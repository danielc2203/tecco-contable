"""Contabilidad de partida doble.

Los comprobantes de documentos, pagos, caja y nómina se arman solos. Si falta una cuenta, la
operación no se detiene: queda como pendiente hasta que el contador la defina.
"""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from sqlalchemy import exists, func, select
from sqlalchemy.orm import selectinload

from app import banco, plan
from app import servicios as s
from app.exportar import _hoja
from app.liquidacion import Resultado
from app.models import (
    Asiento,
    Clase,
    Cuenta,
    CuentaDeSistema,
    DatosFiscales,
    Documento,
    Emitido,
    Empresa,
    Estado,
    EstadoNomina,
    MovimientoBanco,
    MovimientoCaja,
    Nomina,
    Pago,
    Partida,
    Tercero,
    TipoAsiento,
    TipoCaja,
    TipoDocumento,
    TipoEmitido,
    TipoNomina,
    Volante,
)

CERO = Decimal(0)
# Para qué se usa cada cuenta y la que se propone si existe en el plan de cuentas.
PAPELES: dict[str, tuple[str, str]] = {
    "clientes": ("Clientes que nos deben", "130505"),
    "proveedores": ("Facturas de proveedores por pagar", "220505"),
    "cuentas_de_cobro": ("Cuentas de cobro por pagar", "233525"),
    "iva_ventas": ("IVA generado en ventas", "240805"),
    "iva_compras": ("IVA descontable de compras", "240810"),
    "retencion_a_favor": ("Retenciones que nos practican", "135515"),
    "retencion_por_pagar": ("Retenciones que practicamos, si la tarifa no trae cuenta", "236540"),
    "utilidad": ("Utilidad del ejercicio", "360505"),
    "perdida": ("Pérdida del ejercicio", "361005"),
    "gasto_sueldos": ("Gasto: sueldos", "510506"),
    "gasto_extras": ("Gasto: horas extras y recargos", "510515"),
    "gasto_comisiones": ("Gasto: comisiones", "510518"),
    "gasto_bonificaciones": ("Gasto: bonificaciones", "510548"),
    "gasto_auxilio": ("Gasto: auxilio de transporte", "510527"),
    "gasto_incapacidades": ("Gasto: incapacidades y licencias", "510524"),
    "gasto_indemnizaciones": ("Gasto: indemnizaciones", "510560"),
    "gasto_cesantias": ("Gasto: cesantías", "510530"),
    "gasto_intereses": ("Gasto: intereses sobre cesantías", "510533"),
    "gasto_prima": ("Gasto: prima de servicios", "510536"),
    "gasto_vacaciones": ("Gasto: vacaciones", "510539"),
    "gasto_riesgos": ("Gasto: riesgos laborales", "510568"),
    "gasto_salud": ("Gasto: salud", "510569"),
    "gasto_pension": ("Gasto: pensión", "510570"),
    "gasto_caja": ("Gasto: caja de compensación", "510572"),
    "gasto_icbf": ("Gasto: ICBF", "510575"),
    "gasto_sena": ("Gasto: SENA", "510578"),
    "deuda_salarios": ("Por pagar: salarios", "250505"),
    "deuda_cesantias": ("Por pagar: cesantías", "251010"),
    "deuda_intereses": ("Por pagar: intereses sobre cesantías", "251505"),
    "deuda_prima": ("Por pagar: prima de servicios", "252005"),
    "deuda_vacaciones": ("Por pagar: vacaciones", "252505"),
    "deuda_salud": ("Por pagar: EPS", "237005"),
    "deuda_riesgos": ("Por pagar: riesgos laborales", "237006"),
    "deuda_parafiscales": ("Por pagar: caja, SENA e ICBF", "237010"),
    "deuda_pension": ("Por pagar: pensión", "238030"),
    "deuda_retencion": ("Por pagar: retención sobre salarios", "236505"),
    "deuda_otras_deducciones": ("Otras deducciones a empleados", "238095"),
}
MESES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
    "octubre", "noviembre", "diciembre",
)  # fmt: skip
PRESTACIONES = ("cesantias", "intereses", "prima", "vacaciones")
PARAFISCALES = ("caja", "sena", "icbf")
NOMBRES_TIPO = {
    TipoAsiento.DOCUMENTO: "Documento",
    TipoAsiento.ANULACION: "Anulación",
    TipoAsiento.PAGO: "Pago",
    TipoAsiento.CAJA: "Entrada o salida",
    TipoAsiento.NOMINA: "Nómina",
    TipoAsiento.ANULACION_NOMINA: "Anulación de nómina",
    TipoAsiento.MANUAL: "Manual",
    TipoAsiento.REVERSO: "Reverso",
    TipoAsiento.CIERRE: "Cierre anual",
}


class Falta(Exception):
    """No se puede contabilizar todavía. Explica qué definir."""


# ---------- Cuentas de sistema ----------


def papeles(ctx: s.Contexto) -> dict[str, str]:
    return {c.papel: c.cuenta for c in ctx.db.scalars(ctx.listar(CuentaDeSistema))}


def guardar_papeles(ctx: s.Contexto, valores: dict[str, str]) -> None:
    ctx.exigir("parametrizar")
    actuales = {c.papel: c for c in ctx.db.scalars(ctx.listar(CuentaDeSistema))}
    for papel, codigo in valores.items():
        if papel not in PAPELES:
            continue
        codigo = codigo.strip()
        if not codigo:
            if papel in actuales:
                ctx.db.delete(actuales[papel])
            continue
        if papel in actuales and actuales[papel].cuenta == codigo:
            continue
        s.validar_cuenta(ctx, codigo)
        if not ctx.db.scalar(ctx.listar(Cuenta, Cuenta.codigo == codigo)):
            raise s.ErrorNegocio(f"La cuenta {codigo} no está en el plan de cuentas")
        if papel in actuales:
            actuales[papel].cuenta = codigo
        else:
            ctx.db.add(CuentaDeSistema(empresa_id=ctx.empresa.id, papel=papel, cuenta=codigo))
    ctx.auditar("editar", "cuentas de sistema", ctx.empresa.id, **valores)
    ctx.db.commit()
    contabilizar(ctx)


def propuestas(ctx: s.Contexto) -> dict[str, str]:
    """Para lo que falta: la cuenta usual, si está en el plan o tiene una sola debajo."""
    codigos = [c.codigo for c in ctx.db.scalars(ctx.listar(Cuenta, Cuenta.activa))]
    definidas, salida = papeles(ctx), {}
    for papel, (_, usual) in PAPELES.items():
        if papel in definidas:
            continue
        debajo = [c for c in codigos if c.startswith(usual)]
        finales = list(plan.transaccionales(debajo))
        if len(finales) == 1:
            salida[papel] = finales[0]
    return salida


# ---------- Asientos ----------


@dataclass
class Borrador:
    """Partidas de un comprobante antes de guardarlo. Suma lo repetido y omite lo que da cero."""

    fecha: date
    descripcion: str
    partidas: dict[tuple[str, int | None], Decimal] = field(default_factory=dict)

    def mover(self, cuenta: str, valor: Decimal, tercero_id: int | None = None) -> None:
        """Positivo es débito y negativo es crédito."""
        clave = (cuenta, tercero_id)
        self.partidas[clave] = self.partidas.get(clave, CERO) + valor

    def invertido(self) -> "Borrador":
        return Borrador(
            self.fecha, self.descripcion, {k: -v for k, v in self.partidas.items()}
        )  # fmt: skip


def _bloquear(ctx: s.Contexto) -> Empresa:
    return ctx.db.scalar(
        select(Empresa)
        .where(Empresa.id == ctx.empresa.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


def _primer_dia_abierto(empresa: Empresa, fecha: date) -> date:
    if empresa.cerrado_hasta and fecha <= empresa.cerrado_hasta:
        return empresa.cerrado_hasta + timedelta(days=1)
    return fecha


def _guardar(
    ctx: s.Contexto,
    empresa: Empresa,
    tipo: TipoAsiento,
    origen_id: int | None,
    b: Borrador,
    ficha: uuid.UUID | None = None,
    *,
    en_cerrado: bool = False,
) -> Asiento | None:
    """La empresa ya debe estar bloqueada: así el número no se repite ni deja huecos."""
    partidas = [(c, t, v) for (c, t), v in b.partidas.items() if v]
    if not partidas:
        return None
    if sum((v for _, _, v in partidas), CERO) != 0:
        raise AssertionError(f"El comprobante no cuadra: {b.descripcion}")
    fecha = b.fecha if en_cerrado else _primer_dia_abierto(empresa, b.fecha)
    descripcion = b.descripcion
    if fecha != b.fecha:
        descripcion = f"{descripcion} (del {b.fecha}, periodo cerrado)"
    empresa.ultimo_asiento += 1
    asiento = Asiento(
        empresa_id=empresa.id, numero=empresa.ultimo_asiento, tipo=tipo, origen_id=origen_id,
        ficha=ficha, fecha=fecha, descripcion=descripcion[:300],
        creado_por=None if ctx.automatico else ctx.usuario.id,
        partidas=[
            Partida(
                empresa_id=empresa.id, cuenta=c, tercero_id=t,
                debito=max(v, CERO), credito=max(-v, CERO),
            )
            for c, t, v in sorted(partidas, key=lambda x: (x[2] < 0, x[0]))
        ],
    )  # fmt: skip
    ctx.db.add(asiento)
    ctx.db.flush()
    return asiento


class _Cuentas:
    """Resuelve las cuentas de una empresa y dice con claridad cuál falta."""

    def __init__(self, ctx: s.Contexto):
        self.papeles = papeles(ctx)
        todas = list(ctx.db.scalars(ctx.listar(Cuenta)))
        self.usables = plan.transaccionales(c.codigo for c in todas)

    def papel(self, nombre: str) -> str:
        if nombre not in self.papeles:
            raise Falta(f"Define la cuenta «{PAPELES[nombre][0]}» en Contabilidad, Ajustes")
        return self.revisar(self.papeles[nombre], PAPELES[nombre][0])

    def revisar(self, codigo: str, de_que: str) -> str:
        if not codigo:
            raise Falta(f"«{de_que}» no tiene cuenta contable")
        if codigo not in self.usables:
            raise Falta(f"La cuenta {codigo} de «{de_que}» no es un auxiliar del plan de cuentas")
        return codigo


def _de_documento(d: Documento, cuentas: _Cuentas, descuenta_iva: bool) -> Borrador:
    b = Borrador(d.fecha, f"{d.codigo}, {d.numero}: {d.descripcion}")
    reparto = [(cuentas.revisar(c.cuenta, c.nombre), v) for c, v in d.reparto]
    if d.clase == Clase.POR_COBRAR:
        b.mover(cuentas.papel("clientes"), d.neto, d.tercero_id)
        for r in d.retenciones:
            propia = r.cuenta_a_favor
            cuenta = (
                cuentas.revisar(propia, r.nombre) if propia else cuentas.papel("retencion_a_favor")
            )
            b.mover(cuenta, r.valor, d.tercero_id)
        for cuenta, valor in reparto:
            b.mover(cuenta, -valor, d.tercero_id)
        if d.iva:
            b.mover(cuentas.papel("iva_ventas"), -d.iva, d.tercero_id)
        return b
    for cuenta, valor in reparto:
        b.mover(cuenta, valor, d.tercero_id)
    if d.iva:
        # Sin derecho a descontarlo, el IVA es parte del costo.
        de_iva = cuentas.papel("iva_compras") if descuenta_iva else reparto[0][0]
        b.mover(de_iva, d.iva, d.tercero_id)
    for r in d.retenciones:
        propia = r.cuenta
        cuenta = (
            cuentas.revisar(propia, r.nombre) if propia else cuentas.papel("retencion_por_pagar")
        )
        b.mover(cuenta, -r.valor, d.tercero_id)
    b.mover(_deuda(d, cuentas), -d.neto, d.tercero_id)
    return b


def _deuda(d: Documento, cuentas: _Cuentas) -> str:
    cuenta_de_cobro = d.tipo == TipoDocumento.CUENTA_COBRO
    return cuentas.papel("cuentas_de_cobro" if cuenta_de_cobro else "proveedores")


def _de_pago(p: Pago, cuentas: _Cuentas) -> Borrador:
    d = p.documento
    que = "Reverso del pago" if p.reversa_de else "Pago"
    b = Borrador(p.fecha, f"{que} de {d.codigo}, {d.tercero.nombre}. Ref. {p.referencia}")
    banco = cuentas.revisar(p.banco.cuenta, p.banco.nombre)
    signo = 1 if d.clase == Clase.POR_COBRAR else -1
    b.mover(banco, signo * p.valor)
    cartera = cuentas.papel("clientes") if signo > 0 else _deuda(d, cuentas)
    b.mover(cartera, -signo * p.valor, d.tercero_id)
    return b


def _de_caja(m: MovimientoCaja, cuentas: _Cuentas) -> Borrador:
    b = Borrador(m.fecha, m.descripcion)
    banco = cuentas.revisar(m.banco.cuenta, m.banco.nombre)
    signo = 1 if m.tipo == TipoCaja.ENTRADA else -1
    b.mover(banco, signo * m.valor)
    if m.tipo == TipoCaja.TRASLADO:
        b.mover(cuentas.revisar(m.destino.cuenta, m.destino.nombre), m.valor)
        return b
    reversa = -1 if m.reversa_de else 1
    for x in m.contrapartidas:
        cuenta = cuentas.revisar(x["cuenta"], m.descripcion)
        b.mover(cuenta, -signo * reversa * Decimal(x["valor"]), x["tercero_id"])
    return b


def deuda_de(clave: str) -> str:
    return "deuda_parafiscales" if clave in PARAFISCALES else f"deuda_{clave}"


def _provisionado(ctx: s.Contexto, cuenta: str, tercero_id: int) -> Decimal:
    return ctx.db.scalar(
        select(func.coalesce(func.sum(Partida.credito - Partida.debito), 0)).where(
            Partida.empresa_id == ctx.empresa.id, Partida.cuenta == cuenta,
            Partida.tercero_id == tercero_id,
        )
    )  # fmt: skip


def _de_nomina(ctx: s.Contexto, n: Nomina, cuentas: _Cuentas) -> Borrador:
    # Si se aprueba antes de que acabe el periodo, no queda con fecha futura.
    aprobada = n.aprobado_en.astimezone(s.BOGOTA).date()
    b = Borrador(min(n.hasta, aprobada), nombre_nomina(n))
    for v in n.volantes:
        r, quien = Resultado.leer(v.calculo), v.empleado.tercero_id
        for x in r.devengos:
            if x.clave == "vacaciones_pagadas":
                b.mover(cuentas.papel("deuda_vacaciones"), x.valor, quien)
            elif x.clave not in PRESTACIONES:
                b.mover(cuentas.papel(f"gasto_{x.clave}"), x.valor, quien)
            elif n.tipo != TipoNomina.FINAL:
                b.mover(cuentas.papel(f"deuda_{x.clave}"), x.valor, quien)
            else:
                # Al terminar el contrato, lo que no se había acumulado es gasto.
                deuda = cuentas.papel(f"deuda_{x.clave}")
                acumulado = _provisionado(ctx, deuda, quien)
                b.mover(deuda, acumulado, quien)
                b.mover(cuentas.papel(f"gasto_{x.clave}"), x.valor - acumulado, quien)
        for x in r.deducciones:
            b.mover(cuentas.papel(deuda_de(x.clave)), -x.valor, quien)
        for x in r.aportes + r.provisiones:
            b.mover(cuentas.papel(f"gasto_{x.clave}"), x.valor, quien)
            b.mover(cuentas.papel(deuda_de(x.clave)), -x.valor, quien)
        b.mover(cuentas.papel("deuda_salarios"), -v.neto, quien)
    return b


def nombre_nomina(n: Nomina) -> str:
    mes = f"{MESES[n.hasta.month - 1]} de {n.hasta.year}"
    if n.tipo == TipoNomina.MENSUAL:
        return f"Nómina de {mes}"
    if n.tipo == TipoNomina.PRIMA:
        return (
            f"Prima de servicios, {'primer' if n.hasta.month < 7 else 'segundo'} semestre de "
            + (str(n.hasta.year))
        )
    if n.tipo == TipoNomina.CESANTIAS:
        return f"Cesantías e intereses de {n.hasta.year}"
    return f"Liquidación final de {n.volantes[0].empleado.tercero.nombre}"


@dataclass
class Pendiente:
    que: str
    razon: str
    enlace: str


def _faltantes(ctx: s.Contexto, modelo, tipo: TipoAsiento, *filtros):
    hecho = exists().where(
        Asiento.empresa_id == modelo.empresa_id,
        Asiento.tipo == tipo,
        Asiento.origen_id == modelo.id,
    )
    return ctx.listar(modelo, ~hecho, *filtros).order_by(modelo.id)


def _descuenta_iva(ctx: s.Contexto) -> bool:
    fiscales = ctx.db.scalar(ctx.listar(DatosFiscales))
    return fiscales is None or fiscales.responsable_iva


def _por_contabilizar(ctx: s.Contexto) -> Iterator[tuple[TipoAsiento, int, str, str, object]]:
    """Cada registro sin comprobante: tipo, id, nombre, enlace y cómo armarlo."""
    descuenta = _descuenta_iva(ctx)
    carga = (
        selectinload(Documento.concepto), selectinload(Documento.tercero),
        selectinload(Documento.retenciones), selectinload(Documento.partes),
    )  # fmt: skip
    for d in ctx.db.scalars(
        _faltantes(
            ctx, Documento, TipoAsiento.DOCUMENTO, Documento.estado == Estado.APROBADA
        ).options(*carga)
    ):
        yield (
            TipoAsiento.DOCUMENTO, d.id, d.codigo, f"/documentos/{d.id}",
            lambda c, d=d: _de_documento(d, c, descuenta),
        )  # fmt: skip
    con_asiento = exists().where(
        Asiento.empresa_id == Documento.empresa_id,
        Asiento.tipo == TipoAsiento.DOCUMENTO,
        Asiento.origen_id == Documento.id,
    )
    for d in ctx.db.scalars(
        _faltantes(
            ctx, Documento, TipoAsiento.ANULACION, Documento.estado == Estado.ANULADA, con_asiento
        )
    ):
        yield (
            TipoAsiento.ANULACION, d.id, d.codigo, f"/documentos/{d.id}",
            lambda c, d=d: _anular_documento(ctx, d, c),
        )  # fmt: skip
    for p in ctx.db.scalars(
        _faltantes(ctx, Pago, TipoAsiento.PAGO).options(
            selectinload(Pago.documento).selectinload(Documento.tercero), selectinload(Pago.banco)
        )
    ):
        yield (
            TipoAsiento.PAGO, p.id, f"Pago de {p.documento.codigo}",
            f"/documentos/{p.documento_id}", lambda c, p=p: _de_pago(p, c),
        )  # fmt: skip
    for m in ctx.db.scalars(
        _faltantes(ctx, MovimientoCaja, TipoAsiento.CAJA).options(
            selectinload(MovimientoCaja.banco), selectinload(MovimientoCaja.destino)
        )
    ):
        yield (TipoAsiento.CAJA, m.id, m.descripcion, "/movimientos", lambda c, m=m: _de_caja(m, c))

    for n in ctx.db.scalars(
        _faltantes(ctx, Nomina, TipoAsiento.NOMINA, Nomina.estado == EstadoNomina.APROBADA).options(
            selectinload(Nomina.volantes).selectinload(Volante.empleado)
        )
    ):
        yield (
            TipoAsiento.NOMINA, n.id, nombre_nomina(n), f"/nomina/{n.id}",
            lambda c, n=n: _de_nomina(ctx, n, c),
        )  # fmt: skip
    con_asiento = exists().where(
        Asiento.empresa_id == Nomina.empresa_id,
        Asiento.tipo == TipoAsiento.NOMINA,
        Asiento.origen_id == Nomina.id,
    )
    for n in ctx.db.scalars(
        _faltantes(
            ctx, Nomina, TipoAsiento.ANULACION_NOMINA, Nomina.estado == EstadoNomina.ANULADA,
            con_asiento,
        )
    ):  # fmt: skip
        yield (
            TipoAsiento.ANULACION_NOMINA, n.id, nombre_nomina(n), f"/nomina/{n.id}",
            lambda c, n=n: _deshacer(
                ctx, n, TipoAsiento.NOMINA, f"Anulación: {nombre_nomina(n)}"
            ),
        )  # fmt: skip


def _deshacer(ctx: s.Contexto, registro, tipo: TipoAsiento, descripcion: str) -> Borrador:
    original = ctx.db.scalar(
        ctx.listar(Asiento, Asiento.tipo == tipo, Asiento.origen_id == registro.id).options(
            selectinload(Asiento.partidas)
        )
    )
    return _reverso_de(original, s.hoy(), descripcion)


def _anular_documento(ctx: s.Contexto, d: Documento, cuentas: _Cuentas) -> Borrador:
    b = _deshacer(ctx, d, TipoAsiento.DOCUMENTO, f"Anulación de {d.codigo}")
    con_nota = ctx.db.scalar(
        ctx.listar(
            Emitido, Emitido.documento_id == d.id, Emitido.tipo == TipoEmitido.FACTURA,
            Emitido.nota_que_anula.has(),
        ).limit(1)
    )  # fmt: skip
    if con_nota:
        # Con nota crédito el ingreso queda como estaba y se muestra la devolución aparte.
        for c, valor in d.reparto:
            if c.cuenta_devoluciones and b.partidas.get((c.cuenta, d.tercero_id), CERO) >= valor:
                b.mover(c.cuenta, -valor, d.tercero_id)
                b.mover(cuentas.revisar(c.cuenta_devoluciones, c.nombre), valor, d.tercero_id)
    return b


def _reverso_de(a: Asiento, fecha: date, descripcion: str) -> Borrador:
    b = Borrador(fecha, descripcion)
    for p in a.partidas:
        b.mover(p.cuenta, p.credito - p.debito, p.tercero_id)
    return b


def contabilizar(ctx: s.Contexto, *, guardar: bool = True) -> list[Pendiente]:
    """Arma los comprobantes que falten y devuelve lo que no se pudo. Repetirlo no duplica.

    Sin guardar, solo dice qué está pendiente.
    """
    if not ctx.db.scalar(ctx.listar(Cuenta).limit(1)):
        return []
    empresa = _bloquear(ctx) if guardar else ctx.empresa
    cuentas, pendientes = _Cuentas(ctx), []
    for tipo, id_, que, enlace, armar in list(_por_contabilizar(ctx)):
        try:
            borrador = armar(cuentas)
            if guardar:
                _guardar(ctx, empresa, tipo, id_, borrador)
            else:
                pendientes.append(Pendiente(que, "Listo para contabilizar", enlace))
        except Falta as e:
            pendientes.append(Pendiente(que, str(e), enlace))
    for m in ctx.db.scalars(
        ctx.listar(MovimientoBanco, MovimientoBanco.motivo != "").order_by(MovimientoBanco.id)
    ):
        pendientes.append(
            Pendiente(
                f"{m.descripcion or 'Movimiento del banco'}, {s.pesos(m.valor)}",
                f"Se cerró como «{m.motivo}» sin cuenta contable. Deshazlo y ciérralo con ella",
                "/banco",
            )
        )
    if guardar:
        ctx.db.commit()
    return pendientes


@dataclass
class Vista:
    """Cómo quedó, o cómo quedaría, un documento en los libros."""

    asiento: Asiento | None = None
    # Cuenta, nombre, débito y crédito.
    partidas: list[tuple[str, str, Decimal, Decimal]] = field(default_factory=list)
    falta: str = ""


def vista_documento(ctx: s.Contexto, d: Documento) -> Vista:
    asiento = ctx.db.scalar(
        ctx.listar(
            Asiento, Asiento.tipo == TipoAsiento.DOCUMENTO, Asiento.origen_id == d.id
        ).options(selectinload(Asiento.partidas))
    )
    if asiento:
        valores = [(p.cuenta, p.debito - p.credito) for p in asiento.partidas]
    elif d.estado in (Estado.ANULADA, Estado.RECHAZADA):
        return Vista()
    else:
        try:
            b = _de_documento(d, _Cuentas(ctx), _descuenta_iva(ctx))
        except Falta as e:
            return Vista(falta=str(e))
        valores = [(c, v) for (c, _), v in b.partidas.items() if v]
    nombres = _nombres(ctx)
    return Vista(
        asiento,
        [
            (c, nombres.get(c, ""), max(v, CERO), max(-v, CERO))
            for c, v in sorted(valores, key=lambda x: (x[1] < 0, x[0]))
        ],
    )


@dataclass
class Renglon:
    cuenta: str
    tercero_id: int | None
    debito: Decimal
    credito: Decimal
    detalle: str = ""


def registrar_manual(
    ctx: s.Contexto, *, ficha: uuid.UUID, fecha: date, descripcion: str, renglones: list[Renglon]
) -> Asiento:
    """Comprobante que escribe el contador: apertura, ajustes, depreciación, impuestos."""
    ctx.exigir("contabilizar")
    empresa = _bloquear(ctx)
    previo = ctx.db.scalar(ctx.listar(Asiento, Asiento.ficha == ficha))
    if previo:
        return previo
    descripcion = s._texto(descripcion, "la descripción", 300)
    if fecha > s.hoy():
        raise s.ErrorNegocio("La fecha no puede ser futura")
    if empresa.cerrado_hasta and fecha <= empresa.cerrado_hasta:
        raise s.ErrorNegocio(f"La contabilidad está cerrada hasta el {empresa.cerrado_hasta}")
    if len(renglones) < 2:
        raise s.ErrorNegocio("Un comprobante lleva al menos dos renglones")
    cuentas = _Cuentas(ctx)
    for i, r in enumerate(renglones, 1):
        s.validar_cuenta(ctx, r.cuenta)
        if r.cuenta not in cuentas.usables:
            raise s.ErrorNegocio(f"Renglón {i}: escribe una cuenta del plan de cuentas")
        if (r.debito > 0) == (r.credito > 0) or min(r.debito, r.credito) < 0:
            raise s.ErrorNegocio(f"Renglón {i}: escribe un valor en débito o en crédito")
        if r.tercero_id:
            ctx.obtener(Tercero, r.tercero_id)
    diferencia = sum((r.debito - r.credito for r in renglones), CERO)
    if diferencia:
        raise s.ErrorNegocio(
            f"No cuadra: {'sobran débitos' if diferencia > 0 else 'sobran créditos'} por "
            f"{s.pesos(abs(diferencia))}"
        )
    empresa.ultimo_asiento += 1
    asiento = Asiento(
        empresa_id=empresa.id, numero=empresa.ultimo_asiento, tipo=TipoAsiento.MANUAL,
        ficha=ficha, fecha=fecha, descripcion=descripcion, creado_por=ctx.usuario.id,
        partidas=[
            Partida(
                empresa_id=empresa.id, cuenta=r.cuenta, tercero_id=r.tercero_id,
                debito=r.debito, credito=r.credito,
                detalle=s._texto(r.detalle, "el detalle", 200, obligatorio=False),
            )
            for r in renglones
        ],
    )  # fmt: skip
    ctx.db.add(asiento)
    ctx.db.flush()
    ctx.auditar("crear", "asiento", asiento.id, numero=asiento.numero, descripcion=descripcion)
    ctx.db.commit()
    return asiento


def reversar(ctx: s.Contexto, id_: int, motivo: str) -> Asiento:
    ctx.exigir("contabilizar")
    empresa = _bloquear(ctx)
    original = ctx.obtener(Asiento, id_)
    if original.tipo != TipoAsiento.MANUAL:
        raise s.ErrorNegocio("Este comprobante es automático: corrige el registro que lo produjo")
    if ctx.db.scalar(
        ctx.listar(Asiento, Asiento.tipo == TipoAsiento.REVERSO, Asiento.origen_id == original.id)
    ):
        raise s.ErrorNegocio("Este comprobante ya fue reversado")
    motivo = s._texto(motivo, "el motivo", 200)
    b = _reverso_de(original, s.hoy(), f"Reverso del comprobante {original.numero}: {motivo}")
    reverso = _guardar(ctx, empresa, TipoAsiento.REVERSO, original.id, b)
    ctx.auditar("reversar", "asiento", original.id, numero=original.numero, motivo=motivo)
    ctx.db.commit()
    return reverso


# ---------- Cierres ----------


def cerrar_periodo(ctx: s.Contexto, hasta: date) -> None:
    """Impide nuevos comprobantes hasta ese día, inclusive."""
    ctx.exigir("contabilizar")
    if hasta >= s.hoy():
        raise s.ErrorNegocio("Solo se cierran días que ya pasaron")
    if pendientes := contabilizar(ctx):
        raise s.ErrorNegocio(
            f"Hay {len(pendientes)} registros sin contabilizar. Resuélvelos antes de cerrar"
        )
    empresa = _bloquear(ctx)
    if empresa.cerrado_hasta and hasta <= empresa.cerrado_hasta:
        raise s.ErrorNegocio(f"Ya está cerrado hasta el {empresa.cerrado_hasta}")
    ctx.auditar("cerrar_periodo", "contabilidad", empresa.id, hasta=hasta)
    empresa.cerrado_hasta = hasta
    ctx.db.commit()


def reabrir_periodo(ctx: s.Contexto, desde: date, motivo: str) -> None:
    ctx.exigir("administrar")
    empresa = _bloquear(ctx)
    if not empresa.cerrado_hasta or desde > empresa.cerrado_hasta:
        raise s.ErrorNegocio("Ese día ya está abierto")
    ultimo = ctx.db.scalar(
        select(func.max(Asiento.origen_id)).where(
            Asiento.empresa_id == empresa.id, Asiento.tipo == TipoAsiento.CIERRE
        )
    )
    if ultimo and desde.year <= ultimo:
        raise s.ErrorNegocio(f"El año {ultimo} ya tiene cierre anual y no se reabre")
    motivo = s._texto(motivo, "el motivo", 300)
    ctx.auditar(
        "reabrir_periodo", "contabilidad", empresa.id, desde=desde, motivo=motivo,
        estaba_hasta=empresa.cerrado_hasta,
    )  # fmt: skip
    empresa.cerrado_hasta = desde - timedelta(days=1)
    ctx.db.commit()


def cerrar_ano(ctx: s.Contexto, ano: int) -> Asiento:
    """Lleva ingresos, gastos y costos del año a la utilidad o pérdida, y cierra el año."""
    ctx.exigir("contabilizar")
    if not 2000 <= ano < s.hoy().year:
        raise s.ErrorNegocio("Solo se cierran años que ya terminaron")
    if pendientes := contabilizar(ctx):
        raise s.ErrorNegocio(
            f"Hay {len(pendientes)} registros sin contabilizar. Resuélvelos antes de cerrar"
        )
    empresa = _bloquear(ctx)
    fin = date(ano, 12, 31)
    if empresa.cerrado_hasta and empresa.cerrado_hasta > fin:
        raise s.ErrorNegocio(f"La contabilidad ya está cerrada hasta el {empresa.cerrado_hasta}")
    anos = ctx.db.scalars(
        select(func.extract("year", Asiento.fecha))
        .where(
            Asiento.empresa_id == empresa.id,
            Asiento.fecha < date(ano, 1, 1),
            Asiento.id.in_(
                select(Partida.asiento_id).where(
                    Partida.empresa_id == empresa.id, Partida.cuenta.op("~")("^[4-7]")
                )
            ),
        )
        .distinct()
    )
    cerrados = set(
        ctx.db.scalars(
            select(Asiento.origen_id).where(
                Asiento.empresa_id == empresa.id, Asiento.tipo == TipoAsiento.CIERRE
            )
        )
    )
    if ano in cerrados:
        raise s.ErrorNegocio(f"El año {ano} ya está cerrado")
    if abiertos := sorted({int(a) for a in anos} - cerrados):
        raise s.ErrorNegocio(f"Cierra primero el año {abiertos[0]}")
    b = Borrador(fin, f"Cierre del año {ano}")
    for x in saldos(ctx, date(ano, 1, 1), fin):
        if x.cuenta[0] in "4567":
            b.mover(x.cuenta, -x.final)
    resultado = sum(b.partidas.values(), CERO)
    if not resultado and not any(b.partidas.values()):
        raise s.ErrorNegocio(f"El año {ano} no tiene ingresos ni gastos")
    try:
        cuentas = _Cuentas(ctx)
        b.mover(cuentas.papel("utilidad" if resultado >= 0 else "perdida"), -resultado)
    except Falta as e:
        raise s.ErrorNegocio(str(e)) from e
    asiento = _guardar(ctx, empresa, TipoAsiento.CIERRE, ano, b, en_cerrado=True)
    empresa.cerrado_hasta = fin
    ctx.auditar("cerrar_ano", "contabilidad", empresa.id, ano=ano, resultado=resultado)
    ctx.db.commit()
    return asiento


# ---------- Libros ----------


@dataclass
class Saldo:
    cuenta: str
    nombre: str
    anterior: Decimal
    debitos: Decimal
    creditos: Decimal
    # Solo en las cuentas del último nivel.
    de_movimiento: bool = True

    @property
    def final(self) -> Decimal:
        """Positivo es saldo débito y negativo, crédito."""
        return self.anterior + self.debitos - self.creditos


def saldos(ctx: s.Contexto, desde: date, hasta: date, *, sin_cierre: bool = False) -> list[Saldo]:
    """Movimiento de cada cuenta de último nivel en el periodo y lo que traía de antes."""
    antes = Asiento.fecha < desde
    filtros = [Partida.empresa_id == ctx.empresa.id, Asiento.fecha <= hasta]
    if sin_cierre:
        # El cierre deja en cero los resultados: sin él se ve cómo le fue a la empresa.
        filtros.append((Asiento.tipo != TipoAsiento.CIERRE) | antes)
    filas = ctx.db.execute(
        select(
            Partida.cuenta,
            func.coalesce(func.sum(Partida.debito - Partida.credito).filter(antes), 0),
            func.coalesce(func.sum(Partida.debito).filter(~antes), 0),
            func.coalesce(func.sum(Partida.credito).filter(~antes), 0),
        )
        .join(Asiento, Asiento.id == Partida.asiento_id)
        .where(*filtros)
        .group_by(Partida.cuenta)
    ).all()
    nombres = _nombres(ctx)
    return sorted(
        (Saldo(c, nombres.get(c, ""), a, d, h) for c, a, d, h in filas), key=lambda x: x.cuenta
    )


def _nombres(ctx: s.Contexto) -> dict[str, str]:
    return {c.codigo: c.nombre for c in ctx.db.scalars(ctx.listar(Cuenta))}


def balance_de_prueba(ctx: s.Contexto, desde: date, hasta: date, nivel: int = 10) -> list[Saldo]:
    """Suma cada cuenta en las que la agrupan. El nivel es el largo máximo del código."""
    nombres, filas = _nombres(ctx), {}
    for x in saldos(ctx, desde, hasta):
        for largo in (1, 2, 4, 6, 8, 10):
            if largo > min(len(x.cuenta), nivel):
                break
            codigo = x.cuenta[:largo]
            fila = filas.setdefault(
                codigo, Saldo(codigo, nombres.get(codigo, ""), CERO, CERO, CERO, False)
            )
            fila.anterior += x.anterior
            fila.debitos += x.debitos
            fila.creditos += x.creditos
            fila.de_movimiento = largo == len(x.cuenta)
    return sorted(filas.values(), key=lambda x: x.cuenta)


@dataclass
class Bloque:
    titulo: str
    # Código, nombre, valor y nivel de cada renglón.
    filas: list[tuple[str, str, Decimal, int]]
    total: Decimal


def _bloque(
    titulo: str, nombres: dict[str, str], lista: list[Saldo], prefijos: str | tuple, signo: int
) -> Bloque:
    grupos: dict[str, Decimal] = {}
    total = CERO
    for x in lista:
        if x.cuenta.startswith(prefijos):
            total += signo * x.final
            for largo in (2, 4):
                codigo = x.cuenta[:largo]
                grupos[codigo] = grupos.get(codigo, CERO) + signo * x.final
    filas = [(c, nombres.get(c, ""), v, len(c)) for c, v in sorted(grupos.items()) if v]
    return Bloque(titulo, filas, total)


@dataclass
class EstadoDeResultados:
    ingresos: Bloque
    otros_ingresos: Bloque
    costos: Bloque
    gastos: Bloque
    otros_gastos: Bloque
    impuestos: Bloque

    @property
    def bruta(self) -> Decimal:
        return self.ingresos.total - self.costos.total

    @property
    def operacional(self) -> Decimal:
        return self.bruta - self.gastos.total

    @property
    def antes_de_impuestos(self) -> Decimal:
        return self.operacional + self.otros_ingresos.total - self.otros_gastos.total

    @property
    def neta(self) -> Decimal:
        return self.antes_de_impuestos - self.impuestos.total


def estado_de_resultados(ctx: s.Contexto, desde: date, hasta: date) -> EstadoDeResultados:
    lista = saldos(ctx, desde, hasta, sin_cierre=True)
    for x in lista:
        # Solo cuenta lo del periodo.
        x.anterior = CERO
    nombres = _nombres(ctx)
    otros_gastos = tuple(f"5{i}" for i in "356789")
    otros_ingresos = tuple(f"4{i}" for i in "23456789")
    return EstadoDeResultados(
        ingresos=_bloque("Ingresos de la operación", nombres, lista, "41", -1),
        otros_ingresos=_bloque("Otros ingresos", nombres, lista, otros_ingresos, -1),
        costos=_bloque("Costos", nombres, lista, ("6", "7"), 1),
        gastos=_bloque("Gastos de administración y ventas", nombres, lista, ("51", "52"), 1),
        otros_gastos=_bloque("Otros gastos", nombres, lista, otros_gastos, 1),
        impuestos=_bloque("Impuesto de renta", nombres, lista, "54", 1),
    )


@dataclass
class SituacionFinanciera:
    activo: Bloque
    pasivo: Bloque
    patrimonio: Bloque
    # Ganancia o pérdida que todavía no se ha llevado al patrimonio con un cierre anual.
    resultado: Decimal

    @property
    def diferencia(self) -> Decimal:
        return self.activo.total - self.pasivo.total - self.patrimonio.total - self.resultado


def situacion_financiera(ctx: s.Contexto, corte: date) -> SituacionFinanciera:
    lista, nombres = saldos(ctx, corte, corte), _nombres(ctx)
    resultado = -sum(
        (x.final for x in lista if x.cuenta[0] in "4567"), CERO
    )  # fmt: skip
    return SituacionFinanciera(
        activo=_bloque("Activo", nombres, lista, "1", 1),
        pasivo=_bloque("Pasivo", nombres, lista, "2", -1),
        patrimonio=_bloque("Patrimonio", nombres, lista, "3", -1),
        resultado=resultado,
    )


@dataclass
class Auxiliar:
    partida: Partida
    saldo: Decimal


def auxiliar(
    ctx: s.Contexto,
    codigo: str,
    desde: date,
    hasta: date,
    tercero_id: int | None = None,
    *,
    exacta: bool = False,
) -> tuple[Decimal, list[Auxiliar]]:
    """Movimientos de una cuenta, o de un grupo, con el saldo después de cada uno."""
    de_cuenta = Partida.cuenta == codigo if exacta else Partida.cuenta.startswith(codigo)
    filtros = [Partida.empresa_id == ctx.empresa.id, de_cuenta]
    if tercero_id:
        filtros.append(Partida.tercero_id == tercero_id)
    inicial = saldo = ctx.db.scalar(
        select(func.coalesce(func.sum(Partida.debito - Partida.credito), 0))
        .join(Asiento, Asiento.id == Partida.asiento_id)
        .where(*filtros, Asiento.fecha < desde)
    )
    salida = []
    for p in ctx.db.scalars(
        select(Partida)
        .join(Asiento, Asiento.id == Partida.asiento_id)
        .where(*filtros, Asiento.fecha.between(desde, hasta))
        .options(selectinload(Partida.asiento), selectinload(Partida.tercero))
        .order_by(Asiento.fecha, Asiento.numero, Partida.id)
    ):
        saldo += p.debito - p.credito
        salida.append(Auxiliar(p, saldo))
    return inicial, salida


def diario(ctx: s.Contexto, desde: date, hasta: date) -> list[Asiento]:
    return list(
        ctx.db.scalars(
            ctx.listar(Asiento, Asiento.fecha.between(desde, hasta))
            .options(selectinload(Asiento.partidas).selectinload(Partida.tercero))
            .order_by(Asiento.fecha, Asiento.numero)
        )
    )


def pares_de_banco(ctx: s.Contexto) -> list[tuple[str, Decimal, Decimal | None]]:
    """Saldo de cada banco según el control de caja y según los libros."""
    en_libros = {x.cuenta: x.final for x in saldos(ctx, s.hoy(), s.hoy())}
    lista = banco.saldos(ctx)
    # Dos bancos con la misma cuenta contable se comparan juntos.
    por_cuenta: dict[str, list] = {}
    for x in lista:
        por_cuenta.setdefault(x.banco.cuenta or f"sin cuenta {x.banco.id}", []).append(x)
    return [
        (
            ", ".join(x.banco.nombre for x in grupo),
            sum((x.saldo for x in grupo), CERO),
            en_libros.get(cuenta, CERO) if grupo[0].banco.cuenta else None,
        )
        for cuenta, grupo in por_cuenta.items()
    ]


def libros_excel(ctx: s.Contexto, desde: date, hasta: date) -> bytes:
    ctx.exigir("libros")
    asientos = diario(ctx, desde, hasta)
    balance = balance_de_prueba(ctx, desde, hasta)
    nombres = _nombres(ctx)
    r, f = estado_de_resultados(ctx, desde, hasta), situacion_financiera(ctx, hasta)
    libro = Workbook()
    libro.remove(libro.active)
    _hoja(
        libro, "Libro diario",
        ["Comprobante", "Fecha", "Tipo", "Descripción", "Cuenta", "Nombre", "Identificación",
         "Tercero", "Detalle", "Débito", "Crédito"],
        [
            [
                str(a.numero), a.fecha, NOMBRES_TIPO[a.tipo], a.descripcion, p.cuenta,
                nombres.get(p.cuenta, ""), p.tercero.identificacion if p.tercero else "",
                p.tercero.nombre if p.tercero else "", p.detalle, p.debito or None,
                p.credito or None,
            ]
            for a in asientos
            for p in a.partidas
        ],
    )  # fmt: skip
    mayor = []
    for x in saldos(ctx, desde, hasta):
        saldo = x.anterior
        mayor.append([x.cuenta, x.nombre, desde, "", "Saldo anterior", "", None, None, saldo])
        for a in auxiliar(ctx, x.cuenta, desde, hasta, exacta=True)[1]:
            p = a.partida
            mayor.append([
                x.cuenta, x.nombre, p.asiento.fecha, str(p.asiento.numero), p.asiento.descripcion,
                p.tercero.nombre if p.tercero else "", p.debito or None, p.credito or None, a.saldo,
            ])  # fmt: skip
    _hoja(
        libro, "Mayor y auxiliares",
        ["Cuenta", "Nombre", "Fecha", "Comprobante", "Descripción", "Tercero", "Débito", "Crédito",
         "Saldo"],
        mayor,
    )  # fmt: skip
    _hoja(
        libro, "Balance de prueba",
        ["Cuenta", "Nombre", "Saldo anterior", "Débitos", "Créditos", "Saldo final"],
        [[x.cuenta, x.nombre, x.anterior, x.debitos, x.creditos, x.final] for x in balance],
    )  # fmt: skip

    def renglones(b: Bloque) -> list[list]:
        return [[c, n, v] for c, n, v, _ in b.filas] + [["", f"Total {b.titulo.lower()}", b.total]]

    _hoja(
        libro, "Resultados", ["Cuenta", "Concepto", "Valor"],
        renglones(r.ingresos) + renglones(r.costos) + [["", "Utilidad bruta", r.bruta]]
        + renglones(r.gastos) + [["", "Utilidad operacional", r.operacional]]
        + renglones(r.otros_ingresos) + renglones(r.otros_gastos) + renglones(r.impuestos)
        + [["", "Resultado del periodo", r.neta]],
    )  # fmt: skip
    _hoja(
        libro, "Situación financiera", ["Cuenta", "Concepto", "Valor"],
        renglones(f.activo) + renglones(f.pasivo) + renglones(f.patrimonio)
        + [["", "Resultado sin cierre anual", f.resultado]],
    )  # fmt: skip
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()
