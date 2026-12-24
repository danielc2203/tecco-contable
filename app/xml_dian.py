"""Lee el XML de una factura electrónica de la DIAN (UBL 2.1, anexo técnico 1.9).

El archivo viene de afuera: se limita su tamaño y se rechazan las entidades y los DTD.
Leerlo no prueba que sea auténtico; para eso está la consulta del CUFE en la DIAN.
"""

import re
import zipfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

from app.dinero import CENTAVO, MAXIMO, pesos
from app.servicios import digito_verificacion

NS = {
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}
MAXIMO_XML = 3 * 1024 * 1024
MAXIMO_PDF = 10 * 1024 * 1024
MAXIMO_ARCHIVOS = 60
TIPOS_IDENTIFICACION = {"13": "CC", "22": "CE", "31": "NIT", "41": "PAS", "48": "PPT"}


class XmlInvalido(ValueError):
    """El mensaje se le muestra al usuario."""


@dataclass
class Parte:
    tipo_identificacion: str
    identificacion: str
    nombre: str
    correo: str


@dataclass
class FacturaLeida:
    cufe: str
    numero: str
    emisor: Parte
    receptor: Parte
    descripcion: str
    fecha: date
    vence: date
    subtotal: Decimal
    iva: Decimal
    otros: Decimal


def separar(nombre: str, contenido: bytes) -> list[tuple[str, bytes, bytes | None]]:
    """Devuelve (nombre, xml, pdf) por cada XML. El PDF solo si el ZIP trae una única factura."""
    if not contenido.startswith(b"PK\x03\x04"):
        return [(nombre, contenido, None)]
    try:
        with zipfile.ZipFile(BytesIO(contenido)) as z:
            entradas = [i for i in z.infolist() if not i.is_dir()]
            if len(entradas) > MAXIMO_ARCHIVOS:
                raise XmlInvalido(f"El ZIP trae más de {MAXIMO_ARCHIVOS} archivos")
            xml = [i for i in entradas if i.filename.lower().endswith(".xml")]
            pdf = [i for i in entradas if i.filename.lower().endswith(".pdf")]
            if not xml:
                raise XmlInvalido("El ZIP no trae ningún XML")
            # file_size es lo que zipfile lee como máximo, así que acota una bomba de compresión.
            if any(i.file_size > MAXIMO_XML for i in xml):
                raise XmlInvalido("Un XML del ZIP es demasiado grande")
            anexo = None
            if len(xml) == len(pdf) == 1 and pdf[0].file_size <= MAXIMO_PDF:
                anexo = z.read(pdf[0])
                if not anexo.startswith(b"%PDF-"):
                    anexo = None
            return [(i.filename.rsplit("/", 1)[-1], z.read(i), anexo) for i in xml]
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError) as e:
        raise XmlInvalido("El ZIP está dañado o tiene contraseña") from e


def _raiz(contenido: bytes | str):
    if len(contenido) > MAXIMO_XML:
        raise XmlInvalido("El XML es demasiado grande")
    try:
        return fromstring(contenido, forbid_dtd=True)
    except (ParseError, DefusedXmlException, ValueError, LookupError) as e:
        raise XmlInvalido("El archivo no es un XML válido") from e


def _nombre(elemento) -> str:
    return elemento.tag.rsplit("}", 1)[-1]


def _texto(elemento, ruta: str) -> str:
    # PostgreSQL no guarda el carácter nulo y los demás de control estorban en pantalla.
    return re.sub(r"[\x00-\x1f\s]+", " ", elemento.findtext(ruta, "", NS)).strip()


def _valor(elemento, ruta: str) -> Decimal:
    texto = _texto(elemento, ruta)
    try:
        valor = Decimal(texto or "0")
        if not valor.is_finite() or not 0 <= valor <= MAXIMO:
            raise InvalidOperation
        return valor.quantize(CENTAVO)
    except InvalidOperation as e:
        raise XmlInvalido(f"El XML trae un valor que no se entiende: {texto[:30]}") from e


def _fecha(texto: str) -> date:
    try:
        return date.fromisoformat(texto[:10])
    except ValueError as e:
        raise XmlInvalido("El XML trae una fecha no válida") from e


def _parte(raiz, rol: str) -> Parte:
    parte = raiz.find(f"cac:{rol}/cac:Party", NS)
    codigo = parte.find("cac:PartyTaxScheme/cbc:CompanyID", NS) if parte is not None else None
    if codigo is None or not (codigo.text or "").strip():
        raise XmlInvalido("El XML no identifica al emisor o al cliente")
    numero = re.sub(r"[.\s-]", "", codigo.text).upper()
    tipo = TIPOS_IDENTIFICACION.get(codigo.get("schemeName", ""), "")
    if tipo == "NIT":
        if not re.fullmatch(r"\d{6,15}", numero):
            raise XmlInvalido("El XML trae un NIT no válido")
        numero = f"{numero}-{digito_verificacion(numero)}"
    nombre = _texto(parte, "cac:PartyTaxScheme/cbc:RegistrationName") or _texto(
        parte, "cac:PartyName/cbc:Name"
    )
    return Parte(
        tipo, numero[:20], nombre[:200], _texto(parte, "cac:Contact/cbc:ElectronicMail")[:254]
    )


def leer(contenido: bytes) -> FacturaLeida:
    raiz = _raiz(contenido)
    if _nombre(raiz) == "AttachedDocument":
        # El contenedor que se envía por correo lleva la factura como texto.
        interior = raiz.findtext(
            "cac:Attachment/cac:ExternalReference/cbc:Description", "", NS
        ).strip()
        raiz = _raiz(re.sub(r"^<\?xml[^>]*\?>", "", interior))
    if _nombre(raiz) in ("CreditNote", "DebitNote"):
        raise XmlInvalido("Es una nota crédito o débito. Por ahora solo se leen facturas")
    if _nombre(raiz) != "Invoice":
        raise XmlInvalido("El XML no es una factura electrónica")
    if _texto(raiz, "cbc:InvoiceTypeCode") not in ("01", "02", "03", "04"):
        raise XmlInvalido("El XML no es una factura de venta")
    if (moneda := _texto(raiz, "cbc:DocumentCurrencyCode")) != "COP":
        raise XmlInvalido(f"La factura está en {moneda[:10]}. Regístrala a mano en pesos")
    cufe = _texto(raiz, "cbc:UUID").lower()
    if not re.fullmatch(r"[0-9a-f]{96}", cufe):
        raise XmlInvalido("La factura no trae un CUFE válido")
    numero = _texto(raiz, "cbc:ID")
    if not 0 < len(numero) <= 40:
        raise XmlInvalido("La factura no trae número")

    fecha = _fecha(_texto(raiz, "cbc:IssueDate"))
    vence = fecha
    for medio in raiz.findall("cac:PaymentMeans", NS):
        # 2 es crédito. De contado la factura vence el mismo día.
        if _texto(medio, "cbc:ID") == "2" and (limite := _texto(medio, "cbc:PaymentDueDate")):
            vence = max(vence, _fecha(limite))

    total = _valor(raiz, "cac:LegalMonetaryTotal/cbc:PayableAmount")
    lineas = _valor(raiz, "cac:LegalMonetaryTotal/cbc:LineExtensionAmount")
    iva = sum(
        (
            _valor(s, "cbc:TaxAmount")
            for t in raiz.findall("cac:TaxTotal", NS)
            for s in t.findall("cac:TaxSubtotal", NS)
            if _texto(s, "cac:TaxCategory/cac:TaxScheme/cbc:ID") == "01"
        ),
        Decimal(0),
    )
    subtotal = total - iva
    if subtotal <= 0:
        raise XmlInvalido(f"El total de la factura, {pesos(total)}, no alcanza a cubrir su IVA")
    productos = [
        texto
        for linea in raiz.findall("cac:InvoiceLine", NS)[:20]
        if (texto := _texto(linea, "cac:Item/cbc:Description"))
    ]
    return FacturaLeida(
        cufe=cufe,
        numero=numero,
        emisor=_parte(raiz, "AccountingSupplierParty"),
        receptor=_parte(raiz, "AccountingCustomerParty"),
        descripcion="; ".join(productos)[:500] or f"Factura {numero}",
        fecha=fecha,
        vence=vence,
        subtotal=subtotal,
        iva=iva,
        otros=subtotal - lineas,
    )
