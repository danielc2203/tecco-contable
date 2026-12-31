"""Rutas para emitir facturas, documentos soporte y notas, y para sus ajustes."""

import uuid
from decimal import Decimal, InvalidOperation
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import selectinload

from app import contabilidad, emision, ubl
from app import servicios as s
from app.config import config
from app.dinero import leer_valor, pesos
from app.models import (
    Concepto,
    Contrato,
    Documento,
    Emitido,
    TarifaRetencion,
    TipoConcepto,
    TipoEmitido,
)
from app.web import CSRF, Ctx, _entero, _fecha, _uuid, ir, pagina, plantillas
from app.web_automatizacion import _conceptos, _intentar, _leer, _terceros

router = APIRouter()
RENGLONES = 8
NOMBRE = {
    "factura": "Factura", "soporte": "Documento soporte",
    "nota_credito": "Nota crédito", "nota_ajuste": "Nota de ajuste",
}  # fmt: skip
plantillas.env.filters["emitido"] = lambda t: NOMBRE[t.value]


@router.get("/emision")
def ver_emision(request: Request, ctx: Ctx):
    return pagina(
        request, "emision.html", ctx,
        lista=emision.listar(ctx), faltan=emision.pendientes(ctx), datos=emision.fiscales(ctx),
        sin_soporte=[
            d for d in s.resumen(ctx).sin_documento_soporte if d.estado.value == "aprobada"
        ],
        envio=config().dian_envio,
    )  # fmt: skip


# ---------- Ajustes ----------


def _ajustes(request, ctx, error=None, v=None, n=None):
    return pagina(
        request, "emision_ajustes.html", ctx, estado=422 if error else 200, error=error,
        datos=emision.fiscales(ctx), v=v or emision.fiscales(ctx) or {}, n=n or {},
        numeraciones=emision.numeraciones(ctx), tipos=NOMBRE, faltan=emision.pendientes(ctx),
        produccion=config().dian_produccion,
    )  # fmt: skip


@router.get("/emision/ajustes")
def ver_ajustes(request: Request, ctx: Ctx):
    return _ajustes(request, ctx)


@router.post("/emision/ajustes", dependencies=[CSRF])
def guardar_ajustes(
    request: Request,
    ctx: Ctx,
    direccion: Annotated[str, Form()] = "",
    municipio: Annotated[str, Form()] = "",
    codigo_postal: Annotated[str, Form()] = "",
    telefono: Annotated[str, Form()] = "",
    correo: Annotated[str, Form()] = "",
    responsabilidades: Annotated[list[str] | None, Form()] = None,
    responsable_iva: Annotated[bool, Form()] = False,
):
    campos = dict(
        direccion=direccion, municipio=municipio, codigo_postal=codigo_postal,
        telefono=telefono, correo=correo, responsable_iva=responsable_iva,
    )  # fmt: skip
    codigos = responsabilidades or []
    return _intentar(
        request, ctx,
        lambda: emision.guardar_fiscales(ctx, responsabilidades=codigos, **campos),
        "/emision/ajustes", "Datos fiscales guardados",
        lambda r, c, error: _ajustes(
            r, c, error, {**campos, "responsabilidades": ";".join(codigos)}
        ),
    )  # fmt: skip


@router.post("/emision/software", dependencies=[CSRF])
def guardar_software(
    request: Request,
    ctx: Ctx,
    software_id: Annotated[str, Form()] = "",
    pin: Annotated[str, Form()] = "",
    set_pruebas: Annotated[str, Form()] = "",
    ambiente: Annotated[str, Form()] = "",
):
    def hacer():
        emision.guardar_software(
            ctx, software_id=software_id, pin=pin, set_pruebas=set_pruebas, ambiente=ambiente
        )

    return _intentar(request, ctx, hacer, "/emision/ajustes", "Software guardado", _ajustes)


@router.post("/emision/certificado", dependencies=[CSRF])
def cargar_certificado(
    request: Request,
    ctx: Ctx,
    archivo: Annotated[UploadFile, File()],
    clave: Annotated[str, Form()] = "",
):
    return _intentar(
        request, ctx, lambda: emision.cargar_certificado(ctx, _leer(archivo), clave),
        "/emision/ajustes", "Certificado guardado y cifrado", _ajustes,
    )  # fmt: skip


@router.post("/emision/preparar-pruebas", dependencies=[CSRF])
def preparar_pruebas(request: Request, ctx: Ctx):
    return _intentar(
        request, ctx, lambda: emision.preparar_pruebas(ctx), "/emision",
        "Listo para ensayar con un certificado y una numeración de prueba", _ajustes,
    )  # fmt: skip


@router.post("/emision/numeraciones", dependencies=[CSRF])
def agregar_numeracion(
    request: Request,
    ctx: Ctx,
    tipo: Annotated[str, Form()] = "",
    prefijo: Annotated[str, Form()] = "",
    autorizacion: Annotated[str, Form()] = "",
    primero: Annotated[str, Form()] = "",
    ultimo: Annotated[str, Form()] = "",
    inicio: Annotated[str, Form()] = "",
    fin: Annotated[str, Form()] = "",
    clave_tecnica: Annotated[str, Form()] = "",
):
    def numero(texto: str) -> int:
        if not texto.isascii() or not texto.isdigit() or len(texto) > 12:
            raise s.ErrorNegocio("Revisa el rango de números")
        return int(texto)

    def hacer():
        emision.agregar_numeracion(
            ctx, tipo=tipo, prefijo=prefijo, autorizacion=autorizacion, desde=numero(primero),
            hasta=numero(ultimo), inicio=_fecha(inicio, "la fecha de inicio"),
            fin=_fecha(fin, "la fecha final"), clave_tecnica=clave_tecnica.strip(),
        )  # fmt: skip

    def ver(request, ctx, error):
        n = dict(
            tipo=tipo, prefijo=prefijo, autorizacion=autorizacion, primero=primero,
            ultimo=ultimo, inicio=inicio, fin=fin,
        )  # fmt: skip
        return _ajustes(request, ctx, error, n=n)

    return _intentar(request, ctx, hacer, "/emision/ajustes", "Numeración guardada", ver)


# ---------- Emitir ----------


def _formulario(request, ctx, v, renglones, *, cuenta=None, error=None):
    vacio = {"producto": "", "descripcion": "", "cantidad": "", "unidad": "", "precio": "",
             "iva": "producto"}  # fmt: skip
    total = 1 if cuenta else max(RENGLONES, len(renglones))
    return pagina(
        request, "emision_form.html", ctx, estado=422 if error else 200, error=error, v=v,
        cuenta=cuenta, renglones=(renglones + [vacio] * total)[:total],
        faltan=emision.pendientes(ctx), datos=emision.fiscales(ctx),
        terceros=_terceros(ctx), conceptos=_conceptos(ctx, TipoConcepto.INGRESO),
        contratos=ctx.db.scalars(
            ctx.listar(Contrato, Contrato.activo)
            .options(selectinload(Contrato.tercero))
            .order_by(Contrato.numero)
        ).all(),
        tarifas=ctx.db.scalars(
            ctx.listar(
                TarifaRetencion,
                TarifaRetencion.desde <= s.hoy(),
                TarifaRetencion.hasta.is_(None) | (TarifaRetencion.hasta >= s.hoy()),
            ).order_by(TarifaRetencion.nombre)
        ).all(),
        medios=ubl.MEDIOS_PAGO, unidades=ubl.UNIDADES,
    )  # fmt: skip


@router.get("/emision/nueva")
def nueva_emision(request: Request, ctx: Ctx, documento: int | None = None):
    ctx.exigir("registrar")
    v = {
        "ficha": str(uuid.uuid4()), "vence": s.hoy().isoformat(), "medio_pago": "47",
        "tarifas": [],
    }  # fmt: skip
    if documento is None:
        return _formulario(request, ctx, v, [])
    cuenta = ctx.obtener(Documento, documento)
    renglon = {
        "descripcion": cuenta.descripcion[:300], "codigo": "", "cantidad": "1", "unidad": "94",
        "precio": pesos(cuenta.subtotal).lstrip("$"), "iva": "",
    }  # fmt: skip
    v["vence"] = max(cuenta.vence, s.hoy()).isoformat()
    return _formulario(request, ctx, v, [renglon], cuenta=cuenta)


def _cantidad(texto: str) -> Decimal:
    try:
        valor = Decimal(texto.strip().replace(",", "."))
    except InvalidOperation as e:
        raise s.ErrorNegocio(f"«{texto[:20]}» no es una cantidad válida") from e
    if not valor.is_finite() or valor != valor.quantize(Decimal("0.0001")):
        raise s.ErrorNegocio("La cantidad admite hasta 4 decimales")
    return valor


@router.post("/emision/nueva", dependencies=[CSRF])
def emitir(
    request: Request,
    ctx: Ctx,
    ficha: Annotated[str, Form()] = "",
    documento_id: Annotated[str, Form()] = "",
    tercero_id: Annotated[str, Form()] = "",
    contrato_id: Annotated[str, Form()] = "",
    vence: Annotated[str, Form()] = "",
    medio_pago: Annotated[str, Form()] = "",
    nota: Annotated[str, Form()] = "",
    tarifas: Annotated[list[str] | None, Form()] = None,
    producto: Annotated[list[str] | None, Form()] = None,
    descripcion: Annotated[list[str] | None, Form()] = None,
    codigo: Annotated[list[str] | None, Form()] = None,
    cantidad: Annotated[list[str] | None, Form()] = None,
    unidad: Annotated[list[str] | None, Form()] = None,
    precio: Annotated[list[str] | None, Form()] = None,
    iva: Annotated[list[str] | None, Form()] = None,
):
    ctx.exigir("registrar")
    cuenta = ctx.obtener(Documento, _entero(documento_id, "")) if documento_id else None
    columnas = dict(
        producto=producto, descripcion=descripcion, codigo=codigo, cantidad=cantidad,
        unidad=unidad, precio=precio, iva=iva,
    )  # fmt: skip
    # Una factura toma el código del producto; un documento soporte no tiene producto propio.
    del columnas["producto" if cuenta else "codigo"]
    renglones = [
        x
        for fila in zip(*(c or [] for c in columnas.values()), strict=False)
        if any((x := dict(zip(columnas, fila, strict=True))).get(k, "").strip()
               for k in ("producto", "descripcion", "precio"))
    ][: emision.MAXIMO_LINEAS + 1]  # fmt: skip
    try:
        lineas = []
        for i, x in enumerate(renglones, 1):
            p = None
            if not cuenta:
                p = ctx.obtener(
                    Concepto, _entero(x["producto"], f"Escoge el producto del renglón {i}")
                )
            tarifa = p.tarifa_iva if p and x["iva"] == "producto" else x["iva"]
            if tarifa not in ubl.TARIFAS_IVA:
                raise s.ErrorNegocio(f"Escoge el IVA del renglón {i}")
            if not x["precio"].strip() and not (p and p.precio):
                raise s.ErrorNegocio(f"Escribe el valor unitario del renglón {i}")
            lineas.append(
                ubl.Linea(
                    descripcion=x["descripcion"].strip() or (p.nombre if p else ""),
                    codigo=p.codigo if p else x["codigo"],
                    unidad=x["unidad"] or (p.unidad if p else ""),
                    cantidad=_cantidad(x["cantidad"] or "1"),
                    precio=leer_valor(x["precio"]) if x["precio"].strip() else p.precio,
                    tarifa_iva=ubl.TARIFAS_IVA[tarifa],
                    concepto_id=p.id if p else None,
                )
            )
        datos = emision.DatosEmision(
            ficha=_uuid(ficha),
            tipo=TipoEmitido.SOPORTE if cuenta else TipoEmitido.FACTURA,
            tercero_id=cuenta.tercero_id if cuenta else _entero(tercero_id, "Escoge el cliente"),
            contrato_id=_entero(contrato_id, "Contrato no válido") if contrato_id else None,
            vence=_fecha(vence, "la fecha de vencimiento"),
            medio_pago=medio_pago,
            nota=nota,
            lineas=lineas,
            tarifas=[_entero(t, "Retención no válida") for t in tarifas or []],
            documento_id=cuenta.id if cuenta else None,
        )
        emitido = emision.emitir(ctx, datos)
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        v = dict(
            ficha=ficha, tercero_id=tercero_id, contrato_id=contrato_id,
            vence=vence, medio_pago=medio_pago, nota=nota, tarifas=tarifas or [],
        )  # fmt: skip
        return _formulario(request, ctx, v, renglones, cuenta=cuenta, error=str(e))
    return ir(request, f"/emision/{emitido.id}", f"{emitido.numero} numerado y firmado")


def _ver_emitido(request, ctx, id_, error=None):
    e = next(iter(emision.listar(ctx, Emitido.id == id_)), None)
    if e is None:
        raise s.NoExiste
    productos = {
        c.id: c for c in ctx.db.scalars(ctx.listar(Concepto, Concepto.tipo == TipoConcepto.INGRESO))
    }
    return pagina(
        request, "emitido.html", ctx, estado=422 if error else 200, error=error, e=e,
        productos=productos,
        vista=contabilidad.vista_documento(ctx, e.documento) if e.documento else None,
        lineas=emision._leer_lineas(e.lineas), unidades=ubl.UNIDADES,
        no_envia=emision.puede_enviar(e), ficha=str(uuid.uuid4()),
        consulta=ubl.enlace_consulta(e.codigo, e.ambiente),
        registrado=e.documento_id
        and (e.tipo != TipoEmitido.SOPORTE or e.documento.documento_soporte == e.numero),
    )  # fmt: skip


@router.get("/emision/{id_}")
def ver_emitido(request: Request, ctx: Ctx, id_: int):
    return _ver_emitido(request, ctx, id_)


@router.get("/emision/{id_}/{formato}")
def descargar_emitido(ctx: Ctx, id_: int, formato: str):
    contenido = emision.archivo(ctx, id_, formato)
    numero = ctx.obtener(Emitido, id_).numero
    return Response(
        contenido,
        media_type=f"application/{formato}",
        headers={"Content-Disposition": f'attachment; filename="{numero}.{formato}"'},
    )


def _accion(request, ctx, id_, hacer, aviso):
    return _intentar(
        request, ctx, hacer, f"/emision/{id_}", aviso,
        lambda r, c, error: _ver_emitido(r, c, id_, error),
    )  # fmt: skip


@router.post("/emision/{id_}/firmar", dependencies=[CSRF])
def firmar_de_nuevo(request: Request, ctx: Ctx, id_: int):
    return _accion(request, ctx, id_, lambda: emision.refirmar(ctx, id_), "Firmado de nuevo")


@router.post("/emision/{id_}/enviar", dependencies=[CSRF])
def enviar(request: Request, ctx: Ctx, id_: int):
    return _accion(
        request, ctx, id_, lambda: _resultado(emision.enviar(ctx, id_)), ""
    )  # fmt: skip


@router.post("/emision/{id_}/consultar", dependencies=[CSRF])
def consultar(request: Request, ctx: Ctx, id_: int):
    return _accion(
        request, ctx, id_, lambda: _resultado(emision.consultar(ctx, id_)), ""
    )  # fmt: skip


def _resultado(e: Emitido) -> str:
    return {
        "aceptado": "La DIAN lo aceptó", "rechazado": "La DIAN lo rechazó: revisa los motivos",
    }.get(e.estado.value, "La DIAN todavía no tiene respuesta. Consulta más tarde")  # fmt: skip


@router.post("/emision/{id_}/destrabar", dependencies=[CSRF])
def destrabar(request: Request, ctx: Ctx, id_: int):
    return _accion(
        request, ctx, id_, lambda: emision.destrabar(ctx, id_), "Ya se puede enviar de nuevo"
    )  # fmt: skip


@router.post("/emision/{id_}/registrar", dependencies=[CSRF])
def registrar(request: Request, ctx: Ctx, id_: int):
    try:
        documento = emision.registrar(ctx, id_)
    except s.ErrorNegocio as e:
        ctx.db.rollback()
        return _ver_emitido(request, ctx, id_, str(e))
    return ir(request, f"/documentos/{documento.id}", f"Registrado en {documento.codigo}")


@router.post("/emision/{id_}/anular", dependencies=[CSRF])
def anular(
    request: Request,
    ctx: Ctx,
    id_: int,
    ficha: Annotated[str, Form()] = "",
    motivo: Annotated[str, Form()] = "",
):
    try:
        nota = emision.anular(ctx, id_, _uuid(ficha), motivo)
    except s.ErrorNegocio as e:
        ctx.db.rollback()
        return _ver_emitido(request, ctx, id_, str(e))
    return ir(request, f"/emision/{nota.id}", f"{nota.numero} firmada")
