"""Bandeja de facturas electrónicas: lee el XML y registra solas las de terceros conocidos."""

import uuid
from dataclasses import dataclass, field

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app import servicios as s
from app import xml_dian
from app.models import (
    PROVISIONAL,
    BaseRetencion,
    Clase,
    Contrato,
    Documento,
    Estado,
    FacturaElectronica,
    TarifaRetencion,
    Tercero,
    TipoDocumento,
)

VIVOS = [Estado.RADICADA, Estado.APROBADA]


@dataclass
class Sugerencia:
    """Lo que se hizo la última vez con el mismo tercero, revisado para esta fecha y valor."""

    concepto_id: int | None = None
    contrato_id: int | None = None
    tarifas: list[int] = field(default_factory=list)
    # Dice qué tiene que mirar una persona. Vacío: se puede registrar sin preguntar.
    duda: str = ""


def sugerir(ctx: s.Contexto, tercero_id: int | None, tipo, fecha, subtotal, iva) -> Sugerencia:
    anterior = tercero_id and ctx.db.scalar(
        ctx.listar(
            Documento,
            Documento.tercero_id == tercero_id,
            Documento.tipo == tipo,
            Documento.estado.in_(VIVOS),
        )
        .order_by(Documento.radicado.desc())
        .limit(1)
    )
    if not anterior:
        return Sugerencia(
            duda="Es la primera de este tercero: escoge el producto o servicio y las retenciones"
        )
    salida = Sugerencia()
    if anterior.concepto.activo:
        salida.concepto_id = anterior.concepto_id
    else:
        salida.duda = "El producto o servicio que se usaba ya no está activo"
    for r in anterior.retenciones:
        tarifa = ctx.db.scalar(
            ctx.listar(
                TarifaRetencion,
                TarifaRetencion.nombre == r.nombre,
                TarifaRetencion.desde <= fecha,
                (TarifaRetencion.hasta.is_(None)) | (TarifaRetencion.hasta >= fecha),
            )
        )
        base = subtotal if tarifa is None or tarifa.base == BaseRetencion.SUBTOTAL else iva
        if tarifa and base > 0 and base >= tarifa.base_minima:
            salida.tarifas.append(tarifa.id)
        else:
            salida.duda = f"La retención {r.nombre} de la factura anterior no aplica a esta"
    if tipo == TipoDocumento.FACTURA_EMITIDA:
        contratos = ctx.db.scalars(
            ctx.listar(Contrato, Contrato.tercero_id == tercero_id, Contrato.activo)
        ).all()
        if len(contratos) == 1:
            salida.contrato_id = contratos[0].id
        elif contratos:
            salida.duda = "El cliente tiene varios contratos: escoge uno"
    return salida


@dataclass
class Resultado:
    archivo: str
    mensaje: str
    bien: bool = True
    documento_id: int | None = None
    factura_id: int | None = None


def importar(ctx: s.Contexto, nombre: str, contenido: bytes) -> list[Resultado]:
    """Procesa un XML o un ZIP. Un archivo malo no detiene a los demás."""
    ctx.exigir("registrar")
    try:
        partes = xml_dian.separar(nombre, contenido)
    except xml_dian.XmlInvalido as e:
        return [Resultado(nombre, str(e), bien=False)]
    resultados = []
    for archivo, xml, pdf in partes:
        try:
            resultados.append(_importar_uno(ctx, archivo, xml, pdf))
        except (s.ErrorNegocio, ValueError) as e:
            ctx.db.rollback()
            resultados.append(Resultado(archivo, str(e), bien=False))
        except IntegrityError:
            ctx.db.rollback()
            resultados.append(Resultado(archivo, "Otra persona la está cargando", bien=False))
    return resultados


def _importar_uno(ctx: s.Contexto, archivo: str, xml: bytes, pdf: bytes | None) -> Resultado:
    f = xml_dian.leer(xml)
    if f.receptor.identificacion == ctx.empresa.nit:
        tipo, otro = TipoDocumento.FACTURA_RECIBIDA, f.emisor
    elif f.emisor.identificacion == ctx.empresa.nit:
        tipo, otro = TipoDocumento.FACTURA_EMITIDA, f.receptor
    else:
        raise s.ErrorNegocio(f"La factura {f.numero} no es de {ctx.empresa.nombre} ni para ella")
    if previa := ctx.db.scalar(ctx.listar(FacturaElectronica, FacturaElectronica.cufe == f.cufe)):
        return Resultado(
            archivo, f"La factura {f.numero} ya estaba en la bandeja", factura_id=previa.id
        )
    if f.fecha > s.hoy():
        raise s.ErrorNegocio(f"La factura {f.numero} tiene fecha futura")
    factura = FacturaElectronica(
        empresa_id=ctx.empresa.id,
        cufe=f.cufe,
        tipo=tipo,
        numero=f.numero,
        tipo_identificacion=otro.tipo_identificacion,
        identificacion=s.normalizar_identificacion(otro.tipo_identificacion, otro.identificacion),
        nombre=otro.nombre or otro.identificacion,
        correo=otro.correo,
        descripcion=f.descripcion,
        fecha=f.fecha,
        vence=f.vence,
        subtotal=f.subtotal,
        iva=f.iva,
        otros=f.otros,
        xml=xml,
        pdf=pdf,
        tiene_pdf=pdf is not None,
        creado_por=ctx.usuario.id,
    )
    ctx.db.add(factura)
    ctx.db.flush()
    ctx.auditar("importar", "factura", factura.id, numero=f.numero, cufe=f.cufe)
    ctx.db.commit()
    try:
        documento, aviso = _registrar_sola(ctx, factura)
    except s.ErrorNegocio as e:
        ctx.db.rollback()
        documento, aviso = None, str(e)
    if documento:
        return Resultado(archivo, aviso, documento_id=documento.id)
    factura.nota = aviso
    ctx.db.commit()
    return Resultado(archivo, f"{f.numero}: {aviso}", factura_id=factura.id)


def tercero_de(ctx: s.Contexto, factura: FacturaElectronica) -> Tercero | None:
    return ctx.db.scalar(
        ctx.listar(
            Tercero,
            Tercero.tipo_identificacion == factura.tipo_identificacion,
            Tercero.identificacion == factura.identificacion,
        )
    )


def _registrar_sola(ctx: s.Contexto, factura: FacturaElectronica) -> tuple[Documento | None, str]:
    """Registra la factura sin preguntar, solo cuando no hay nada que decidir."""
    tercero = tercero_de(ctx, factura)
    if tercero is None:
        return None, "Tercero nuevo: revisa sus datos, el producto o servicio y las retenciones"
    igual = ctx.db.scalar(
        ctx.listar(
            Documento,
            Documento.tercero_id == tercero.id,
            Documento.tipo == factura.tipo,
            Documento.numero == factura.numero,
            Documento.estado.in_(VIVOS),
        )
    )
    if igual:
        if (igual.subtotal + igual.iva, igual.fecha) != (
            factura.subtotal + factura.iva,
            factura.fecha,
        ):
            return (
                None,
                f"El total o la fecha no coinciden con {igual.codigo}. Revisa cuál está mal",
            )
        factura.documento_id = igual.id
        ctx.auditar(
            "enlazar_factura", "documento", igual.id, codigo=igual.codigo, cufe=factura.cufe
        )
        ctx.db.commit()
        return igual, f"{factura.numero} ya estaba registrada en {igual.codigo}: se enlazó el XML"
    if factura.otros:
        return None, "Trae otros impuestos, cargos o descuentos: revisa el subtotal"
    sugerida = sugerir(ctx, tercero.id, factura.tipo, factura.fecha, factura.subtotal, factura.iva)
    if sugerida.duda:
        return None, sugerida.duda
    programada = provisional_de(ctx, factura, tercero)
    tarea = s.Contexto(ctx.db, ctx.empresa, ctx.usuario, ctx.rol, automatico=True)
    documento = s.guardar_documento(
        tarea,
        s.DatosDocumento(
            ficha=uuid.uuid4(),
            tipo=factura.tipo,
            tercero_id=tercero.id,
            concepto_id=sugerida.concepto_id,
            contrato_id=programada.contrato_id if programada else sugerida.contrato_id,
            numero=factura.numero,
            descripcion=factura.descripcion,
            fecha=factura.fecha,
            vence=factura.vence,
            subtotal=factura.subtotal,
            iva=factura.iva,
            tarifas=sugerida.tarifas,
            factura_id=factura.id,
        ),
        documento_id=programada.id if programada else None,
    )
    return documento, f"{factura.numero} registrada como {documento.codigo}"


def provisional_de(ctx: s.Contexto, factura: FacturaElectronica, tercero: Tercero):
    """La cuenta programada del mismo mes que estaba esperando esta factura."""
    esperando = ctx.db.scalars(
        ctx.listar(
            Documento,
            Documento.tercero_id == tercero.id,
            Documento.tipo == factura.tipo,
            Documento.clase == Clase.POR_PAGAR,
            Documento.estado == Estado.RADICADA,
            Documento.numero.startswith(PROVISIONAL),
        )
    ).all()
    del_mes = [
        d
        for d in esperando
        if (d.fecha.year, d.fecha.month) == (factura.fecha.year, factura.fecha.month)
    ]
    return del_mes[0] if len(del_mes) == 1 else None


def descartar(ctx: s.Contexto, factura_id: int, descartada: bool) -> None:
    ctx.exigir("registrar")
    factura = ctx.obtener(FacturaElectronica, factura_id, bloquear=True)
    if factura.situacion == "registrada":
        raise s.ErrorNegocio("Esa factura ya está registrada")
    factura.descartada = descartada
    ctx.auditar(
        "descartar" if descartada else "recuperar", "factura", factura.id, numero=factura.numero
    )
    ctx.db.commit()


def listar(ctx: s.Contexto) -> list[FacturaElectronica]:
    return list(
        ctx.db.scalars(
            ctx.listar(FacturaElectronica)
            .options(selectinload(FacturaElectronica.documento))
            .order_by(FacturaElectronica.fecha.desc(), FacturaElectronica.id.desc())
        )
    )
