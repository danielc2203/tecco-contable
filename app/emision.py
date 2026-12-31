"""Emisión de factura electrónica, documento soporte y sus notas de anulación.

La empresa firma con su certificado y su propio software. El envío a la DIAN está apagado
mientras el servidor no lo permita, y nada firmado con un certificado de prueba se envía.
"""

import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy.orm import selectinload, undefer

from app import dian, firma, ubl
from app import servicios as s
from app.cifrado import cifrar, descifrar
from app.config import config
from app.dinero import MAXIMO
from app.models import (
    Concepto,
    DatosFiscales,
    Documento,
    Emitido,
    Estado,
    EstadoEmitido,
    Numeracion,
    Tercero,
    TipoConcepto,
    TipoDocumento,
    TipoEmitido,
)
from app.representacion import crear_pdf
from app.seguridad import normalizar_correo

USO = "emision"
CODIGO_IDENTIFICACION = {"NIT": "31", "CC": "13", "CE": "22", "PAS": "41", "PPT": "48"}
CODIGO_ARCHIVO = {
    TipoEmitido.FACTURA: "fv", TipoEmitido.SOPORTE: "ds",
    TipoEmitido.NOTA_CREDITO: "nc", TipoEmitido.NOTA_AJUSTE: "nas",
}  # fmt: skip
NOTA_DE = {
    TipoEmitido.FACTURA: TipoEmitido.NOTA_CREDITO, TipoEmitido.SOPORTE: TipoEmitido.NOTA_AJUSTE,
}  # fmt: skip
SOFTWARE_DE_PRUEBA = "00000000-0000-0000-0000-000000000000"
# Numeración que la DIAN publica para habilitarse; no sirve para facturar.
PRUEBA_DIAN = {
    "autorizacion": "18760000001", "inicio": date(2019, 1, 19), "fin": date(2030, 1, 19),
}  # fmt: skip
CLAVE_TECNICA_DE_PRUEBA = "fc8eac422eba16e22ffd8c6f94b3f40a6e38162c"
MAXIMO_LINEAS = 100


# ---------- Datos de la empresa y numeraciones ----------


def fiscales(ctx: s.Contexto) -> DatosFiscales | None:
    return ctx.db.scalar(ctx.listar(DatosFiscales))


def _fiscales(ctx: s.Contexto) -> DatosFiscales:
    datos = fiscales(ctx)
    if datos is None:
        raise s.ErrorNegocio("Primero guarda los datos fiscales de la empresa")
    return datos


def validar_lugar(direccion: str, municipio: str, codigo_postal: str) -> dict[str, str]:
    direccion = s._texto(direccion, "la dirección", 200, obligatorio=False)
    if municipio and municipio not in ubl.lugares()["municipios"]:
        raise s.ErrorNegocio("Escoge el municipio de la lista")
    if codigo_postal and not re.fullmatch(r"[0-9]{6}", codigo_postal):
        raise s.ErrorNegocio("El código postal lleva 6 números")
    if bool(direccion) != bool(municipio):
        raise s.ErrorNegocio("La dirección y el municipio van juntos")
    return {"direccion": direccion, "municipio": municipio, "codigo_postal": codigo_postal}


def validar_responsabilidades(codigos: list[str]) -> str:
    if any(c not in ubl.RESPONSABILIDADES for c in codigos):
        raise s.ErrorNegocio("Responsabilidad fiscal no válida")
    propias = [c for c in ubl.RESPONSABILIDADES if c in codigos and c != "R-99-PN"]
    return ";".join(propias) or "R-99-PN"


def guardar_fiscales(
    ctx: s.Contexto,
    *,
    direccion: str,
    municipio: str,
    codigo_postal: str,
    telefono: str,
    correo: str,
    responsabilidades: list[str],
    responsable_iva: bool,
) -> None:
    ctx.exigir("parametrizar")
    lugar = validar_lugar(direccion, municipio, codigo_postal)
    if not lugar["direccion"]:
        raise s.ErrorNegocio("Escribe la dirección y el municipio de la empresa")
    datos = fiscales(ctx) or DatosFiscales(empresa_id=ctx.empresa.id)
    for campo, valor in lugar.items():
        setattr(datos, campo, valor)
    datos.telefono = s._texto(telefono, "el teléfono", 30, obligatorio=False)
    try:
        datos.correo = normalizar_correo(correo)
    except ValueError as e:
        raise s.ErrorNegocio(str(e)) from e
    datos.responsabilidades = validar_responsabilidades(responsabilidades)
    datos.responsable_iva = responsable_iva
    ctx.db.add(datos)
    ctx.auditar(
        "editar", "datos fiscales", ctx.empresa.id,
        municipio=municipio, responsabilidades=datos.responsabilidades, iva=responsable_iva,
    )  # fmt: skip
    ctx.db.commit()


def guardar_software(
    ctx: s.Contexto, *, software_id: str, pin: str, set_pruebas: str, ambiente: str, nomina=False
) -> None:
    """Datos que entrega la DIAN al registrar el software propio, uno para cada servicio."""
    ctx.exigir("administrar")
    datos = _fiscales(ctx)
    if ambiente not in (ubl.PRUEBAS, ubl.PRODUCCION):
        raise s.ErrorNegocio("Escoge el ambiente")
    if ambiente == ubl.PRODUCCION and not config().dian_produccion:
        raise s.ErrorNegocio("El servidor todavía no permite el ambiente de producción")
    for valor, nombre in ((software_id, "identificador del software"), (set_pruebas, "set")):
        if valor and not re.fullmatch(r"[0-9a-fA-F-]{36}", valor.strip()):
            raise s.ErrorNegocio(f"El {nombre} tiene 36 caracteres, tal como lo muestra la DIAN")
    if not software_id:
        raise s.ErrorNegocio("Escribe el identificador del software")
    if pin and not re.fullmatch(r"[0-9]{5}", pin):
        raise s.ErrorNegocio("El PIN del software lleva 5 números")
    para = "nomina_" if nomina else ""
    if not pin and not getattr(datos, f"{para}pin"):
        raise s.ErrorNegocio("Escribe el PIN del software")
    setattr(datos, f"{para}software_id", software_id.strip())
    setattr(datos, f"{para}set_pruebas", set_pruebas.strip())
    setattr(datos, f"{para}ambiente", ambiente)
    if pin:
        setattr(datos, f"{para}pin", cifrar(USO, pin))
    ctx.auditar(
        "editar", "software DIAN", ctx.empresa.id, para="nómina" if nomina else "facturación",
        ambiente=ambiente, cambio_pin=bool(pin),
    )  # fmt: skip
    ctx.db.commit()


def cargar_certificado(ctx: s.Contexto, contenido: bytes, clave: str) -> None:
    ctx.exigir("administrar")
    datos = _fiscales(ctx)
    try:
        certificado = firma.abrir(contenido, clave)
    except firma.CertificadoInvalido as e:
        raise s.ErrorNegocio(str(e)) from e
    nit = ctx.empresa.nit.split("-")[0]
    if not certificado.de_prueba and nit not in certificado.propio.subject.rfc4514_string():
        raise s.ErrorNegocio(f"El certificado no está expedido para el NIT {nit}")
    _guardar_certificado(ctx, datos, certificado, contenido, clave)
    ctx.db.commit()


def _guardar_certificado(ctx, datos, certificado: firma.Certificado, contenido, clave) -> None:
    datos.certificado = cifrar(USO, contenido)
    datos.clave_certificado = cifrar(USO, clave)
    datos.titular = certificado.titular[:300]
    datos.certificado_vence = certificado.propio.not_valid_after_utc
    datos.certificado_de_prueba = certificado.de_prueba
    ctx.auditar(
        "cargar", "certificado", ctx.empresa.id, titular=datos.titular,
        vence=datos.certificado_vence.date(), de_prueba=certificado.de_prueba,
    )  # fmt: skip


def preparar_pruebas(ctx: s.Contexto) -> None:
    """Deja todo listo para ensayar sin comprar nada. No reemplaza lo que ya exista."""
    ctx.exigir("administrar")
    datos = _fiscales(ctx)
    if datos.ambiente != ubl.PRUEBAS:
        raise s.ErrorNegocio("La empresa ya está en producción")
    if not datos.titular:
        clave = uuid.uuid4().hex
        contenido = firma.crear_de_prueba(ctx.empresa.nombre, clave)
        _guardar_certificado(ctx, datos, firma.abrir(contenido, clave), contenido, clave)
    if not datos.software_id:
        datos.software_id, datos.pin = SOFTWARE_DE_PRUEBA, cifrar(USO, "12345")
    if not datos.nomina_software_id:
        datos.nomina_software_id = SOFTWARE_DE_PRUEBA
        datos.nomina_pin = cifrar(USO, "12345")
    existentes = {
        n.tipo
        for n in ctx.db.scalars(
            ctx.listar(Numeracion, Numeracion.ambiente == ubl.PRUEBAS, Numeracion.activa)
        )
    }
    for tipo, prefijo, desde, hasta in (
        (TipoEmitido.FACTURA, "SETP", 990000000, 995000000),
        (TipoEmitido.SOPORTE, "SEDS", 984000000, 985000000),
        (TipoEmitido.NOTA_CREDITO, "NC", 1, 999999999),
        (TipoEmitido.NOTA_AJUSTE, "NA", 1, 999999999),
    ):
        if tipo in existentes:
            continue
        del_rango = dict(PRUEBA_DIAN, autorizacion="") if tipo.es_nota else PRUEBA_DIAN
        clave = CLAVE_TECNICA_DE_PRUEBA if tipo == TipoEmitido.FACTURA else ""
        ctx.db.add(
            Numeracion(
                empresa_id=ctx.empresa.id, ambiente=ubl.PRUEBAS, tipo=tipo, prefijo=prefijo,
                desde=desde, hasta=hasta, siguiente=desde,
                clave_tecnica=cifrar(USO, clave) if clave else "", **del_rango,
            )
        )  # fmt: skip
    ctx.auditar("preparar_pruebas", "emision", ctx.empresa.id)
    ctx.db.commit()


def numeraciones(ctx: s.Contexto) -> list[Numeracion]:
    return list(
        ctx.db.scalars(
            ctx.listar(Numeracion).order_by(
                Numeracion.activa.desc(), Numeracion.tipo, Numeracion.id
            )
        )
    )


def agregar_numeracion(
    ctx: s.Contexto,
    *,
    tipo: str,
    prefijo: str,
    autorizacion: str,
    desde: int,
    hasta: int,
    inicio: date,
    fin: date,
    clave_tecnica: str,
) -> None:
    """Rango nuevo. Reemplaza al activo del mismo tipo en el ambiente actual."""
    ctx.exigir("parametrizar")
    datos = _fiscales(ctx)
    if tipo not in list(TipoEmitido):
        raise s.ErrorNegocio("Escoge para qué es la numeración")
    tipo, prefijo = TipoEmitido(tipo), prefijo.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{0,4}", prefijo):
        raise s.ErrorNegocio("El prefijo lleva hasta 4 letras o números")
    if not 0 < desde <= hasta <= 999_999_999_999:
        raise s.ErrorNegocio("Revisa el rango de números")
    if fin < inicio:
        raise s.ErrorNegocio("La vigencia termina antes de empezar")
    if tipo.es_nota:
        if not prefijo:
            raise s.ErrorNegocio("Las notas necesitan un prefijo propio")
        autorizacion = clave_tecnica = ""
    elif not re.fullmatch(r"[0-9]{10,20}", autorizacion.strip()):
        raise s.ErrorNegocio("Escribe el número de la autorización de la DIAN")
    if tipo == TipoEmitido.FACTURA and not re.fullmatch(r"[0-9a-fA-F]{20,100}", clave_tecnica):
        raise s.ErrorNegocio("Escribe la clave técnica que la DIAN asoció a la numeración")
    for otra in ctx.db.scalars(
        ctx.listar(
            Numeracion, Numeracion.tipo == tipo, Numeracion.ambiente == datos.ambiente
        ).with_for_update()
    ):
        if otra.prefijo == prefijo and desde <= otra.hasta and otra.desde <= hasta:
            raise s.ErrorNegocio("Ese rango se cruza con otro del mismo prefijo")
        otra.activa = False
    ctx.db.flush()
    ctx.db.add(
        Numeracion(
            empresa_id=ctx.empresa.id, ambiente=datos.ambiente, tipo=tipo, prefijo=prefijo,
            autorizacion=autorizacion.strip(), desde=desde, hasta=hasta, inicio=inicio, fin=fin,
            siguiente=desde, clave_tecnica=cifrar(USO, clave_tecnica) if clave_tecnica else "",
        )
    )  # fmt: skip
    ctx.auditar(
        "crear", "numeracion", prefijo, tipo=tipo.value, desde=desde, hasta=hasta, fin=fin
    )  # fmt: skip
    ctx.db.commit()


def pendientes(ctx: s.Contexto) -> list[str]:
    """Lo que falta para poder emitir."""
    datos = fiscales(ctx)
    if datos is None:
        return ["Datos fiscales de la empresa", "Software propio", "Certificado", "Numeraciones"]
    falta = []
    if not (datos.software_id and datos.pin):
        falta.append("Identificador y PIN del software")
    if not datos.titular:
        falta.append("Certificado para firmar")
    elif datos.certificado_vence <= datetime.now(UTC):
        falta.append("El certificado está vencido")
    tipos = {n.tipo for n in numeraciones(ctx) if n.activa and n.ambiente == datos.ambiente}
    if TipoEmitido.FACTURA not in tipos:
        falta.append("Numeración para facturas")
    if TipoEmitido.SOPORTE not in tipos:
        falta.append("Numeración para documentos soporte")
    return falta


# ---------- Emitir ----------


@dataclass
class DatosEmision:
    ficha: uuid.UUID
    tipo: TipoEmitido
    tercero_id: int
    vence: date
    medio_pago: str
    lineas: list[ubl.Linea]
    nota: str = ""
    concepto_id: int | None = None
    contrato_id: int | None = None
    tarifas: list[int] = field(default_factory=list)
    # Cuenta de cobro que respalda el documento soporte.
    documento_id: int | None = None


def _separar(identificacion: str, tipo: str) -> tuple[str, str]:
    numero, _, digito = identificacion.partition("-")
    if not digito and numero.isdigit():
        digito = str(s.digito_verificacion(numero))
    return numero, digito


def _parte_empresa(ctx: s.Contexto, d: DatosFiscales) -> ubl.Parte:
    numero, digito = _separar(ctx.empresa.nit, "NIT")
    return ubl.Parte(
        nombre=ctx.empresa.nombre, identificacion=numero, tipo_identificacion="31", digito=digito,
        natural=False, responsable_iva=d.responsable_iva, responsabilidades=d.responsabilidades,
        direccion=d.direccion, municipio=d.municipio, codigo_postal=d.codigo_postal,
        telefono=d.telefono, correo=d.correo,
    )  # fmt: skip


def _parte_tercero(t: Tercero, tipo: TipoEmitido) -> ubl.Parte:
    faltan = []
    if not t.municipio:
        faltan.append("la dirección y el municipio")
    if tipo.es_compra and not t.codigo_postal:
        faltan.append("el código postal")
    if not tipo.es_compra and not t.correo:
        faltan.append("el correo")
    if faltan:
        raise s.ErrorNegocio(f"Completa en Terceros {' y '.join(faltan)} de {t.nombre}")
    numero, digito = _separar(t.identificacion, t.tipo_identificacion)
    codigo = CODIGO_IDENTIFICACION[t.tipo_identificacion]
    if tipo.es_compra:
        # Al vendedor residente la DIAN lo identifica por el NIT de su RUT.
        if t.tipo_identificacion not in ("NIT", "CC") or not digito:
            raise s.ErrorNegocio(
                f"{t.nombre} debe estar identificado con NIT o cédula para el documento soporte"
            )
        codigo = "31"
    return ubl.Parte(
        nombre=t.nombre, identificacion=numero, tipo_identificacion=codigo, digito=digito,
        natural=t.persona_natural or t.tipo_identificacion != "NIT",
        responsable_iva=t.responsable_iva, responsabilidades=t.responsabilidades,
        direccion=t.direccion, municipio=t.municipio, codigo_postal=t.codigo_postal,
        telefono=t.telefono, correo=t.correo,
    )  # fmt: skip


def _validar_lineas(lineas: list[ubl.Linea], tipo: TipoEmitido, iva_permitido: bool) -> None:
    if not lineas:
        raise s.ErrorNegocio("Escribe al menos un producto o servicio")
    if len(lineas) > MAXIMO_LINEAS:
        raise s.ErrorNegocio(f"Un documento admite máximo {MAXIMO_LINEAS} renglones")
    for i, x in enumerate(lineas, 1):
        x.descripcion = s._texto(x.descripcion, f"la descripción del renglón {i}", 300)
        # Un carácter de control rompería el XML.
        x.descripcion = re.sub(r"[\x00-\x1f\x7f]+", " ", x.descripcion)
        x.codigo = s._texto(x.codigo or f"{i:03d}", f"el código del renglón {i}", 30)
        if not re.fullmatch(r"[\w .-]+", x.codigo):
            raise s.ErrorNegocio(f"El código del renglón {i} solo lleva letras y números")
        if x.unidad not in ubl.UNIDADES:
            raise s.ErrorNegocio(f"Escoge la unidad del renglón {i}")
        if not 0 < x.cantidad <= 1_000_000 or x.precio <= 0:
            raise s.ErrorNegocio(f"Revisa la cantidad y el valor del renglón {i}")
        if x.tarifa_iva is not None and tipo.es_compra:
            raise s.ErrorNegocio("El documento soporte no lleva IVA: el vendedor no es responsable")
        if x.tarifa_iva and not iva_permitido:
            raise s.ErrorNegocio("La empresa no es responsable de IVA: no puede cobrarlo")
        if x.subtotal <= 0:
            raise s.ErrorNegocio(f"El renglón {i} da cero")
    if sum((x.subtotal + x.iva for x in lineas), Decimal(0)) > MAXIMO:
        raise s.ErrorNegocio("El valor es demasiado grande")


def _numeracion(ctx: s.Contexto, tipo: TipoEmitido, ambiente: str) -> Numeracion:
    """Bloquea el rango: dos personas a la vez reciben números distintos y seguidos."""
    n = ctx.db.scalar(
        ctx.listar(
            Numeracion, Numeracion.tipo == tipo, Numeracion.ambiente == ambiente, Numeracion.activa
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if n is None:
        raise s.ErrorNegocio("Falta la numeración para este documento en los ajustes de emisión")
    if n.siguiente > n.hasta:
        raise s.ErrorNegocio(f"Se acabaron los números {n.prefijo}. Pide otro rango a la DIAN")
    if not n.inicio <= s.hoy() <= n.fin:
        raise s.ErrorNegocio(f"La numeración {n.prefijo} no está vigente")
    return n


def abrir_certificado(datos: DatosFiscales, ambiente: str) -> firma.Certificado:
    if not datos.titular:
        raise s.ErrorNegocio("Falta el certificado para firmar")
    try:
        certificado = firma.abrir(
            descifrar(USO, datos.certificado), descifrar(USO, datos.clave_certificado).decode()
        )
    except firma.CertificadoInvalido as e:
        raise s.ErrorNegocio(str(e)) from e
    if ambiente == ubl.PRODUCCION and certificado.de_prueba:
        raise s.ErrorNegocio("En producción se necesita un certificado comprado a una entidad")
    return certificado


def _firmar(ctx: s.Contexto, e: Emitido, n: Numeracion, datos: DatosFiscales, t: Tercero) -> None:
    """Arma, firma y guarda el XML y el PDF con la hora de este momento."""
    if not (datos.software_id and datos.pin):
        raise s.ErrorNegocio("Falta el identificador y el PIN del software")
    certificado = abrir_certificado(datos, datos.ambiente)
    momento = datetime.now(s.BOGOTA).replace(microsecond=0)
    referencia = None
    if e.referencia_id:
        original = ctx.obtener(Emitido, e.referencia_id)
        referencia = ubl.Referencia(
            original.numero, original.codigo, original.momento.astimezone(s.BOGOTA).date(), e.nota
        )
    comprobante = ubl.Comprobante(
        tipo=e.tipo, numero=e.numero, prefijo=n.prefijo, momento=momento,
        vence=max(e.vence, momento.date()), medio_pago=e.medio_pago, ambiente=e.ambiente,
        emisor=_parte_empresa(ctx, datos), tercero=_parte_tercero(t, e.tipo),
        lineas=_leer_lineas(e.lineas), software_id=datos.software_id,
        pin=descifrar(USO, datos.pin).decode(),
        clave_tecnica=descifrar(USO, n.clave_tecnica).decode() if n.clave_tecnica else "",
        nota="" if e.tipo.es_nota else e.nota,
        autorizacion=None if e.tipo.es_nota else ubl.Autorizacion(
            n.autorizacion, n.prefijo, n.desde, n.hasta, n.inicio, n.fin
        ),
        referencia=referencia,
    )  # fmt: skip
    e.codigo = ubl.codigo_unico(comprobante)
    e.momento, e.vence = momento, comprobante.vence
    e.de_prueba = certificado.de_prueba
    e.xml = firma.firmar(ubl.armar(comprobante, e.codigo), certificado, momento)
    e.pdf = crear_pdf(
        comprobante, e.codigo, prueba=e.de_prueba or e.ambiente == ubl.PRUEBAS
    )  # fmt: skip
    e.estado, e.seguimiento, e.respuesta = EstadoEmitido.FIRMADO, "", ""


def _guardar_lineas(lineas: list[ubl.Linea]) -> list[dict]:
    return [
        {k: v if v is None or k == "concepto_id" else str(v) for k, v in asdict(x).items()}
        for x in lineas
    ]


def _leer_lineas(lineas: list[dict]) -> list[ubl.Linea]:
    return [
        ubl.Linea(
            descripcion=x["descripcion"], codigo=x["codigo"], cantidad=Decimal(x["cantidad"]),
            unidad=x["unidad"], precio=Decimal(x["precio"]),
            tarifa_iva=None if x["tarifa_iva"] is None else Decimal(x["tarifa_iva"]),
            concepto_id=x.get("concepto_id"),
        )
        for x in lineas
    ]  # fmt: skip


def emitir(ctx: s.Contexto, d: DatosEmision) -> Emitido:
    """Numera, firma y guarda. No envía nada a la DIAN."""
    ctx.exigir("registrar")
    previo = ctx.db.scalar(ctx.listar(Emitido, Emitido.ficha == d.ficha))
    if previo:
        return previo
    if d.tipo.es_nota:
        raise s.ErrorNegocio("La nota se hace desde el documento que anula")
    datos = _fiscales(ctx)
    tercero = ctx.obtener(Tercero, d.tercero_id)
    _validar_lineas(d.lineas, d.tipo, datos.responsable_iva)
    if d.medio_pago not in ubl.MEDIOS_PAGO:
        raise s.ErrorNegocio("Escoge el medio de pago")
    if d.vence < s.hoy():
        raise s.ErrorNegocio("El vencimiento no puede ser anterior a hoy")
    subtotal = sum((x.subtotal for x in d.lineas), Decimal(0))
    iva = sum((x.iva for x in d.lineas), Decimal(0))
    concepto_id = None
    if d.tipo == TipoEmitido.SOPORTE:
        _validar_soporte(ctx, d, tercero, subtotal)
    else:
        for x in d.lineas:
            x.concepto_id = x.concepto_id or d.concepto_id
            if ctx.obtener(Concepto, x.concepto_id or 0).tipo != TipoConcepto.INGRESO:
                raise s.ErrorNegocio("Escoge un producto de los que se venden")
        concepto_id = d.lineas[0].concepto_id
        # Se comprueba antes de firmar que después pueda entrar a la cartera.
        s.revisar_venta(ctx, tercero, d.contrato_id, d.tarifas, subtotal, iva)
    n = _numeracion(ctx, d.tipo, datos.ambiente)
    emitido = Emitido(
        empresa_id=ctx.empresa.id, ficha=d.ficha, tipo=d.tipo, ambiente=datos.ambiente,
        numeracion_id=n.id, numero=f"{n.prefijo}{n.siguiente}", tercero_id=tercero.id,
        concepto_id=concepto_id, contrato_id=d.contrato_id, tarifas=d.tarifas,
        documento_id=d.documento_id, vence=d.vence, medio_pago=d.medio_pago,
        nota=s._texto(d.nota, "la nota", 500, obligatorio=False),
        lineas=_guardar_lineas(d.lineas), subtotal=subtotal, iva=iva, total=subtotal + iva,
        creado_por=ctx.usuario.id,
    )  # fmt: skip
    _emitir(ctx, emitido, n, datos, tercero)
    return emitido


def _emitir(ctx: s.Contexto, e: Emitido, n: Numeracion, datos: DatosFiscales, t: Tercero) -> None:
    _firmar(ctx, e, n, datos, t)
    n.siguiente += 1
    ctx.db.add(e)
    ctx.db.flush()
    ctx.auditar(
        "emitir", "emitido", e.id, tipo=e.tipo.value, numero=e.numero, tercero=t.nombre,
        total=e.total, codigo=e.codigo, ambiente=e.ambiente,
    )  # fmt: skip
    ctx.db.commit()


def _validar_soporte(ctx: s.Contexto, d: DatosEmision, tercero: Tercero, subtotal: Decimal) -> None:
    cuenta = ctx.obtener(Documento, d.documento_id or 0, bloquear=True)
    if cuenta.tipo != TipoDocumento.CUENTA_COBRO or cuenta.estado != Estado.APROBADA:
        raise s.ErrorNegocio("El documento soporte se hace desde una cuenta de cobro aprobada")
    if cuenta.tercero_id != tercero.id or cuenta.subtotal != subtotal:
        raise s.ErrorNegocio("El vendedor y el valor deben ser los de la cuenta de cobro")
    if cuenta.documento_soporte:
        raise s.ErrorNegocio(f"Esta cuenta ya tiene el soporte {cuenta.documento_soporte}")
    otros = ctx.db.scalars(
        ctx.listar(
            Emitido, Emitido.documento_id == cuenta.id, Emitido.tipo == TipoEmitido.SOPORTE
        ).options(selectinload(Emitido.nota_que_anula))
    )  # fmt: skip
    if vivo := next((x for x in otros if x.nota_que_anula is None), None):
        raise s.ErrorNegocio(f"Ya se firmó el soporte {vivo.numero} para esta cuenta")


def anular(ctx: s.Contexto, id_: int, ficha: uuid.UUID, motivo: str) -> Emitido:
    """Firma la nota que anula el documento completo y anula lo que haya en la cartera."""
    ctx.exigir("administrar")
    previo = ctx.db.scalar(ctx.listar(Emitido, Emitido.ficha == ficha))
    if previo:
        return previo
    original = ctx.obtener(Emitido, id_, bloquear=True)
    if original.tipo.es_nota:
        raise s.ErrorNegocio("Una nota no se anula con otra nota")
    if ctx.db.scalar(ctx.listar(Emitido, Emitido.referencia_id == original.id)):
        raise s.ErrorNegocio("Este documento ya tiene una nota que lo anula")
    datos = _fiscales(ctx)
    if original.ambiente != datos.ambiente:
        raise s.ErrorNegocio("El documento es de otro ambiente")
    if original.ambiente == ubl.PRODUCCION and original.estado != EstadoEmitido.ACEPTADO:
        raise s.ErrorNegocio("Solo se anulan documentos que la DIAN ya aceptó")
    motivo = re.sub(r"[\x00-\x1f\x7f]+", " ", s._texto(motivo, "el motivo", 300))
    registrado = original.documento_id and ctx.obtener(Documento, original.documento_id)
    if (
        original.tipo == TipoEmitido.FACTURA
        and registrado
        and registrado.estado == Estado.APROBADA
        and registrado.pagado
    ):
        raise s.ErrorNegocio(f"Primero reversa los pagos de {registrado.codigo}")
    tipo = NOTA_DE[original.tipo]
    n = _numeracion(ctx, tipo, datos.ambiente)
    nota = Emitido(
        empresa_id=ctx.empresa.id, ficha=ficha, tipo=tipo, ambiente=datos.ambiente,
        numeracion_id=n.id, numero=f"{n.prefijo}{n.siguiente}", tercero_id=original.tercero_id,
        referencia_id=original.id, vence=s.hoy(), medio_pago=original.medio_pago, nota=motivo,
        lineas=original.lineas, subtotal=original.subtotal, iva=original.iva, total=original.total,
        creado_por=ctx.usuario.id,
    )  # fmt: skip
    _emitir(ctx, nota, n, datos, ctx.obtener(Tercero, original.tercero_id))
    if nota.ambiente == ubl.PRUEBAS:
        _aplicar_nota(ctx, nota)
    return nota


def _aplicar_nota(ctx: s.Contexto, nota: Emitido) -> None:
    original = ctx.obtener(Emitido, nota.referencia_id)
    if original.documento_id is None:
        return
    documento = ctx.obtener(Documento, original.documento_id)
    if original.tipo == TipoEmitido.FACTURA and documento.estado == Estado.APROBADA:
        s.anular(ctx, documento.id, f"Nota crédito {nota.numero}: {nota.nota}", sistema=True)
    elif documento.documento_soporte == original.numero:
        # La cuenta de cobro sigue viva y vuelve a necesitar documento soporte.
        documento.documento_soporte = ""
        ctx.auditar(
            "quitar_documento_soporte", "documento", documento.id,
            codigo=documento.codigo, nota=nota.numero,
        )  # fmt: skip
        ctx.db.commit()


def refirmar(ctx: s.Contexto, id_: int) -> Emitido:
    """Vuelve a armar y firmar con el mismo número lo que la DIAN rechazó o nunca recibió."""
    ctx.exigir("registrar")
    e = ctx.obtener(Emitido, id_, bloquear=True)
    if e.estado not in (EstadoEmitido.FIRMADO, EstadoEmitido.RECHAZADO):
        raise s.ErrorNegocio("Consulta primero qué respondió la DIAN sobre este documento")
    datos = _fiscales(ctx)
    if e.ambiente != datos.ambiente:
        raise s.ErrorNegocio("El documento es de otro ambiente")
    if ctx.db.scalar(ctx.listar(Emitido, Emitido.referencia_id == e.id)):
        raise s.ErrorNegocio("Este documento ya tiene una nota que lo anula")
    _firmar(
        ctx, e, ctx.obtener(Numeracion, e.numeracion_id), datos, ctx.obtener(Tercero, e.tercero_id)
    )
    ctx.auditar("firmar_de_nuevo", "emitido", e.id, numero=e.numero, codigo=e.codigo)
    ctx.db.commit()
    return e


# ---------- Cartera ----------


def registrar(ctx: s.Contexto, id_: int) -> Documento:
    """Lleva la factura a cuentas por cobrar o anota el soporte en la cuenta de cobro."""
    ctx.exigir("registrar")
    e = ctx.obtener(Emitido, id_, bloquear=True)
    if e.tipo.es_nota:
        raise s.ErrorNegocio("Las notas no se registran en la cartera")
    if ctx.db.scalar(ctx.listar(Emitido, Emitido.referencia_id == e.id)):
        raise s.ErrorNegocio("Este documento está anulado")
    if e.ambiente == ubl.PRODUCCION and e.estado != EstadoEmitido.ACEPTADO:
        raise s.ErrorNegocio("Se registra cuando la DIAN lo acepte")
    if e.tipo == TipoEmitido.SOPORTE:
        s.registrar_documento_soporte(ctx, e.documento_id, e.numero)
        return ctx.obtener(Documento, e.documento_id)
    if e.documento_id:
        return ctx.obtener(Documento, e.documento_id)
    fecha = e.momento.astimezone(s.BOGOTA).date()
    partes: dict[int, Decimal] = {}
    for x in _leer_lineas(e.lineas):
        de = x.concepto_id or e.concepto_id
        partes[de] = partes.get(de, Decimal(0)) + x.subtotal
    documento = s.guardar_documento(
        ctx,
        s.DatosDocumento(
            ficha=uuid.uuid5(e.ficha, "cartera"), tipo=TipoDocumento.FACTURA_EMITIDA,
            tercero_id=e.tercero_id, concepto_id=e.concepto_id, numero=e.numero,
            descripcion="; ".join(x["descripcion"] for x in e.lineas)[:2000],
            fecha=fecha, vence=max(e.vence, fecha), subtotal=e.subtotal, iva=e.iva,
            tarifas=e.tarifas, contrato_id=e.contrato_id,
            partes=list(partes.items()) if len(partes) > 1 else [],
        ),
    )  # fmt: skip
    e.documento_id = documento.id
    ctx.db.commit()
    return documento


# ---------- DIAN ----------


def puede_enviar(e: Emitido) -> str:
    """Vacío si se puede enviar. Si no, la razón."""
    cfg = config()
    if not cfg.dian_envio:
        return "El envío a la DIAN está apagado en el servidor"
    if e.ambiente == ubl.PRODUCCION and not cfg.dian_produccion:
        return "El servidor todavía no permite el ambiente de producción"
    if e.de_prueba:
        return "Está firmado con un certificado de prueba, que la DIAN no acepta"
    return ""


def nombre_archivo(ctx: s.Contexto, e: Emitido) -> str:
    nit = ctx.empresa.nit.split("-")[0]
    # 000 significa software propio. El consecutivo va en hexadecimal.
    return f"{CODIGO_ARCHIVO[e.tipo]}{nit:0>10}000{e.momento.astimezone(s.BOGOTA):%y}{e.id:08x}"


def _cargar(ctx: s.Contexto, id_: int) -> Emitido:
    e = ctx.db.scalar(
        ctx.listar(Emitido, Emitido.id == id_)
        .options(undefer(Emitido.xml))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if e is None:
        raise s.NoExiste
    if razon := puede_enviar(e):
        raise s.ErrorNegocio(razon)
    return e


def enviar(ctx: s.Contexto, id_: int, transporte=None) -> Emitido:
    ctx.exigir("registrar")
    e = _cargar(ctx, id_)
    if e.estado != EstadoEmitido.FIRMADO:
        raise s.ErrorNegocio("Este documento ya se envió. Consulta su estado")
    if e.momento.astimezone(s.BOGOTA).date() != s.hoy():
        raise s.ErrorNegocio("Se firmó otro día. Fírmalo de nuevo antes de enviarlo")
    datos = _fiscales(ctx)
    servicio = dian.Servicio(abrir_certificado(datos, e.ambiente), e.ambiente, transporte)
    # Queda marcado antes de llamar: si algo se corta, se consulta en vez de repetir el envío.
    e.estado = EstadoEmitido.ENVIADO
    ctx.auditar("enviar", "emitido", e.id, numero=e.numero, ambiente=e.ambiente)
    nombre, xml = nombre_archivo(ctx, e), e.xml
    set_pruebas = datos.set_pruebas if e.ambiente == ubl.PRUEBAS else ""
    ctx.db.commit()
    try:
        respuesta = servicio.enviar(nombre, xml, set_pruebas)
    except dian.SinRespuesta as error:
        respuesta = dian.Respuesta(None, str(error))
    return _anotar(ctx, id_, respuesta)


def consultar(ctx: s.Contexto, id_: int, transporte=None) -> Emitido:
    ctx.exigir("registrar")
    e = _cargar(ctx, id_)
    if e.estado != EstadoEmitido.ENVIADO:
        raise s.ErrorNegocio("Este documento no está esperando respuesta")
    servicio = dian.Servicio(abrir_certificado(_fiscales(ctx), e.ambiente), e.ambiente, transporte)
    codigo, seguimiento = e.codigo, e.seguimiento
    ctx.db.commit()
    try:
        respuesta = servicio.consultar(codigo, seguimiento)
    except dian.SinRespuesta as error:
        respuesta = dian.Respuesta(None, str(error))
    return _anotar(ctx, id_, respuesta)


def _anotar(ctx: s.Contexto, id_: int, r: dian.Respuesta) -> Emitido:
    e = ctx.obtener(Emitido, id_, bloquear=True)
    if e.estado != EstadoEmitido.ENVIADO:
        ctx.db.commit()
        return e
    e.respuesta = r.texto.replace("\x00", "")[:5000]
    e.seguimiento = r.seguimiento or e.seguimiento
    if r.valido is not None:
        e.estado = EstadoEmitido.ACEPTADO if r.valido else EstadoEmitido.RECHAZADO
    ctx.auditar("respuesta_dian", "emitido", e.id, numero=e.numero, estado=e.estado.value)
    ctx.db.commit()
    if e.estado == EstadoEmitido.ACEPTADO and e.ambiente == ubl.PRODUCCION:
        if e.tipo.es_nota:
            _aplicar_nota(ctx, e)
        else:
            registrar(ctx, e.id)
    return e


def destrabar(ctx: s.Contexto, id_: int) -> None:
    """Permite reenviar algo que la DIAN no encuentra después de un corte."""
    ctx.exigir("administrar")
    e = ctx.obtener(Emitido, id_, bloquear=True)
    if e.estado != EstadoEmitido.ENVIADO:
        raise s.ErrorNegocio("Este documento no está esperando respuesta")
    e.estado = EstadoEmitido.FIRMADO
    ctx.auditar("permitir_reenvio", "emitido", e.id, numero=e.numero)
    ctx.db.commit()


# ---------- Consultas ----------


def listar(ctx: s.Contexto, *filtros) -> list[Emitido]:
    return list(
        ctx.db.scalars(
            ctx.listar(Emitido, *filtros)
            .options(
                selectinload(Emitido.tercero), selectinload(Emitido.referencia),
                selectinload(Emitido.nota_que_anula), selectinload(Emitido.documento),
            )
            .order_by(Emitido.id.desc())
            .limit(500)
        )
    )  # fmt: skip


def archivo(ctx: s.Contexto, id_: int, formato: str) -> bytes:
    if formato not in ("xml", "pdf"):
        raise s.NoExiste
    e = ctx.db.scalar(
        ctx.listar(Emitido, Emitido.id == id_).options(undefer(getattr(Emitido, formato)))
    )
    if e is None:
        raise s.NoExiste
    return getattr(e, formato)
