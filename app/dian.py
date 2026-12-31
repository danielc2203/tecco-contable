"""Cliente de los servicios web de validación previa de la DIAN (SOAP 1.2 con WS-Security)."""

import base64
import hashlib
import io
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from lxml import etree

from app.firma import RSA_SHA256, SHA256, Certificado, en_base64
from app.ubl import PRODUCCION, PRUEBAS

DIRECCION = {
    PRUEBAS: "https://vpfe-hab.dian.gov.co/WcfDianCustomerServices.svc",
    PRODUCCION: "https://vpfe.dian.gov.co/WcfDianCustomerServices.svc",
}
SOAP = "http://www.w3.org/2003/05/soap-envelope"
WCF = "http://wcf.dian.colombia"
WSA = "http://www.w3.org/2005/08/addressing"
WSS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
WSSE, WSU = f"{WSS}wssecurity-secext-1.0.xsd", f"{WSS}wssecurity-utility-1.0.xsd"
DS = "http://www.w3.org/2000/09/xmldsig#"
EXCLUSIVA = "http://www.w3.org/2001/10/xml-exc-c14n#"
RESPUESTA_MAXIMA = 5 * 1024 * 1024


class SinRespuesta(Exception):
    """No se sabe si la DIAN recibió el documento: hay que consultar antes de reenviar."""


@dataclass
class Respuesta:
    # None: la DIAN todavía lo está procesando.
    valido: bool | None
    mensaje: str
    seguimiento: str = ""
    errores: list[str] = field(default_factory=list)

    @property
    def texto(self) -> str:
        return "\n".join([x for x in (self.mensaje, *self.errores) if x])


def empacar(nombre: str, xml: bytes) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(nombre, xml)
    return salida.getvalue()


def _sobre(certificado: Certificado, direccion: str, metodo: str, datos: dict[str, str]) -> bytes:
    """Mensaje firmado como lo pide la DIAN: la firma cubre la dirección de destino."""
    accion = f"{WCF}/IWcfDianCustomerServices/{metodo}"
    sobre = etree.Element(f"{{{SOAP}}}Envelope", nsmap={"soap": SOAP, "wcf": WCF})
    cabecera = etree.SubElement(sobre, f"{{{SOAP}}}Header", nsmap={"wsa": WSA})
    seguridad = etree.SubElement(
        cabecera, f"{{{WSSE}}}Security", nsmap={"wsse": WSSE, "wsu": WSU}
    )  # fmt: skip
    ahora, id_ = datetime.now(UTC), uuid.uuid4().hex.upper()
    tiempo = etree.SubElement(seguridad, f"{{{WSU}}}Timestamp", {f"{{{WSU}}}Id": f"TS-{id_}"})
    formato = "%Y-%m-%dT%H:%M:%SZ"
    etree.SubElement(tiempo, f"{{{WSU}}}Created").text = ahora.strftime(formato)
    vence = ahora + timedelta(minutes=5)
    etree.SubElement(tiempo, f"{{{WSU}}}Expires").text = vence.strftime(formato)
    token = etree.SubElement(
        seguridad, f"{{{WSSE}}}BinarySecurityToken",
        {
            "EncodingType": f"{WSS}soap-message-security-1.0#Base64Binary",
            "ValueType": f"{WSS}x509-token-profile-1.0#X509v3",
            f"{{{WSU}}}Id": f"X509-{id_}",
        },
    )  # fmt: skip
    token.text = en_base64(certificado.propio)
    etree.SubElement(cabecera, f"{{{WSA}}}Action").text = accion
    destino = etree.SubElement(cabecera, f"{{{WSA}}}To", {f"{{{WSU}}}Id": f"ID-{id_}"})
    destino.text = direccion
    llamada = etree.SubElement(etree.SubElement(sobre, f"{{{SOAP}}}Body"), f"{{{WCF}}}{metodo}")
    for nombre, valor in datos.items():
        etree.SubElement(llamada, f"{{{WCF}}}{nombre}").text = valor

    # lxml solo respeta los prefijos que conoce por haberlos leído. Sin releer el mensaje,
    # el primer envío de cada proceso saldría con una firma que no corresponde.
    sobre = etree.fromstring(etree.tostring(sobre))
    seguridad = sobre.find(f".//{{{WSSE}}}Security")
    destino = sobre.find(f".//{{{WSA}}}To")

    def canonico(nodo, prefijos: list[str]) -> bytes:
        return etree.tostring(
            nodo, method="c14n", exclusive=True, inclusive_ns_prefixes=prefijos
        )  # fmt: skip

    firma = etree.SubElement(seguridad, f"{{{DS}}}Signature", nsmap={"ds": DS})
    info = etree.SubElement(firma, f"{{{DS}}}SignedInfo")
    metodo_c14n = etree.SubElement(
        info, f"{{{DS}}}CanonicalizationMethod", Algorithm=EXCLUSIVA
    )  # fmt: skip
    _prefijos(metodo_c14n, "wsa soap wcf")
    etree.SubElement(info, f"{{{DS}}}SignatureMethod", Algorithm=RSA_SHA256)
    referencia = etree.SubElement(info, f"{{{DS}}}Reference", URI=f"#ID-{id_}")
    transformaciones = etree.SubElement(referencia, f"{{{DS}}}Transforms")
    _prefijos(
        etree.SubElement(transformaciones, f"{{{DS}}}Transform", Algorithm=EXCLUSIVA), "soap wcf"
    )
    etree.SubElement(referencia, f"{{{DS}}}DigestMethod", Algorithm=SHA256)
    resumen = hashlib.sha256(canonico(destino, ["soap", "wcf"])).digest()
    etree.SubElement(referencia, f"{{{DS}}}DigestValue").text = base64.b64encode(resumen).decode()
    valor = certificado.llave.sign(
        canonico(info, ["wsa", "soap", "wcf"]), padding.PKCS1v15(), hashes.SHA256()
    )
    etree.SubElement(firma, f"{{{DS}}}SignatureValue").text = base64.b64encode(valor).decode()
    llave = etree.SubElement(firma, f"{{{DS}}}KeyInfo")
    etree.SubElement(
        etree.SubElement(llave, f"{{{WSSE}}}SecurityTokenReference"), f"{{{WSSE}}}Reference",
        URI=f"#X509-{id_}", ValueType=f"{WSS}x509-token-profile-1.0#X509v3",
    )  # fmt: skip
    return etree.tostring(sobre)


def _prefijos(nodo, lista: str) -> None:
    etree.SubElement(
        nodo, f"{{{EXCLUSIVA}}}InclusiveNamespaces", nsmap={"ec": EXCLUSIVA}, PrefixList=lista
    )


class Servicio:
    def __init__(self, certificado: Certificado, ambiente: str, transporte=None):
        self.certificado = certificado
        self.direccion = DIRECCION[ambiente]
        self.transporte = transporte

    def _llamar(self, metodo: str, **datos: str):
        cuerpo = _sobre(self.certificado, self.direccion, metodo, datos)
        tipo = (
            f'application/soap+xml; charset=utf-8; action="{WCF}/IWcfDianCustomerServices/{metodo}"'
        )
        try:
            with httpx.Client(timeout=60, transport=self.transporte) as http:
                r = http.post(self.direccion, content=cuerpo, headers={"Content-Type": tipo})
        except httpx.HTTPError as e:
            raise SinRespuesta("La DIAN no respondió. Consulta el estado en unos minutos") from e
        if len(r.content) > RESPUESTA_MAXIMA:
            raise SinRespuesta("La DIAN respondió algo que no se pudo leer")
        try:
            raiz = fromstring(r.content)
        except (SyntaxError, ValueError, DefusedXmlException) as e:
            raise SinRespuesta(
                f"La DIAN respondió algo que no se pudo leer ({r.status_code})"
            ) from e
        if (falla := raiz.find(f".//{{{SOAP}}}Fault")) is not None:
            motivo = " ".join(t.strip() for t in falla.itertext() if t.strip())
            return Respuesta(False, f"La DIAN no aceptó la comunicación: {motivo[:500]}")
        if r.status_code != 200:
            raise SinRespuesta(f"La DIAN respondió con el código {r.status_code}")
        return raiz

    def enviar(
        self, nombre: str, xml: bytes, set_pruebas: str = "", *, nomina: bool = False
    ) -> Respuesta:
        """El nombre va sin extensión. Con set de pruebas la respuesta llega después."""
        archivo = {
            "fileName": f"{nombre}.zip",
            "contentFile": base64.b64encode(empacar(f"{nombre}.xml", xml)).decode(),
        }
        if nomina and not set_pruebas:
            solo = {"contentFile": archivo["contentFile"]}
            return self._leer(self._llamar("SendNominaSync", **solo))
        if not set_pruebas:
            return self._leer(self._llamar("SendBillSync", **archivo))
        raiz = self._llamar("SendTestSetAsync", **archivo, testSetId=set_pruebas)
        if isinstance(raiz, Respuesta):
            return raiz
        clave = _texto(raiz, "ZipKey")
        errores = [_plano(x) for x in raiz.iter() if x.tag.endswith("}ProcessedMessage")]
        if not clave:
            return Respuesta(False, "La DIAN no recibió el archivo", errores=errores)
        return Respuesta(None, "Recibido. La DIAN lo está validando", seguimiento=clave)

    def consultar(self, codigo: str, seguimiento: str = "") -> Respuesta:
        metodo = "GetStatusZip" if seguimiento else "GetStatus"
        return self._leer(self._llamar(metodo, trackId=seguimiento or codigo))

    @staticmethod
    def _leer(raiz) -> Respuesta:
        if isinstance(raiz, Respuesta):
            return raiz
        valido, estado = _texto(raiz, "IsValid").lower(), _texto(raiz, "StatusCode")
        errores = [
            _plano(x) for lista in raiz.iter() if lista.tag.endswith("}ErrorMessage") for x in lista
        ]
        descripcion = _texto(raiz, "StatusDescription") or _texto(raiz, "StatusMessage")
        if valido == "true":
            return Respuesta(True, descripcion or "Documento validado por la DIAN", errores=errores)
        # 66 es «no se encuentra» y 98 «en proceso»: ninguno es un rechazo.
        # La regla 90 avisa que ese documento ya se había procesado antes.
        if valido != "false" or estado in ("66", "98") or any("Regla: 90" in e for e in errores):
            return Respuesta(
                None, descripcion or "La DIAN todavía no tiene respuesta", errores=errores
            )
        return Respuesta(False, descripcion or "La DIAN rechazó el documento", errores=errores)


def _plano(nodo) -> str:
    return " ".join(t.strip() for t in nodo.itertext() if t.strip())[:500]


def _texto(raiz, nombre: str) -> str:
    nodo = next((x for x in raiz.iter() if x.tag.rpartition("}")[2] == nombre), None)
    return (nodo.text or "").strip() if nodo is not None else ""
