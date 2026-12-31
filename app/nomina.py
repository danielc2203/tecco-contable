"""Contratos de trabajo, nómina mensual, prima, cesantías y liquidación final."""

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from io import BytesIO

from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app import caja, contabilidad, legales, liquidacion
from app import servicios as s
from app.exportar import _hoja
from app.liquidacion import AUSENCIAS, CERO, VALORES, Historia, Novedades, Persona, Resultado
from app.models import (
    Empleado,
    EstadoNomina,
    MovimientoCaja,
    Nomina,
    Tercero,
    TipoCaja,
    TipoNomina,
    Volante,
)

CONTRATOS = {
    "indefinido": "Término indefinido",
    "fijo": "Término fijo",
    "obra": "Obra o labor",
}


# ---------- Contratos ----------


def empleados(ctx: s.Contexto) -> list[Empleado]:
    ctx.exigir("ver_nomina")
    return list(
        ctx.db.scalars(
            ctx.listar(Empleado)
            .options(selectinload(Empleado.tercero))
            .order_by(Empleado.fin.is_not(None), Empleado.inicio, Empleado.id)
        )
    )


def guardar_empleado(ctx: s.Contexto, *, id_: int | None, tercero_id: int, **datos) -> Empleado:
    ctx.exigir("nomina")
    e = ctx.obtener(Empleado, id_, bloquear=True) if id_ else Empleado(empresa_id=ctx.empresa.id)
    tercero = ctx.obtener(Tercero, tercero_id if not id_ else e.tercero_id)
    if tercero.tipo_identificacion == "NIT":
        raise s.ErrorNegocio("Un empleado es una persona: regístralo con su cédula")
    inicio, fin = datos["inicio"], datos["fin"]
    if datos["tipo_contrato"] not in CONTRATOS:
        raise s.ErrorNegocio("Escoge el tipo de contrato")
    if fin and fin < inicio:
        raise s.ErrorNegocio("El contrato termina antes de empezar")
    if datos["riesgo"] not in legales.RIESGOS:
        raise s.ErrorNegocio("La clase de riesgo va de 1 a 5")
    # Cada nómina revisa además el mínimo de su año.
    p = legales.parametros(max(min(s.hoy(), inicio), date(min(legales.ANOS), 1, 1)))
    if datos["integral"] and datos["salario"] < 13 * p.minimo:
        raise s.ErrorNegocio(f"El salario integral empieza en {s.pesos(13 * p.minimo)}")
    if datos["salario"] < p.minimo:
        raise s.ErrorNegocio(f"El salario mínimo de {p.ano} es {s.pesos(p.minimo)}")
    otros = ctx.listar(Empleado, Empleado.tercero_id == tercero.id, Empleado.id != (id_ or 0))
    for otro in ctx.db.scalars(otros):
        if (otro.fin is None or otro.fin >= inicio) and (fin is None or fin >= otro.inicio):
            raise s.ErrorNegocio(f"{tercero.nombre} ya tiene un contrato en esas fechas")
    if id_:
        liquidadas = ctx.db.execute(
            select(func.min(Nomina.desde), func.max(Nomina.hasta))
            .join(Volante, Volante.nomina_id == Nomina.id)
            .where(
                Volante.empresa_id == ctx.empresa.id, Volante.empleado_id == e.id,
                Nomina.estado == EstadoNomina.APROBADA,
            )
        ).one()  # fmt: skip
        if liquidadas[0] and inicio != e.inicio:
            raise s.ErrorNegocio("Ya tiene nóminas aprobadas: la fecha de inicio no cambia")
        if _final(ctx, e.id):
            raise s.ErrorNegocio("Ya tiene liquidación final. Anúlala para cambiar el contrato")
    e.tercero_id, antes = tercero.id, e.salario
    for texto in ("eps", "fondo_pension", "fondo_cesantias"):
        datos[texto] = s._texto(datos.get(texto, ""), texto, 80, obligatorio=False)
    datos["cargo"] = s._texto(datos["cargo"], "el cargo", 120)
    for campo, valor in datos.items():
        setattr(e, campo, valor)
    ctx.db.add(e)
    ctx.db.flush()
    ctx.auditar(
        "editar" if id_ else "crear", "empleado", e.id, nombre=tercero.nombre,
        salario=e.salario, salario_anterior=antes or "", inicio=inicio, fin=fin or "",
    )  # fmt: skip
    ctx.db.commit()
    return e


def persona(e: Empleado) -> Persona:
    return Persona(
        salario=e.salario, inicio=e.inicio, fin=e.fin, integral=e.integral, riesgo=e.riesgo,
        auxilio=e.auxilio, pensionado=e.pensionado, dependientes=e.dependientes,
        vivienda=e.vivienda, prepagada=e.prepagada,
    )  # fmt: skip


def definir_exoneracion(ctx: s.Contexto, exonerada: bool) -> None:
    ctx.exigir("nomina")
    ctx.empresa.exonerada_aportes = exonerada
    ctx.auditar("editar", "nomina", ctx.empresa.id, exonerada_aportes=exonerada)
    ctx.db.commit()


# ---------- Historia ----------


def _mensuales(ctx: s.Contexto, empleado_id: int, desde: date, hasta: date) -> list[Resultado]:
    return [
        Resultado.leer(v.calculo)
        for v in ctx.db.scalars(
            select(Volante)
            .join(Nomina, Nomina.id == Volante.nomina_id)
            .where(
                Volante.empresa_id == ctx.empresa.id, Volante.empleado_id == empleado_id,
                Nomina.tipo == TipoNomina.MENSUAL, Nomina.estado == EstadoNomina.APROBADA,
                Nomina.hasta >= desde, Nomina.desde <= hasta,
            )
            .order_by(Nomina.hasta)
        )
    ]  # fmt: skip


def historia(ctx: s.Contexto, e: Empleado, desde: date, hasta: date, *, ultimos=0) -> Historia:
    """Promedios del periodo. Sin nóminas aprobadas se usa el salario del contrato.

    Con «ultimos», el salario solo se promedia si cambió en esos meses, como en las cesantías.
    """
    meses = _mensuales(ctx, e.id, desde, hasta)
    dias = sum((D(r.datos["dias"]) for r in meses), CERO)
    if not dias:
        return Historia(e.salario)
    recientes = meses[-ultimos:] if ultimos else meses
    salario = e.salario
    if any(D(r.datos["salario"]) != e.salario for r in recientes):
        salario = sum((D(r.datos["salario"]) * D(r.datos["dias"]) for r in meses), CERO) / dias

    def promedio(clave: str) -> D:
        return sum((D(r.datos[clave]) for r in meses), CERO) / dias * 30

    return Historia(
        salario, promedio("variable"), promedio("variable_sin_extras"),
        int(sum(D(r.datos["sin_sueldo"]) for r in meses)),
    )  # fmt: skip


def vacaciones_pendientes(ctx: s.Contexto, e: Empleado, hasta: date) -> D:
    meses = _mensuales(ctx, e.id, e.inicio, hasta)
    return liquidacion.dias_vacaciones(
        persona(e), hasta, int(sum(D(r.datos["sin_sueldo"]) for r in meses)),
        sum((D(r.datos["vacaciones"]) for r in meses), CERO),
    )  # fmt: skip


def _final(ctx: s.Contexto, empleado_id: int) -> Nomina | None:
    return ctx.db.scalar(
        ctx.listar(
            Nomina, Nomina.tipo == TipoNomina.FINAL, Nomina.estado != EstadoNomina.ANULADA,
            Nomina.volantes.any(Volante.empleado_id == empleado_id),
        )
    )  # fmt: skip


# ---------- Liquidación ----------


def leer_novedades(dato: dict) -> Novedades:
    return Novedades(
        *(
            {k: D(v) for k, v in dato.get(grupo, {}).items()}
            for grupo in ("dias", "horas", "valores")
        )
    )


def _calcular(ctx: s.Contexto, n: Nomina, v: Volante, e: Empleado) -> Resultado:
    quien = persona(e)
    try:
        if n.tipo == TipoNomina.MENSUAL:
            novedades = leer_novedades(v.novedades)
            return liquidacion.mensual(
                quien, n.desde, n.hasta, novedades, exonerado=ctx.empresa.exonerada_aportes
            )
        if n.tipo == TipoNomina.PRIMA:
            return liquidacion.prima(quien, n.desde, n.hasta, historia(ctx, e, n.desde, n.hasta))
        if n.tipo == TipoNomina.CESANTIAS:
            h = historia(ctx, e, n.desde, n.hasta, ultimos=3)
            return liquidacion.cesantias(quien, n.desde, n.hasta, h)
        semestre = date(e.fin.year, 1 if e.fin.month <= 6 else 7, 1)
        valores = leer_novedades(v.novedades).valores
        return liquidacion.final(
            quien,
            historia(ctx, e, date(e.fin.year, 1, 1), e.fin, ultimos=3),
            historia(ctx, e, semestre, e.fin),
            vacaciones_pendientes(ctx, e, e.fin),
            valores.get("indemnizacion", CERO),
            valores.get("otras_deducciones", CERO),
        )
    except s.ErrorNegocio as error:
        raise s.ErrorNegocio(f"{e.tercero.nombre}: {error}") from error


def _aplicar(v: Volante, r: Resultado) -> None:
    v.calculo, v.neto = r.guardar(), r.neto


def periodo(tipo: TipoNomina, ano: int, mes: int) -> tuple[date, date]:
    if not (2000 <= ano <= 2100 and 1 <= mes <= 12):
        raise s.ErrorNegocio("Revisa el año y el mes")
    if tipo == TipoNomina.PRIMA:
        return (
            (date(ano, 1, 1), date(ano, 6, 30))
            if mes <= 6
            else (date(ano, 7, 1), date(ano, 12, 31))
        )
    if tipo == TipoNomina.CESANTIAS:
        return date(ano, 1, 1), date(ano, 12, 31)
    siguiente = date(ano + mes // 12, mes % 12 + 1, 1)
    return date(ano, mes, 1), siguiente - timedelta(days=1)


def crear(ctx: s.Contexto, tipo: TipoNomina, ano: int, mes: int) -> Nomina:
    ctx.exigir("nomina")
    if tipo == TipoNomina.FINAL:
        raise s.ErrorNegocio("La liquidación final se hace desde el contrato del empleado")
    desde, hasta = periodo(tipo, ano, mes)
    legales.parametros(hasta)
    if desde > s.hoy():
        raise s.ErrorNegocio("Ese periodo todavía no empieza")
    vigentes = [
        e
        for e in empleados(ctx)
        if e.inicio <= hasta
        and (e.fin is None or e.fin >= desde)
        # La prima, las cesantías y sus intereses de quien se fue van en la liquidación final.
        and (tipo == TipoNomina.MENSUAL or (not e.integral and (not e.fin or e.fin > hasta)))
    ]
    if not vigentes:
        raise s.ErrorNegocio("No hay empleados con contrato en ese periodo")
    return _nueva(ctx, tipo, desde, hasta, vigentes)


def crear_final(ctx: s.Contexto, empleado_id: int) -> Nomina:
    ctx.exigir("nomina")
    e = ctx.obtener(Empleado, empleado_id, bloquear=True)
    if e.fin is None or e.fin > s.hoy():
        raise s.ErrorNegocio("Escribe primero en el contrato el día en que terminó")
    if _final(ctx, e.id):
        raise s.ErrorNegocio("Este contrato ya tiene liquidación final")
    dia = e.fin
    hechas = {
        (n.tipo, n.hasta)
        for n in ctx.db.scalars(
            ctx.listar(
                Nomina, Nomina.estado == EstadoNomina.APROBADA,
                Nomina.volantes.any(Volante.empleado_id == e.id),
            )
        )
    }  # fmt: skip
    if (TipoNomina.MENSUAL, periodo(TipoNomina.MENSUAL, dia.year, dia.month)[1]) not in hechas:
        raise s.ErrorNegocio("Aprueba primero la nómina de su último mes")
    if not e.integral:
        # Lo de periodos anteriores se paga aparte para no mezclarlo con lo que falta.
        for hasta in sorted(h for t, h in hechas if t == TipoNomina.MENSUAL):
            _, semestre = periodo(TipoNomina.PRIMA, hasta.year, hasta.month)
            if semestre < dia and (TipoNomina.PRIMA, semestre) not in hechas:
                raise s.ErrorNegocio(f"Falta aprobar la prima del semestre que terminó {semestre}")
            if hasta.year < dia.year and (
                (TipoNomina.CESANTIAS, date(hasta.year, 12, 31)) not in hechas
            ):
                raise s.ErrorNegocio(f"Falta aprobar las cesantías de {hasta.year}")
    for n in ctx.db.scalars(
        ctx.listar(
            Nomina, Nomina.tipo == TipoNomina.CESANTIAS, Nomina.estado == EstadoNomina.APROBADA,
            Nomina.volantes.any(Volante.empleado_id == e.id),
        )
    ):  # fmt: skip
        if n.planilla_caja_id not in pagos_vigentes(ctx, n):
            raise s.ErrorNegocio(
                f"Falta registrar la consignación al fondo: {contabilidad.nombre_nomina(n)}"
            )
    return _nueva(ctx, TipoNomina.FINAL, max(e.inicio, date(dia.year, 1, 1)), dia, [e])


def _nueva(
    ctx: s.Contexto, tipo: TipoNomina, desde: date, hasta: date, lista: list[Empleado]
) -> Nomina:
    n = Nomina(
        empresa_id=ctx.empresa.id, tipo=tipo, desde=desde, hasta=hasta, creado_por=ctx.usuario.id,
        estado=EstadoNomina.BORRADOR,
    )  # fmt: skip
    for e in lista:
        v = Volante(empresa_id=ctx.empresa.id, empleado_id=e.id, novedades={})
        _aplicar(v, _calcular(ctx, n, v, e))
        n.volantes.append(v)
    ctx.db.add(n)
    try:
        ctx.db.flush()
    except IntegrityError as e:
        ctx.db.rollback()
        raise s.ErrorNegocio("Ya existe esa nómina. Ábrela en la lista") from e
    ctx.auditar("crear", "nomina", n.id, tipo=tipo.value, desde=desde, hasta=hasta)
    ctx.db.commit()
    return n


def _borrador(ctx: s.Contexto, id_: int) -> Nomina:
    ctx.exigir("nomina")
    n = ctx.obtener(Nomina, id_, bloquear=True)
    if n.estado != EstadoNomina.BORRADOR:
        raise s.ErrorNegocio("Esta nómina ya no es un borrador")
    return n


def guardar_novedades(ctx: s.Contexto, volante_id: int, novedades: dict[str, dict]) -> Volante:
    v = ctx.obtener(Volante, volante_id)
    n = _borrador(ctx, v.nomina_id)
    ctx.db.refresh(v)
    if n.tipo in (TipoNomina.PRIMA, TipoNomina.CESANTIAS):
        raise s.ErrorNegocio("Este cálculo sale de las nóminas aprobadas y no lleva novedades")
    permitidas = {
        "dias": AUSENCIAS, "horas": legales.horas(n.hasta), "valores": VALORES,
    }  # fmt: skip
    if n.tipo == TipoNomina.FINAL:
        permitidas = {"valores": {"indemnizacion": "", "otras_deducciones": ""}}
    v.novedades = {
        grupo: {k: str(x) for k, x in novedades.get(grupo, {}).items() if k in claves and x > 0}
        for grupo, claves in permitidas.items()
    }
    _aplicar(v, _calcular(ctx, n, v, v.empleado))
    ctx.auditar("novedades", "nomina", n.id, volante=v.id, neto=v.neto)
    ctx.db.commit()
    return v


def recalcular(ctx: s.Contexto, id_: int) -> None:
    """Toma los cambios de los contratos. En la mensual agrega a quien falte."""
    n = _borrador(ctx, id_)
    if n.tipo == TipoNomina.MENSUAL:
        ya = {v.empleado_id for v in n.volantes}
        for e in empleados(ctx):
            if e.id not in ya and e.inicio <= n.hasta and (e.fin is None or e.fin >= n.desde):
                n.volantes.append(Volante(empresa_id=n.empresa_id, empleado_id=e.id, novedades={}))
        ctx.db.flush()
        for v in n.volantes:
            ctx.db.refresh(v, ["empleado"])
    for v in n.volantes:
        _aplicar(v, _calcular(ctx, n, v, v.empleado))
    ctx.auditar("recalcular", "nomina", n.id)
    ctx.db.commit()


def quitar_volante(ctx: s.Contexto, volante_id: int) -> int:
    v = ctx.obtener(Volante, volante_id)
    n = _borrador(ctx, v.nomina_id)
    if len(n.volantes) < 2:
        raise s.ErrorNegocio("Es el único empleado: borra el borrador completo")
    ctx.auditar("quitar_empleado", "nomina", n.id, empleado=v.empleado_id)
    n.volantes.remove(v)
    ctx.db.commit()
    return n.id


def borrar(ctx: s.Contexto, id_: int) -> None:
    n = _borrador(ctx, id_)
    ctx.auditar("borrar", "nomina", n.id, tipo=n.tipo.value, hasta=n.hasta)
    ctx.db.delete(n)
    ctx.db.commit()


def aprobar(ctx: s.Contexto, id_: int) -> Nomina:
    ctx.exigir("aprobar")
    n = ctx.obtener(Nomina, id_, bloquear=True)
    if n.estado != EstadoNomina.BORRADOR:
        raise s.ErrorNegocio("Esta nómina ya no es un borrador")
    for v in n.volantes:
        if _calcular(ctx, n, v, v.empleado).guardar() != v.calculo:
            raise s.ErrorNegocio(
                f"Los datos de {v.empleado.tercero.nombre} cambiaron. Recalcula y revisa de nuevo"
            )
    n.estado, n.aprobado_por = EstadoNomina.APROBADA, ctx.usuario.id
    n.aprobado_en = datetime.combine(s.hoy(), datetime.now(s.BOGOTA).timetz())
    ctx.auditar("aprobar", "nomina", n.id, neto=sum((v.neto for v in n.volantes), CERO))
    ctx.db.commit()
    s.contabilizar(ctx)
    return n


# ---------- Pagos ----------


def pagos_vigentes(ctx: s.Contexto, n: Nomina) -> dict[int, MovimientoCaja]:
    """Movimientos de caja de esta nómina que no se han reversado."""
    ids = {v.caja_id for v in n.volantes} | {n.planilla_caja_id}
    reversados = select(MovimientoCaja.reversa_de).where(MovimientoCaja.reversa_de.is_not(None))
    return {
        m.id: m
        for m in ctx.db.scalars(
            ctx.listar(
                MovimientoCaja, MovimientoCaja.id.in_(ids - {None}),
                MovimientoCaja.id.not_in(reversados),
            )
        )
    }  # fmt: skip


def anular(ctx: s.Contexto, id_: int, motivo: str) -> None:
    ctx.exigir("administrar")
    n = ctx.obtener(Nomina, id_, bloquear=True)
    if n.estado != EstadoNomina.APROBADA:
        raise s.ErrorNegocio("Solo se anula una nómina aprobada")
    if pagos_vigentes(ctx, n):
        raise s.ErrorNegocio("Reversa primero sus pagos en Entradas y salidas")
    if n.tipo != TipoNomina.FINAL:
        for v in n.volantes:
            if _final(ctx, v.empleado_id):
                raise s.ErrorNegocio(
                    f"{v.empleado.tercero.nombre} ya tiene liquidación final. Anúlala primero"
                )
    n.estado, n.motivo = EstadoNomina.ANULADA, s._texto(motivo, "el motivo", 300)
    ctx.auditar("anular", "nomina", n.id, motivo=n.motivo)
    ctx.db.commit()
    s.contabilizar(ctx)


def _para_pagar(ctx: s.Contexto, id_: int) -> tuple[Nomina, contabilidad._Cuentas]:
    ctx.exigir("ver_nomina")
    ctx.exigir("pagar")
    n = ctx.obtener(Nomina, id_, bloquear=True)
    if n.estado != EstadoNomina.APROBADA:
        raise s.ErrorNegocio("Aprueba la nómina antes de pagarla")
    return n, contabilidad._Cuentas(ctx)


def pagar(ctx: s.Contexto, id_: int, *, banco_id: int, fecha: date, referencia: str) -> int:
    """Una salida por empleado, para que cada una aparezca en el extracto."""
    n, cuentas = _para_pagar(ctx, id_)
    vigentes, pagados = pagos_vigentes(ctx, n), 0
    try:
        cuenta = cuentas.papel("deuda_salarios")
    except contabilidad.Falta as e:
        raise s.ErrorNegocio(str(e)) from e
    for v in n.volantes:
        if v.caja_id in vigentes or not v.neto:
            continue
        v.caja_id = caja.registrar(
            ctx, ficha=uuid.uuid4(), tipo=TipoCaja.SALIDA, fecha=fecha, banco_id=banco_id,
            valor=v.neto, cuenta=cuenta, tercero_id=v.empleado.tercero_id,
            descripcion=contabilidad.nombre_nomina(n), referencia=referencia, confirmar=False,
        ).id  # fmt: skip
        pagados += 1
    if not pagados:
        raise s.ErrorNegocio("Esta nómina ya está pagada")
    ctx.db.commit()
    s.contabilizar(ctx)
    return pagados


def planilla(n: Nomina) -> dict[str, D]:
    """Total de cada aporte, sumado entre empleados."""
    totales: dict[str, D] = {}
    for v in n.volantes:
        for x in Resultado.leer(v.calculo).planilla:
            totales[x.clave] = totales.get(x.clave, CERO) + x.valor
    return totales


def pagar_planilla(ctx: s.Contexto, id_: int, *, banco_id: int, fecha: date, referencia: str):
    n, cuentas = _para_pagar(ctx, id_)
    if n.planilla_caja_id in pagos_vigentes(ctx, n):
        raise s.ErrorNegocio("Este pago ya está registrado")
    # Por empleado, para que lo que se le debe a cada uno quede en cero.
    partes: dict[tuple[str, int], D] = {}
    try:
        for v in n.volantes:
            for x in Resultado.leer(v.calculo).planilla:
                clave = cuentas.papel(contabilidad.deuda_de(x.clave)), v.empleado.tercero_id
                partes[clave] = partes.get(clave, CERO) + x.valor
    except contabilidad.Falta as e:
        raise s.ErrorNegocio(str(e)) from e
    if not partes:
        raise s.ErrorNegocio("Esta nómina no tiene aportes por pagar")
    que = "Consignación" if n.tipo == TipoNomina.CESANTIAS else "Seguridad social"
    n.planilla_caja_id = caja.registrar(
        ctx, ficha=uuid.uuid4(), tipo=TipoCaja.SALIDA, fecha=fecha, banco_id=banco_id,
        valor=sum(partes.values(), CERO),
        contrapartidas=[(c, v, t) for (c, t), v in partes.items()],
        descripcion=f"{que}: {contabilidad.nombre_nomina(n)}", referencia=referencia,
        confirmar=False,
    ).id  # fmt: skip
    ctx.db.commit()
    s.contabilizar(ctx)


# ---------- Consultas ----------


@dataclass
class Resumen:
    nomina: Nomina
    nombre: str
    resultados: dict[int, Resultado] = field(default_factory=dict)
    pagos: dict[int, MovimientoCaja] = field(default_factory=dict)

    def total(self, que: str) -> D:
        return sum((getattr(r, que) for r in self.resultados.values()), CERO)

    @property
    def pagada(self) -> bool:
        return all(v.caja_id in self.pagos for v in self.nomina.volantes if v.neto)


def resumir(ctx: s.Contexto, *filtros) -> list[Resumen]:
    ctx.exigir("ver_nomina")
    lista = ctx.db.scalars(
        ctx.listar(Nomina, *filtros)
        .options(
            selectinload(Nomina.volantes)
            .selectinload(Volante.empleado)
            .selectinload(Empleado.tercero)
        )
        .order_by(Nomina.hasta.desc(), Nomina.id.desc())
    )
    return [
        Resumen(
            n, contabilidad.nombre_nomina(n),
            {v.id: Resultado.leer(v.calculo) for v in n.volantes}, pagos_vigentes(ctx, n),
        )
        for n in lista
    ]  # fmt: skip


def excel(ctx: s.Contexto, id_: int) -> bytes:
    ctx.obtener(Nomina, id_)
    [x] = resumir(ctx, Nomina.id == id_)
    claves: dict[str, dict[str, str]] = {"devengos": {}, "deducciones": {}, "provisiones": {}}
    for r in x.resultados.values():
        for grupo, nombres in claves.items():
            nombres.update({linea.nombre: "" for linea in getattr(r, grupo)})
    # La tarifa de salud cambia con el sueldo: va en una sola columna.
    columnas = {g: list(dict.fromkeys(n.split(",")[0] for n in v)) for g, v in claves.items()}

    def suma(r: Resultado, grupo: str, columna: str) -> D:
        return sum((q.valor for q in getattr(r, grupo) if q.nombre.split(",")[0] == columna), CERO)

    libro = Workbook()
    libro.remove(libro.active)
    _hoja(
        libro, "Nómina",
        ["Identificación", "Empleado", "Cargo", "Salario", *columnas["devengos"],
         "Total devengado", *columnas["deducciones"], "Total deducido", "Neto",
         *(f"Acumula {c.lower()}" for c in columnas["provisiones"]), "Costo para la empresa"],
        [
            [
                v.empleado.tercero.identificacion, v.empleado.tercero.nombre, v.empleado.cargo,
                v.empleado.salario, *(suma(r, "devengos", c) for c in columnas["devengos"]),
                r.devengado, *(suma(r, "deducciones", c) for c in columnas["deducciones"]),
                r.deducido, r.neto,
                *(suma(r, "provisiones", c) for c in columnas["provisiones"]), r.costo,
            ]
            for v in x.nomina.volantes
            for r in (x.resultados[v.id],)
        ],
    )  # fmt: skip
    aportes = list(planilla(x.nomina))
    nombres = {q.clave: q.nombre for r in x.resultados.values() for q in r.planilla}
    if aportes:
        _hoja(
            libro, "Aportes",
            ["Identificación", "Empleado", "EPS", "Fondo de pensión", "Fondo de cesantías",
             "Clase de riesgo", "Días", "Base", *(nombres[a] for a in aportes), "Total"],
            [
                [
                    v.empleado.tercero.identificacion, v.empleado.tercero.nombre, v.empleado.eps,
                    v.empleado.fondo_pension, v.empleado.fondo_cesantias, v.empleado.riesgo,
                    D(r.datos["dias"]), D(r.datos.get("ibc") or r.datos["base"]),
                    *(sum((q.valor for q in r.planilla if q.clave == a), CERO) for a in aportes),
                    sum((q.valor for q in r.planilla), CERO),
                ]
                for v in x.nomina.volantes
                for r in (x.resultados[v.id],)
            ],
        )  # fmt: skip
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()


def pila(ctx: s.Contexto, id_: int) -> bytes:
    """Datos para diligenciar la planilla de aportes, con el número de campo de la norma."""
    n = ctx.obtener(Nomina, id_)
    if n.tipo != TipoNomina.MENSUAL or n.estado != EstadoNomina.APROBADA:
        raise s.ErrorNegocio("La planilla sale de una nómina mensual aprobada")
    [x] = resumir(ctx, Nomina.id == id_)
    p, filas = legales.parametros(n.hasta), []
    for v in n.volantes:
        r, e = x.resultados[v.id], v.empleado
        t, dato = e.tercero, r.datos
        total = {q.clave: q.valor for q in r.planilla}
        ausente = {k: D(d) for k, d in v.novedades.get("dias", {}).items()}
        ibc = D(dato["ibc"])
        tarifa = CERO if e.pensionado else legales.solidaridad(ibc, p.minimo)
        fondo = liquidacion.centena(liquidacion.peso(ibc * tarifa / 100))
        solidaridad = liquidacion.centena(fondo * D("0.5") / tarifa) if tarifa else CERO
        dias = D(dato["dias"]) - D(dato["sin_sueldo"])

        def de(clave: str, base: D, total=total) -> list:
            """Tarifa y valor de un aporte."""
            valor = total.get(clave, CERO)
            return [(valor * 100 / base).quantize(D("0.01")) if base else CERO, valor]

        otros = max(total.get("sena", CERO), total.get("icbf", CERO))
        filas.append([
            t.tipo_identificacion, t.identificacion, "01", "01" if e.pensionado else "00",
            t.primer_apellido, t.segundo_apellido, t.primer_nombre, t.otros_nombres,
            e.inicio if n.desde <= e.inicio <= n.hasta else None,
            e.fin if e.fin and n.desde <= e.fin <= n.hasta else None,
            ausente.get("licencia_no_remunerada", CERO), ausente.get("incapacidad_comun", CERO),
            ausente.get("licencia_paternidad", CERO),
            ausente.get("vacaciones", CERO) + ausente.get("licencia_remunerada", CERO),
            ausente.get("incapacidad_laboral", CERO),
            "" if e.pensionado else e.fondo_pension, e.eps, "COMPLETAR", e.riesgo,
            CERO if e.pensionado else dias, dias, D(dato["trabajados"]), dias, e.salario,
            "SI" if e.integral else "NO", CERO if e.pensionado else ibc, ibc,
            D(dato["ibc_riesgos"]), D(dato["ibc_caja"]),
            CERO if e.pensionado else legales.PENSION, total.get("pension", CERO) - fondo,
            solidaridad, fondo - solidaridad, *de("salud", ibc),
            legales.RIESGOS[e.riesgo], total.get("riesgos", CERO), legales.CAJA,
            total.get("caja", CERO), *de("sena", D(dato["ibc_caja"])),
            *de("icbf", D(dato["ibc_caja"])), "NO" if otros else "SI",
            sum(total.values(), CERO),
        ])  # fmt: skip
    libro = Workbook()
    libro.remove(libro.active)
    _hoja(
        libro, "Cotizantes",
        ["Tipo de documento", "Número de documento", "Tipo de cotizante (5)", "Subtipo (6)",
         "Primer apellido", "Segundo apellido", "Primer nombre", "Otros nombres",
         "Ingreso", "Retiro", "Días de licencia no remunerada", "Días de incapacidad general",
         "Días de maternidad o paternidad", "Días de vacaciones o licencia remunerada",
         "Días de incapacidad laboral", "Fondo de pensión (31)", "EPS (33)", "Caja (35)",
         "Clase de riesgo", "Días pensión (36)", "Días salud (37)", "Días riesgos (38)",
         "Días caja (39)", "Salario básico (40)", "Salario integral", "Base pensión (42)",
         "Base salud (43)", "Base riesgos (44)", "Base caja (45)", "Tarifa pensión % (46)",
         "Cotización pensión (47)", "Fondo de solidaridad (51)", "Fondo de subsistencia (52)",
         "Tarifa salud % (54)", "Cotización salud (55)", "Tarifa riesgos % (61)",
         "Cotización riesgos (63)", "Tarifa caja % (64)", "Aporte caja (65)",
         "Tarifa SENA % (66)", "Aporte SENA (67)", "Tarifa ICBF % (68)", "Aporte ICBF (69)",
         "Exonerado de salud, SENA e ICBF", "Total"],
        filas,
    )  # fmt: skip
    _hoja(
        libro, "Antes de pagar", ["Revisa"],
        [
            ["Es una ayuda para llenar la planilla en la página del operador. No es el archivo "
             "plano que se sube."],
            ["Escoge en el operador el código oficial de la EPS, el fondo de pensión, la ARL y la "
             "caja."],
            ["Compara el total del operador con el de aquí. El operador puede redondear distinto y "
             "suma intereses si se paga tarde."],
            ["En 2027 la tarifa de salud reúne lo del trabajador y lo del empleador sobre lo "
             "que pase de tres salarios mínimos: confirma cómo lo pide el operador."],
        ],
    )  # fmt: skip
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()


def desprendible(ctx: s.Contexto, volante_id: int) -> bytes:
    from app.representacion import crear_desprendible

    ctx.exigir("ver_nomina")
    v = ctx.obtener(Volante, volante_id)
    e = v.empleado
    return crear_desprendible(
        empresa=ctx.empresa.nombre, nit=ctx.empresa.nit,
        titulo=contabilidad.nombre_nomina(v.nomina), borrador=v.nomina.estado.value,
        datos=[
            ("Empleado", e.tercero.nombre),
            ("Identificación", f"{e.tercero.tipo_identificacion} {e.tercero.identificacion}"),
            ("Cargo", e.cargo), ("Salario", s.pesos(e.salario)),
            ("Periodo", f"{max(v.nomina.desde, e.inicio)} a {v.nomina.hasta}"),
        ],
        r=Resultado.leer(v.calculo),
    )  # fmt: skip
