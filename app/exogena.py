"""Información exógena del año: los datos de cada formato de la DIAN, en Excel.

Conceptos y topes de la Resolución 000227 de 2025 y sus modificaciones para el año gravable 2026.
Los libros no saben todo lo que pide la DIAN: lo que falta queda señalado en una hoja aparte.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP
from decimal import Decimal as D
from io import BytesIO

from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app import contabilidad, impuestos, legales
from app import servicios as s
from app.emision import CODIGO_IDENTIFICACION
from app.exportar import _hoja
from app.liquidacion import Resultado
from app.models import (
    Asiento,
    Clase,
    Cuenta,
    DatosFiscales,
    Documento,
    Empleado,
    EstadoNomina,
    Nomina,
    Partida,
    Tercero,
    TipoAsiento,
    TipoNomina,
    Volante,
)

CERO = D(0)
MENORES = "222222222"
DIAN = ("31", "800197268", "4", "DIRECCIÓN DE IMPUESTOS Y ADUANAS NACIONALES")
COMPLETAR = "COMPLETAR"
# Cuenta, o grupo de cuentas, y concepto en que se informa. Manda la más larga.
PAGOS = {
    "14": "5007", "15": "5008", "1592": "", "62": "5007", "6": "5016", "7": "5016", "5": "5016",
    "5105": "", "5205": "", "5110": "5002", "5210": "5002", "5115": "5015", "5215": "5015",
    "511510": "5101", "521510": "5101", "5120": "5005", "5220": "5005", "5125": "5058",
    "5225": "5058", "5135": "5004", "5235": "5004", "5145": "5004", "5245": "5004", "5160": "",
    "5260": "", "5165": "", "5265": "", "5199": "", "5299": "", "530515": "5003",
    "530520": "5006", "530525": "5088", "5310": "", "54": "",
}  # fmt: skip
CONCEPTOS = {
    "5002": "Honorarios", "5003": "Comisiones", "5004": "Servicios", "5005": "Arrendamientos",
    "5006": "Intereses", "5007": "Compra de activos movibles", "5008": "Compra de activos fijos",
    "5010": "Caja, SENA e ICBF", "5011": "Salud y riesgos laborales", "5012": "Pensión",
    "5015": "Impuestos deducidos", "5016": "Demás costos y deducciones",
    "5058": "Aportes, tasas y contribuciones", "5088": "Diferencia en cambio",
    "5101": "Gravamen a los movimientos financieros", "1302": "Retención por ventas",
    "1303": "Retención por servicios", "1304": "Retención por honorarios",
    "1305": "Retención por comisiones", "1306": "Retención por rendimientos",
    "1307": "Retención por arrendamientos", "1308": "Retención por otros conceptos",
    "1309": "Retención de IVA", "4001": "Ingresos de actividades ordinarias",
    "4002": "Otros ingresos", "4003": "Intereses y rendimientos", "1315": "Clientes",
    "1316": "Socios", "1317": "Otras cuentas por cobrar", "2201": "Proveedores",
    "2202": "Socios", "2203": "Obligaciones financieras", "2204": "Impuestos",
    "2214": "Seguridad social, parafiscales y cesantías", "2215": "Pasivos laborales",
    "2206": "Demás pasivos",
}  # fmt: skip
INGRESOS = {"41": "4001", "4": "4002", "4210": "4003"}
RETENIDAS = {
    "41": "1303", "4120": "1302", "4135": "1302", "4210": "1306", "4220": "1307", "4": "1308",
}  # fmt: skip
POR_COBRAR = {"13": "1317", "1305": "1315", "1325": "1316", "1355": "", "1399": ""}
POR_PAGAR = {
    "2": "2206", "21": "2203", "22": "2201", "2355": "2202", "2360": "2202", "2365": "2204",
    "2367": "2204", "2368": "2204", "24": "2204", "2370": "2214", "25": "2215", "2510": "2214",
}  # fmt: skip


def concepto(mapa: dict[str, str], cuenta: str) -> str:
    for largo in range(len(cuenta), 0, -1):
        if cuenta[:largo] in mapa:
            return mapa[cuenta[:largo]]
    return ""


def entero(valor: D) -> D:
    return valor.quantize(D(1), ROUND_HALF_UP)


@dataclass
class Formato:
    codigo: str
    version: str
    nombre: str
    columnas: list[str]
    filas: list[list] = field(default_factory=list)

    @property
    def titulo(self) -> str:
        return f"{self.codigo} v{self.version}"


@dataclass
class Exogena:
    ano: int
    formatos: list[Formato] = field(default_factory=list)
    faltan: list[str] = field(default_factory=list)

    def formato(self, codigo: str) -> Formato:
        return next(f for f in self.formatos if f.codigo == codigo)


# ---------- A quién se informa ----------

PERSONA = [
    "Tipo de documento", "Número", "DV", "Primer apellido", "Segundo apellido", "Primer nombre",
    "Otros nombres", "Razón social",
]  # fmt: skip
LUGAR = ["Dirección", "Departamento", "Municipio", "País"]


class _Quien:
    """Arma las columnas de cada tercero y anota lo que le falta."""

    def __init__(self, ctx: s.Contexto, faltan: list[str]):
        self.terceros = {t.id: t for t in ctx.db.scalars(ctx.listar(Tercero))}
        self.faltan = faltan
        self.datos = ctx.db.scalar(ctx.listar(DatosFiscales))
        numero, _, dv = ctx.empresa.nit.partition("-")
        self.propia = ["31", numero, dv, "", "", "", "", ctx.empresa.nombre]
        self.sede = self._sede()

    def _sede(self) -> list[str]:
        d = self.datos
        return self._lugar(d.direccion, d.municipio) if d else ["", "", "", "169"]

    @staticmethod
    def _lugar(direccion: str, municipio: str) -> list[str]:
        return [direccion, municipio[:2], municipio[2:], "169"]

    def _falta(self, texto: str) -> None:
        if texto not in self.faltan:
            self.faltan.append(texto)

    def persona(self, clave) -> list[str]:
        """La clave es un tercero, una entidad ya identificada o el nombre de una sin NIT."""
        if clave == MENORES:
            return ["43", MENORES, "", "", "", "", "", "CUANTÍAS MENORES"]
        if clave is None:
            return ["", COMPLETAR, "", "", "", "", "", "SIN TERCERO EN LOS LIBROS"]
        if isinstance(clave, tuple):
            tipo, numero, dv, nombre = clave
            return [tipo, numero, dv, "", "", "", "", nombre]
        if isinstance(clave, str):
            self._falta(f"Escribe el NIT de {clave}.")
            return ["31", COMPLETAR, "", "", "", "", "", clave.upper()]
        t = self.terceros[clave]
        numero, _, dv = t.identificacion.partition("-")
        tipo = CODIGO_IDENTIFICACION[t.tipo_identificacion]
        if not impuestos.persona_natural(t):
            return [tipo, numero, dv, "", "", "", "", t.nombre]
        if not (t.primer_nombre and t.primer_apellido):
            self._falta(f"Separa en Terceros los nombres y los apellidos de {t.nombre}.")
        return [tipo, numero, dv, t.primer_apellido, t.segundo_apellido, t.primer_nombre,
                t.otros_nombres, "" if t.primer_apellido else t.nombre]  # fmt: skip

    def lugar(self, clave) -> list[str]:
        if clave == MENORES:
            return self.sede
        if clave is None or isinstance(clave, str | tuple):
            return ["", "", "", "169"]
        t = self.terceros[clave]
        if not (t.direccion and t.municipio):
            self._falta(f"Escribe en Terceros la dirección y el municipio de {t.nombre}.")
        return self._lugar(t.direccion, t.municipio)


# ---------- Libros ----------


def _asientos(ctx: s.Contexto, ano: int) -> list[Asiento]:
    """La nómina se informa aparte y el cierre no es una operación."""
    fuera = (TipoAsiento.CIERRE, TipoAsiento.NOMINA, TipoAsiento.ANULACION_NOMINA)
    return list(
        ctx.db.scalars(
            ctx.listar(
                Asiento, Asiento.fecha.between(date(ano, 1, 1), date(ano, 12, 31)),
                Asiento.tipo.not_in(fuera),
            )
            .options(selectinload(Asiento.partidas))
            .order_by(Asiento.numero)
        )
    )  # fmt: skip


def _volantes(ctx: s.Contexto, ano: int) -> list[tuple[Volante, Resultado]]:
    lista = ctx.db.scalars(
        select(Volante)
        .join(Nomina, (Nomina.empresa_id == Volante.empresa_id) & (Nomina.id == Volante.nomina_id))
        .where(
            Volante.empresa_id == ctx.empresa.id, Nomina.estado == EstadoNomina.APROBADA,
            Nomina.hasta.between(date(ano, 1, 1), date(ano, 12, 31)),
        )
        .options(
            selectinload(Volante.nomina),
            selectinload(Volante.empleado).selectinload(Empleado.tercero),
        )
        .order_by(Volante.id)
    )  # fmt: skip
    return [(v, Resultado.leer(v.calculo)) for v in lista]


def _entidad(clave: str, e: Empleado) -> str:
    return {
        "salud": e.eps or "la EPS", "pension": e.fondo_pension or "el fondo de pensiones",
        "riesgos": "la ARL", "caja": "la caja de compensación", "sena": "SENA", "icbf": "ICBF",
        "cesantias": e.fondo_cesantias or "el fondo de cesantías",
    }[clave]  # fmt: skip


# ---------- 1001: pagos y retenciones practicadas ----------


@dataclass
class _Pago:
    deducible: D = CERO
    no_deducible: D = CERO
    iva: D = CERO
    renta: D = CERO
    iva_retenido: D = CERO

    def sumar(self, otro: "_Pago") -> None:
        for campo in ("deducible", "no_deducible", "iva", "renta", "iva_retenido"):
            setattr(self, campo, getattr(self, campo) + getattr(otro, campo))

    @property
    def base(self) -> D:
        return self.deducible + self.no_deducible

    def valores(self) -> list[D]:
        return [entero(v) for v in (self.deducible, self.no_deducible, self.iva, CERO, self.renta,
                                    CERO, self.iva_retenido, CERO)]  # fmt: skip


def _pagos(ctx, asientos, volantes, quien: _Quien, uvt: D, faltan: list[str]) -> Formato:
    f = Formato(
        "1001", "11", "Pagos y retenciones practicadas",
        ["Concepto", *PERSONA, *LUGAR, "Pago deducible", "Pago no deducible",
         "IVA mayor valor deducible", "IVA mayor valor no deducible", "Retención de renta",
         "Retención de renta asumida", "Retención de IVA a responsables",
         "Retención de IVA a no residentes"],
    )  # fmt: skip
    pagos: dict[tuple[str, object], _Pago] = defaultdict(_Pago)
    descuenta = quien.datos is None or quien.datos.responsable_iva
    ivas = {} if descuenta else {
        id_: valor
        for id_, valor in ctx.db.execute(
            select(Documento.id, Documento.iva).where(
                Documento.empresa_id == ctx.empresa.id, Documento.clase == Clase.POR_PAGAR
            )
        )
    }  # fmt: skip
    sueltas = saldos_iniciales = CERO
    for a in asientos:
        del_asiento: dict[object, dict[str, D]] = defaultdict(lambda: defaultdict(lambda: CERO))
        for p in a.partidas:
            if de_que := concepto(PAGOS, p.cuenta):
                if (
                    p.tercero_id is None
                    and p.cuenta.startswith(("14", "15"))
                    and a.tipo in (TipoAsiento.MANUAL, TipoAsiento.REVERSO)
                ):
                    # Casi siempre son saldos de apertura, no una compra del año.
                    saldos_iniciales += p.debito - p.credito
                    continue
                del_asiento[p.tercero_id][de_que] += p.debito - p.credito
        for p in a.partidas:
            if not p.cuenta.startswith(("2365", "2367")) or p.cuenta.startswith(
                ("236505", "236575")
            ):
                continue
            # Al pagar la declaración también se mueve la cuenta, pero sin un gasto al lado.
            if p.tercero_id not in del_asiento:
                if a.tipo != TipoAsiento.CAJA:
                    sueltas += p.credito - p.debito
                continue
            grupo = del_asiento[p.tercero_id]
            mayor = max(grupo, key=lambda k: abs(grupo[k]))
            campo = "renta" if p.cuenta.startswith("2365") else "iva_retenido"
            pagos[mayor, p.tercero_id].sumar(_Pago(**{campo: p.credito - p.debito}))
        for tercero, grupo in del_asiento.items():
            for de_que, valor in grupo.items():
                parte = _Pago(deducible=valor)
                if a.tipo in (TipoAsiento.DOCUMENTO, TipoAsiento.ANULACION) and ivas.get(
                    a.origen_id
                ):
                    signo = 1 if a.tipo == TipoAsiento.DOCUMENTO else -1
                    parte = _Pago(
                        deducible=valor - signo * ivas[a.origen_id], iva=signo * ivas[a.origen_id]
                    )
                pagos[de_que, tercero].sumar(parte)
    if saldos_iniciales:
        faltan.append(
            f"Hay inventarios o activos fijos por {s.pesos(saldos_iniciales)} en comprobantes "
            "manuales sin tercero, como los saldos iniciales. No están en el formato 1001: si son "
            "compras del año, regístralas con su proveedor."
        )
    if sueltas:
        faltan.append(
            f"Hay retenciones por {s.pesos(sueltas)} en comprobantes sin gasto del mismo tercero. "
            "No están en el formato 1001."
        )
    for v, r in volantes:
        if v.nomina.tipo == TipoNomina.CESANTIAS:
            continue
        for lista, campo in ((r.aportes, "deducible"), (r.deducciones, "no_deducible")):
            for x in lista:
                de_que = {
                    "salud": "5011", "riesgos": "5011", "pension": "5012", "caja": "5010",
                    "sena": "5010", "icbf": "5010",
                }.get(x.clave)  # fmt: skip
                if de_que:
                    clave = de_que, _entidad(x.clave, v.empleado)
                    pagos[clave].sumar(_Pago(**{campo: x.valor}))
    if any(tercero is None for _, tercero in pagos):
        faltan.append(
            "Hay gastos sin tercero, como cuotas del banco o servicios públicos. En el formato "
            "1001 salen como «sin tercero en los libros»: escribe a quién se pagó."
        )
    por_persona: dict[object, _Pago] = defaultdict(_Pago)
    for (_, tercero), p in pagos.items():
        por_persona[tercero].sumar(p)
    menores: dict[str, _Pago] = defaultdict(_Pago)
    for (de_que, tercero), p in sorted(pagos.items(), key=lambda x: (x[0][0], str(x[0][1]))):
        if not any(p.valores()):
            continue
        todo = por_persona[tercero]
        if tercero is not None and todo.base < 3 * uvt and not (todo.renta or todo.iva_retenido):
            menores[de_que].sumar(p)
            continue
        f.filas.append([de_que, *quien.persona(tercero), *quien.lugar(tercero), *p.valores()])
    for de_que, p in menores.items():
        f.filas.append([de_que, *quien.persona(MENORES), *quien.lugar(MENORES), *p.valores()])
    return f


# ---------- 1003, 1005, 1006 y 1007 ----------


def _nos_retuvieron(ctx, ano: int, quien: _Quien) -> Formato:
    f = Formato(
        "1003", "7", "Retenciones que nos practicaron",
        ["Concepto", *PERSONA, *LUGAR, "Pago sujeto a retención", "Retención"],
    )  # fmt: skip
    mov = impuestos.movimientos(ctx, date(ano, 1, 1), date(ano, 12, 31))
    de_iva = impuestos.tarifas_de_iva(ctx)
    total: dict[tuple[str, int], list[D]] = defaultdict(lambda: [CERO, CERO])
    for lista, signo in ((mov.vigentes, 1), (mov.anulados, -1)):
        for _, d in lista:
            if d.clase != Clase.POR_COBRAR:
                continue
            for r in d.retenciones:
                if r.cuenta_a_favor.startswith("135518"):
                    continue
                de_que = "1309" if r.tarifa_id in de_iva else concepto(RETENIDAS, d.concepto.cuenta)
                fila = total[de_que or "1308", d.tercero_id]
                fila[0] += signo * r.base
                fila[1] += signo * r.valor
    for (de_que, tercero), valores in sorted(total.items()):
        if any(valores):
            f.filas.append(
                [de_que, *quien.persona(tercero), *quien.lugar(tercero), *map(entero, valores)]
            )
    return f


def _por_tercero(asientos, prueba) -> dict[tuple, list[D]]:
    """Débitos y créditos por tercero de las partidas que clasifica la prueba."""
    total: dict[tuple, list[D]] = defaultdict(lambda: [CERO, CERO])
    for a in asientos:
        for p in a.partidas:
            if de_que := prueba(p.cuenta):
                total[de_que, p.tercero_id][0] += p.debito
                total[de_que, p.tercero_id][1] += p.credito
    return total


def _ivas(ctx, asientos, quien: _Quien) -> list[Formato]:
    papeles = contabilidad.papeles(ctx)
    ventas, compras = papeles.get("iva_ventas"), papeles.get("iva_compras")
    # Pagar la declaración o cruzar las dos cuentas no es una compra ni una venta.
    propios = [a for a in asientos if a.tipo in (TipoAsiento.DOCUMENTO, TipoAsiento.ANULACION)]
    total = _por_tercero(
        propios, lambda c: "v" if c == ventas else "c" if c == compras else ""
    )  # fmt: skip
    descontable = Formato(
        "1005", "9", "IVA descontable",
        [*PERSONA, "IVA descontable", "IVA de devoluciones en ventas"],
    )  # fmt: skip
    generado = Formato(
        "1006", "8", "IVA generado",
        [*PERSONA, "IVA generado", "IVA recuperado en devoluciones de compras",
         "Impuesto al consumo"],
    )  # fmt: skip
    for tercero in sorted({t for _, t in total}, key=lambda t: t or 0):
        venta, compra = total["v", tercero], total["c", tercero]
        if compra[0] or venta[0]:
            descontable.filas.append([*quien.persona(tercero), entero(compra[0]), entero(venta[0])])
        if venta[1] or compra[1]:
            generado.filas.append(
                [*quien.persona(tercero), entero(venta[1]), entero(compra[1]), CERO]
            )
    return [descontable, generado]


def _ingresos(asientos, quien: _Quien, faltan: list[str]) -> Formato:
    f = Formato(
        "1007", "9", "Ingresos recibidos",
        ["Concepto", *PERSONA, "País", "Ingresos brutos", "Devoluciones y descuentos"],
    )  # fmt: skip
    total = _por_tercero(asientos, lambda c: concepto(INGRESOS, c))
    for (de_que, tercero), (debito, credito) in sorted(
        total.items(), key=lambda x: (x[0][0], x[0][1] or 0)
    ):
        if tercero is None:
            faltan.append(
                f"Hay {CONCEPTOS[de_que].lower()} sin tercero por {s.pesos(credito - debito)}. En "
                "el formato 1007 van como cuantías menores: si sabes quién pagó, cámbialo."
            )
        quienes = quien.persona(MENORES if tercero is None else tercero)
        f.filas.append([de_que, *quienes, "169", entero(credito), entero(debito)])
    return f


# ---------- 1008 y 1009: saldos al 31 de diciembre ----------


def _saldos(ctx, ano: int, quien: _Quien, uvt: D, faltan: list[str]) -> list[Formato]:
    cobrar = Formato(
        "1008", "7", "Cuentas por cobrar al 31 de diciembre",
        ["Concepto", *PERSONA, *LUGAR, "Saldo"],
    )  # fmt: skip
    pagar = Formato(
        "1009", "7", "Pasivos al 31 de diciembre", ["Concepto", *PERSONA, *LUGAR, "Saldo"]
    )  # fmt: skip
    papeles = {
        cuenta: papel.removeprefix("deuda_")
        for papel, cuenta in contabilidad.papeles(ctx).items()
        if papel in ("deuda_salud", "deuda_pension", "deuda_riesgos", "deuda_parafiscales",
                     "deuda_cesantias")
    }  # fmt: skip
    empleados = {
        e.tercero_id: e for e in ctx.db.scalars(ctx.listar(Empleado).order_by(Empleado.id))
    }
    # El cierre lleva los resultados a la cuenta 36: no toca estas.
    saldos = ctx.db.execute(
        select(Partida.cuenta, Partida.tercero_id, func.sum(Partida.debito - Partida.credito))
        .join(Asiento, Asiento.id == Partida.asiento_id)
        .where(
            Partida.empresa_id == ctx.empresa.id, Asiento.fecha <= date(ano, 12, 31),
            Partida.cuenta.startswith("13") | Partida.cuenta.startswith("2"),
        )
        .group_by(Partida.cuenta, Partida.tercero_id)
    )  # fmt: skip
    por_cobrar: dict[tuple, D] = defaultdict(lambda: CERO)
    por_pagar: dict[tuple, D] = defaultdict(lambda: CERO)
    for cuenta, tercero, saldo in saldos:
        if cuenta.startswith("13"):
            if de_que := concepto(POR_COBRAR, cuenta):
                por_cobrar[de_que, tercero] += saldo
            continue
        de_que, clave = concepto(POR_PAGAR, cuenta), tercero
        if cuenta in papeles and tercero in empleados:
            de_que = "2214"
            clave = (
                "la caja, el SENA y el ICBF (sepáralos)"
                if papeles[cuenta] == "parafiscales"
                else _entidad(papeles[cuenta], empleados[tercero])
            )
        elif de_que == "2204":
            municipal = cuenta.startswith(("2368", "2412"))
            clave = "la secretaría de hacienda del municipio" if municipal else DIAN
        por_pagar[de_que, clave] -= saldo
    if any(v < 0 for v in por_cobrar.values()) or any(v < 0 for v in por_pagar.values()):
        faltan.append(
            "Hay saldos contrarios a su naturaleza, como un anticipo en la cuenta de un cliente. "
            "No están en los formatos 1008 y 1009: reclasifícalos."
        )
    for f, total in ((cobrar, por_cobrar), (pagar, por_pagar)):
        menores: dict[str, D] = defaultdict(lambda: CERO)
        for (de_que, clave), saldo in sorted(total.items(), key=lambda x: (x[0][0], str(x[0][1]))):
            if saldo <= 0:
                continue
            if saldo < 12 * uvt:
                menores[de_que] += saldo
                continue
            f.filas.append([de_que, *quien.persona(clave), *quien.lugar(clave), entero(saldo)])
        for de_que, saldo in menores.items():
            f.filas.append([de_que, *quien.persona(MENORES), *quien.lugar(MENORES), entero(saldo)])
    return [cobrar, pagar]


# ---------- 2276: rentas de trabajo ----------

RENTAS = [
    "Salarios", "Comisiones", "Prestaciones sociales", "Otros pagos",
    "Cesantías e intereses pagados al empleado", "Cesantías consignadas al fondo",
    "Total ingresos brutos", "Aportes a salud", "Aportes a pensión y solidaridad",
    "Retención en la fuente", "Ingreso promedio de los últimos seis meses",
]  # fmt: skip


def _laborales(volantes, quien: _Quien) -> Formato:
    f = Formato("2276", "4", "Rentas de trabajo", ["Entidad informante", *PERSONA, *LUGAR, *RENTAS])
    por_persona: dict[int, dict[str, D]] = defaultdict(lambda: defaultdict(lambda: CERO))
    por_mes: dict[int, dict[int, D]] = defaultdict(lambda: defaultdict(lambda: CERO))
    for v, r in volantes:
        x = por_persona[v.empleado.tercero_id]
        for q in r.devengos:
            x[
                {
                    "sueldos": RENTAS[0], "extras": RENTAS[0], "incapacidades": RENTAS[0],
                    "comisiones": RENTAS[1], "prima": RENTAS[2], "vacaciones": RENTAS[2],
                    "vacaciones_pagadas": RENTAS[2], "cesantias": RENTAS[4],
                    "intereses": RENTAS[4],
                }.get(q.clave, RENTAS[3])
            ] += q.valor  # fmt: skip
        if v.nomina.tipo == TipoNomina.CESANTIAS:
            x[RENTAS[5]] += r.planilla[0].valor
        for q in r.deducciones:
            if columna := {"salud": RENTAS[7], "pension": RENTAS[8], "retencion": RENTAS[9]}.get(
                q.clave
            ):
                x[columna] += q.valor
        por_mes[v.empleado.tercero_id][v.nomina.hasta.month] += r.devengado
    for tercero, x in sorted(por_persona.items()):
        x[RENTAS[6]] = sum((x[k] for k in RENTAS[:6]), CERO)
        ultimos = [valor for _, valor in sorted(por_mes[tercero].items())][-6:]
        x[RENTAS[10]] = sum(ultimos, CERO) / len(ultimos)
        f.filas.append(
            ["1", *quien.persona(tercero), *quien.lugar(tercero), *(entero(x[k]) for k in RENTAS)]
        )
    return f


# ---------- Todo el año ----------


def armar(ctx: s.Contexto, ano: int) -> Exogena:
    ctx.exigir("libros")
    ctx.exigir("ver_nomina")
    uvt = legales.parametros(date(ano, 12, 31)).uvt
    x = Exogena(ano, faltan=impuestos.avisos_generales(ctx, date(ano, 12, 31)))
    quien = _Quien(ctx, x.faltan)
    asientos, volantes = _asientos(ctx, ano), _volantes(ctx, ano)
    x.formatos = [
        _pagos(ctx, asientos, volantes, quien, uvt, x.faltan), _nos_retuvieron(ctx, ano, quien),
        *_ivas(ctx, asientos, quien), _ingresos(asientos, quien, x.faltan),
        *_saldos(ctx, ano, quien, uvt, x.faltan), _laborales(volantes, quien),
    ]  # fmt: skip
    x.faltan += [
        "Formato 1010, socios: escribe a mano el porcentaje y el valor nominal de cada uno. El "
        "sistema no guarda el libro de accionistas.",
        "Todos los pagos salen como deducibles, menos los aportes del trabajador. Mueve a «no "
        "deducible» los que no se lleven a la declaración de renta.",
        "Los anticipos y saldos a favor de impuestos, cuenta 1355, no están en el formato 1008.",
    ]
    return x


def _por_cuenta(ctx: s.Contexto) -> list[list]:
    """En qué concepto quedó cada cuenta, para que el contador lo confirme."""
    filas = []
    for c in ctx.db.scalars(ctx.listar(Cuenta).order_by(Cuenta.codigo)):
        if len(c.codigo) < 6:
            continue
        for formato, mapa, grupos in (
            ("1001", PAGOS, ("14", "15", "5", "6", "7")), ("1007", INGRESOS, ("4",)),
            ("1008", POR_COBRAR, ("13",)), ("1009", POR_PAGAR, ("2",)),
        ):  # fmt: skip
            if c.codigo.startswith(grupos):
                de_que = concepto(mapa, c.codigo)
                filas.append(
                    [c.codigo, c.nombre, formato, de_que or "No se informa",
                     CONCEPTOS.get(de_que, "")]
                )  # fmt: skip
    return filas


def excel(ctx: s.Contexto, ano: int) -> bytes:
    x = armar(ctx, ano)
    libro = Workbook()
    libro.remove(libro.active)
    _hoja(libro, "Por completar", ["Antes de presentar"], [[f] for f in x.faltan])
    for f in x.formatos:
        _hoja(libro, f.titulo, f.columnas, f.filas)
    _hoja(
        libro, "Cuentas y conceptos",
        ["Cuenta", "Nombre", "Formato", "Concepto", "Nombre del concepto"], _por_cuenta(ctx),
    )  # fmt: skip
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()
