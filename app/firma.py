"""Firma digital XAdES-EPES de los documentos, según la política de firma de la DIAN."""

import base64
import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from lxml import etree

from app.ubl import NS

DS, XADES = NS["ds"], NS["xades"]
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
POLITICA = "https://facturaelectronica.dian.gov.co/politicadefirma/v2/politicadefirmav2.pdf"
# Resumen del PDF de la política, tal como viene en los ejemplos oficiales de la DIAN.
POLITICA_SHA256 = "dMoMvtcG5aIzgYo0tIsSQeVJBDnUnfSOfBpxXrmor0Y="


class CertificadoInvalido(ValueError):
    """El mensaje se le muestra al usuario."""


@dataclass
class Certificado:
    llave: rsa.RSAPrivateKey
    propio: x509.Certificate
    cadena: list[x509.Certificate]

    @property
    def titular(self) -> str:
        nombres = self.propio.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return str(nombres[0].value) if nombres else self.propio.subject.rfc4514_string()

    @property
    def de_prueba(self) -> bool:
        """Firmado por sí mismo: ninguna entidad lo respalda."""
        return self.propio.issuer == self.propio.subject

    def vigente(self, momento: datetime) -> bool:
        return self.propio.not_valid_before_utc <= momento <= self.propio.not_valid_after_utc


def abrir(contenido: bytes, clave: str) -> Certificado:
    """Lee un archivo .p12 o .pfx y comprueba que sirva para firmar."""
    try:
        llave, propio, cadena = pkcs12.load_key_and_certificates(contenido, clave.encode())
    except ValueError as e:
        raise CertificadoInvalido("La contraseña no abre el archivo o no es un .p12 válido") from e
    if llave is None or propio is None:
        raise CertificadoInvalido("El archivo no trae el certificado con su llave privada")
    if not isinstance(llave, rsa.RSAPrivateKey) or llave.key_size < 2048:
        raise CertificadoInvalido("El certificado debe usar una llave RSA de 2048 bits o más")
    if propio.signature_hash_algorithm is None or propio.signature_hash_algorithm.name not in (
        "sha256", "sha384", "sha512",
    ):  # fmt: skip
        raise CertificadoInvalido("La DIAN exige un certificado emitido con SHA-256 o superior")
    try:
        uso = propio.extensions.get_extension_for_class(x509.KeyUsage).value
    except x509.ExtensionNotFound:
        uso = None
    if uso is None or not (uso.digital_signature and uso.content_commitment):
        raise CertificadoInvalido("El certificado no es de firma digital con no repudio")
    if not datetime.now(UTC) <= propio.not_valid_after_utc:
        raise CertificadoInvalido("El certificado está vencido")
    return Certificado(llave, propio, list(cadena))


def crear_de_prueba(nombre: str, clave: str) -> bytes:
    """Certificado propio para ensayar la firma. La DIAN no lo acepta."""
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sujeto = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CO"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"PRUEBA {nombre}"[:64]),
        ]
    )
    ahora = datetime.now(UTC)
    usos = dict.fromkeys(
        ("key_encipherment", "data_encipherment", "key_agreement", "key_cert_sign", "crl_sign",
         "encipher_only", "decipher_only"), False,
    )  # fmt: skip
    certificado = (
        x509.CertificateBuilder()
        .subject_name(sujeto)
        .issuer_name(sujeto)
        .public_key(llave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - timedelta(minutes=5))
        .not_valid_after(ahora + timedelta(days=365))
        .add_extension(
            x509.KeyUsage(digital_signature=True, content_commitment=True, **usos), critical=True
        )
        .sign(llave, hashes.SHA256())
    )
    cifrado = serialization.BestAvailableEncryption(clave.encode())
    return pkcs12.serialize_key_and_certificates(b"prueba", llave, certificado, None, cifrado)


def _canonico(elemento) -> bytes:
    return etree.tostring(elemento, method="c14n")


def _resumen(contenido: bytes) -> str:
    return base64.b64encode(hashlib.sha256(contenido).digest()).decode()


def _sub(padre, espacio: str, nombre: str, texto: str | None = None, **atributos: str):
    hijo = etree.SubElement(padre, f"{{{espacio}}}{nombre}", atributos)
    hijo.text = texto
    return hijo


def _referencia(padre, resumen: str, uri: str, *, envuelta=False, **atributos: str) -> None:
    referencia = _sub(padre, DS, "Reference", **atributos, URI=uri)
    if envuelta:
        transformaciones = _sub(referencia, DS, "Transforms")
        _sub(transformaciones, DS, "Transform", Algorithm=f"{DS}enveloped-signature")
    _sub(referencia, DS, "DigestMethod", Algorithm=SHA256)
    _sub(referencia, DS, "DigestValue", resumen)


def en_base64(certificado: x509.Certificate) -> str:
    return base64.b64encode(certificado.public_bytes(serialization.Encoding.DER)).decode()


def firmar(raiz, certificado: Certificado, momento: datetime) -> bytes:
    """Firma el documento completo y devuelve el XML final, que ya no se puede reescribir."""
    del_documento = _resumen(_canonico(raiz))
    id_ = f"xmldsig-{uuid.uuid4()}"
    espacio = raiz.findall("ext:UBLExtensions/ext:UBLExtension/ext:ExtensionContent", NS)[-1]
    firma = _sub(espacio, DS, "Signature", Id=id_)
    informacion = _sub(firma, DS, "SignedInfo")
    valor = _sub(firma, DS, "SignatureValue", Id=f"{id_}-sigvalue")
    llave = _sub(firma, DS, "KeyInfo", Id=f"{id_}-keyinfo")
    _sub(_sub(llave, DS, "X509Data"), DS, "X509Certificate", en_base64(certificado.propio))
    propiedades = _propiedades(firma, id_, certificado, momento)

    _sub(informacion, DS, "CanonicalizationMethod", Algorithm=C14N)
    _sub(informacion, DS, "SignatureMethod", Algorithm=RSA_SHA256)
    _referencia(informacion, del_documento, "", envuelta=True, Id=f"{id_}-ref0")
    _referencia(informacion, _resumen(_canonico(llave)), f"#{id_}-keyinfo")
    _referencia(
        informacion, _resumen(_canonico(propiedades)), f"#{id_}-signedprops",
        Type="http://uri.etsi.org/01903#SignedProperties",
    )  # fmt: skip
    firmado = certificado.llave.sign(_canonico(informacion), padding.PKCS1v15(), hashes.SHA256())
    valor.text = base64.b64encode(firmado).decode()
    return etree.tostring(raiz, xml_declaration=True, encoding="UTF-8", standalone=False)


def _propiedades(firma, id_: str, certificado: Certificado, momento: datetime):
    calificadas = _sub(
        _sub(firma, DS, "Object"), XADES, "QualifyingProperties", Target=f"#{id_}"
    )  # fmt: skip
    propiedades = _sub(calificadas, XADES, "SignedProperties", Id=f"{id_}-signedprops")
    de_firma = _sub(propiedades, XADES, "SignedSignatureProperties")
    _sub(de_firma, XADES, "SigningTime", momento.isoformat(timespec="milliseconds"))
    firmantes = _sub(de_firma, XADES, "SigningCertificate")
    for uno in (certificado.propio, *certificado.cadena):
        cert = _sub(firmantes, XADES, "Cert")
        resumen = _sub(cert, XADES, "CertDigest")
        _sub(resumen, DS, "DigestMethod", Algorithm=SHA256)
        der = uno.public_bytes(serialization.Encoding.DER)
        _sub(resumen, DS, "DigestValue", _resumen(der))
        serie = _sub(cert, XADES, "IssuerSerial")
        _sub(serie, DS, "X509IssuerName", uno.issuer.rfc4514_string())
        _sub(serie, DS, "X509SerialNumber", str(uno.serial_number))
    politica = _sub(_sub(de_firma, XADES, "SignaturePolicyIdentifier"), XADES, "SignaturePolicyId")
    identificador = _sub(politica, XADES, "SigPolicyId")
    _sub(identificador, XADES, "Identifier", POLITICA)
    _sub(
        identificador, XADES, "Description",
        "Política de firma para facturas electrónicas de la República de Colombia.",
    )  # fmt: skip
    resumen = _sub(politica, XADES, "SigPolicyHash")
    _sub(resumen, DS, "DigestMethod", Algorithm=SHA256)
    _sub(resumen, DS, "DigestValue", POLITICA_SHA256)
    roles = _sub(_sub(de_firma, XADES, "SignerRole"), XADES, "ClaimedRoles")
    _sub(roles, XADES, "ClaimedRole", "supplier")
    return propiedades
