"""Factura, documento soporte y notas: códigos oficiales, esquemas, firma, reglas y envío."""

import base64
import io
import re
import shutil
import subprocess
import threading
import uuid
import zipfile
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from lxml import etree
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import dian, emision, firma, ubl
from app import servicios as s
from app.config import config
from app.db import fabrica
from app.models import (
    DatosFiscales,
    Emitido,
    Estado,
    EstadoEmitido,
    Numeracion,
    Rol,
    TipoEmitido,
    Usuario,
)
from tests.conftest import nueva_empresa
from tests.test_reglas import Mundo

UBICACION = {"direccion": "Calle 1 # 2-3", "municipio": "11001", "codigo_postal": "110111"}
FISCALES = dict(
    **UBICACION, telefono="6011234567", correo="facturas@ejemplo.co", responsabilidades=[],
    responsable_iva=True,
)  # fmt: skip


def preparar(m) -> None:
    emision.guardar_fiscales(m.ctx, **FISCALES)
    emision.preparar_pruebas(m.ctx)
    for t in (m.contratista, m.proveedor):
        t.correo = "cliente@ejemplo.co"
        for campo, valor in UBICACION.items():
            setattr(t, campo, valor)
    m.ctx.db.commit()


def linea(precio="1000000", iva: str | None = "19", cantidad="1", descripcion="Desarrollo"):
    return ubl.Linea(
        descripcion, "", Decimal(cantidad), "94", Decimal(precio), iva and Decimal(iva)
    )


def facturar(m, *lineas, **kw) -> Emitido:
    datos = dict(
        ficha=uuid.uuid4(), tipo=TipoEmitido.FACTURA, tercero_id=m.proveedor.id, vence=s.hoy(),
        medio_pago="47", lineas=list(lineas) or [linea()], concepto_id=m.ingreso.id,
    )  # fmt: skip
    return emision.emitir(m.ctx, emision.DatosEmision(**{**datos, **kw}))


def soportar(m, cuenta, **kw) -> Emitido:
    datos = dict(
        ficha=uuid.uuid4(), tipo=TipoEmitido.SOPORTE, tercero_id=cuenta.tercero_id,
        vence=s.hoy(), medio_pago="47", documento_id=cuenta.id,
        lineas=[linea(str(cuenta.subtotal), None)],
    )  # fmt: skip
    return emision.emitir(m.ctx, emision.DatosEmision(**{**datos, **kw}))


def cuenta_aprobada(m, **kw):
    return s.aprobar(m.ctx, m.radicar(**kw).id)


@pytest.fixture
def m(ctx):
    mundo = Mundo(ctx)
    preparar(mundo)
    return mundo


# ---------- Códigos y XML ----------


def comprobante(tipo, numero, momento, valor, iva, vendedor, comprador, *, pin="", clave=""):
    """El valor va excluido y el IVA aparte, para usar los números de los ejemplos oficiales."""

    def parte(numero):
        return ubl.Parte("X", numero, "31", "0", False, True, "", "", "", "", "", "")

    class Fijo(ubl.Comprobante):
        subtotal = Decimal(valor)
        total = property(lambda self: self._total)

    Fijo.iva = Decimal(iva)
    c = Fijo(
        tipo=tipo, numero=numero, prefijo="", momento=momento, vence=date(2030, 1, 1),
        medio_pago="1", ambiente="1", lineas=[], software_id="", pin=pin, clave_tecnica=clave,
        emisor=parte(comprador if tipo.es_compra else vendedor),
        tercero=parte(vendedor if tipo.es_compra else comprador),
    )  # fmt: skip
    return c


BOGOTA_FIJA = timezone(timedelta(hours=-5))


def test_codigos_de_los_ejemplos_oficiales():
    """Los tres ejemplos vienen en los anexos técnicos de la DIAN."""
    casos = [
        (TipoEmitido.FACTURA, "323200000129", datetime(2019, 1, 16, 10, 53, 10), "1500000",
         "285000", "1785000", "700085371", "800199436",
         {"clave": "693ff6f2a553c3646a063436fd4dd9ded0311471"},
         "8bb918b19ba22a694f1da11c643b5e9de39adf60311cf179179e9b33381030bc"
         "d4c3c3f156c506ed5908f9276f5bd9b4"),
        (TipoEmitido.NOTA_CREDITO, "8110007871", datetime(2019, 1, 12, 7), "5000", "950", "5950",
         "900373076", "8355990", {"pin": "12301"},
         "907e4444decc9e59c160a2fb3b6659b33dc5b632a5008922b9a62f83f757b1c4"
         "48e47f5867f2b50dbdb96f48c7681168"),
        (TipoEmitido.SOPORTE, "0000000001", datetime(2020, 10, 24, 14, 4, 35), "15000", "19",
         "16350", "900373076", "8355990", {"pin": "12345"},
         "bf4bb6920d5054ac065ddb7e6df0398e63e3ba2ff29cb341edd7d46ee8f2ea18"
         "02f84aaca91a19a24623e5e3baff3a71"),
    ]  # fmt: skip
    for tipo, numero, momento, valor, iva, total, vendedor, comprador, claves, esperado in casos:
        c = comprobante(
            tipo, numero, momento.replace(tzinfo=BOGOTA_FIJA), valor, iva, vendedor, comprador,
            **claves,
        )  # fmt: skip
        c._total = Decimal(total)
        assert ubl.codigo_unico(c) == esperado, tipo


@pytest.fixture(scope="session")
def esquemas(tmp_path_factory):
    carpeta = tmp_path_factory.mktemp("xsd")
    archivo = Path(__file__).parent / "esquemas" / "ubl-2.1-dian.zip"
    zipfile.ZipFile(archivo).extractall(carpeta)
    return {
        clase: etree.XMLSchema(etree.parse(carpeta / f"XSD/maindoc/UBL-{clase}-2.1.xsd"))
        for clase in ("Invoice", "CreditNote")
    }


def verificar_firma(xml: bytes) -> None:
    """Comprobación propia: las tres referencias y el valor de la firma."""
    raiz = etree.fromstring(xml)
    ns = ubl.NS
    f = raiz.find(".//ds:Signature", ns)

    def resumen(nodo):
        return firma._resumen(etree.tostring(nodo, method="c14n"))

    propiedades, llave = f.find(".//xades:SignedProperties", ns), f.find("ds:KeyInfo", ns)
    info = f.find("ds:SignedInfo", ns)
    valores = [x.text for x in info.findall("ds:Reference/ds:DigestValue", ns)]
    assert valores[1:] == [resumen(llave), resumen(propiedades)]
    certificado = x509.load_der_x509_certificate(
        base64.b64decode(llave.findtext(".//ds:X509Certificate", namespaces=ns))
    )
    certificado.public_key().verify(
        base64.b64decode(f.findtext("ds:SignatureValue", namespaces=ns)),
        etree.tostring(info, method="c14n"), padding.PKCS1v15(), hashes.SHA256(),
    )  # fmt: skip
    f.getparent().remove(f)
    assert valores[0] == resumen(raiz)


def xmlsec(ruta: Path) -> bool:
    ids = ["--id-attr:Id", "http://uri.etsi.org/01903/v1.3.2#:SignedProperties",
           "--id-attr:Id", "http://www.w3.org/2000/09/xmldsig#:KeyInfo"]  # fmt: skip
    orden = ["xmlsec1", "--verify", "--insecure", "--enabled-key-data", "x509", *ids, str(ruta)]
    return subprocess.run(orden, capture_output=True).returncode == 0


def test_xml_cumple_el_esquema_y_la_firma_es_valida(m, esquemas, tmp_path):
    m.proveedor.nombre = "Cliente & Cía <S.A.S.> ñandú"
    m.ctx.db.commit()
    lineas = [linea("150000.55", "19", "2.5"), linea("80000", "5"), linea("500", "0"),
              linea("1000", None)]  # fmt: skip
    f = facturar(m, *lineas, vence=s.hoy() + timedelta(days=30), nota="Orden 5 & 6")
    assert (f.subtotal, f.iva) == (Decimal("456501.38"), Decimal("75250.26"))
    cuenta = cuenta_aprobada(m)
    d = soportar(m, cuenta)
    nc = emision.anular(m.ctx, f.id, uuid.uuid4(), "Error en los datos")
    na = emision.anular(m.ctx, d.id, uuid.uuid4(), "Se repitió")
    for e in (f, d, nc, na):
        xml = emision.archivo(m.ctx, e.id, "xml")
        raiz = etree.fromstring(xml)
        esquema = esquemas["CreditNote" if e.tipo.es_nota else "Invoice"]
        assert esquema.validate(raiz), (e.tipo, esquema.error_log)
        assert raiz.findtext("cbc:UUID", namespaces=ubl.NS) == e.codigo
        verificar_firma(xml)
        ruta = tmp_path / f"{e.id}.xml"
        ruta.write_bytes(xml)
        if shutil.which("xmlsec1"):
            assert xmlsec(ruta)
        alterado = xml.replace(b"COP", b"USD", 1)
        with pytest.raises(AssertionError):
            verificar_firma(alterado)
        assert emision.archivo(m.ctx, e.id, "pdf").startswith(b"%PDF-")
    raiz = etree.fromstring(emision.archivo(m.ctx, f.id, "xml"))
    ns = ubl.NS
    totales = {x.tag.rpartition("}")[2]: x.text for x in raiz.find("cac:LegalMonetaryTotal", ns)}
    assert totales == {
        "LineExtensionAmount": "456501.38", "TaxExclusiveAmount": "455501.38",
        "TaxInclusiveAmount": "531751.64", "PayableAmount": "531751.64",
    }  # fmt: skip
    # Un subtotal por tarifa, y el renglón excluido sin impuesto.
    assert [x.text for x in raiz.findall("cac:TaxTotal//cbc:Percent", ns)] == [
        "19.00", "5.00", "0.00",
    ]  # fmt: skip
    assert [len(x.findall("cac:TaxTotal", ns)) for x in raiz.findall("cac:InvoiceLine", ns)] == [
        1, 1, 1, 0,
    ]  # fmt: skip
    assert raiz.findtext(".//cac:PaymentMeans/cbc:ID", namespaces=ns) == "2"
    vendedor = etree.fromstring(emision.archivo(m.ctx, d.id, "xml")).find(
        "cac:AccountingSupplierParty//cbc:CompanyID", ns
    )
    assert (vendedor.text, vendedor.get("schemeName")) == ("52000111", "31")
    assert vendedor.get("schemeID") == str(s.digito_verificacion("52000111"))


# ---------- Numeración ----------


def test_numeros_seguidos_y_sin_repetir(m):
    ficha = uuid.uuid4()
    a, b = facturar(m, ficha=ficha), facturar(m, ficha=ficha)
    assert a.id == b.id and a.numero == "SETP990000000"
    # Un intento fallido no gasta número.
    with pytest.raises(s.ErrorNegocio, match="Revisa la cantidad"):
        facturar(m, linea("0"))
    m.ctx.db.rollback()
    usuario, empresa = m.ctx.usuario.id, m.ctx.empresa.id
    proveedor, ingreso, numeros, fallos = m.proveedor.id, m.ingreso.id, [], []

    def emitir_uno():
        with fabrica()() as db:
            ctx = s.Contexto(db, db.get(s.Empresa, empresa), db.get(Usuario, usuario),
                             Rol.ADMINISTRADOR)  # fmt: skip
            try:
                e = emision.emitir(ctx, emision.DatosEmision(
                    uuid.uuid4(), TipoEmitido.FACTURA, proveedor, s.hoy(), "47", [linea()],
                    concepto_id=ingreso,
                ))  # fmt: skip
                numeros.append(e.numero)
            except Exception as e:
                fallos.append(e)

    hilos = [threading.Thread(target=emitir_uno) for _ in range(5)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert not fallos
    assert sorted(numeros) == [f"SETP99000000{i}" for i in range(1, 6)]


def test_rango_agotado_vencido_y_cruzado(m):
    n = m.ctx.db.scalar(m.ctx.listar(Numeracion, Numeracion.tipo == TipoEmitido.FACTURA))
    n.siguiente = n.hasta + 1
    m.ctx.db.commit()
    with pytest.raises(s.ErrorNegocio, match="Se acabaron"):
        facturar(m)
    m.ctx.db.rollback()
    n.siguiente, n.fin = n.desde, s.hoy() - timedelta(days=1)
    m.ctx.db.commit()
    with pytest.raises(s.ErrorNegocio, match="no está vigente"):
        facturar(m)
    m.ctx.db.rollback()
    base = dict(
        tipo="factura", prefijo="setp", autorizacion="18760000002", desde=994000000,
        hasta=996000000, inicio=s.hoy(), fin=s.hoy(), clave_tecnica="ab" * 20,
    )  # fmt: skip
    for cambio, aviso in (
        ({}, "se cruza"), ({"prefijo": "LARGO"}, "prefijo"), ({"hasta": 5}, "rango"),
        ({"autorizacion": "1"}, "autorización"), ({"clave_tecnica": ""}, "clave técnica"),
        ({"tipo": "x"}, "para qué"), ({"tipo": "nota_credito", "prefijo": ""}, "prefijo propio"),
    ):  # fmt: skip
        with pytest.raises(s.ErrorNegocio, match=aviso):
            emision.agregar_numeracion(m.ctx, **{**base, **cambio})
        m.ctx.db.rollback()
    emision.agregar_numeracion(m.ctx, **{**base, "prefijo": "TEC", "desde": 1, "hasta": 50})
    assert facturar(m).numero == "TEC1"


# ---------- Reglas ----------


def test_datos_que_impiden_emitir(m):
    m.proveedor.correo = ""
    m.contratista.codigo_postal = ""
    m.ctx.db.commit()
    with pytest.raises(s.ErrorNegocio, match="el correo de Proveedor"):
        facturar(m)
    m.ctx.db.rollback()
    cuenta = cuenta_aprobada(m)
    with pytest.raises(s.ErrorNegocio, match="código postal de Ana"):
        soportar(m, cuenta)
    m.ctx.db.rollback()
    m.proveedor.correo, m.contratista.codigo_postal = "a@b.co", "110111"
    m.ctx.db.commit()
    for kw, aviso in (
        ({"concepto_id": m.gasto.id}, "concepto de ingreso"), ({"medio_pago": "9"}, "medio"),
        ({"vence": s.hoy() - timedelta(days=1)}, "vencimiento"),
        ({"tipo": TipoEmitido.NOTA_CREDITO}, "desde el documento"),
        ({"lineas": []}, "al menos un"), ({"lineas": [linea()] * 101}, "máximo 100"),
    ):  # fmt: skip
        with pytest.raises(s.ErrorNegocio, match=aviso):
            facturar(m, **kw)
        m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="no lleva IVA"):
        soportar(m, cuenta, lineas=[linea()])
    m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="deben ser los de la cuenta"):
        soportar(m, cuenta, lineas=[linea("5", None)])
    m.ctx.db.rollback()
    emision.guardar_fiscales(m.ctx, **{**FISCALES, "responsable_iva": False})
    with pytest.raises(s.ErrorNegocio, match="no es responsable de IVA"):
        facturar(m)


def test_factura_llega_a_la_cartera_y_la_nota_la_anula(m):
    tarifa = m.tarifa()
    f = facturar(m, tarifas=[tarifa.id])
    d = emision.registrar(m.ctx, f.id)
    assert (d.numero, d.neto, d.estado) == (f.numero, Decimal(1090000), Estado.APROBADA)
    assert emision.registrar(m.ctx, f.id).id == d.id
    with pytest.raises(s.ErrorNegocio, match="anúlalo con una nota"):
        s.anular(m.ctx, d.id, "x")
    m.ctx.db.rollback()
    pago = m.pagar(d, 1090000)
    with pytest.raises(s.ErrorNegocio, match="Primero reversa"):
        emision.anular(m.ctx, f.id, uuid.uuid4(), "x")
    m.ctx.db.rollback()
    s.reversar_pago(m.ctx, pago.id, "x")
    ficha = uuid.uuid4()
    nota = emision.anular(m.ctx, f.id, ficha, "Se devolvió")
    assert emision.anular(m.ctx, f.id, ficha, "Se devolvió").id == nota.id
    m.ctx.db.refresh(d)
    assert d.estado == Estado.ANULADA and nota.numero in d.motivo
    with pytest.raises(s.ErrorNegocio, match="ya tiene una nota"):
        emision.anular(m.ctx, f.id, uuid.uuid4(), "x")
    m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="no se anula con otra"):
        emision.anular(m.ctx, nota.id, uuid.uuid4(), "x")


def test_soporte_marca_la_cuenta_de_cobro(m):
    cuenta = m.radicar()
    with pytest.raises(s.ErrorNegocio, match="cuenta de cobro aprobada"):
        soportar(m, cuenta)
    m.ctx.db.rollback()
    s.aprobar(m.ctx, cuenta.id)
    d = soportar(m, cuenta)
    with pytest.raises(s.ErrorNegocio, match="Ya se firmó el soporte"):
        soportar(m, cuenta)
    m.ctx.db.rollback()
    emision.registrar(m.ctx, d.id)
    m.ctx.db.refresh(cuenta)
    assert cuenta.documento_soporte == d.numero == "SEDS984000000"
    emision.anular(m.ctx, d.id, uuid.uuid4(), "x")
    m.ctx.db.refresh(cuenta)
    assert cuenta.documento_soporte == "" and cuenta.estado == Estado.APROBADA
    m.ctx.db.expire_all()
    assert soportar(m, cuenta).numero == "SEDS984000001"


def test_la_base_protege_lo_emitido(m):
    f = facturar(m)
    f.estado = EstadoEmitido.ACEPTADO
    m.ctx.db.commit()
    for orden in ("DELETE FROM emitidos", "UPDATE emitidos SET total = total + 1",
                  "UPDATE emitidos SET numero = 'X'", "UPDATE emitidos SET xml = 'x'",
                  "UPDATE emitidos SET estado = 'firmado'"):  # fmt: skip
        with pytest.raises(DBAPIError):
            m.ctx.db.execute(text(orden))
        m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio):
        emision.refirmar(m.ctx, f.id)


# ---------- Certificado y secretos ----------


def certificado_real(nit="900123456", dias=100, uso=True) -> bytes:
    """Imita el de una entidad: lo firma otra llave y lleva el NIT."""
    llave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    autoridad = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def nombre(texto, *mas):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, texto), *mas])

    ahora = datetime.now(UTC)
    c = (
        x509.CertificateBuilder()
        .subject_name(nombre("Empresa", x509.NameAttribute(NameOID.SERIAL_NUMBER, nit)))
        .issuer_name(nombre("Entidad de certificación"))
        .public_key(llave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - timedelta(days=200))
        .not_valid_after(ahora + timedelta(days=dias))
        .add_extension(
            x509.KeyUsage(uso, uso, *[False] * 7), critical=True,
        )
        .sign(autoridad, hashes.SHA256())
    )  # fmt: skip
    return pkcs12.serialize_key_and_certificates(
        b"x", llave, c, None, serialization.BestAvailableEncryption(b"clave")
    )


def test_certificado_equivocado(m):
    for contenido, clave, aviso in (
        (b"nada", "x", "contraseña"), (certificado_real(), "otra", "contraseña"),
        (certificado_real(dias=-1), "clave", "vencido"),
        (certificado_real(nit="800197268"), "clave", "NIT 900123456"),
        (certificado_real(uso=False), "clave", "no repudio"),
    ):  # fmt: skip
        with pytest.raises(s.ErrorNegocio, match=aviso):
            emision.cargar_certificado(m.ctx, contenido, clave)
        m.ctx.db.rollback()
    emision.cargar_certificado(m.ctx, certificado_real(), "clave")
    assert not facturar(m).de_prueba


def test_secretos_cifrados_y_fuera_del_historial(m):
    emision.cargar_certificado(m.ctx, certificado_real(), "clave")
    emision.guardar_software(
        m.ctx, software_id=str(uuid.uuid4()), pin="98765", set_pruebas="", ambiente="2"
    )
    fila = m.ctx.db.execute(text("SELECT pin, clave_certificado, certificado FROM datos_fiscales"))
    guardado = " ".join(fila.one())
    historial = str(m.ctx.db.execute(text("SELECT detalle FROM auditoria")).all())
    assert "98765" not in guardado + historial and "clave'" not in historial
    with pytest.raises(s.ErrorNegocio, match="no permite el ambiente de producción"):
        emision.guardar_software(
            m.ctx, software_id=str(uuid.uuid4()), pin="", set_pruebas="", ambiente="1"
        )


# ---------- Envío ----------


class DianFalsa:
    """Responde como el servicio de la DIAN y comprueba que el mensaje venga bien firmado."""

    def __init__(self, *respuestas):
        self.respuestas, self.llamadas, self.archivos = list(respuestas), [], []

    def __call__(self, peticion: httpx.Request) -> httpx.Response:
        raiz = etree.fromstring(peticion.content)
        self.llamadas.append(re.search(r"/(\w+)\"$", peticion.headers["content-type"])[1])
        ns = {"ds": ubl.NS["ds"], "wsa": dian.WSA, "wsse": dian.WSSE}
        destino, info = raiz.find(".//wsa:To", ns), raiz.find(".//ds:SignedInfo", ns)
        assert destino.text == str(peticion.url)
        canonico = etree.tostring(
            destino, method="c14n", exclusive=True, inclusive_ns_prefixes=["soap", "wcf"]
        )
        assert info.findtext(".//ds:DigestValue", namespaces=ns) == firma._resumen(canonico)
        certificado = x509.load_der_x509_certificate(
            base64.b64decode(raiz.findtext(".//wsse:BinarySecurityToken", namespaces=ns))
        )
        certificado.public_key().verify(
            base64.b64decode(raiz.findtext(".//ds:SignatureValue", namespaces=ns)),
            etree.tostring(info, method="c14n", exclusive=True,
                           inclusive_ns_prefixes=["wsa", "soap", "wcf"]),
            padding.PKCS1v15(), hashes.SHA256(),
        )  # fmt: skip
        if archivo := raiz.findtext(".//{http://wcf.dian.colombia}contentFile"):
            z = zipfile.ZipFile(io.BytesIO(base64.b64decode(archivo)))
            self.archivos.append((z.namelist()[0], z.read(z.namelist()[0])))
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r if isinstance(r, httpx.Response) else httpx.Response(200, text=r)


def responde(valido="true", estado="00", texto="Procesado Correctamente", errores=()):
    lista = "".join(f"<c:string>{e}</c:string>" for e in errores)
    return (
        f'<s:Envelope xmlns:s="{dian.SOAP}" xmlns:b="x" xmlns:c="y"><s:Body><b:R>'
        f"<b:ErrorMessage>{lista}</b:ErrorMessage><b:IsValid>{valido}</b:IsValid>"
        f"<b:StatusCode>{estado}</b:StatusCode><b:StatusDescription>{texto}"
        "</b:StatusDescription></b:R></s:Body></s:Envelope>"
    )


@pytest.fixture
def envio():
    """Enciende el envío solo durante la prueba."""
    config().dian_envio = True
    yield
    config().dian_envio = config().dian_produccion = False


def con_certificado(m):
    emision.cargar_certificado(m.ctx, certificado_real(), "clave")


def test_envio_apagado_por_defecto(m):
    con_certificado(m)
    f = facturar(m)
    with pytest.raises(s.ErrorNegocio, match="apagado"):
        emision.enviar(m.ctx, f.id, httpx.MockTransport(DianFalsa()))


def test_no_envia_lo_firmado_con_certificado_de_prueba(m, envio):
    f = facturar(m)
    with pytest.raises(s.ErrorNegocio, match="certificado de prueba"):
        emision.enviar(m.ctx, f.id, httpx.MockTransport(DianFalsa()))


def test_envia_corrige_y_acepta(m, envio):
    con_certificado(m)
    f = facturar(m)
    falsa = DianFalsa(
        responde("false", "99", "Con errores", ["Regla: FAJ44b, Rechazo: NIT"]), responde()
    )
    transporte = httpx.MockTransport(falsa)
    emision.enviar(m.ctx, f.id, transporte)
    assert f.estado == EstadoEmitido.RECHAZADO and "FAJ44b" in f.respuesta
    codigo, numero = f.codigo, f.numero
    emision.refirmar(m.ctx, f.id)
    assert f.numero == numero and f.estado == EstadoEmitido.FIRMADO and codigo
    emision.enviar(m.ctx, f.id, transporte)
    assert f.estado == EstadoEmitido.ACEPTADO
    nombre, xml = falsa.archivos[1]
    assert re.fullmatch(r"fv0900123456000\d\d[0-9a-f]{8}\.xml", nombre)
    assert xml == emision.archivo(m.ctx, f.id, "xml")
    assert falsa.llamadas == ["SendBillSync"] * 2
    with pytest.raises(s.ErrorNegocio, match="ya se envió"):
        emision.enviar(m.ctx, f.id, transporte)


def test_corte_no_repite_el_envio(m, envio):
    con_certificado(m)
    f = facturar(m)
    falsa = DianFalsa(httpx.ReadTimeout("x"), httpx.Response(503, text="<a/>"),
                      httpx.Response(200, text="<!DOCTYPE a [<!ENTITY b 'c'>]><a>&b;</a>"),
                      responde("false", "66", "No existe"), responde())  # fmt: skip
    transporte = httpx.MockTransport(falsa)
    emision.enviar(m.ctx, f.id, transporte)
    for _ in range(3):
        assert f.estado == EstadoEmitido.ENVIADO
        with pytest.raises(s.ErrorNegocio):
            emision.enviar(m.ctx, f.id, transporte)
        m.ctx.db.rollback()
        with pytest.raises(s.ErrorNegocio, match="Consulta primero"):
            emision.refirmar(m.ctx, f.id)
        m.ctx.db.rollback()
        emision.consultar(m.ctx, f.id, transporte)
    emision.consultar(m.ctx, f.id, transporte)
    assert f.estado == EstadoEmitido.ACEPTADO
    assert falsa.llamadas == ["SendBillSync"] + ["GetStatus"] * 4


def test_set_de_pruebas(m, envio):
    con_certificado(m)
    emision.guardar_software(
        m.ctx, software_id=str(uuid.uuid4()), pin="", set_pruebas=str(uuid.uuid4()), ambiente="2"
    )
    f = facturar(m)
    recibido = (
        f'<s:Envelope xmlns:s="{dian.SOAP}"><s:Body><ZipKey>abc</ZipKey></s:Body></s:Envelope>'
    )
    falsa = DianFalsa(recibido, responde("false", "98", "En proceso"), responde())
    transporte = httpx.MockTransport(falsa)
    emision.enviar(m.ctx, f.id, transporte)
    assert (f.estado, f.seguimiento) == (EstadoEmitido.ENVIADO, "abc")
    emision.consultar(m.ctx, f.id, transporte)
    emision.consultar(m.ctx, f.id, transporte)
    assert f.estado == EstadoEmitido.ACEPTADO
    assert falsa.llamadas == ["SendTestSetAsync", "GetStatusZip", "GetStatusZip"]


def test_produccion_registra_al_aceptar(m, envio):
    config().dian_produccion = True
    con_certificado(m)
    emision.guardar_software(
        m.ctx, software_id=str(uuid.uuid4()), pin="", set_pruebas="", ambiente="1"
    )
    with pytest.raises(s.ErrorNegocio, match="Falta la numeración"):
        facturar(m)
    m.ctx.db.rollback()
    for tipo, prefijo in (("factura", "FE"), ("nota_credito", "NC")):
        emision.agregar_numeracion(
            m.ctx, tipo=tipo, prefijo=prefijo, autorizacion="18760000002", desde=1, hasta=9,
            inicio=s.hoy(), fin=s.hoy(), clave_tecnica="ab" * 20,
        )  # fmt: skip
    f = facturar(m)
    with pytest.raises(s.ErrorNegocio, match="cuando la DIAN lo acepte"):
        emision.registrar(m.ctx, f.id)
    m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="ya aceptó"):
        emision.anular(m.ctx, f.id, uuid.uuid4(), "x")
    m.ctx.db.rollback()
    transporte = httpx.MockTransport(DianFalsa(responde(), responde()))
    emision.enviar(m.ctx, f.id, transporte)
    m.ctx.db.expire_all()
    assert f.documento.estado == Estado.APROBADA
    nota = emision.anular(m.ctx, f.id, uuid.uuid4(), "Devolución")
    m.ctx.db.expire_all()
    assert f.documento.estado == Estado.APROBADA
    emision.enviar(m.ctx, nota.id, transporte)
    m.ctx.db.expire_all()
    assert f.documento.estado == Estado.ANULADA


# ---------- Páginas ----------


def test_recorrido_en_pantalla(nav, m):
    nav.ingresar()
    assert "Preparar pruebas" not in nav.ver("/emision/ajustes").text
    campos = {
        "ficha": str(uuid.uuid4()), "tercero_id": m.proveedor.id, "concepto_id": m.ingreso.id,
        "vence": s.hoy(), "medio_pago": "47", "descripcion": ["<b>Sitio</b>", ""],
        "codigo": ["", ""], "cantidad": ["2", ""], "unidad": ["94", "94"],
        "precio": ["1.000.000", ""], "iva": ["19", "19"],
    }  # fmt: skip
    r = nav.enviar("/emision/nueva", **{**campos, "precio": ["x", ""]})
    assert r.status_code == 422 and "&lt;b&gt;Sitio" in r.text
    r = nav.enviar("/emision/nueva", **campos)
    assert "SETP990000000" in r.text and "$2.380.000" in r.text and "<b>Sitio" not in r.text
    pdf = nav.ver("/emision/1/pdf")
    assert pdf.content.startswith(b"%PDF") and "attachment" in pdf.headers["content-disposition"]
    assert "Registrado en CXC-" in nav.enviar("/emision/1/registrar").text
    assert "apagado" in nav.enviar("/emision/1/enviar").text
    r = nav.enviar("/emision/1/anular", ficha=str(uuid.uuid4()), motivo="Prueba")
    assert "NC1 firmada" in r.text
    cuenta = cuenta_aprobada(m)
    assert "Hacer soporte" in nav.ver("/emision").text
    assert "No lleva" in nav.ver(f"/emision/nueva?documento={cuenta.id}").text


def test_datos_del_tercero_en_pantalla(nav, m):
    nav.ingresar()
    base = {
        "id": m.contratista.id, "tipo_identificacion": "CC", "identificacion": "52000111",
        "nombre": "Ana", "obligado_a_facturar": "no",
    }  # fmt: skip
    for mal in ({"municipio": "99999", "direccion": "x"}, {"codigo_postal": "1"},
                {"direccion": "x", "municipio": ""}, {"responsabilidades": ["X"]}):  # fmt: skip
        assert nav.enviar("/terceros", **{**base, **mal}).status_code == 422, mal
    r = nav.enviar("/terceros", **base, direccion="Calle 9", municipio="05001",
                   persona_natural="true", responsabilidades=["O-15", "O-13"])  # fmt: skip
    assert r.status_code == 200
    m.ctx.db.refresh(m.contratista)
    assert m.contratista.responsabilidades == "O-13;O-15" and m.contratista.persona_natural


def test_otra_empresa_no_usa_mis_datos(m, db):
    ajeno = Mundo(nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co"))
    f = facturar(m)
    assert emision.fiscales(ajeno.ctx) is None
    with pytest.raises(s.ErrorNegocio, match="datos fiscales"):
        facturar(ajeno)
    db.rollback()
    preparar(ajeno)
    with pytest.raises(s.NoExiste):
        facturar(ajeno, tercero_id=m.proveedor.id)
    db.rollback()
    with pytest.raises(s.NoExiste):
        emision.archivo(ajeno.ctx, f.id, "xml")
    assert ajeno.ctx.db.query(DatosFiscales).count() == 2
