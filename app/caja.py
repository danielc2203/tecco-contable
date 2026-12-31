"""Entradas, salidas y traslados de dinero que no nacen de una factura ni de una cuenta de cobro."""

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import selectinload

from app import servicios as s
from app.models import (
    Concepto,
    MovimientoBanco,
    MovimientoCaja,
    Tercero,
    TipoCaja,
    TipoConcepto,
)


def _banco(ctx: s.Contexto, id_: int | None) -> Concepto:
    banco = ctx.obtener(Concepto, id_ or 0)
    if banco.tipo != TipoConcepto.BANCO or not banco.activo:
        raise s.ErrorNegocio("Escoge la cuenta de banco o caja")
    return banco


def registrar(
    ctx: s.Contexto,
    *,
    ficha: uuid.UUID,
    tipo: TipoCaja,
    fecha: date,
    banco_id: int,
    valor: Decimal,
    descripcion: str,
    cuenta: str = "",
    destino_id: int | None = None,
    tercero_id: int | None = None,
    referencia: str = "",
    contrapartidas: list[tuple[str, Decimal, int | None]] | None = None,
    confirmar: bool = True,
) -> MovimientoCaja:
    """Con confirmar en falso, quien llama guarda todo junto y luego contabiliza."""
    ctx.exigir("pagar")
    previo = ctx.db.scalar(ctx.listar(MovimientoCaja, MovimientoCaja.ficha == ficha))
    if previo:
        return previo
    banco = _banco(ctx, banco_id)
    if valor <= 0:
        raise s.ErrorNegocio("El valor debe ser mayor que cero")
    if fecha > s.hoy():
        raise s.ErrorNegocio("La fecha no puede ser futura")
    if tipo == TipoCaja.TRASLADO:
        if _banco(ctx, destino_id).id == banco.id:
            raise s.ErrorNegocio("El traslado debe ir a otra cuenta")
        lista = []
    else:
        destino_id = None
        lista = contrapartidas or [(cuenta, valor, tercero_id)]
        for codigo in {codigo for codigo, _, _ in lista}:
            if not codigo.strip():
                raise s.ErrorNegocio("Escribe la cuenta contable que explica el movimiento")
            s.validar_cuenta(ctx, codigo)
        for quien in {quien for _, _, quien in lista if quien}:
            ctx.obtener(Tercero, quien)
        if sum((parte for _, parte, _ in lista), Decimal(0)) != valor:
            raise s.ErrorNegocio("Las contrapartidas no suman el valor del movimiento")
    if tercero_id:
        ctx.obtener(Tercero, tercero_id)
    movimiento = MovimientoCaja(
        empresa_id=ctx.empresa.id, ficha=ficha, tipo=tipo, fecha=fecha, banco_id=banco.id,
        destino_id=destino_id, tercero_id=tercero_id, valor=valor,
        contrapartidas=[
            {"cuenta": c.strip(), "valor": str(v), "tercero_id": t} for c, v, t in lista
        ],
        descripcion=s._texto(descripcion, "la descripción", 300),
        referencia=s._texto(referencia, "la referencia", 80, obligatorio=False),
        creado_por=ctx.usuario.id,
    )  # fmt: skip
    ctx.db.add(movimiento)
    ctx.db.flush()
    ctx.auditar(
        "registrar", "caja", movimiento.id, tipo=tipo.value, valor=valor,
        banco=banco.nombre, descripcion=movimiento.descripcion,
    )  # fmt: skip
    if confirmar:
        ctx.db.commit()
        s.contabilizar(ctx)
    return movimiento


def reversar(ctx: s.Contexto, id_: int, motivo: str, *, confirmar: bool = True) -> MovimientoCaja:
    if confirmar:
        ctx.exigir("administrar")
    original = ctx.obtener(MovimientoCaja, id_, bloquear=True)
    if original.reversa_de is not None:
        raise s.ErrorNegocio("Un reverso no se puede reversar. Registra el movimiento de nuevo")
    if ctx.db.scalar(ctx.listar(MovimientoCaja, MovimientoCaja.reversa_de == original.id)):
        raise s.ErrorNegocio("Este movimiento ya fue reversado")
    motivo = s._texto(motivo, "el motivo", 200)
    reverso = MovimientoCaja(
        empresa_id=ctx.empresa.id, ficha=uuid.uuid4(), tipo=original.tipo, fecha=s.hoy(),
        banco_id=original.banco_id, destino_id=original.destino_id,
        tercero_id=original.tercero_id, valor=-original.valor,
        contrapartidas=original.contrapartidas, descripcion=f"Reverso: {motivo}",
        referencia=original.referencia, reversa_de=original.id, creado_por=ctx.usuario.id,
    )  # fmt: skip
    ctx.db.add(reverso)
    ctx.db.flush()
    for m in ctx.db.scalars(ctx.listar(MovimientoBanco, MovimientoBanco.caja_id == original.id)):
        m.caja_id = None
    ctx.auditar("reversar", "caja", original.id, valor=original.valor, motivo=motivo)
    if confirmar:
        ctx.db.commit()
        s.contabilizar(ctx)
    return reverso


def efecto(m: MovimientoCaja, banco_id: int) -> Decimal:
    """Cuánto suma o resta ese movimiento en una cuenta de banco o caja."""
    if m.destino_id == banco_id:
        return m.valor
    if m.banco_id != banco_id:
        return Decimal(0)
    return m.valor if m.tipo == TipoCaja.ENTRADA else -m.valor


def listar(ctx: s.Contexto, *filtros) -> list[MovimientoCaja]:
    return list(
        ctx.db.scalars(
            ctx.listar(MovimientoCaja, *filtros)
            .options(
                selectinload(MovimientoCaja.banco), selectinload(MovimientoCaja.destino),
                selectinload(MovimientoCaja.tercero),
            )
            .order_by(MovimientoCaja.fecha.desc(), MovimientoCaja.id.desc())
        )
    )  # fmt: skip
