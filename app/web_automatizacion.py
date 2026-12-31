"""Rutas de facturas electrónicas, plan de cuentas, banco, contratos, programados e informes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import or_
from sqlalchemy.orm import selectinload, undefer

from app import banco, contratos, facturas, informes, plan, programados
from app import servicios as s
from app.config import config
from app.dinero import leer_porcentaje, leer_valor
from app.models import (
    Clase,
    Concepto,
    Contrato,
    Cuenta,
    Extracto,
    FacturaElectronica,
    MovimientoBanco,
    Obligacion,
    Programado,
    Tercero,
    TipoConcepto,
    TipoDocumento,
)
from app.web import CSRF, Ctx, _entero, _fecha, _uuid, ir, pagina

router = APIRouter()
MAXIMO_ARCHIVOS = 20


def _leer(archivo: UploadFile) -> bytes:
    limite = config().tamano_maximo_soporte
    contenido = archivo.file.read(limite + 1)
    if len(contenido) > limite:
        raise s.ErrorNegocio(f"{archivo.filename} supera {limite // 1024 // 1024} MB")
    return contenido


def _intentar(request: Request, ctx: s.Contexto, hacer, volver: str, aviso: str, ver):
    """Ejecuta y redirige. Si la regla no lo permite, repite la página con el error."""
    try:
        resultado = hacer()
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        return ver(request, ctx, error=str(e))
    return ir(request, volver, aviso or resultado)


def _terceros(ctx: s.Contexto):
    return ctx.db.scalars(ctx.listar(Tercero).order_by(Tercero.nombre)).all()


def _conceptos(ctx: s.Contexto, tipo: TipoConcepto):
    return ctx.db.scalars(
        ctx.listar(Concepto, Concepto.tipo == tipo, Concepto.activo).order_by(Concepto.nombre)
    ).all()


# ---------- Facturas electrónicas ----------


def _facturas(request, ctx, error=None, resultados=()):
    lista = facturas.listar(ctx)
    return pagina(
        request, "facturas.html", ctx, estado=422 if error else 200, error=error,
        resultados=resultados,
        pendientes=[f for f in lista if f.situacion == "pendiente"],
        cerradas=[f for f in lista if f.situacion != "pendiente"][:100],
    )  # fmt: skip


@router.get("/facturas")
def ver_facturas(request: Request, ctx: Ctx):
    return _facturas(request, ctx)


@router.post("/facturas", dependencies=[CSRF])
def subir_facturas(request: Request, ctx: Ctx, archivos: Annotated[list[UploadFile], File()]):
    ctx.exigir("registrar")
    if len(archivos) > MAXIMO_ARCHIVOS:
        return _facturas(request, ctx, f"Sube máximo {MAXIMO_ARCHIVOS} archivos a la vez")
    resultados = []
    for archivo in archivos:
        try:
            resultados += facturas.importar(ctx, archivo.filename or "archivo", _leer(archivo))
        except s.ErrorNegocio as e:
            resultados.append(facturas.Resultado(archivo.filename or "", str(e), bien=False))
    return _facturas(request, ctx, resultados=resultados)


@router.post("/facturas/{id_}/descartar", dependencies=[CSRF])
def descartar_factura(
    request: Request, ctx: Ctx, id_: int, descartada: Annotated[bool, Form()] = False
):
    return _intentar(
        request, ctx, lambda: facturas.descartar(ctx, id_, descartada), "/facturas",
        "Factura descartada" if descartada else "Factura de nuevo en la bandeja", _facturas,
    )  # fmt: skip


@router.get("/facturas/{id_}/{formato}")
def descargar_factura(ctx: Ctx, id_: int, formato: str):
    if formato not in ("xml", "pdf"):
        raise s.NoExiste
    columna = getattr(FacturaElectronica, formato)
    factura = ctx.db.scalar(
        ctx.listar(FacturaElectronica, FacturaElectronica.id == id_).options(undefer(columna))
    )
    contenido = factura and getattr(factura, formato)
    if not contenido:
        raise s.NoExiste
    # Siempre como descarga: un XML abierto en el navegador podría traer estilos ajenos.
    return Response(
        contenido,
        media_type=f"application/{formato}",
        headers={"Content-Disposition": f'attachment; filename="factura-{factura.id}.{formato}"'},
    )


# ---------- Plan de cuentas ----------


def _cuentas(request, ctx, error=None, q="", editando=None, v=None):
    todas = plan.listar(ctx)
    return pagina(
        request, "cuentas.html", ctx, estado=422 if error else 200, error=error,
        clases=plan.arbol(todas),
        halladas=plan.buscar(todas, q) if q.strip() else None,
        total=len(todas), niveles=plan.NOMBRES,
        sin_auxiliar=len(plan.sin_auxiliar(todas)),
        usables={c.codigo for c in plan.movimiento(ctx)},
        q=q, editando=editando, v=v or editando or {},
    )  # fmt: skip


@router.get("/cuentas")
def ver_cuentas(request: Request, ctx: Ctx, q: str = "", editar: int | None = None):
    return _cuentas(request, ctx, q=q, editando=ctx.obtener(Cuenta, editar) if editar else None)


@router.post("/cuentas", dependencies=[CSRF])
def guardar_cuenta(
    request: Request,
    ctx: Ctx,
    id_: Annotated[str, Form(alias="id")] = "",
    codigo: Annotated[str, Form()] = "",
    nombre: Annotated[str, Form()] = "",
    activa: Annotated[bool, Form()] = False,
):
    ctx.exigir("parametrizar")
    editando = ctx.obtener(Cuenta, _entero(id_, "Cuenta no válida")) if id_ else None

    def hacer():
        if editando:
            plan.editar(ctx, editando.id, nombre, activa)
            return "Cuenta guardada"
        return plan.agregar(ctx, codigo, nombre)

    def ver(request, ctx, error):
        v = dict(codigo=codigo, nombre=nombre, activa=activa)
        return _cuentas(request, ctx, error, editando=editando, v=v)

    return _intentar(request, ctx, hacer, "/cuentas", "", ver)


@router.post("/cuentas/importar", dependencies=[CSRF])
def importar_cuentas(
    request: Request,
    ctx: Ctx,
    archivo: Annotated[UploadFile, File()],
    es_modelo: Annotated[bool, Form()] = False,
):
    return _intentar(
        request, ctx, lambda: plan.importar(ctx, _leer(archivo), es_modelo=es_modelo),
        "/cuentas", "", _cuentas,
    )  # fmt: skip


@router.post("/cuentas/auxiliares", dependencies=[CSRF])
def crear_auxiliares(request: Request, ctx: Ctx):
    return _intentar(request, ctx, lambda: plan.crear_auxiliares(ctx), "/cuentas", "", _cuentas)


@router.get("/cuentas/excel")
def descargar_cuentas(ctx: Ctx):
    ctx.exigir("libros")
    return Response(
        plan.excel(ctx),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="plan-de-cuentas.xlsx"'},
    )


@router.post("/cuentas/basico", dependencies=[CSRF])
def cargar_plan_basico(request: Request, ctx: Ctx):
    return _intentar(request, ctx, lambda: plan.cargar_basico(ctx), "/cuentas", "", _cuentas)


# ---------- Banco ----------


def _banco(request, ctx, error=None):
    saldos = banco.saldos(ctx)
    return pagina(
        request, "banco.html", ctx, estado=422 if error else 200, error=error,
        saldos=saldos,
        bancos=[x.banco for x in saldos if x.banco.activo],
        propuestas=banco.propuestas(ctx),
        ficha=uuid.uuid4,
        cuentas=plan.movimiento(ctx),
        cerrados=ctx.db.scalars(
            ctx.listar(
                MovimientoBanco,
                or_(
                    MovimientoBanco.pago_id.is_not(None),
                    MovimientoBanco.caja_id.is_not(None),
                    MovimientoBanco.motivo != "",
                ),
            )
            .options(
                selectinload(MovimientoBanco.pago), selectinload(MovimientoBanco.banco),
                selectinload(MovimientoBanco.caja),
            )
            .order_by(MovimientoBanco.fecha.desc(), MovimientoBanco.id.desc())
            .limit(100)
        ).all(),
        extractos=ctx.db.scalars(
            ctx.listar(Extracto)
            .options(selectinload(Extracto.banco), selectinload(Extracto.movimientos))
            .order_by(Extracto.id.desc())
            .limit(12)
        ).all(),
    )  # fmt: skip


@router.get("/banco")
def ver_banco(request: Request, ctx: Ctx):
    return _banco(request, ctx)


@router.post("/banco/extractos", dependencies=[CSRF])
def cargar_extracto(
    request: Request,
    ctx: Ctx,
    archivo: Annotated[UploadFile, File()],
    banco_id: Annotated[str, Form()] = "",
):
    def hacer():
        elegido = _entero(banco_id, "Escoge la cuenta de banco")
        return banco.importar(ctx, elegido, archivo.filename or "", _leer(archivo))

    return _intentar(request, ctx, hacer, "/banco", "", _banco)


@router.post("/banco/extractos/{id_}/borrar", dependencies=[CSRF])
def borrar_extracto(request: Request, ctx: Ctx, id_: int):
    return _intentar(
        request, ctx, lambda: banco.borrar_extracto(ctx, id_), "/banco", "Extracto borrado", _banco
    )


@router.post("/banco/movimientos/{id_}/unir", dependencies=[CSRF])
def unir_movimiento(request: Request, ctx: Ctx, id_: int, pago_id: Annotated[str, Form()] = ""):
    return _intentar(
        request, ctx, lambda: banco.unir(ctx, id_, _entero(pago_id, "Escoge el pago")),
        "/banco", "Movimiento conciliado", _banco,
    )  # fmt: skip


@router.post("/banco/movimientos/{id_}/unir-caja", dependencies=[CSRF])
def unir_a_caja(request: Request, ctx: Ctx, id_: int, caja_id: Annotated[str, Form()] = ""):
    return _intentar(
        request, ctx,
        lambda: banco.unir_caja(ctx, id_, _entero(caja_id, "Escoge la entrada o salida")),
        "/banco", "Movimiento conciliado", _banco,
    )  # fmt: skip


@router.post("/banco/movimientos/{id_}/pagar", dependencies=[CSRF])
def pagar_con_movimiento(
    request: Request,
    ctx: Ctx,
    id_: int,
    ficha: Annotated[str, Form()] = "",
    documento_id: Annotated[str, Form()] = "",
):
    return _intentar(
        request, ctx,
        lambda: banco.pagar(
            ctx, id_, _entero(documento_id, "Escoge el documento"), _uuid(ficha)
        ),
        "/banco", "Pago registrado y conciliado", _banco,
    )  # fmt: skip


@router.post("/banco/movimientos/{id_}/explicar", dependencies=[CSRF])
def explicar_movimiento(
    request: Request,
    ctx: Ctx,
    id_: int,
    motivo: Annotated[str, Form()] = "",
    cuenta: Annotated[str, Form()] = "",
):
    return _intentar(
        request, ctx, lambda: banco.explicar(ctx, id_, motivo, cuenta), "/banco",
        "Movimiento cerrado", _banco,
    )  # fmt: skip


@router.post("/banco/movimientos/{id_}/deshacer", dependencies=[CSRF])
def deshacer_conciliacion(request: Request, ctx: Ctx, id_: int):
    return _intentar(
        request, ctx, lambda: banco.deshacer(ctx, id_), "/banco",
        "El movimiento quedó pendiente otra vez. El pago registrado sigue igual", _banco,
    )  # fmt: skip


# ---------- Contratos y reserva ----------


def _contratos(request, ctx, error=None, editando=None, v=None):
    return pagina(
        request, "contratos.html", ctx, estado=422 if error else 200, error=error,
        lista=contratos.balances(ctx),
        saldo=contratos.saldo_reserva(ctx),
        movimientos=contratos.movimientos_reserva(ctx),
        terceros=_terceros(ctx),
        editando=editando,
        v=v or {},
    )  # fmt: skip


@router.get("/contratos")
def ver_contratos(request: Request, ctx: Ctx, editar: int | None = None):
    c = ctx.obtener(Contrato, editar) if editar else None
    v = c and {
        "tercero_id": str(c.tercero_id), "numero": c.numero, "objeto": c.objeto,
        "valor": s.pesos(c.valor).lstrip("$"), "inicio": c.inicio, "fin": c.fin,
        "reserva": _tasa(c.reserva_porcentaje), "activo": c.activo,
    }  # fmt: skip
    return _contratos(request, ctx, editando=c, v=v)


def _tasa(valor) -> str:
    return "" if valor is None else f"{valor.normalize():f}".replace(".", ",")


def _leer_reserva(texto: str):
    """Vacío es «sin definir» y cero es «no apartar»."""
    if not texto.strip():
        return None
    return s.Decimal(0) if texto.strip() in ("0", "0%") else leer_porcentaje(texto)


@router.get("/contratos/{id_}")
def ver_contrato(request: Request, ctx: Ctx, id_: int):
    ctx.obtener(Contrato, id_)
    return pagina(request, "contrato.html", ctx, b=contratos.balances(ctx, Contrato.id == id_)[0])


@router.post("/contratos", dependencies=[CSRF])
def guardar_contrato(
    request: Request,
    ctx: Ctx,
    id_: Annotated[str, Form(alias="id")] = "",
    tercero_id: Annotated[str, Form()] = "",
    numero: Annotated[str, Form()] = "",
    objeto: Annotated[str, Form()] = "",
    valor: Annotated[str, Form()] = "",
    inicio: Annotated[str, Form()] = "",
    fin: Annotated[str, Form()] = "",
    reserva: Annotated[str, Form()] = "",
    activo: Annotated[bool, Form()] = False,
):
    ctx.exigir("registrar")
    editando = ctx.obtener(Contrato, _entero(id_, "Contrato no válido")) if id_ else None

    def hacer():
        contratos.guardar(
            ctx,
            id_=editando.id if editando else None,
            tercero_id=_entero(tercero_id, "Escoge el cliente"),
            numero=numero,
            objeto=objeto,
            valor=leer_valor(valor),
            inicio=_fecha(inicio, "la fecha de inicio"),
            fin=_fecha(fin, "la fecha final"),
            reserva_porcentaje=_leer_reserva(reserva),
            activo=activo,
        )

    def ver(request, ctx, error):
        v = dict(
            tercero_id=tercero_id, numero=numero, objeto=objeto, valor=valor, inicio=inicio,
            fin=fin, reserva=reserva, activo=activo,
        )  # fmt: skip
        return _contratos(request, ctx, error, editando, v)

    return _intentar(request, ctx, hacer, "/contratos", "Contrato guardado", ver)


@router.post("/reserva/porcentaje", dependencies=[CSRF])
def definir_reserva(request: Request, ctx: Ctx, reserva: Annotated[str, Form()] = ""):
    return _intentar(
        request, ctx, lambda: contratos.definir_reserva(ctx, _leer_reserva(reserva)),
        "/contratos", "Reserva actualizada. Rige para los próximos cobros", _contratos,
    )  # fmt: skip


@router.post("/reserva/movimientos", dependencies=[CSRF])
def mover_reserva(
    request: Request,
    ctx: Ctx,
    accion: Annotated[str, Form()] = "",
    valor: Annotated[str, Form()] = "",
    motivo: Annotated[str, Form()] = "",
):
    def hacer():
        if accion not in ("usar", "aumentar"):
            raise s.ErrorNegocio("Escoge si vas a usar o a aumentar la reserva")
        contratos.mover_reserva(ctx, usar=accion == "usar", valor=leer_valor(valor), motivo=motivo)

    return _intentar(request, ctx, hacer, "/contratos", "Reserva actualizada", _contratos)


# ---------- Cuentas programadas ----------


def _programados(request, ctx, error=None, v=None):
    return pagina(
        request, "programados.html", ctx, estado=422 if error else 200, error=error,
        lista=ctx.db.scalars(
            ctx.listar(Programado)
            .options(selectinload(Programado.tercero), selectinload(Programado.concepto))
            .order_by(Programado.activo.desc(), Programado.dia)
        ).all(),
        terceros=_terceros(ctx),
        conceptos=_conceptos(ctx, TipoConcepto.GASTO),
        v=v or {"iva": "0", "plazo": "0"},
    )  # fmt: skip


@router.get("/programados")
def ver_programados(request: Request, ctx: Ctx):
    return _programados(request, ctx)


@router.post("/programados", dependencies=[CSRF])
def crear_programado(
    request: Request,
    ctx: Ctx,
    tipo: Annotated[str, Form()] = "",
    tercero_id: Annotated[str, Form()] = "",
    concepto_id: Annotated[str, Form()] = "",
    descripcion: Annotated[str, Form()] = "",
    subtotal: Annotated[str, Form()] = "",
    iva: Annotated[str, Form()] = "0",
    dia: Annotated[str, Form()] = "",
    plazo: Annotated[str, Form()] = "0",
    hasta: Annotated[str, Form()] = "",
):
    def hacer():
        if tipo not in list(TipoDocumento):
            raise s.ErrorNegocio("Escoge el tipo de documento")
        programados.crear(
            ctx,
            tipo=TipoDocumento(tipo),
            tercero_id=_entero(tercero_id, "Escoge quién cobra"),
            concepto_id=_entero(concepto_id, "Escoge el producto o servicio"),
            descripcion=descripcion,
            subtotal=leer_valor(subtotal),
            iva=leer_valor(iva or "0"),
            dia=_entero(dia, "Escribe el día del mes"),
            plazo=_entero(plazo or "0", "Escribe el plazo en días"),
            hasta=_fecha(hasta, "la fecha final") if hasta else None,
        )

    def ver(request, ctx, error):
        v = dict(
            tipo=tipo, tercero_id=tercero_id, concepto_id=concepto_id, descripcion=descripcion,
            subtotal=subtotal, iva=iva, dia=dia, plazo=plazo, hasta=hasta,
        )  # fmt: skip
        return _programados(request, ctx, error, v)

    return _intentar(request, ctx, hacer, "/programados", "Cuenta programada", ver)


@router.post("/programados/{id_}", dependencies=[CSRF])
def cambiar_programado(
    request: Request, ctx: Ctx, id_: int, activo: Annotated[bool, Form()] = False
):
    return _intentar(
        request, ctx, lambda: programados.cambiar(ctx, id_, activo), "/programados",
        "Cuenta reactivada" if activo else "Cuenta detenida", _programados,
    )  # fmt: skip


# ---------- Calendario ----------


def _calendario(request, ctx, error=None):
    return pagina(
        request, "calendario.html", ctx, estado=422 if error else 200, error=error,
        lista=ctx.db.scalars(
            ctx.listar(Obligacion).order_by(Obligacion.cumplida.is_not(None), Obligacion.vence)
        ).all(),
    )  # fmt: skip


@router.get("/calendario")
def ver_calendario(request: Request, ctx: Ctx):
    return _calendario(request, ctx)


@router.post("/calendario", dependencies=[CSRF])
def agregar_obligacion(
    request: Request,
    ctx: Ctx,
    nombre: Annotated[str, Form()] = "",
    vence: Annotated[str, Form()] = "",
):
    return _intentar(
        request, ctx,
        lambda: programados.agregar_obligacion(ctx, nombre, _fecha(vence, "la fecha")),
        "/calendario", "Fecha agregada", _calendario,
    )  # fmt: skip


@router.post("/calendario/{id_}", dependencies=[CSRF])
def cumplir_obligacion(
    request: Request, ctx: Ctx, id_: int, cumplida: Annotated[bool, Form()] = False
):
    return _intentar(
        request, ctx, lambda: programados.cumplir_obligacion(ctx, id_, cumplida), "/calendario",
        "Calendario actualizado", _calendario,
    )  # fmt: skip


@router.post("/calendario/{id_}/borrar", dependencies=[CSRF])
def borrar_obligacion(request: Request, ctx: Ctx, id_: int):
    return _intentar(
        request, ctx, lambda: programados.borrar_obligacion(ctx, id_), "/calendario",
        "Fecha borrada", _calendario,
    )  # fmt: skip


# ---------- Informes ----------


@router.get("/informes")
def ver_informes(request: Request, ctx: Ctx, desde: str = "", hasta: str = ""):
    dia, error = s.hoy(), None
    inicio, fin = dia.replace(month=1, day=1), dia
    try:
        if desde or hasta:
            inicio, fin = _fecha(desde, "la fecha inicial"), _fecha(hasta, "la fecha final")
        if fin < inicio:
            raise s.ErrorNegocio("La fecha final no puede ser anterior a la inicial")
    except s.ErrorNegocio as e:
        error, inicio, fin = str(e), dia.replace(month=1, day=1), dia
    return pagina(
        request, "informes.html", ctx, estado=422 if error else 200, error=error,
        desde=inicio, hasta=fin,
        r=informes.resultado(ctx, inicio, fin),
        flujo=informes.flujo(ctx),
        edades=informes.EDADES,
        carteras=[
            ("Nos deben", informes.cartera(ctx, Clase.POR_COBRAR)),
            ("Debemos", informes.cartera(ctx, Clase.POR_PAGAR)),
        ],
    )  # fmt: skip
