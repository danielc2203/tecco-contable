"""Contratos con clientes y la reserva que se aparta de lo que se cobra."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app import servicios as s
from app.models import (
    Clase,
    Contrato,
    Documento,
    Empresa,
    Estado,
    MovimientoReserva,
    Tercero,
)

CERO = Decimal(0)


def guardar(
    ctx: s.Contexto,
    *,
    id_: int | None,
    tercero_id: int,
    numero: str,
    objeto: str,
    valor: Decimal,
    inicio: date,
    fin: date,
    reserva_porcentaje: Decimal | None,
    activo: bool,
) -> Contrato:
    ctx.exigir("registrar")
    contrato = ctx.obtener(Contrato, id_) if id_ else Contrato(empresa_id=ctx.empresa.id)
    if (contrato.reserva_porcentaje if id_ else None) != reserva_porcentaje:
        # Cambiar cuánto se guarda es decisión de quien administra.
        ctx.exigir("administrar")
    tercero = ctx.obtener(Tercero, tercero_id)
    if valor <= 0:
        raise s.ErrorNegocio("El valor del contrato debe ser mayor que cero")
    if fin < inicio:
        raise s.ErrorNegocio("El contrato no puede terminar antes de empezar")
    numero = s._texto(numero, "el número del contrato", 60)
    if ctx.db.scalar(
        ctx.listar(
            Contrato,
            Contrato.tercero_id == tercero.id,
            Contrato.numero == numero,
            Contrato.id != (id_ or 0),
        )
    ):
        raise s.ErrorNegocio(f"El contrato {numero} de {tercero.nombre} ya existe")
    if id_ and contrato.tercero_id != tercero.id:
        if ctx.db.scalar(ctx.listar(Documento, Documento.contrato_id == id_).limit(1)):
            raise s.ErrorNegocio("El contrato ya tiene documentos: no se puede cambiar el cliente")
    contrato.tercero_id = tercero.id
    contrato.numero = numero
    contrato.objeto = s._texto(objeto, "el objeto", 2000)
    contrato.valor, contrato.inicio, contrato.fin = valor, inicio, fin
    contrato.reserva_porcentaje, contrato.activo = reserva_porcentaje, activo
    ctx.db.add(contrato)
    ctx.db.flush()
    ctx.auditar(
        "editar" if id_ else "crear", "contrato", contrato.id, numero=numero, valor=valor,
        fin=fin, reserva=reserva_porcentaje, activo=activo,
    )  # fmt: skip
    ctx.db.commit()
    return contrato


@dataclass
class Balance:
    contrato: Contrato
    facturado: Decimal
    cobrado: Decimal
    costos: Decimal
    reservado: Decimal
    documentos: list[Documento]

    @property
    def por_facturar(self) -> Decimal:
        return max(self.contrato.valor - self.facturado, CERO)

    @property
    def resultado(self) -> Decimal:
        return self.facturado - self.costos


def balances(ctx: s.Contexto, *filtros) -> list[Balance]:
    """Valores antes de IVA, que no es dinero de la empresa. Cobrado es lo que entró al banco."""
    contratos = ctx.db.scalars(
        ctx.listar(Contrato, *filtros)
        .options(selectinload(Contrato.tercero))
        .order_by(Contrato.activo.desc(), Contrato.fin.desc())
    ).all()
    por_contrato: dict[int, list[Documento]] = {}
    for d in s.documentos(ctx, Documento.contrato_id.in_([c.id for c in contratos])):
        por_contrato.setdefault(d.contrato_id, []).append(d)
    reservas = dict(
        ctx.db.execute(
            select(MovimientoReserva.contrato_id, func.sum(MovimientoReserva.valor))
            .where(MovimientoReserva.empresa_id == ctx.empresa.id)
            .group_by(MovimientoReserva.contrato_id)
        ).all()
    )
    salida = []
    for c in contratos:
        lista = por_contrato.get(c.id, [])
        firmes = [d for d in lista if d.estado == Estado.APROBADA]
        ventas = [d for d in firmes if d.clase == Clase.POR_COBRAR]
        salida.append(
            Balance(
                c,
                facturado=sum((d.subtotal for d in ventas), CERO),
                cobrado=sum((d.pagado for d in ventas), CERO),
                costos=sum((d.subtotal for d in firmes if d.clase == Clase.POR_PAGAR), CERO),
                reservado=reservas.get(c.id, CERO),
                documentos=lista,
            )
        )
    return salida


# ---------- Reserva ----------


def saldo_reserva(ctx: s.Contexto) -> Decimal:
    return ctx.db.scalar(
        select(func.coalesce(func.sum(MovimientoReserva.valor), 0)).where(
            MovimientoReserva.empresa_id == ctx.empresa.id
        )
    )


def movimientos_reserva(ctx: s.Contexto) -> list[MovimientoReserva]:
    return list(
        ctx.db.scalars(
            ctx.listar(MovimientoReserva)
            .options(selectinload(MovimientoReserva.contrato))
            .order_by(MovimientoReserva.id.desc())
            .limit(200)
        )
    )


def definir_reserva(ctx: s.Contexto, porcentaje: Decimal | None) -> None:
    """Rige para los cobros que se registren desde ahora. Lo ya apartado no cambia."""
    ctx.exigir("administrar")
    ctx.auditar(
        "editar", "empresa", ctx.empresa.id,
        reserva_anterior=ctx.empresa.reserva_porcentaje, reserva=porcentaje,
    )  # fmt: skip
    ctx.empresa.reserva_porcentaje = porcentaje
    ctx.db.commit()


def mover_reserva(ctx: s.Contexto, *, usar: bool, valor: Decimal, motivo: str) -> None:
    ctx.exigir("administrar")
    if valor <= 0:
        raise s.ErrorNegocio("El valor debe ser mayor que cero")
    motivo = s._texto(motivo, "el motivo", 300)
    # Dos usos a la vez no deben gastar la misma reserva.
    ctx.db.scalar(select(Empresa.id).where(Empresa.id == ctx.empresa.id).with_for_update())
    if usar and valor > (saldo := saldo_reserva(ctx)):
        raise s.ErrorNegocio(f"La reserva solo tiene {s.pesos(saldo)}")
    movimiento = MovimientoReserva(
        empresa_id=ctx.empresa.id,
        valor=-valor if usar else valor,
        motivo=motivo,
        creado_por=ctx.usuario.id,
    )
    ctx.db.add(movimiento)
    ctx.db.flush()
    ctx.auditar(
        "usar_reserva" if usar else "aumentar_reserva", "reserva", movimiento.id,
        valor=valor, motivo=motivo,
    )  # fmt: skip
    ctx.db.commit()
