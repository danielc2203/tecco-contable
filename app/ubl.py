"""Arma el XML UBL 2.1 que pide la DIAN y calcula su código único.

Sigue el anexo técnico 1.9 de la factura electrónica y el 1.1 del documento soporte.
Aquí no hay base de datos: recibe todos los datos ya validados.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

from lxml import etree

from app.dinero import CENTAVO
from app.models import TipoEmitido as Tipo


def algoritmo(tipo: Tipo) -> str:
    if tipo.es_compra:
        return "CUDS-SHA384"
    return "CUFE-SHA384" if tipo == Tipo.FACTURA else "CUDE-SHA384"


PERFIL = {
    Tipo.FACTURA: "DIAN 2.1: Factura Electrónica de Venta",
    Tipo.SOPORTE: "DIAN 2.1: documento soporte en adquisiciones efectuadas a no obligados a "
    "facturar.",
    Tipo.NOTA_CREDITO: "DIAN 2.1: Nota Crédito de Factura Electrónica de Venta",
    Tipo.NOTA_AJUSTE: "DIAN 2.1: Nota de ajuste al documento soporte en adquisiciones efectuadas "
    "a sujetos no obligados a expedir factura o documento equivalente",
}
CODIGO = {
    Tipo.FACTURA: "01", Tipo.SOPORTE: "05", Tipo.NOTA_CREDITO: "91", Tipo.NOTA_AJUSTE: "95",
}  # fmt: skip
# Procedencia del vendedor (10: residente) o tipo de operación (10: estándar, 20: con factura).
OPERACION = {
    Tipo.FACTURA: "10", Tipo.SOPORTE: "10", Tipo.NOTA_CREDITO: "20", Tipo.NOTA_AJUSTE: "10",
}  # fmt: skip
CONCEPTO_ANULACION = "2"
PRUEBAS, PRODUCCION = "2", "1"
NIT_DIAN = "800197268"
AGENCIA = {
    "schemeAgencyID": "195",
    "schemeAgencyName": "CO, DIAN (Dirección de Impuestos y Aduanas Nacionales)",
}
RAIZ = "urn:oasis:names:specification:ubl:schema:xsd:"
NS = {
    "cac": RAIZ + "CommonAggregateComponents-2",
    "cbc": RAIZ + "CommonBasicComponents-2",
    "ext": RAIZ + "CommonExtensionComponents-2",
    "ds": "http://www.w3.org/2000/09/xmldsig#",
    "sts": "dian:gov:co:facturaelectronica:Structures-2-1",
    "xades": "http://uri.etsi.org/01903/v1.3.2#",
    "xades141": "http://uri.etsi.org/01903/v1.4.1#",
}
RESPONSABILIDADES = {
    "O-13": "Gran contribuyente",
    "O-15": "Autorretenedor",
    "O-23": "Agente de retención de IVA",
    "O-47": "Régimen simple de tributación",
    "R-99-PN": "No aplica",
}
MEDIOS_PAGO = {
    "47": "Transferencia bancaria", "42": "Consignación bancaria", "10": "Efectivo",
    "20": "Cheque", "48": "Tarjeta crédito", "49": "Tarjeta débito", "1": "Sin definir",
}  # fmt: skip
UNIDADES = {"94": "Unidad", "HUR": "Hora", "DAY": "Día", "MON": "Mes"}
# None: excluido o no causa IVA. No es lo mismo que exento, que informa tarifa cero.
TARIFAS_IVA = {"": None, "0": Decimal(0), "5": Decimal(5), "19": Decimal(19)}


@lru_cache
def lugares() -> dict[str, dict[str, str]]:
    archivo = Path(__file__).parent / "datos" / "municipios.json"
    return json.loads(archivo.read_text(encoding="utf-8"))


@dataclass
class Parte:
    nombre: str
    # Número sin puntos, guion ni dígito de verificación.
    identificacion: str
    tipo_identificacion: str  # Código DIAN: 13 cédula, 31 NIT...
    digito: str
    natural: bool
    responsable_iva: bool
    responsabilidades: str
    direccion: str
    municipio: str
    codigo_postal: str
    telefono: str
    correo: str


@dataclass
class Linea:
    descripcion: str
    codigo: str
    cantidad: Decimal
    unidad: str
    precio: Decimal
    tarifa_iva: Decimal | None
    # Producto del que salió. No va en el documento: dice a qué cuenta entra el ingreso.
    concepto_id: int | None = None

    @property
    def subtotal(self) -> Decimal:
        return (self.cantidad * self.precio).quantize(CENTAVO, ROUND_HALF_UP)

    @property
    def iva(self) -> Decimal:
        return (self.subtotal * (self.tarifa_iva or 0) / 100).quantize(CENTAVO, ROUND_HALF_UP)


@dataclass
class Autorizacion:
    """Resolución de numeración. Las notas no la llevan."""

    numero: str
    prefijo: str
    desde: int
    hasta: int
    inicio: date
    fin: date


@dataclass
class Referencia:
    numero: str
    codigo: str
    fecha: date
    motivo: str


@dataclass
class Comprobante:
    tipo: Tipo
    numero: str
    prefijo: str
    momento: datetime
    vence: date
    medio_pago: str
    ambiente: str
    emisor: Parte
    tercero: Parte
    lineas: list[Linea]
    software_id: str
    pin: str
    # Clave técnica de la numeración: solo la usa la factura.
    clave_tecnica: str = ""
    nota: str = ""
    autorizacion: Autorizacion | None = None
    referencia: Referencia | None = None

    @property
    def subtotal(self) -> Decimal:
        return sum((x.subtotal for x in self.lineas), Decimal(0))

    @property
    def iva(self) -> Decimal:
        return sum((x.iva for x in self.lineas), Decimal(0))

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.iva

    @property
    def fecha(self) -> str:
        return self.momento.strftime("%Y-%m-%d")

    @property
    def hora(self) -> str:
        return self.momento.strftime("%H:%M:%S") + "-05:00"

    @property
    def vendedor(self) -> Parte:
        return self.tercero if self.tipo.es_compra else self.emisor

    @property
    def comprador(self) -> Parte:
        return self.emisor if self.tipo.es_compra else self.tercero


def _dos(valor: Decimal) -> str:
    return str(valor.quantize(CENTAVO, ROUND_DOWN))


def _sha384(*partes: str) -> str:
    return hashlib.sha384("".join(partes).encode()).hexdigest()


def codigo_unico(c: Comprobante) -> str:
    """CUFE de la factura, CUDE de la nota crédito o CUDS del documento soporte y su nota."""
    impuestos = ["01", _dos(c.iva)]
    if not c.tipo.es_compra:
        impuestos += ["04", "0.00", "03", "0.00"]
    return _sha384(
        c.numero, c.fecha, c.hora, _dos(c.subtotal), *impuestos, _dos(c.total),
        c.vendedor.identificacion, c.comprador.identificacion,
        c.clave_tecnica if c.tipo == Tipo.FACTURA else c.pin, c.ambiente,
    )  # fmt: skip


def codigo_seguridad(software_id: str, pin: str, numero: str) -> str:
    return _sha384(software_id, pin, numero)


def enlace_consulta(codigo: str, ambiente: str) -> str:
    sufijo = "-hab" if ambiente == PRUEBAS else ""
    return f"https://catalogo-vpfe{sufijo}.dian.gov.co/document/searchqr?documentkey={codigo}"


class _Nodo:
    """Atajo para escribir XML: n("cbc:ID", "1", schemeID="2")."""

    def __init__(self, elemento):
        self.elemento = elemento

    def __call__(self, nombre: str, texto: object = None, **atributos: str) -> "_Nodo":
        prefijo, _, local = nombre.partition(":")
        hijo = etree.SubElement(self.elemento, f"{{{NS[prefijo]}}}{local}", atributos)
        if texto is not None:
            hijo.text = str(texto)
        return _Nodo(hijo)

    def dinero(self, nombre: str, valor: Decimal) -> None:
        self(nombre, valor.quantize(CENTAVO), currencyID="COP")


def armar(c: Comprobante, codigo: str) -> etree._Element:
    """Devuelve el documento sin firmar, con el espacio de la firma reservado."""
    clase = "CreditNote" if c.tipo.es_nota else "Invoice"
    raiz = etree.Element(
        f"{{{RAIZ}{clase}-2}}{clase}", nsmap={None: f"{RAIZ}{clase}-2", **NS}
    )  # fmt: skip
    n = _Nodo(raiz)
    extensiones = n("ext:UBLExtensions")
    _extension_dian(extensiones("ext:UBLExtension")("ext:ExtensionContent"), c, codigo)
    extensiones("ext:UBLExtension")("ext:ExtensionContent")

    n("cbc:UBLVersionID", "UBL 2.1")
    n("cbc:CustomizationID", OPERACION[c.tipo])
    n("cbc:ProfileID", PERFIL[c.tipo])
    n("cbc:ProfileExecutionID", c.ambiente)
    n("cbc:ID", c.numero)
    n("cbc:UUID", codigo, schemeID=c.ambiente, schemeName=algoritmo(c.tipo))
    n("cbc:IssueDate", c.fecha)
    n("cbc:IssueTime", c.hora)
    if not c.tipo.es_nota:
        n("cbc:DueDate", c.vence)
    n(f"cbc:{clase}TypeCode", CODIGO[c.tipo])
    if c.nota:
        n("cbc:Note", c.nota)
    n("cbc:DocumentCurrencyCode", "COP")
    n("cbc:LineCountNumeric", len(c.lineas))
    if c.referencia:
        motivo = n("cac:DiscrepancyResponse")
        motivo("cbc:ReferenceID", c.referencia.numero)
        motivo("cbc:ResponseCode", CONCEPTO_ANULACION)
        motivo("cbc:Description", c.referencia.motivo)
        origen = n("cac:BillingReference")("cac:InvoiceDocumentReference")
        origen("cbc:ID", c.referencia.numero)
        origen(
            "cbc:UUID", c.referencia.codigo,
            schemeName="CUDS-SHA384" if c.tipo.es_compra else "CUFE-SHA384",
        )  # fmt: skip
        origen("cbc:IssueDate", c.referencia.fecha)
    _parte(n("cac:AccountingSupplierParty"), c.vendedor, c, vende=True)
    _parte(n("cac:AccountingCustomerParty"), c.comprador, c, vende=False)

    pago = n("cac:PaymentMeans")
    a_credito = c.vence > c.momento.date()
    pago("cbc:ID", "2" if a_credito else "1")
    pago("cbc:PaymentMeansCode", c.medio_pago)
    if a_credito:
        pago("cbc:PaymentDueDate", c.vence)
    _impuestos(n, c.lineas)
    totales = n("cac:LegalMonetaryTotal")
    totales.dinero("cbc:LineExtensionAmount", c.subtotal)
    gravado = sum((x.subtotal for x in c.lineas if x.tarifa_iva is not None), Decimal(0))
    totales.dinero("cbc:TaxExclusiveAmount", gravado)
    totales.dinero("cbc:TaxInclusiveAmount", c.total)
    totales.dinero("cbc:PayableAmount", c.total)
    for i, linea in enumerate(c.lineas, 1):
        _linea(n(f"cac:{clase}Line"), i, linea, c)
    return raiz


def _extension_dian(contenido: _Nodo, c: Comprobante, codigo: str) -> None:
    dian = contenido("sts:DianExtensions")
    if a := c.autorizacion:
        control = dian("sts:InvoiceControl")
        control("sts:InvoiceAuthorization", a.numero)
        periodo = control("sts:AuthorizationPeriod")
        periodo("cbc:StartDate", a.inicio)
        periodo("cbc:EndDate", a.fin)
        rango = control("sts:AuthorizedInvoices")
        if a.prefijo:
            rango("sts:Prefix", a.prefijo)
        rango("sts:From", a.desde)
        rango("sts:To", a.hasta)
    dian("sts:InvoiceSource")(
        "cbc:IdentificationCode", "CO", listAgencyID="6",
        listAgencyName="United Nations Economic Commission for Europe",
        listSchemeURI="urn:oasis:names:specification:ubl:codelist:gc:"
        "CountryIdentificationCode-2.1",
    )  # fmt: skip
    proveedor = dian("sts:SoftwareProvider")
    proveedor(
        "sts:ProviderID", c.emisor.identificacion, schemeID=c.emisor.digito, schemeName="31",
        **AGENCIA,
    )  # fmt: skip
    proveedor("sts:SoftwareID", c.software_id, **AGENCIA)
    dian(
        "sts:SoftwareSecurityCode", codigo_seguridad(c.software_id, c.pin, c.numero), **AGENCIA
    )  # fmt: skip
    dian("sts:AuthorizationProvider")(
        "sts:AuthorizationProviderID", NIT_DIAN, schemeID="4", schemeName="31", **AGENCIA
    )
    dian("sts:QRCode", enlace_consulta(codigo, c.ambiente))


def _identificacion(n: _Nodo, nombre: str, p: Parte) -> None:
    digito = {"schemeID": p.digito} if p.tipo_identificacion == "31" else {}
    n(nombre, p.identificacion, schemeName=p.tipo_identificacion, **digito, **AGENCIA)


def _direccion(n: _Nodo, p: Parte) -> None:
    departamento = p.municipio[:2]
    n("cbc:ID", p.municipio)
    n("cbc:CityName", lugares()["municipios"][p.municipio])
    if p.codigo_postal:
        n("cbc:PostalZone", p.codigo_postal)
    n("cbc:CountrySubentity", lugares()["departamentos"][departamento])
    n("cbc:CountrySubentityCode", departamento)
    n("cac:AddressLine")("cbc:Line", p.direccion)
    pais = n("cac:Country")
    pais("cbc:IdentificationCode", "CO")
    pais("cbc:Name", "Colombia", languageID="es")


def _parte(n: _Nodo, p: Parte, c: Comprobante, *, vende: bool) -> None:
    n("cbc:AdditionalAccountID", "2" if p.natural else "1")
    parte = n("cac:Party")
    es_venta = not c.tipo.es_compra
    if es_venta and not vende and p.natural:
        _identificacion(parte("cac:PartyIdentification"), "cbc:ID", p)
    if es_venta:
        parte("cac:PartyName")("cbc:Name", p.nombre)
    if p.municipio and (es_venta or vende):
        _direccion(parte("cac:PhysicalLocation")("cac:Address"), p)
    fiscal = parte("cac:PartyTaxScheme")
    fiscal("cbc:RegistrationName", p.nombre)
    _identificacion(fiscal, "cbc:CompanyID", p)
    fiscal("cbc:TaxLevelCode", p.responsabilidades)
    if es_venta and p.municipio:
        _direccion(fiscal("cac:RegistrationAddress"), p)
    tributo = fiscal("cac:TaxScheme")
    tributo("cbc:ID", "01" if p.responsable_iva else "ZZ")
    tributo("cbc:Name", "IVA" if p.responsable_iva else "No aplica")
    if not es_venta:
        return
    legal = parte("cac:PartyLegalEntity")
    legal("cbc:RegistrationName", p.nombre)
    _identificacion(legal, "cbc:CompanyID", p)
    if vende:
        legal("cac:CorporateRegistrationScheme")("cbc:ID", c.prefijo)
    contacto = parte("cac:Contact")
    if p.telefono:
        contacto("cbc:Telephone", p.telefono)
    contacto("cbc:ElectronicMail", p.correo)


def _impuestos(n: _Nodo, lineas: list[Linea]) -> None:
    """Un TaxTotal de IVA con un TaxSubtotal por tarifa. Lo excluido no se informa."""
    gravadas = [x for x in lineas if x.tarifa_iva is not None]
    if not gravadas:
        return
    total = n("cac:TaxTotal")
    total.dinero("cbc:TaxAmount", sum((x.iva for x in gravadas), Decimal(0)))
    for tarifa in sorted({x.tarifa_iva for x in gravadas}, reverse=True):
        grupo = [x for x in gravadas if x.tarifa_iva == tarifa]
        parcial = total("cac:TaxSubtotal")
        parcial.dinero("cbc:TaxableAmount", sum((x.subtotal for x in grupo), Decimal(0)))
        parcial.dinero("cbc:TaxAmount", sum((x.iva for x in grupo), Decimal(0)))
        categoria = parcial("cac:TaxCategory")
        categoria("cbc:Percent", tarifa.quantize(CENTAVO))
        esquema = categoria("cac:TaxScheme")
        esquema("cbc:ID", "01")
        esquema("cbc:Name", "IVA")


def _linea(n: _Nodo, i: int, linea: Linea, c: Comprobante) -> None:
    n("cbc:ID", i)
    cantidad = "cbc:CreditedQuantity" if c.tipo.es_nota else "cbc:InvoicedQuantity"
    n(cantidad, f"{linea.cantidad:f}", unitCode=linea.unidad)
    n.dinero("cbc:LineExtensionAmount", linea.subtotal)
    if c.tipo == Tipo.SOPORTE:
        periodo = n("cac:InvoicePeriod")
        periodo("cbc:StartDate", c.fecha)
        periodo("cbc:DescriptionCode", "1")
        periodo("cbc:Description", "Por operación")
    _impuestos(n, [linea])
    articulo = n("cac:Item")
    articulo("cbc:Description", linea.descripcion)
    articulo("cac:SellersItemIdentification")("cbc:ID", linea.codigo)
    articulo("cac:StandardItemIdentification")(
        "cbc:ID", linea.codigo, schemeID="999", schemeName="Estándar de adopción del contribuyente"
    )
    precio = n("cac:Price")
    precio("cbc:PriceAmount", f"{linea.precio.quantize(CENTAVO)}", currencyID="COP")
    precio("cbc:BaseQuantity", f"{linea.cantidad:f}", unitCode=linea.unidad)
