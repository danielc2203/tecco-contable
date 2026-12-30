"""Borradores de las declaraciones de IVA, retención en la fuente e ICA.

Salen de los comprobantes de contabilidad del periodo. No reemplazan la declaración: el contador
la revisa y la presenta en el portal de la DIAN o del municipio.
"""

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from io import BytesIO

from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import aliased, selectinload

from app import contabilidad
from app import servicios as s
from app.emision import _leer_lineas
from app.exportar import _hoja
from app.liquidacion import Resultado
from app.models import (
    Asiento,
    BaseRetencion,
    Clase,
    DatosFiscales,
    Documento,
    Emitido,
    EstadoEmitido,
    Nomina,
    Partida,
    Retencion,
    TarifaRetencion,
    Tercero,
    TipoAsiento,
    TipoEmitido,
    Volante,
)

CERO = D(0)
FRECUENCIAS = {
    1: "Mensual", 2: "Bimestral", 4: "Cuatrimestral", 12: "Anual",
}  # fmt: skip
# Renglones del formulario 350: base y retención de personas jurídicas, y luego de naturales.
RETENCIONES = {
    "honorarios": ("Honorarios", 29, 42, 79, 95),
    "comisiones": ("Comisiones", 30, 43, 80, 96),
    "servicios": ("Servicios", 31, 44, 81, 97),
    "rendimientos": ("Rendimientos financieros", 32, 45, 82, 98),
    "arrendamientos": ("Arrendamientos", 33, 46, 83, 99),
    "dividendos": ("Dividendos y participaciones", 35, 48, 85, 101),
    "compras": ("Compras", 36, 49, 86, 102),
    "loterias": ("Loterías, rifas y apuestas", 39, 52, 90, 106),
    "otros": ("Otros pagos sujetos a retención", 41, 54, 92, 108),
}
POR_CUENTA = {
    "236510": "dividendos", "236515": "honorarios", "236520": "comisiones",
    "236525": "servicios", "236530": "arrendamientos", "236535": "rendimientos",
    "236540": "compras", "236545": "loterias",
}  # fmt: skip
# Inventarios, activos fijos, compras de mercancía y papelería. Lo demás son servicios.
BIENES = ("14", "15", "62", "519525", "519530", "529525", "529530")


def redondear(valor: D) -> D:
    """Las declaraciones se diligencian al múltiplo de mil más cercano."""
    return (valor / 1000).quantize(D(1), ROUND_HALF_UP) * 1000


@dataclass
class Casilla:
    numero: int | None
    nombre: str
    valor: D
    total: bool = False


@dataclass
class Declaracion:
    titulo: str
    desde: date
    hasta: date
    # Título de cada parte y sus casillas.
    partes: list[tuple[str, list[Casilla]]] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    # De dónde sale cada valor: fecha, comprobante, tercero, renglón, base y valor.
    soporte: list[list] = field(default_factory=list)

    def valor(self, numero: int) -> D:
        return next(c.valor for _, grupo in self.partes for c in grupo if c.numero == numero)

    @property
    def vacia(self) -> bool:
        return not any(c.valor for _, grupo in self.partes for c in grupo)


def periodo(ano: int, numero: int, meses: int) -> tuple[date, date]:
    """El periodo de tantos meses, contado desde enero."""
    if meses not in FRECUENCIAS or not 1 <= numero <= 12 // meses or not 2000 <= ano <= 2100:
        raise s.ErrorNegocio("Revisa el año y el periodo")
    fin = numero * meses
    return date(ano, fin - meses + 1, 1), date(ano, fin, calendar.monthrange(ano, fin)[1])


# ---------- Lo que pasó en el periodo ----------


@dataclass
class Movimientos:
    """Documentos contabilizados en el periodo y los de antes que se anularon en él."""

    vigentes: list[tuple[date, Documento]]
    anulados: list[tuple[date, Documento]]


def movimientos(ctx: s.Contexto, desde: date, hasta: date) -> Movimientos:
    alta, baja = aliased(Asiento), aliased(Asiento)
    filas = ctx.db.execute(
        select(Documento, alta.fecha, baja.fecha)
        .join(
            alta,
            (alta.empresa_id == Documento.empresa_id)
            & (alta.origen_id == Documento.id)
            & (alta.tipo == TipoAsiento.DOCUMENTO),
        )
        .outerjoin(
            baja,
            (baja.empresa_id == Documento.empresa_id)
            & (baja.origen_id == Documento.id)
            & (baja.tipo == TipoAsiento.ANULACION),
        )
        .where(Documento.empresa_id == ctx.empresa.id, alta.fecha <= hasta)
        .where((alta.fecha >= desde) | baja.fecha.between(desde, hasta))
        .options(
            selectinload(Documento.tercero), selectinload(Documento.concepto),
            selectinload(Documento.retenciones),
        )
        .order_by(alta.fecha, Documento.id)
    ).all()  # fmt: skip
    return Movimientos(
        # Lo que se registró y se anuló dentro del mismo periodo no se declara.
        [(f, d) for d, f, b in filas if f >= desde and (b is None or b > hasta)],
        [(b, d) for d, f, b in filas if f < desde and b is not None and desde <= b <= hasta],
    )


def tarifas_de_iva(ctx: s.Contexto) -> set[int]:
    return set(
        ctx.db.scalars(
            select(TarifaRetencion.id).where(
                TarifaRetencion.empresa_id == ctx.empresa.id,
                TarifaRetencion.base == BaseRetencion.IVA,
            )
        )
    )


def movimiento(ctx: s.Contexto, prefijo: str, desde: date, hasta: date, *tipos) -> D:
    """Débitos menos créditos de unas cuentas, sin el cierre anual."""
    filtros = [Asiento.tipo.in_(tipos)] if tipos else [Asiento.tipo != TipoAsiento.CIERRE]
    return ctx.db.scalar(
        select(func.coalesce(func.sum(Partida.debito - Partida.credito), 0))
        .join(Asiento, Asiento.id == Partida.asiento_id)
        .where(
            Partida.empresa_id == ctx.empresa.id, Partida.cuenta.startswith(prefijo),
            Asiento.fecha.between(desde, hasta), *filtros,
        )
    )  # fmt: skip


def avisos_generales(ctx: s.Contexto, hasta: date) -> list[str]:
    avisos = []
    if hasta >= s.hoy():
        avisos.append("El periodo no ha terminado: los valores pueden cambiar.")
    if quedan := len(contabilidad.contabilizar(ctx, guardar=False)):
        avisos.append(
            f"Hay {quedan} registros sin contabilizar. No están en este borrador: resuélvelos en "
            "Contabilidad."
        )
    return avisos


def _renglon(cuando: date, d: Documento, que: str, base: D, valor: D) -> list:
    return [cuando, f"{d.codigo}, {d.numero}", d.tercero.identificacion, d.tercero.nombre, que,
            base, valor]  # fmt: skip


# ---------- IVA, formulario 300 ----------


def _por_tarifa(subtotal: D, iva: D, lineas: list[dict] | None) -> tuple[dict[int, list[D]], bool]:
    """Base e IVA de cada tarifa. El segundo dato dice si hubo que deducirla."""
    partes: dict[int, list[D]] = {0: [CERO, CERO], 5: [CERO, CERO], 19: [CERO, CERO]}
    if lineas:
        for x in _leer_lineas(lineas):
            tarifa = int(x.tarifa_iva or 0)
            if tarifa in partes:
                partes[tarifa][0] += x.subtotal
                partes[tarifa][1] += x.iva
        if sum(p[0] for p in partes.values()) == subtotal:
            return partes, False
        partes = {k: [CERO, CERO] for k in partes}
    if not iva:
        partes[0][0] = subtotal
        return partes, False
    # Un peso de diferencia por línea es redondeo.
    for tarifa in (19, 5):
        if abs(iva - subtotal * tarifa / 100) <= max(D(5), subtotal / 10000):
            partes[tarifa] = [subtotal, iva]
            return partes, False
    base = min((iva * 100 / 19).quantize(D("0.01")), subtotal)
    partes[19], partes[0] = [base, iva], [subtotal - base, CERO]
    return partes, True


def iva(ctx: s.Contexto, desde: date, hasta: date, *, saldo_anterior: D = CERO) -> Declaracion:
    ctx.exigir("libros")
    x = Declaracion("IVA, formulario 300", desde, hasta, avisos=avisos_generales(ctx, hasta))
    c: dict[int, D] = defaultdict(lambda: CERO)
    datos = ctx.db.scalar(ctx.listar(DatosFiscales))
    descuenta = datos is None or datos.responsable_iva
    if not descuenta:
        x.avisos.append("Los datos fiscales dicen que la empresa no es responsable de IVA.")
    mov = movimientos(ctx, desde, hasta)
    lineas = {
        e.documento_id: e.lineas
        for e in ctx.db.scalars(
            ctx.listar(
                Emitido, Emitido.tipo == TipoEmitido.FACTURA, Emitido.documento_id.is_not(None),
                Emitido.estado != EstadoEmitido.RECHAZADO,
            )
        )
    }  # fmt: skip
    deducidas, de_iva = [], tarifas_de_iva(ctx)
    for anulado, lista in ((False, mov.vigentes), (True, mov.anulados)):
        for cuando, d in lista:
            partes, deducida = _por_tarifa(d.subtotal, d.iva, lineas.get(d.id))
            if deducida:
                deducidas.append(d.codigo)
            for tarifa, (base, valor) in partes.items():
                if not base:
                    continue
                if d.clase == Clase.POR_COBRAR:
                    if anulado:
                        # El IVA de una venta que se deshizo se descuenta en este periodo.
                        c[42] += base
                        c[79] += valor
                        que = "Venta anulada"
                    else:
                        c[{0: 39, 5: 27, 19: 28}[tarifa]] += base
                        c[{0: 39, 5: 58, 19: 59}[tarifa]] += valor
                        que = f"Venta al {tarifa} %" if tarifa else "Venta sin IVA"
                elif anulado:
                    c[56] += base
                    c[66] += valor if descuenta else CERO
                    que = "Compra anulada"
                else:
                    bien = d.concepto.cuenta.startswith(BIENES)
                    de_que = "Compra" if bien else "Servicio comprado"
                    if tarifa and descuenta:
                        c[
                            {(5, True): 50, (19, True): 51, (5, False): 52, (19, False): 53}[
                                tarifa, bien
                            ]
                        ] += base
                        c[
                            {(5, True): 71, (19, True): 72, (5, False): 74, (19, False): 75}[
                                tarifa, bien
                            ]
                        ] += valor
                        que = f"{de_que} al {tarifa} %"
                    else:
                        c[54] += base
                        que = f"{de_que} sin IVA descontable"
                x.soporte.append(_renglon(cuando, d, que, base, valor))
            if d.clase == Clase.POR_COBRAR:
                for r in d.retenciones:
                    if r.tarifa_id in de_iva:
                        c[85] += -r.valor if anulado else r.valor
    c[85] = max(c[85], CERO)
    c[84] = saldo_anterior
    c = defaultdict(lambda: CERO, {k: redondear(v) for k, v in c.items()})
    c[41] = c[27] + c[28] + c[39]
    c[43] = c[41] - c[42]
    c[55] = c[50] + c[51] + c[52] + c[53] + c[54]
    c[57] = c[55] - c[56]
    c[67] = c[58] + c[59] + c[66]
    c[77] = c[71] + c[72] + c[74] + c[75]
    c[81] = c[77] + c[79]
    c[82], c[83] = max(c[67] - c[81], CERO), max(c[81] - c[67], CERO)
    a_favor = c[83] + c[84] + c[85]
    c[86] = max(c[82] - a_favor, CERO)
    c[88], c[89] = c[86], max(a_favor - c[82], CERO)

    def grupo(titulo: str, *filas: tuple[int, str]) -> None:
        totales = {41, 43, 55, 57, 67, 77, 81, 82, 83, 88, 89}
        x.partes.append((titulo, [Casilla(n, t, c[n], n in totales) for n, t in filas]))

    grupo(
        "Ingresos", (27, "Por operaciones al 5 %"), (28, "Por operaciones a la tarifa general"),
        (39, "Por operaciones excluidas o sin IVA"), (41, "Total ingresos brutos"),
        (42, "Devoluciones en ventas"), (43, "Total ingresos netos"),
    )  # fmt: skip
    grupo(
        "Compras", (50, "De bienes gravados al 5 %"), (51, "De bienes a la tarifa general"),
        (52, "De servicios gravados al 5 %"), (53, "De servicios a la tarifa general"),
        (54, "De bienes y servicios excluidos, exentos o no gravados"),
        (55, "Total compras brutas"), (56, "Devoluciones en compras"),
        (57, "Total compras netas"),
    )  # fmt: skip
    grupo(
        "IVA generado", (58, "A la tarifa del 5 %"), (59, "A la tarifa general"),
        (66, "IVA recuperado en devoluciones de compras"), (67, "Total IVA generado"),
    )  # fmt: skip
    grupo(
        "IVA descontable", (71, "Por compras de bienes al 5 %"),
        (72, "Por compras de bienes a la tarifa general"), (74, "Por servicios al 5 %"),
        (75, "Por servicios a la tarifa general"), (77, "Total IVA pagado"),
        (79, "IVA de devoluciones en ventas"), (81, "Total IVA descontable"),
    )  # fmt: skip
    grupo(
        "Liquidación", (82, "Saldo a pagar por el periodo"), (83, "Saldo a favor del periodo"),
        (84, "Saldo a favor del periodo anterior"), (85, "Retenciones de IVA que nos practicaron"),
        (88, "Total saldo a pagar, sin sanciones"), (89, "Total saldo a favor"),
    )  # fmt: skip
    if deducidas:
        x.avisos.append(
            "Tienen IVA que no es del 5 % ni del 19 % de todo el subtotal, y se repartieron entre "
            f"gravado al 19 % y sin IVA: {', '.join(deducidas)}. Revísalas."
        )
    if c[39]:
        x.avisos.append(
            "Las ventas sin IVA van en la casilla 39. Las exentas o no gravadas van en la 35, la "
            "40 u otra: sepáralas según lo vendido."
        )
    if any(d.concepto.cuenta.startswith("15") and d.iva for _, d in mov.vigentes):
        x.avisos.append(
            "Hay IVA en compra de activos fijos. Decide si se descuenta aquí o en renta, artículo "
            "258-1 del Estatuto Tributario."
        )
    otros = -movimiento(
        ctx, "4", desde, hasta, TipoAsiento.CAJA, TipoAsiento.MANUAL, TipoAsiento.REVERSO
    )
    if otros:
        x.avisos.append(
            f"Hay ingresos contabilizados sin factura por {s.pesos(otros)}, como intereses. No "
            "están en las casillas."
        )
    papeles = contabilidad.papeles(ctx)
    en_libros = sum(
        (-movimiento(ctx, papeles[p], desde, hasta, TipoAsiento.DOCUMENTO, TipoAsiento.ANULACION,
                     TipoAsiento.MANUAL, TipoAsiento.REVERSO)
         for p in {"iva_ventas", "iva_compras"} & papeles.keys()), CERO,
    )  # fmt: skip
    if abs(en_libros - (c[67] - c[81])) > 5000:
        x.avisos.append(
            f"En los libros el IVA del periodo da {s.pesos(en_libros)} y en este borrador "
            f"{s.pesos(c[67] - c[81])}. Revisa los comprobantes manuales de las cuentas de IVA."
        )
    return x


# ---------- Retención en la fuente, formulario 350 ----------


def persona_natural(t: Tercero) -> bool:
    return t.persona_natural or t.tipo_identificacion != "NIT"


def cuenta_de(r: Retencion, papeles: dict[str, str]) -> str:
    return r.cuenta or papeles.get("retencion_por_pagar", "")


def de_salarios(r: Resultado) -> tuple[D, D]:
    """Pagos gravables y retención de un volante. Sin retención no hay base que informar."""
    retenido = sum((x.valor for x in r.deducciones if x.clave == "retencion"), CERO)
    if not retenido:
        return CERO, CERO
    aportes = sum((x.valor for x in r.deducciones if x.clave in ("salud", "pension")), CERO)
    return r.devengado - aportes, retenido


def _volantes(ctx: s.Contexto, tipo: TipoAsiento, desde: date, hasta: date) -> list:
    return ctx.db.execute(
        select(Volante, Asiento.fecha)
        .join(Nomina, (Nomina.empresa_id == Volante.empresa_id) & (Nomina.id == Volante.nomina_id))
        .join(Asiento, (Asiento.empresa_id == Nomina.empresa_id) & (Asiento.origen_id == Nomina.id))
        .where(
            Volante.empresa_id == ctx.empresa.id, Asiento.tipo == tipo,
            Asiento.fecha.between(desde, hasta),
        )
        .options(selectinload(Volante.nomina), selectinload(Volante.empleado))
        .order_by(Asiento.fecha, Volante.id)
    ).all()  # fmt: skip


def retencion(ctx: s.Contexto, ano: int, mes: int, *, autorretencion: D = CERO) -> Declaracion:
    """La autorretención es la tarifa del artículo 114-1, en porcentaje."""
    ctx.exigir("libros")
    ctx.exigir("ver_nomina")
    desde, hasta = periodo(ano, mes, 1)
    x = Declaracion(
        "Retención en la fuente, formulario 350", desde, hasta, avisos=avisos_generales(ctx, hasta)
    )
    c: dict[int, D] = defaultdict(lambda: CERO)
    mov, de_iva, papeles = (
        movimientos(ctx, desde, hasta), tarifas_de_iva(ctx), contabilidad.papeles(ctx),
    )  # fmt: skip
    de_ica = CERO
    for anulado, lista in ((False, mov.vigentes), (True, mov.anulados)):
        for cuando, d in lista:
            if d.clase != Clase.POR_PAGAR:
                continue
            for r in d.retenciones:
                cuenta = cuenta_de(r, papeles)
                if cuenta.startswith("2368"):
                    de_ica += -r.valor if anulado else r.valor
                    continue
                if r.tarifa_id in de_iva:
                    c[133 if anulado else 131] += r.valor
                    que = "IVA"
                else:
                    nombre, *casillas = RETENCIONES[POR_CUENTA.get(cuenta[:6], "otros")]
                    que = f"{nombre}, {'natural' if persona_natural(d.tercero) else 'jurídica'}"
                    if anulado:
                        c[129] += r.valor
                    else:
                        base, valor = casillas[2:] if persona_natural(d.tercero) else casillas[:2]
                        c[base] += r.base
                        c[valor] += r.valor
                x.soporte.append(
                    _renglon(cuando, d, f"Anulada: {que}" if anulado else que, r.base, r.valor)
                )
    # Una nómina que se aprobó y se anuló en el mismo mes no se declara.
    altas = _volantes(ctx, TipoAsiento.NOMINA, desde, hasta)
    bajas = _volantes(ctx, TipoAsiento.ANULACION_NOMINA, desde, hasta)
    en_mes, fuera = {v.id for v, _ in altas}, {v.id for v, _ in bajas}
    for lista, anulado in ((altas, False), (bajas, True)):
        for v, cuando in lista:
            if v.id in en_mes and v.id in fuera:
                continue
            base, valor = de_salarios(Resultado.leer(v.calculo))
            if not valor:
                continue
            if anulado:
                c[129] += valor
            else:
                c[77] += base
                c[93] += valor
            t = v.empleado.tercero
            x.soporte.append([
                cuando, contabilidad.nombre_nomina(v.nomina), t.identificacion, t.nombre,
                "Anulada: rentas de trabajo" if anulado else "Rentas de trabajo", base, valor,
            ])  # fmt: skip
    if autorretencion:
        ingresos = -movimiento(ctx, "4", desde, hasta)
        c[59] = max(ingresos, CERO)
        c[68] = c[59] * autorretencion / 100
    c = defaultdict(lambda: CERO, {k: redondear(v) for k, v in c.items()})
    retenidas = [n for fila in RETENCIONES.values() for n in (fila[2], fila[4])]
    c[130] = sum((c[n] for n in retenidas), CERO) + c[68] + c[93] - c[129]
    c[134] = c[131] - c[133]
    c[136] = c[130] + c[134]
    c[138] = c[136]

    juridicas, naturales = [], [
        Casilla(77, "Rentas de trabajo: pagos gravables", c[77]),
        Casilla(93, "Rentas de trabajo: retención", c[93]),
    ]  # fmt: skip
    for nombre, *n in RETENCIONES.values():
        for grupo, base, valor in ((juridicas, n[0], n[1]), (naturales, n[2], n[3])):
            if c[base] or c[valor]:
                grupo += [
                    Casilla(base, f"{nombre}: base", c[base]),
                    Casilla(valor, f"{nombre}: retención", c[valor]),
                ]
    x.partes = [
        ("Pagos a personas jurídicas", juridicas),
        ("Pagos a personas naturales", naturales),
        ("Autorretención del artículo 114-1", [
            Casilla(59, "Base", c[59]), Casilla(68, "Autorretención", c[68]),
        ]),
        ("Liquidación", [
            Casilla(129, "Menos retenciones de renta en exceso o anuladas", c[129]),
            Casilla(130, "Total retenciones de renta", c[130], True),
            Casilla(131, "IVA retenido a responsables", c[131]),
            Casilla(133, "Menos retenciones de IVA en exceso o anuladas", c[133]),
            Casilla(134, "Total retenciones de IVA", c[134], True),
            Casilla(136, "Total retenciones", c[136], True),
            Casilla(138, "Total a pagar, sin sanciones", c[138], True),
        ]),
    ]  # fmt: skip
    x.partes = [p for p in x.partes if p[1]]
    sin_cuenta = sorted({
        r.nombre for _, d in mov.vigentes if d.clase == Clase.POR_PAGAR
        for r in d.retenciones if not r.cuenta and r.tarifa_id not in de_iva
    })  # fmt: skip
    if sin_cuenta:
        x.avisos.append(
            f"Estas tarifas no tienen cuenta y quedaron en el renglón de la cuenta general: "
            f"{', '.join(sin_cuenta)}. Asígnales la suya en Conceptos y retenciones."
        )
    if not autorretencion and ctx.empresa.exonerada_aportes:
        x.avisos.append(
            "La nómina está marcada como exonerada de aportes. Esas empresas suelen practicarse "
            "la autorretención del artículo 114-1: escribe la tarifa de su actividad."
        )
    if c[93]:
        x.avisos.append(
            "La casilla 77 lleva lo devengado menos salud y pensión de quienes tuvieron "
            "retención. Confirma si debe restarse también la parte exenta."
        )
    if de_ica:
        x.avisos.append(
            f"Se practicaron retenciones de ICA por {s.pesos(de_ica)}. Se declaran al municipio, "
            "no en este formulario."
        )
    if c[130] < 0 or c[134] < 0:
        x.avisos.append("Lo anulado pasa de lo retenido: se descuenta en los meses siguientes.")
    if x.vacia:
        x.avisos.append("Sin retenciones en el mes no hay que presentar esta declaración.")
    en_libros = -sum(
        movimiento(ctx, cuenta, desde, hasta, TipoAsiento.DOCUMENTO, TipoAsiento.ANULACION,
                   TipoAsiento.NOMINA, TipoAsiento.ANULACION_NOMINA, TipoAsiento.MANUAL,
                   TipoAsiento.REVERSO)
        for cuenta in ("2365", "2367")
    )  # fmt: skip
    en_borrador = c[136] - c[68]
    if abs(en_libros - en_borrador) > 5000:
        x.avisos.append(
            f"En los libros las retenciones del mes suman {s.pesos(en_libros)} y en este borrador "
            f"{s.pesos(en_borrador)}. Revisa las cuentas 2365 y 2367."
        )
    return x


# ---------- ICA ----------


def ica(
    ctx: s.Contexto,
    desde: date,
    hasta: date,
    *,
    tarifa: D = CERO,
    fuera: D = CERO,
    avisos_tableros: bool = False,
) -> Declaracion:
    """Impuesto de industria y comercio de un municipio. La tarifa va por mil."""
    ctx.exigir("libros")
    x = Declaracion("Industria y comercio (ICA)", desde, hasta, avisos=avisos_generales(ctx, hasta))
    devoluciones = movimiento(ctx, "4175", desde, hasta)
    brutos = devoluciones - movimiento(ctx, "4", desde, hasta)
    if fuera > brutos - devoluciones:
        raise s.ErrorNegocio("Los ingresos de otros municipios pasan de los ingresos del periodo")
    base = redondear(brutos - devoluciones - fuera)
    impuesto = redondear(base * tarifa / 1000)
    tableros = redondear(impuesto * 15 / 100) if avisos_tableros else CERO
    papeles = contabilidad.papeles(ctx)
    mov, favor, practicadas = movimientos(ctx, desde, hasta), CERO, CERO
    for anulado, lista in ((False, mov.vigentes), (True, mov.anulados)):
        for cuando, d in lista:
            for r in d.retenciones:
                if d.clase == Clase.POR_COBRAR and r.cuenta_a_favor.startswith("135518"):
                    favor += -r.valor if anulado else r.valor
                    que = "ICA que nos retuvieron"
                elif d.clase == Clase.POR_PAGAR and cuenta_de(r, papeles).startswith("2368"):
                    practicadas += -r.valor if anulado else r.valor
                    que = "ICA que retuvimos"
                else:
                    continue
                x.soporte.append(
                    _renglon(cuando, d, f"Anulada: {que}" if anulado else que, r.base, r.valor)
                )
    favor, practicadas = redondear(favor), redondear(practicadas)
    a_cargo = impuesto + tableros
    x.partes = [
        ("Base gravable", [
            Casilla(None, "Ingresos brutos del periodo", redondear(brutos)),
            Casilla(None, "Menos devoluciones", redondear(devoluciones)),
            Casilla(None, "Menos ingresos de otros municipios", redondear(fuera)),
            Casilla(None, "Base gravable", base, True),
        ]),
        ("Impuesto", [
            Casilla(None, f"Industria y comercio, {tarifa.normalize():f} por mil", impuesto),
            Casilla(None, "Avisos y tableros, 15 % del impuesto", tableros),
            Casilla(None, "Total impuesto", a_cargo, True),
            Casilla(None, "Menos ICA que nos retuvieron", favor),
            Casilla(None, "Saldo a pagar" if a_cargo >= favor else "Saldo a favor",
                    abs(a_cargo - favor), True),
        ]),
        ("Retenciones de ICA practicadas a otros", [
            Casilla(None, "Se declaran aparte en Bogotá", practicadas),
        ]),
    ]  # fmt: skip
    if not tarifa:
        x.avisos.append("Escribe la tarifa por mil de la actividad en el municipio.")
    x.avisos.append(
        "La base toma todas las cuentas de ingresos. Resta en «otros municipios» lo que no se "
        "grava aquí y revisa ingresos excluidos, como la venta de activos fijos."
    )
    return x


# ---------- Excel ----------


def excel(x: Declaracion) -> bytes:
    libro = Workbook()
    libro.remove(libro.active)
    _hoja(
        libro, "Borrador", ["Parte", "Casilla", "Concepto", "Valor"],
        [["", "", f"{x.titulo}. Del {x.desde} al {x.hasta}", None]]
        + [
            [titulo, str(c.numero or ""), c.nombre, c.valor]
            for titulo, grupo in x.partes for c in grupo
        ],
    )  # fmt: skip
    _hoja(
        libro, "Soporte",
        ["Fecha", "Documento", "Identificación", "Tercero", "Renglón", "Base", "Impuesto"],
        x.soporte,
    )  # fmt: skip
    _hoja(libro, "Por revisar", ["Antes de declarar"], [[a] for a in x.avisos])
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()
