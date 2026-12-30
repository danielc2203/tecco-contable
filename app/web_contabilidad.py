"""Rutas de contabilidad: comprobantes, libros, estados, cierres y movimientos de caja."""

import uuid
from datetime import date, timedelta
from itertools import zip_longest
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app import banco, caja, contabilidad, plan
from app import servicios as s
from app.dinero import leer_valor
from app.models import Asiento, MovimientoBanco, MovimientoCaja, Partida, TipoAsiento, TipoCaja
from app.web import CSRF, Ctx, _entero, _fecha, _uuid, ir, pagina
from app.web_automatizacion import _intentar, _terceros

router = APIRouter()
RENGLONES = 12


def _periodo(desde: str, hasta: str) -> tuple[date, date, str | None]:
    dia = s.hoy()
    try:
        inicio = date.fromisoformat(desde) if desde else dia.replace(day=1)
        fin = date.fromisoformat(hasta) if hasta else dia
        if inicio > fin:
            raise ValueError
        return inicio, fin, None
    except ValueError:
        return dia.replace(day=1), dia, "Revisa las fechas del periodo"


# ---------- Inicio, ajustes y cierres ----------


def _inicio(request, ctx, error=None):
    ctx.exigir("libros")
    dia = s.hoy()
    return pagina(
        request, "contabilidad.html", ctx, estado=422 if error else 200, error=error,
        hay_plan=bool(plan.movimiento(ctx)),
        pendientes=contabilidad.contabilizar(ctx, guardar=False),
        bancos=contabilidad.pares_de_banco(ctx),
        fin_mes=dia.replace(day=1) - timedelta(days=1),
        ano=dia.year - 1,
        papeles=contabilidad.PAPELES,
        definidos=contabilidad.papeles(ctx),
        propuestas=contabilidad.propuestas(ctx),
        cuentas=plan.movimiento(ctx),
    )  # fmt: skip


@router.get("/contabilidad")
def ver_contabilidad(request: Request, ctx: Ctx):
    return _inicio(request, ctx)


@router.post("/contabilidad/contabilizar", dependencies=[CSRF])
def contabilizar(request: Request, ctx: Ctx):
    ctx.exigir("contabilizar")
    quedan = len(contabilidad.contabilizar(ctx))
    return ir(
        request, "/contabilidad",
        f"Quedan {quedan} registros por resolver" if quedan else "Todo está contabilizado",
    )  # fmt: skip


@router.post("/contabilidad/ajustes", dependencies=[CSRF])
def guardar_ajustes(
    request: Request,
    ctx: Ctx,
    papel: Annotated[list[str] | None, Form()] = None,
    cuenta: Annotated[list[str] | None, Form()] = None,
):
    ctx.exigir("parametrizar")

    def hacer():
        valores = dict(zip(papel or [], cuenta or [], strict=False))
        contabilidad.guardar_papeles(ctx, valores)

    return _intentar(request, ctx, hacer, "/contabilidad", "Cuentas guardadas", _inicio)


@router.post("/contabilidad/cerrar", dependencies=[CSRF])
def cerrar_periodo(request: Request, ctx: Ctx, fecha: Annotated[str, Form()] = ""):
    return _intentar(
        request, ctx,
        lambda: contabilidad.cerrar_periodo(ctx, _fecha(fecha, "la fecha del cierre")),
        "/contabilidad", "Periodo cerrado", _inicio,
    )  # fmt: skip


@router.post("/contabilidad/reabrir", dependencies=[CSRF])
def reabrir_periodo(
    request: Request,
    ctx: Ctx,
    fecha: Annotated[str, Form()] = "",
    motivo: Annotated[str, Form()] = "",
):
    ctx.exigir("administrar")
    return _intentar(
        request, ctx,
        lambda: contabilidad.reabrir_periodo(ctx, _fecha(fecha, "la fecha"), motivo),
        "/contabilidad", "Periodo reabierto", _inicio,
    )  # fmt: skip


@router.post("/contabilidad/cerrar-ano", dependencies=[CSRF])
def cerrar_ano(request: Request, ctx: Ctx, ano: Annotated[str, Form()] = ""):
    return _intentar(
        request, ctx, lambda: contabilidad.cerrar_ano(ctx, _entero(ano, "Escribe el año")) and None,
        "/contabilidad", "Año cerrado", _inicio,
    )  # fmt: skip


# ---------- Comprobantes ----------


@router.get("/contabilidad/diario")
def ver_diario(request: Request, ctx: Ctx, desde: str = "", hasta: str = ""):
    ctx.exigir("libros")
    inicio, fin, error = _periodo(desde, hasta)
    lista = contabilidad.diario(ctx, inicio, fin)
    return pagina(
        request, "diario.html", ctx, estado=422 if error else 200, error=error, desde=inicio,
        hasta=fin, lista=lista, tipos=contabilidad.NOMBRES_TIPO,
        nombres=contabilidad._nombres(ctx),
        total=sum((p.debito for a in lista for p in a.partidas), s.Decimal(0)),
    )  # fmt: skip


def _comprobante(request, ctx, error=None, v=None, renglones=()):
    ctx.exigir("contabilizar")
    vacio = {"cuenta": "", "tercero": "", "detalle": "", "debito": "", "credito": ""}
    return pagina(
        request, "comprobante_form.html", ctx, estado=422 if error else 200, error=error,
        cuentas=plan.movimiento(ctx), terceros=_terceros(ctx),
        v=v or {"ficha": uuid.uuid4(), "fecha": s.hoy()},
        renglones=[*renglones, *[vacio] * (RENGLONES - len(renglones))],
    )  # fmt: skip


@router.get("/contabilidad/comprobantes/nuevo")
def nuevo_comprobante(request: Request, ctx: Ctx):
    return _comprobante(request, ctx)


@router.post("/contabilidad/comprobantes", dependencies=[CSRF])
def guardar_comprobante(
    request: Request,
    ctx: Ctx,
    ficha: Annotated[str, Form()] = "",
    fecha: Annotated[str, Form()] = "",
    descripcion: Annotated[str, Form()] = "",
    cuenta: Annotated[list[str] | None, Form()] = None,
    tercero: Annotated[list[str] | None, Form()] = None,
    detalle: Annotated[list[str] | None, Form()] = None,
    debito: Annotated[list[str] | None, Form()] = None,
    credito: Annotated[list[str] | None, Form()] = None,
):
    ctx.exigir("contabilizar")
    filas = [
        dict(zip(("cuenta", "tercero", "detalle", "debito", "credito"), x, strict=True))
        for x in zip_longest(
            cuenta or [], tercero or [], detalle or [], debito or [], credito or [], fillvalue=""
        )
    ]
    filas = [f for f in filas if f["cuenta"] or f["debito"] or f["credito"]][:200]
    try:
        asiento = contabilidad.registrar_manual(
            ctx, ficha=_uuid(ficha), fecha=_fecha(fecha, "la fecha"), descripcion=descripcion,
            renglones=[
                contabilidad.Renglon(
                    f["cuenta"].strip(),
                    _entero(f["tercero"], "Tercero no válido") if f["tercero"] else None,
                    leer_valor(f["debito"] or "0"), leer_valor(f["credito"] or "0"), f["detalle"],
                )
                for f in filas
            ],
        )  # fmt: skip
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        v = {"ficha": ficha, "fecha": fecha, "descripcion": descripcion}
        return _comprobante(request, ctx, str(e), v, filas)
    return ir(request, f"/contabilidad/comprobantes/{asiento.id}", "Comprobante guardado")


def _ver_comprobante(request, ctx, id_, error=None):
    ctx.exigir("libros")
    ctx.obtener(Asiento, id_)
    a = ctx.db.scalar(
        ctx.listar(Asiento, Asiento.id == id_).options(
            selectinload(Asiento.partidas).selectinload(Partida.tercero)
        )
    )
    reverso = ctx.db.scalar(
        ctx.listar(Asiento, Asiento.tipo == TipoAsiento.REVERSO, Asiento.origen_id == a.id)
    )
    enlace = {
        TipoAsiento.DOCUMENTO: f"/documentos/{a.origen_id}",
        TipoAsiento.ANULACION: f"/documentos/{a.origen_id}",
        TipoAsiento.NOMINA: f"/nomina/{a.origen_id}",
        TipoAsiento.ANULACION_NOMINA: f"/nomina/{a.origen_id}",
        TipoAsiento.CAJA: "/movimientos",
        TipoAsiento.REVERSO: f"/contabilidad/comprobantes/{a.origen_id}",
    }.get(a.tipo)
    return pagina(
        request, "comprobante.html", ctx, estado=422 if error else 200, error=error, a=a,
        reverso=reverso, enlace=enlace, tipos=contabilidad.NOMBRES_TIPO,
        nombres=contabilidad._nombres(ctx),
    )  # fmt: skip


@router.get("/contabilidad/comprobantes/{id_}")
def ver_comprobante(request: Request, ctx: Ctx, id_: int):
    return _ver_comprobante(request, ctx, id_)


@router.post("/contabilidad/comprobantes/{id_}/reversar", dependencies=[CSRF])
def reversar_comprobante(request: Request, ctx: Ctx, id_: int, motivo: Annotated[str, Form()] = ""):
    ctx.exigir("contabilizar")
    ctx.obtener(Asiento, id_)
    return _intentar(
        request, ctx, lambda: contabilidad.reversar(ctx, id_, motivo) and None,
        f"/contabilidad/comprobantes/{id_}", "Comprobante reversado",
        lambda r, c, error: _ver_comprobante(r, c, id_, error),
    )  # fmt: skip


# ---------- Libros y estados financieros ----------


@router.get("/contabilidad/auxiliar")
def ver_auxiliar(
    request: Request, ctx: Ctx, cuenta: str = "", desde: str = "", hasta: str = "",
    tercero: str = "",
):  # fmt: skip
    ctx.exigir("libros")
    inicio, fin, error = _periodo(desde, hasta)
    if cuenta and not cuenta.isascii() or cuenta and not cuenta.isdigit():
        cuenta, error = "", "Escribe el código de la cuenta"
    quien = _entero(tercero, "Tercero no válido") if tercero else None
    inicial, filas = (
        contabilidad.auxiliar(ctx, cuenta, inicio, fin, quien) if cuenta else (s.Decimal(0), [])
    )
    return pagina(
        request, "auxiliar.html", ctx, estado=422 if error else 200, error=error, cuenta=cuenta,
        desde=inicio, hasta=fin, tercero=tercero, inicial=inicial, filas=filas,
        cuentas=plan.listar(ctx), terceros=_terceros(ctx), nombres=contabilidad._nombres(ctx),
    )  # fmt: skip


@router.get("/contabilidad/balance")
def ver_balance(request: Request, ctx: Ctx, desde: str = "", hasta: str = "", nivel: str = "10"):
    ctx.exigir("libros")
    inicio, fin, error = _periodo(desde, hasta)
    if nivel not in ("2", "4", "6", "10"):
        nivel = "10"
    filas = contabilidad.balance_de_prueba(ctx, inicio, fin, int(nivel))
    clases = [x for x in filas if len(x.cuenta) == 1]
    return pagina(
        request, "balance.html", ctx, estado=422 if error else 200, error=error, desde=inicio,
        hasta=fin, nivel=nivel, filas=filas,
        debitos=sum((x.debitos for x in clases), s.Decimal(0)),
        creditos=sum((x.creditos for x in clases), s.Decimal(0)),
        diferencia=sum((x.final for x in clases), s.Decimal(0)),
    )  # fmt: skip


@router.get("/contabilidad/estados")
def ver_estados(request: Request, ctx: Ctx, desde: str = "", hasta: str = ""):
    ctx.exigir("libros")
    inicio, fin, error = _periodo(desde or s.hoy().replace(month=1, day=1).isoformat(), hasta)
    return pagina(
        request, "estados.html", ctx, estado=422 if error else 200, error=error, desde=inicio,
        hasta=fin, r=contabilidad.estado_de_resultados(ctx, inicio, fin),
        f=contabilidad.situacion_financiera(ctx, fin),
    )  # fmt: skip


@router.get("/contabilidad/excel")
def descargar_libros(ctx: Ctx, desde: str = "", hasta: str = ""):
    ctx.exigir("libros")
    inicio, fin, error = _periodo(desde, hasta)
    if error:
        raise s.ErrorNegocio(error)
    contenido = contabilidad.libros_excel(ctx, inicio, fin)
    ctx.auditar("exportar", "libros", ctx.empresa.id, desde=inicio, hasta=fin)
    ctx.db.commit()
    return Response(
        contenido,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="libros-{inicio}-a-{fin}.xlsx"'},
    )


# ---------- Entradas y salidas ----------


def _movimientos(request, ctx, error=None, v=None, desde="", hasta=""):
    inicio, fin, aviso = _periodo(desde, hasta)
    lista = caja.listar(ctx, MovimientoCaja.fecha.between(inicio, fin))
    todos = select(MovimientoCaja.reversa_de).where(
        MovimientoCaja.empresa_id == ctx.empresa.id, MovimientoCaja.reversa_de.is_not(None)
    )
    return pagina(
        request, "movimientos.html", ctx, estado=422 if error or aviso else 200,
        error=error or aviso, lista=lista, reversados=set(ctx.db.scalars(todos)),
        en_extracto=set(
            ctx.db.scalars(
                select(MovimientoBanco.caja_id).where(
                    MovimientoBanco.empresa_id == ctx.empresa.id,
                    MovimientoBanco.caja_id.is_not(None),
                )
            )
        ),
        bancos=[x.banco for x in banco.saldos(ctx) if x.banco.activo], desde=inicio, hasta=fin,
        cuentas=plan.movimiento(ctx), terceros=_terceros(ctx),
        v=v or {"ficha": uuid.uuid4(), "fecha": s.hoy()},
    )  # fmt: skip


@router.get("/movimientos")
def ver_movimientos(request: Request, ctx: Ctx, desde: str = "", hasta: str = ""):
    return _movimientos(request, ctx, desde=desde, hasta=hasta)


@router.post("/movimientos", dependencies=[CSRF])
def guardar_movimiento(
    request: Request,
    ctx: Ctx,
    ficha: Annotated[str, Form()] = "",
    tipo: Annotated[str, Form()] = "",
    fecha: Annotated[str, Form()] = "",
    banco_id: Annotated[str, Form()] = "",
    destino_id: Annotated[str, Form()] = "",
    valor: Annotated[str, Form()] = "",
    cuenta: Annotated[str, Form()] = "",
    tercero_id: Annotated[str, Form()] = "",
    descripcion: Annotated[str, Form()] = "",
    referencia: Annotated[str, Form()] = "",
):
    ctx.exigir("pagar")

    def hacer():
        if tipo not in list(TipoCaja):
            raise s.ErrorNegocio("Escoge si entra, sale o se traslada")
        caja.registrar(
            ctx, ficha=_uuid(ficha), tipo=TipoCaja(tipo), fecha=_fecha(fecha, "la fecha"),
            banco_id=_entero(banco_id, "Escoge la cuenta de banco o caja"),
            destino_id=_entero(destino_id, "Destino no válido") if destino_id else None,
            tercero_id=_entero(tercero_id, "Tercero no válido") if tercero_id else None,
            valor=leer_valor(valor), cuenta=cuenta, descripcion=descripcion, referencia=referencia,
        )  # fmt: skip

    def ver(request, ctx, error):
        v = dict(
            ficha=ficha, tipo=tipo, fecha=fecha, banco_id=banco_id, destino_id=destino_id,
            valor=valor, cuenta=cuenta, tercero_id=tercero_id, descripcion=descripcion,
            referencia=referencia,
        )  # fmt: skip
        return _movimientos(request, ctx, error, v)

    return _intentar(request, ctx, hacer, "/movimientos", "Movimiento registrado", ver)


@router.post("/movimientos/{id_}/reversar", dependencies=[CSRF])
def reversar_movimiento(request: Request, ctx: Ctx, id_: int, motivo: Annotated[str, Form()] = ""):
    ctx.exigir("administrar")
    return _intentar(
        request, ctx, lambda: caja.reversar(ctx, id_, motivo) and None, "/movimientos",
        "Movimiento reversado", _movimientos,
    )  # fmt: skip
