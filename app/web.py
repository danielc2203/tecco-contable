"""Rutas HTML. Leen el formulario, llaman a servicios y redirigen."""

import secrets
import time
import uuid
from datetime import date
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app import banco, contabilidad, contratos, emision, facturas, plan, segundo_paso, ubl
from app import servicios as s
from app.config import config
from app.db import sesion_db
from app.dinero import leer_porcentaje, leer_valor, pesos, porcentaje
from app.exportar import ETIQUETA_TIPO, libro_contador
from app.models import (
    Auditoria,
    BaseRetencion,
    Clase,
    Concepto,
    Contrato,
    Documento,
    Estado,
    FacturaElectronica,
    Membresia,
    Rol,
    Soporte,
    TarifaRetencion,
    Tercero,
    TipoConcepto,
    TipoDocumento,
    Usuario,
)
from app.seguridad import autenticar, cifrar_clave, puede, verificar_clave

router = APIRouter()
plantillas = Jinja2Templates("app/templates")
plantillas.env.filters.update(
    pesos=pesos,
    porcentaje=porcentaje,
    tipo=lambda t: ETIQUETA_TIPO[t.value],
    momento=lambda m: m.astimezone(s.BOGOTA).strftime("%Y-%m-%d %H:%M"),
    accion=lambda a: a.replace("_", " ").capitalize(),
)
plantillas.env.globals.update(
    puede=puede,
    hoy=s.hoy,
    municipios=lambda: ubl.lugares()["municipios"],
    departamentos=lambda: ubl.lugares()["departamentos"],
    RESPONSABILIDADES=ubl.RESPONSABILIDADES,
)

DB = Annotated[Session, Depends(sesion_db)]


class RequiereIngreso(Exception):
    pass


class RequiereCambioClave(Exception):
    pass


class RequiereSegundoPaso(Exception):
    pass


class TokenInvalido(Exception):
    pass


def token_csrf(request: Request) -> str:
    return request.session.setdefault("csrf", secrets.token_urlsafe(32))


def verificar_csrf(request: Request, csrf: Annotated[str, Form()] = "") -> None:
    esperado = request.session.get("csrf", "")
    if not esperado or not secrets.compare_digest(esperado.encode(), csrf.encode()):
        raise TokenInvalido


CSRF = Depends(verificar_csrf)


def usuario_actual(request: Request, db: DB) -> Usuario:
    usuario = db.get(Usuario, request.session.get("usuario", 0))
    if usuario is None or usuario.version_sesion != request.session.get("version"):
        raise RequiereIngreso
    return usuario


def contexto(
    request: Request, db: DB, usuario: Annotated[Usuario, Depends(usuario_actual)]
) -> s.Contexto:
    if usuario.debe_cambiar_clave:
        raise RequiereCambioClave
    if not usuario.totp_activo:
        raise RequiereSegundoPaso
    activas = db.scalars(
        select(Membresia)
        .where(Membresia.usuario_id == usuario.id, Membresia.activa)
        .options(selectinload(Membresia.empresa))
        .order_by(Membresia.empresa_id)
    ).all()
    if not activas:
        raise RequiereIngreso
    elegida = next(
        (m for m in activas if m.empresa_id == request.session.get("empresa")), activas[0]
    )
    request.state.membresias = activas
    return s.Contexto(db, elegida.empresa, usuario, elegida.rol)


Ctx = Annotated[s.Contexto, Depends(contexto)]


def pagina(request: Request, nombre: str, ctx: s.Contexto | None = None, estado=200, **datos):
    return plantillas.TemplateResponse(
        request,
        nombre,
        {
            "ctx": ctx,
            "csrf": token_csrf(request),
            "aviso": request.session.pop("aviso", None),
            **datos,
        },
        status_code=estado,
    )


def ir(request: Request, ruta: str, aviso: str = "") -> RedirectResponse:
    if aviso:
        request.session["aviso"] = aviso
    return RedirectResponse(ruta, status_code=303)


def _fecha(texto: str, nombre: str) -> date:
    try:
        return date.fromisoformat(texto)
    except ValueError as e:
        raise s.ErrorNegocio(f"Falta {nombre} o no es válida") from e


def _entero(texto: str, falta: str) -> int:
    # El límite es el de un INTEGER de PostgreSQL.
    if not texto.isascii() or not texto.isdigit() or int(texto) > 2_147_483_647:
        raise s.ErrorNegocio(falta)
    return int(texto)


def _uuid(texto: str) -> uuid.UUID:
    try:
        return uuid.UUID(texto)
    except ValueError as e:
        raise s.ErrorNegocio("El formulario venció. Vuelve a abrirlo") from e


# ---------- Ingreso ----------

MINUTOS_PARA_EL_CODIGO = 10
ERROR_CODIGO = (
    "El código no es correcto o ya se usó. Espera el siguiente. Tras 5 intentos fallidos "
    "la cuenta se bloquea 15 minutos."
)


@router.get("/ingresar")
def ver_ingreso(request: Request):
    return pagina(request, "ingresar.html")


@router.post("/ingresar", dependencies=[CSRF])
def ingresar(
    request: Request, db: DB, correo: Annotated[str, Form()], clave: Annotated[str, Form()]
):
    usuario = autenticar(db, correo, clave)
    if usuario is None:
        return pagina(
            request,
            "ingresar.html",
            estado=401,
            error="El correo o la contraseña no son correctos. Tras 5 intentos fallidos "
            "la cuenta se bloquea 15 minutos.",
            correo=correo,
        )
    request.session.clear()
    if usuario.totp_activo:
        request.session["pendiente"] = [usuario.id, usuario.version_sesion, int(time.time())]
        return ir(request, "/ingresar/codigo")
    request.session.update(usuario=usuario.id, version=usuario.version_sesion)
    return ir(request, "/")


def usuario_pendiente(request: Request, db: DB) -> Usuario:
    """Quien ya escribió bien la contraseña, pero todavía no el código."""
    id_, version, desde = request.session.get("pendiente", (0, 0, 0))
    usuario = db.get(Usuario, id_)
    if (
        usuario is None
        or usuario.version_sesion != version
        or time.time() - desde > MINUTOS_PARA_EL_CODIGO * 60
    ):
        raise RequiereIngreso
    return usuario


@router.get("/ingresar/codigo")
def ver_codigo(request: Request, usuario: Annotated[Usuario, Depends(usuario_pendiente)]):
    return pagina(request, "codigo.html")


@router.post("/ingresar/codigo", dependencies=[CSRF])
def ingresar_codigo(
    request: Request,
    db: DB,
    usuario: Annotated[Usuario, Depends(usuario_pendiente)],
    codigo: Annotated[str, Form()],
):
    if not segundo_paso.verificar(db, usuario, codigo):
        return pagina(request, "codigo.html", estado=401, error=ERROR_CODIGO)
    request.session.clear()
    request.session.update(usuario=usuario.id, version=usuario.version_sesion)
    return ir(request, "/")


@router.get("/segundo-paso")
def ver_segundo_paso(
    request: Request, db: DB, usuario: Annotated[Usuario, Depends(usuario_actual)]
):
    return _pagina_segundo_paso(request, db, usuario)


def _pagina_segundo_paso(request: Request, db: Session, usuario: Usuario, **datos):
    if usuario.debe_cambiar_clave:
        raise RequiereCambioClave
    if usuario.totp_activo:
        return pagina(
            request, "segundo_paso.html", activo=True,
            restantes=len(usuario.codigos_recuperacion), **datos,
        )  # fmt: skip
    qr, secreto = segundo_paso.preparar(db, usuario)
    return pagina(request, "segundo_paso.html", qr=qr, secreto=secreto, **datos)


@router.post("/segundo-paso", dependencies=[CSRF])
def activar_segundo_paso(
    request: Request,
    db: DB,
    usuario: Annotated[Usuario, Depends(usuario_actual)],
    codigo: Annotated[str, Form()],
):
    if usuario.debe_cambiar_clave:
        raise RequiereCambioClave
    if usuario.totp_activo:
        return ir(request, "/segundo-paso")
    codigos = segundo_paso.activar(db, usuario, codigo)
    if codigos is None:
        return _pagina_segundo_paso(
            request, db, usuario, estado=422,
            error="El código no es correcto. Espera el siguiente y revisa la hora del celular.",
        )  # fmt: skip
    request.session["version"] = usuario.version_sesion
    return pagina(request, "segundo_paso.html", codigos=codigos)


@router.post("/segundo-paso/cambiar", dependencies=[CSRF])
def cambiar_celular(
    request: Request,
    db: DB,
    usuario: Annotated[Usuario, Depends(usuario_actual)],
    codigo: Annotated[str, Form()],
):
    if usuario.totp_activo:
        if not segundo_paso.cambiar_celular(db, usuario, codigo):
            return _pagina_segundo_paso(request, db, usuario, estado=422, error=ERROR_CODIGO)
        request.session["version"] = usuario.version_sesion
    return ir(request, "/segundo-paso")


@router.post("/salir", dependencies=[CSRF])
def salir(request: Request):
    request.session.clear()
    return ir(request, "/ingresar")


@router.get("/clave")
def ver_clave(request: Request, usuario: Annotated[Usuario, Depends(usuario_actual)]):
    return pagina(request, "clave.html", obligatorio=usuario.debe_cambiar_clave)


@router.post("/clave", dependencies=[CSRF])
def cambiar_clave(
    request: Request,
    db: DB,
    usuario: Annotated[Usuario, Depends(usuario_actual)],
    actual: Annotated[str, Form()],
    nueva: Annotated[str, Form()],
    repetida: Annotated[str, Form()],
):
    error = None
    if not verificar_clave(usuario.clave_hash, actual):
        error = "La contraseña actual no es correcta"
    elif nueva != repetida:
        error = "Las contraseñas nuevas no coinciden"
    elif nueva == actual:
        error = "La contraseña nueva debe ser distinta"
    else:
        try:
            usuario.clave_hash = cifrar_clave(nueva)
        except ValueError as e:
            error = str(e)
    if error:
        return pagina(
            request, "clave.html", estado=422, error=error, obligatorio=usuario.debe_cambiar_clave
        )
    usuario.debe_cambiar_clave = False
    usuario.version_sesion += 1
    db.commit()
    request.session["version"] = usuario.version_sesion
    return ir(request, "/", "Contraseña actualizada")


@router.post("/empresa-activa", dependencies=[CSRF])
def elegir_empresa(request: Request, ctx: Ctx, empresa: Annotated[int, Form()]):
    if all(m.empresa_id != empresa for m in request.state.membresias):
        raise s.NoExiste
    request.session["empresa"] = empresa
    return ir(request, "/")


# ---------- Inicio y documentos ----------


@router.get("/")
def inicio(request: Request, ctx: Ctx):
    return pagina(request, "inicio.html", ctx, r=s.resumen(ctx))


FILTROS = ("", "radicada", "pendiente", "abonada", "pagada", "rechazada", "anulada")


@router.get("/documentos")
def lista_documentos(
    request: Request, ctx: Ctx, clase: Clase = Clase.POR_PAGAR, situacion: str = "", q: str = ""
):
    filtros = [Documento.clase == clase]
    if q.strip():
        patron = f"%{q.strip().replace('%', r'\%').replace('_', r'\_')}%"
        filtros.append(
            or_(
                Documento.numero.ilike(patron),
                Documento.descripcion.ilike(patron),
                Documento.tercero_id.in_(
                    select(Tercero.id).where(
                        Tercero.empresa_id == ctx.empresa.id, Tercero.nombre.ilike(patron)
                    )
                ),
            )
        )
    lista = s.documentos(ctx, *filtros)
    if situacion in FILTROS and situacion:
        lista = [d for d in lista if d.situacion == situacion]
    return pagina(
        request,
        "documentos.html",
        ctx,
        lista=lista,
        clase=clase,
        situacion=situacion,
        q=q,
        filtros=FILTROS,
    )


def _formulario_documento(request, ctx, clase, valores, *, documento=None, error=None):
    tipo_concepto = TipoConcepto.INGRESO if clase == Clase.POR_COBRAR else TipoConcepto.GASTO
    return pagina(
        request,
        "documento_form.html",
        ctx,
        estado=422 if error else 200,
        error=error,
        clase=clase,
        documento=documento,
        v=valores,
        tipos=[TipoDocumento.FACTURA_EMITIDA]
        if clase == Clase.POR_COBRAR
        else [TipoDocumento.CUENTA_COBRO, TipoDocumento.FACTURA_RECIBIDA],
        terceros=ctx.db.scalars(ctx.listar(Tercero).order_by(Tercero.nombre)).all(),
        conceptos=ctx.db.scalars(
            ctx.listar(Concepto, Concepto.tipo == tipo_concepto, Concepto.activo).order_by(
                Concepto.nombre
            )
        ).all(),
        tarifas=ctx.db.scalars(
            ctx.listar(TarifaRetencion).order_by(
                TarifaRetencion.nombre, TarifaRetencion.desde.desc()
            )
        ).all(),
        contratos=ctx.db.scalars(
            ctx.listar(
                Contrato, Contrato.activo | (Contrato.id == (documento and documento.contrato_id))
            )
            .options(selectinload(Contrato.tercero))
            .order_by(Contrato.numero)
        ).all(),
        factura=ctx.obtener(FacturaElectronica, int(valores["factura_id"]))
        if valores.get("factura_id")
        else None,
    )


@router.get("/facturas/{id_}/registrar")
def registrar_factura(request: Request, ctx: Ctx, id_: int):
    """Abre el formulario con lo que trae el XML y lo que se hizo la última vez."""
    ctx.exigir("registrar")
    f = ctx.obtener(FacturaElectronica, id_)
    if f.situacion == "registrada":
        return ir(request, f"/documentos/{f.documento_id}")
    tercero = facturas.tercero_de(ctx, f)
    if tercero is None:
        return pagina(
            request, "terceros.html", ctx, lista=[], tipos=s.TIPOS_IDENTIFICACION, factura=f,
            v={"tipo_identificacion": f.tipo_identificacion, "identificacion": f.identificacion,
               "nombre": f.nombre, "correo": f.correo,
               "obligado_a_facturar": True if f.tipo == TipoDocumento.FACTURA_RECIBIDA else None},
        )  # fmt: skip
    sugerida = facturas.sugerir(ctx, tercero.id, f.tipo, f.fecha, f.subtotal, f.iva)
    valores = {
        "ficha": str(uuid.uuid4()), "tipo": f.tipo.value, "tercero_id": str(tercero.id),
        "concepto_id": str(sugerida.concepto_id or ""), "numero": f.numero,
        "descripcion": f.descripcion, "fecha": f.fecha.isoformat(), "vence": f.vence.isoformat(),
        "subtotal": pesos(f.subtotal).lstrip("$"), "iva": pesos(f.iva).lstrip("$"),
        "tarifas": [str(t) for t in sugerida.tarifas], "factura_id": str(f.id),
        "contrato_id": str(sugerida.contrato_id or ""),
    }  # fmt: skip
    clase = Clase.POR_COBRAR if f.tipo == TipoDocumento.FACTURA_EMITIDA else Clase.POR_PAGAR
    programada = facturas.provisional_de(ctx, f, tercero)
    return _formulario_documento(request, ctx, clase, valores, documento=programada)


@router.get("/documentos/nuevo")
def nuevo_documento(request: Request, ctx: Ctx, clase: Clase = Clase.POR_PAGAR):
    ctx.exigir("registrar")
    dia = s.hoy().isoformat()
    valores = {"ficha": str(uuid.uuid4()), "fecha": dia, "vence": dia, "iva": "0", "tarifas": []}
    return _formulario_documento(request, ctx, clase, valores)


@router.get("/documentos/{id_}/corregir")
def ver_correccion(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("registrar")
    d = ctx.obtener(Documento, id_)
    if d.estado != Estado.RADICADA:
        return ir(request, f"/documentos/{id_}", "Solo se corrigen documentos sin aprobar")
    valores = {
        "ficha": str(d.ficha), "tipo": d.tipo.value, "tercero_id": str(d.tercero_id),
        "concepto_id": str(d.concepto_id), "numero": d.numero, "descripcion": d.descripcion,
        "fecha": d.fecha.isoformat(), "vence": d.vence.isoformat(),
        "subtotal": pesos(d.subtotal).lstrip("$"), "iva": pesos(d.iva).lstrip("$"),
        "tarifas": [str(r.tarifa_id) for r in d.retenciones],
        "contrato_id": str(d.contrato_id or ""),
        "factura_id": str(d.factura.id) if d.factura else "",
    }  # fmt: skip
    return _formulario_documento(request, ctx, d.clase, valores, documento=d)


@router.post("/documentos/guardar", dependencies=[CSRF])
def guardar_documento(
    request: Request,
    ctx: Ctx,
    clase: Annotated[Clase, Form()],
    ficha: Annotated[str, Form()],
    documento_id: Annotated[str, Form()] = "",
    tipo: Annotated[str, Form()] = "",
    tercero_id: Annotated[str, Form()] = "",
    concepto_id: Annotated[str, Form()] = "",
    numero: Annotated[str, Form()] = "",
    descripcion: Annotated[str, Form()] = "",
    fecha: Annotated[str, Form()] = "",
    vence: Annotated[str, Form()] = "",
    subtotal: Annotated[str, Form()] = "",
    iva: Annotated[str, Form()] = "0",
    tarifas: Annotated[list[str] | None, Form()] = None,
    contrato_id: Annotated[str, Form()] = "",
    factura_id: Annotated[str, Form()] = "",
):
    ctx.exigir("registrar")
    tarifas = tarifas or []
    existente = ctx.obtener(Documento, _entero(documento_id, "")) if documento_id else None
    factura = ctx.obtener(FacturaElectronica, _entero(factura_id, "")) if factura_id else None
    try:
        if tipo not in list(TipoDocumento):
            raise s.ErrorNegocio("Escoge el tipo de documento")
        datos = s.DatosDocumento(
            ficha=_uuid(ficha),
            tipo=TipoDocumento(tipo),
            tercero_id=_entero(tercero_id, "Escoge el tercero"),
            concepto_id=_entero(concepto_id, "Escoge el producto o servicio"),
            numero=numero,
            descripcion=descripcion,
            fecha=_fecha(fecha, "la fecha del documento"),
            vence=_fecha(vence, "la fecha de vencimiento"),
            subtotal=leer_valor(subtotal),
            iva=leer_valor(iva or "0"),
            tarifas=[_entero(t, "Retención no válida") for t in tarifas],
            contrato_id=_entero(contrato_id, "Contrato no válido") if contrato_id else None,
            factura_id=factura.id if factura else None,
        )
        documento = s.guardar_documento(
            ctx, datos, documento_id=existente.id if existente else None
        )
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        valores = dict(
            ficha=ficha, tipo=tipo, tercero_id=tercero_id, concepto_id=concepto_id,
            numero=numero, descripcion=descripcion, fecha=fecha, vence=vence,
            subtotal=subtotal, iva=iva, tarifas=tarifas, contrato_id=contrato_id,
            factura_id=factura_id,
        )  # fmt: skip
        return _formulario_documento(
            request, ctx, clase, valores, documento=existente, error=str(e)
        )
    return ir(
        request,
        f"/documentos/{documento.id}",
        f"{documento.codigo} {'corregido' if existente else 'registrado'}",
    )


@router.get("/documentos/{id_}")
def ver_documento(request: Request, ctx: Ctx, id_: int):
    return _detalle(request, ctx, id_)


def _detalle(request: Request, ctx: s.Contexto, id_: int, error: str | None = None):
    documento = ctx.obtener(Documento, id_)
    historial = ctx.db.scalars(
        ctx.listar(
            Auditoria, Auditoria.entidad == "documento", Auditoria.entidad_id == str(documento.id)
        )
        .options(selectinload(Auditoria.usuario))
        .order_by(Auditoria.id.desc())
    ).all()
    bancos = ctx.db.scalars(
        ctx.listar(Concepto, Concepto.tipo == TipoConcepto.BANCO, Concepto.activo).order_by(
            Concepto.nombre
        )
    ).all()
    return pagina(
        request,
        "documento.html",
        ctx,
        estado=422 if error else 200,
        error=error,
        d=documento,
        historial=historial,
        bancos=bancos,
        ficha=uuid.uuid4(),
        reversados={p.reversa_de for p in documento.pagos if p.reversa_de},
        reserva=(reserva := contratos.saldo_reserva(ctx)),
        disponible=sum((x.saldo for x in banco.saldos(ctx)), s.Decimal(0)) - reserva,
        vista=contabilidad.vista_documento(ctx, documento),
        ya_aprobo=any(a.usuario_id == ctx.usuario.id for a in documento.aprobaciones),
    )


def _accion(request: Request, ctx: s.Contexto, id_: int, hacer, aviso: str):
    """Ejecuta una acción sobre un documento y vuelve a su página, con el error si lo hay."""
    try:
        hacer()
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        return _detalle(request, ctx, id_, str(e))
    return ir(request, f"/documentos/{id_}", aviso)


@router.post("/documentos/{id_}/aprobar", dependencies=[CSRF])
def aprobar(request: Request, ctx: Ctx, id_: int):
    return _accion(request, ctx, id_, lambda: s.aprobar(ctx, id_), "Aprobación registrada")


@router.post("/documentos/{id_}/rechazar", dependencies=[CSRF])
def rechazar(request: Request, ctx: Ctx, id_: int, motivo: Annotated[str, Form()] = ""):
    return _accion(request, ctx, id_, lambda: s.rechazar(ctx, id_, motivo), "Documento rechazado")


@router.post("/documentos/{id_}/anular", dependencies=[CSRF])
def anular(request: Request, ctx: Ctx, id_: int, motivo: Annotated[str, Form()] = ""):
    return _accion(request, ctx, id_, lambda: s.anular(ctx, id_, motivo), "Documento anulado")


@router.post("/documentos/{id_}/documento-soporte", dependencies=[CSRF])
def documento_soporte(request: Request, ctx: Ctx, id_: int, numero: Annotated[str, Form()] = ""):
    return _accion(
        request, ctx, id_, lambda: s.registrar_documento_soporte(ctx, id_, numero),
        "Documento soporte registrado",
    )  # fmt: skip


@router.post("/documentos/{id_}/recibo", dependencies=[CSRF])
def confirmar_recibo(request: Request, ctx: Ctx, id_: int, fecha: Annotated[str, Form()] = ""):
    return _accion(
        request, ctx, id_, lambda: s.confirmar_recibo(ctx, id_, _fecha(fecha, "la fecha")),
        "Recibo confirmado",
    )  # fmt: skip


@router.post("/documentos/{id_}/pagos", dependencies=[CSRF])
def pagar(
    request: Request,
    ctx: Ctx,
    id_: int,
    ficha: Annotated[str, Form()],
    banco_id: Annotated[str, Form()] = "",
    fecha: Annotated[str, Form()] = "",
    valor: Annotated[str, Form()] = "",
    referencia: Annotated[str, Form()] = "",
):
    return _accion(
        request,
        ctx,
        id_,
        lambda: s.registrar_pago(
            ctx,
            id_,
            ficha=_uuid(ficha),
            banco_id=_entero(banco_id, "Escoge la cuenta de banco o caja"),
            fecha=_fecha(fecha, "la fecha del pago"),
            valor=leer_valor(valor),
            referencia=referencia,
        ),
        "Pago registrado",
    )


@router.post("/documentos/{id_}/pagos/{pago_id}/reversar", dependencies=[CSRF])
def reversar(
    request: Request, ctx: Ctx, id_: int, pago_id: int, motivo: Annotated[str, Form()] = ""
):
    return _accion(
        request, ctx, id_, lambda: s.reversar_pago(ctx, pago_id, motivo), "Pago reversado"
    )


@router.post("/documentos/{id_}/soportes", dependencies=[CSRF])
def adjuntar(request: Request, ctx: Ctx, id_: int, archivo: Annotated[UploadFile, File()]):
    limite = config().tamano_maximo_soporte
    contenido = archivo.file.read(limite + 1)

    def hacer():
        if len(contenido) > limite:
            raise s.ErrorNegocio(f"El soporte supera {limite // 1024 // 1024} MB")
        s.adjuntar_soporte(
            ctx, id_, nombre=archivo.filename or "", contenido=contenido,
            carpeta=config().carpeta_soportes,
        )  # fmt: skip

    return _accion(request, ctx, id_, hacer, "Soporte adjuntado")


@router.get("/soportes/{id_}")
def descargar(ctx: Ctx, id_: uuid.UUID):
    soporte = ctx.obtener(Soporte, id_)
    ruta = s.ruta_soporte(config().carpeta_soportes, soporte)
    if not ruta.is_file():
        raise s.NoExiste
    return FileResponse(ruta, media_type=soporte.tipo_mime, filename=soporte.nombre)


# ---------- Terceros ----------


def _terceros(request, ctx, *, editando=None, v=None, error=None, factura=None):
    return pagina(
        request,
        "terceros.html",
        ctx,
        estado=422 if error else 200,
        error=error,
        lista=ctx.db.scalars(ctx.listar(Tercero).order_by(Tercero.nombre)).all(),
        editando=editando,
        v=v or editando,
        tipos=s.TIPOS_IDENTIFICACION,
        factura=factura,
    )


@router.get("/terceros")
def ver_terceros(request: Request, ctx: Ctx, editar: int | None = None):
    return _terceros(request, ctx, editando=ctx.obtener(Tercero, editar) if editar else None)


@router.post("/terceros", dependencies=[CSRF])
def guardar_tercero(
    request: Request,
    ctx: Ctx,
    id_: Annotated[str, Form(alias="id")] = "",
    tipo_identificacion: Annotated[str, Form()] = "",
    identificacion: Annotated[str, Form()] = "",
    nombre: Annotated[str, Form()] = "",
    correo: Annotated[str, Form()] = "",
    obligado_a_facturar: Annotated[str, Form()] = "",
    datos_pago: Annotated[str, Form()] = "",
    factura_id: Annotated[str, Form()] = "",
    persona_natural: Annotated[bool, Form()] = False,
    direccion: Annotated[str, Form()] = "",
    municipio: Annotated[str, Form()] = "",
    codigo_postal: Annotated[str, Form()] = "",
    telefono: Annotated[str, Form()] = "",
    responsabilidades: Annotated[list[str] | None, Form()] = None,
    responsable_iva: Annotated[bool, Form()] = False,
    primer_nombre: Annotated[str, Form()] = "",
    otros_nombres: Annotated[str, Form()] = "",
    primer_apellido: Annotated[str, Form()] = "",
    segundo_apellido: Annotated[str, Form()] = "",
):
    ctx.exigir("registrar")
    separados = dict(
        primer_nombre=primer_nombre, otros_nombres=otros_nombres, primer_apellido=primer_apellido,
        segundo_apellido=segundo_apellido,
    )  # fmt: skip
    factura = ctx.obtener(FacturaElectronica, _entero(factura_id, "")) if factura_id else None
    campos = dict(
        tipo_identificacion=tipo_identificacion, identificacion=identificacion, nombre=nombre,
        correo=correo, datos_pago=datos_pago,
    )  # fmt: skip
    editando = ctx.obtener(Tercero, _entero(id_, "")) if id_ else None
    try:
        if obligado_a_facturar not in ("si", "no"):
            raise s.ErrorNegocio("Indica si está obligado a facturar. Aparece en su RUT")
        s.guardar_tercero(
            ctx,
            id_=editando.id if editando else None,
            obligado_a_facturar=obligado_a_facturar == "si",
            **campos,
            dian={
                **emision.validar_lugar(direccion, municipio, codigo_postal),
                "responsabilidades": emision.validar_responsabilidades(responsabilidades or []),
                "telefono": s._texto(telefono, "el teléfono", 30, obligatorio=False),
                "persona_natural": persona_natural,
                "responsable_iva": responsable_iva,
                **s.validar_nombres(**separados),
            },
        )
    except s.ErrorNegocio as e:
        ctx.db.rollback()
        campos |= dict(
            persona_natural=persona_natural, direccion=direccion, municipio=municipio,
            codigo_postal=codigo_postal, telefono=telefono, responsable_iva=responsable_iva,
            responsabilidades=";".join(responsabilidades or []), **separados,
        )  # fmt: skip
        obligado = {"si": True, "no": False}.get(obligado_a_facturar)
        return _terceros(
            request, ctx, editando=editando, error=str(e), factura=factura,
            v={**campos, "obligado_a_facturar": obligado},
        )  # fmt: skip
    volver = f"/facturas/{factura.id}/registrar" if factura else "/terceros"
    return ir(request, volver, f"{nombre.strip()} guardado")


# ---------- Parámetros ----------


def _parametros(request, ctx, error=None):
    return pagina(
        request,
        "parametros.html",
        ctx,
        estado=422 if error else 200,
        error=error,
        conceptos=ctx.db.scalars(
            ctx.listar(Concepto, Concepto.tipo == TipoConcepto.BANCO).order_by(Concepto.nombre)
        ).all(),
        tarifas=ctx.db.scalars(
            ctx.listar(TarifaRetencion).order_by(
                TarifaRetencion.nombre, TarifaRetencion.desde.desc()
            )
        ).all(),
        tipos=[TipoConcepto.BANCO],
        bases=list(BaseRetencion),
        cuentas=plan.movimiento(ctx),
    )


@router.get("/parametros")
def ver_parametros(request: Request, ctx: Ctx):
    return _parametros(request, ctx)


@router.post("/parametros/conceptos", dependencies=[CSRF])
def guardar_concepto(
    request: Request,
    ctx: Ctx,
    tipo: Annotated[TipoConcepto, Form()],
    id_: Annotated[str, Form(alias="id")] = "",
    nombre: Annotated[str, Form()] = "",
    cuenta: Annotated[str, Form()] = "",
    activo: Annotated[bool, Form()] = False,
    saldo_inicial: Annotated[str, Form()] = "",
):
    try:
        s.guardar_concepto(
            ctx,
            id_=_entero(id_, "Concepto no válido") if id_ else None,
            tipo=tipo,
            nombre=nombre,
            cuenta=cuenta,
            activo=activo,
            saldo_inicial=leer_valor(saldo_inicial) if saldo_inicial else None,
        )
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        return _parametros(request, ctx, str(e))
    return ir(request, "/parametros", "Cuenta de banco guardada")


@router.post("/parametros/tarifas", dependencies=[CSRF])
def guardar_tarifa(
    request: Request,
    ctx: Ctx,
    base: Annotated[BaseRetencion, Form()],
    nombre: Annotated[str, Form()] = "",
    porcentaje: Annotated[str, Form()] = "",
    base_minima: Annotated[str, Form()] = "0",
    cuenta: Annotated[str, Form()] = "",
    cuenta_a_favor: Annotated[str, Form()] = "",
    desde: Annotated[str, Form()] = "",
):
    try:
        s.crear_tarifa(
            ctx,
            nombre=nombre,
            base=base,
            porcentaje=leer_porcentaje(porcentaje),
            base_minima=leer_valor(base_minima or "0"),
            cuenta=cuenta,
            cuenta_a_favor=cuenta_a_favor,
            desde=_fecha(desde, "la fecha de inicio"),
        )
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        return _parametros(request, ctx, str(e))
    return ir(request, "/parametros", "Tarifa guardada")


# ---------- Contador ----------


@router.get("/exportar")
def exportar(request: Request, ctx: Ctx, desde: str = "", hasta: str = ""):
    ctx.exigir("exportar")
    dia = s.hoy()
    if not desde and not hasta:
        return pagina(
            request, "exportar.html", ctx, desde=dia.replace(day=1).isoformat(),
            hasta=dia.isoformat(),
        )  # fmt: skip
    try:
        inicio_, fin = _fecha(desde, "la fecha inicial"), _fecha(hasta, "la fecha final")
        if fin < inicio_:
            raise s.ErrorNegocio("La fecha final no puede ser anterior a la inicial")
    except s.ErrorNegocio as e:
        return pagina(
            request, "exportar.html", ctx, estado=422, desde=desde, hasta=hasta, error=str(e)
        )
    contenido = libro_contador(ctx, inicio_, fin)
    ctx.auditar("exportar", "empresa", ctx.empresa.id, desde=inicio_, hasta=fin)
    ctx.db.commit()
    nombre = quote(f"movimientos_{inicio_}_{fin}.xlsx")
    return Response(
        contenido,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


# ---------- Administración ----------


def _equipo(request, ctx, error=None):
    ctx.exigir("administrar")
    return pagina(
        request,
        "equipo.html",
        ctx,
        estado=422 if error else 200,
        error=error,
        roles=list(Rol),
        miembros=ctx.db.scalars(
            select(Membresia)
            .where(Membresia.empresa_id == ctx.empresa.id)
            .options(selectinload(Membresia.usuario))
            .order_by(Membresia.usuario_id)
        ).all(),
        historial=ctx.db.scalars(
            ctx.listar(Auditoria)
            .options(selectinload(Auditoria.usuario))
            .order_by(Auditoria.id.desc())
            .limit(50)
        ).all(),
    )


@router.get("/equipo")
def ver_equipo(request: Request, ctx: Ctx):
    return _equipo(request, ctx)


def _accion_equipo(request, ctx, hacer, aviso):
    try:
        hacer()
    except s.ErrorNegocio as e:
        ctx.db.rollback()
        return _equipo(request, ctx, str(e))
    return ir(request, "/equipo", aviso)


@router.post("/equipo", dependencies=[CSRF])
def agregar_usuario(
    request: Request,
    ctx: Ctx,
    rol: Annotated[Rol, Form()],
    correo: Annotated[str, Form()] = "",
    nombre: Annotated[str, Form()] = "",
    clave: Annotated[str, Form()] = "",
):
    return _accion_equipo(
        request,
        ctx,
        lambda: s.agregar_usuario(ctx, correo=correo, nombre=nombre, rol=rol, clave=clave),
        "Persona agregada. Deberá cambiar la contraseña al entrar",
    )


@router.post("/equipo/{usuario_id}", dependencies=[CSRF])
def cambiar_membresia(
    request: Request,
    ctx: Ctx,
    usuario_id: int,
    rol: Annotated[Rol, Form()],
    activa: Annotated[bool, Form()] = False,
):
    return _accion_equipo(
        request,
        ctx,
        lambda: s.cambiar_membresia(ctx, usuario_id, rol=rol, activa=activa),
        "Acceso actualizado",
    )


@router.post("/aprobaciones", dependencies=[CSRF])
def cambiar_aprobaciones(request: Request, ctx: Ctx, cantidad: Annotated[int, Form()]):
    return _accion_equipo(
        request, ctx, lambda: s.cambiar_aprobaciones(ctx, cantidad), "Regla de aprobación guardada"
    )
