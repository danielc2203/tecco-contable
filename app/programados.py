"""Cuentas que se repiten cada mes y fechas del calendario."""

import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.exc import IntegrityError

from app import facturas
from app import servicios as s
from app.models import (
    PROVISIONAL,
    Concepto,
    Documento,
    Estado,
    Obligacion,
    Programado,
    Rol,
    Tercero,
    TipoConcepto,
    TipoDocumento,
    Usuario,
)

MESES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
    "octubre", "noviembre", "diciembre",
)  # fmt: skip


def crear(
    ctx: s.Contexto,
    *,
    tipo: TipoDocumento,
    tercero_id: int,
    concepto_id: int,
    descripcion: str,
    subtotal: Decimal,
    iva: Decimal,
    dia: int,
    plazo: int,
    hasta: date | None,
) -> Programado:
    ctx.exigir("registrar")
    tercero = ctx.obtener(Tercero, tercero_id)
    if tipo == TipoDocumento.FACTURA_EMITIDA:
        raise s.ErrorNegocio("Solo se programan cuentas por pagar")
    if tipo == TipoDocumento.CUENTA_COBRO and (tercero.obligado_a_facturar or iva):
        raise s.ErrorNegocio("Una cuenta de cobro es de quien no factura y no lleva IVA")
    if ctx.obtener(Concepto, concepto_id).tipo != TipoConcepto.GASTO:
        raise s.ErrorNegocio("Escoge un producto o servicio de los que se compran")
    if subtotal <= 0:
        raise s.ErrorNegocio("El subtotal debe ser mayor que cero")
    if not 1 <= dia <= 28:
        raise s.ErrorNegocio("El día debe estar entre 1 y 28")
    if not 0 <= plazo <= 180:
        raise s.ErrorNegocio("El plazo debe estar entre 0 y 180 días")
    hoy = s.hoy()
    if hasta and hasta < hoy:
        raise s.ErrorNegocio("La fecha final ya pasó")
    programado = Programado(
        empresa_id=ctx.empresa.id,
        tipo=tipo,
        tercero_id=tercero.id,
        concepto_id=concepto_id,
        descripcion=s._texto(descripcion, "la descripción", 250),
        subtotal=subtotal,
        iva=iva,
        dia=dia,
        plazo=plazo,
        # Empieza hoy: no crea cuentas de meses ni días pasados.
        desde=hoy,
        hasta=hasta,
        creado_por=ctx.usuario.id,
    )
    ctx.db.add(programado)
    ctx.db.flush()
    ctx.auditar(
        "crear", "programado", programado.id, tercero=tercero.nombre, dia=dia, subtotal=subtotal
    )
    ctx.db.commit()
    generar(ctx, programado)
    return programado


def cambiar(ctx: s.Contexto, id_: int, activo: bool) -> None:
    ctx.exigir("registrar")
    programado = ctx.obtener(Programado, id_, bloquear=True)
    if activo and not programado.activo:
        programado.desde = s.hoy()  # No recupera los meses en que estuvo detenido.
    programado.activo, programado.error = activo, ""
    ctx.auditar("editar", "programado", programado.id, activo=activo)
    ctx.db.commit()


def fechas_pendientes(p: Programado, hoy: date) -> list[date]:
    fechas = []
    fecha = p.desde.replace(day=p.dia)
    while fecha <= min(hoy, p.hasta or hoy):
        if fecha >= p.desde:
            fechas.append(fecha)
        fecha = (fecha.replace(day=1) + timedelta(days=32)).replace(day=p.dia)
    return fechas


def generar(ctx: s.Contexto, p: Programado) -> int:
    """Registra las cuentas que ya tocan. Repetirlo no duplica: la ficha depende del mes."""
    usuario = ctx.db.get(Usuario, p.creado_por)
    tarea = s.Contexto(ctx.db, ctx.empresa, usuario, Rol.OPERADOR, automatico=True)
    nuevas = 0
    for fecha in fechas_pendientes(p, s.hoy()):
        ficha = uuid.uuid5(uuid.NAMESPACE_OID, f"programado:{p.id}:{fecha:%Y-%m}")
        if ctx.db.scalar(ctx.listar(Documento, Documento.ficha == ficha)):
            continue
        if ya_llego(ctx, p, fecha):
            continue
        sugerida = facturas.sugerir(ctx, p.tercero_id, p.tipo, fecha, p.subtotal, p.iva)
        try:
            s.guardar_documento(
                tarea,
                s.DatosDocumento(
                    ficha=ficha,
                    tipo=p.tipo,
                    tercero_id=p.tercero_id,
                    concepto_id=p.concepto_id,
                    numero=f"{PROVISIONAL}{p.id}-{fecha:%Y%m}",
                    descripcion=f"{p.descripcion}, {MESES[fecha.month - 1]} de {fecha.year}",
                    fecha=fecha,
                    vence=fecha + timedelta(days=p.plazo),
                    subtotal=p.subtotal,
                    iva=p.iva,
                    tarifas=sugerida.tarifas,
                ),
            )
            nuevas += 1
        except IntegrityError:
            ctx.db.rollback()  # Otra tarea la registró al mismo tiempo.
        except s.ErrorNegocio as e:
            ctx.db.rollback()
            p.error = str(e)
            ctx.db.commit()
            return nuevas
    if p.error:
        p.error = ""
        ctx.db.commit()
    return nuevas


def ya_llego(ctx: s.Contexto, p: Programado, fecha: date) -> bool:
    """Si la factura real del mes llegó antes que la fecha programada, no hay nada que crear."""
    del_mes = ctx.db.scalars(
        ctx.listar(
            Documento,
            Documento.tercero_id == p.tercero_id,
            Documento.concepto_id == p.concepto_id,
            Documento.tipo == p.tipo,
            Documento.estado.in_([Estado.RADICADA, Estado.APROBADA]),
            Documento.fecha.between(
                fecha.replace(day=1),
                (fecha.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1),
            ),
            Documento.subtotal == p.subtotal,
        )
    ).all()
    return any(not d.provisional for d in del_mes)


# ---------- Calendario ----------


def agregar_obligacion(ctx: s.Contexto, nombre: str, vence: date) -> None:
    ctx.exigir("parametrizar")
    obligacion = Obligacion(
        empresa_id=ctx.empresa.id, nombre=s._texto(nombre, "el nombre", 160), vence=vence
    )
    ctx.db.add(obligacion)
    ctx.db.flush()
    ctx.auditar("crear", "obligacion", obligacion.id, nombre=obligacion.nombre, vence=vence)
    ctx.db.commit()


def cumplir_obligacion(ctx: s.Contexto, id_: int, cumplida: bool) -> None:
    ctx.exigir("parametrizar")
    obligacion = ctx.obtener(Obligacion, id_)
    obligacion.cumplida = s.hoy() if cumplida else None
    ctx.auditar(
        "cumplir" if cumplida else "reabrir", "obligacion", obligacion.id, nombre=obligacion.nombre
    )
    ctx.db.commit()


def borrar_obligacion(ctx: s.Contexto, id_: int) -> None:
    ctx.exigir("parametrizar")
    obligacion = ctx.obtener(Obligacion, id_)
    if obligacion.cumplida:
        raise s.ErrorNegocio("Una obligación cumplida no se borra")
    ctx.auditar(
        "borrar", "obligacion", obligacion.id, nombre=obligacion.nombre, vence=obligacion.vence
    )
    ctx.db.delete(obligacion)
    ctx.db.commit()
