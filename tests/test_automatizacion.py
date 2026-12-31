import io
import threading
import zipfile
from datetime import date, timedelta
from decimal import Decimal

import pytest
from openpyxl import Workbook
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app import banco, contratos, facturas, informes, programados, tareas, xml_dian
from app import servicios as s
from app.db import fabrica
from app.models import (
    Clase,
    Documento,
    Empresa,
    Estado,
    FacturaElectronica,
    MovimientoBanco,
    Programado,
    Rol,
    TipoDocumento,
    Usuario,
)
from tests.test_reglas import Mundo

HOY = s.hoy()
UBL = "urn:oasis:names:specification:ubl:schema:xsd"


def xml_factura(
    numero="FV-1", emisor=("800197268", "4", "Proveedor SAS"),
    receptor=("900123456", "8", "Empresa"), base="1000000.00", iva="190000.00", total=None,
    fecha=None, vence=None, moneda="COP", tipo="01", cufe=None, raiz="Invoice", item="Hosting",
):  # fmt: skip
    fecha = fecha or HOY
    total = total or str(Decimal(base) + Decimal(iva))
    cufe = cufe or (numero.encode().hex() * 96)[:96]

    def parte(rol, datos):
        nit, dv, nombre = datos
        return (
            f"<cac:{rol}><cac:Party><cac:PartyTaxScheme><cbc:RegistrationName>{nombre}"
            f"</cbc:RegistrationName><cbc:CompanyID schemeID='{dv}' schemeName='31'>{nit}"
            f"</cbc:CompanyID></cac:PartyTaxScheme></cac:Party></cac:{rol}>"
        )

    credito = vence and (
        f"<cac:PaymentMeans><cbc:ID>2</cbc:ID><cbc:PaymentDueDate>{vence}</cbc:PaymentDueDate>"
        "</cac:PaymentMeans>"
    )
    return (
        f"<?xml version='1.0' encoding='UTF-8'?><{raiz} xmlns='{UBL}:{raiz}-2' "
        f"xmlns:cac='{UBL}:CommonAggregateComponents-2' xmlns:cbc='{UBL}:CommonBasicComponents-2'>"
        f"<cbc:ID>{numero}</cbc:ID><cbc:UUID>{cufe}</cbc:UUID><cbc:IssueDate>{fecha}</cbc:IssueDate>"
        f"<cbc:InvoiceTypeCode>{tipo}</cbc:InvoiceTypeCode>"
        f"<cbc:DocumentCurrencyCode>{moneda}</cbc:DocumentCurrencyCode>"
        f"{parte('AccountingSupplierParty', emisor)}{parte('AccountingCustomerParty', receptor)}"
        f"{credito or ''}<cac:TaxTotal><cbc:TaxAmount>{iva}</cbc:TaxAmount><cac:TaxSubtotal>"
        f"<cbc:TaxAmount>{iva}</cbc:TaxAmount><cac:TaxCategory><cac:TaxScheme><cbc:ID>01</cbc:ID>"
        "</cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>"
        f"<cac:LegalMonetaryTotal><cbc:LineExtensionAmount>{base}</cbc:LineExtensionAmount>"
        f"<cbc:PayableAmount>{total}</cbc:PayableAmount></cac:LegalMonetaryTotal>"
        f"<cac:InvoiceLine><cac:Item><cbc:Description>{item}</cbc:Description></cac:Item>"
        f"</cac:InvoiceLine></{raiz}>"
    ).encode()


def contenedor(xml: bytes) -> bytes:
    return (
        f"<AttachedDocument xmlns='{UBL}:AttachedDocument-2' "
        f"xmlns:cac='{UBL}:CommonAggregateComponents-2' xmlns:cbc='{UBL}:CommonBasicComponents-2'>"
        "<cac:Attachment><cac:ExternalReference><cbc:Description><![CDATA["
    ).encode() + xml + (
        b"]]></cbc:Description></cac:ExternalReference></cac:Attachment></AttachedDocument>"
    )  # fmt: skip


def hacer_zip(**archivos) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, contenido in archivos.items():
            z.writestr(nombre.replace("_", "."), contenido)
    return salida.getvalue()


@pytest.fixture
def m(ctx):
    return Mundo(ctx)


def comprar(m, numero="FV-0", **kw):
    return m.radicar(
        tipo=TipoDocumento.FACTURA_RECIBIDA, tercero_id=m.proveedor.id, numero=numero,
        **{"iva": Decimal(190000), **kw},
    )  # fmt: skip


def vender(m, numero="FE-1", **kw):
    return m.radicar(
        tipo=TipoDocumento.FACTURA_EMITIDA, tercero_id=m.proveedor.id, concepto_id=m.ingreso.id,
        numero=numero, **{"iva": Decimal(190000), **kw},
    )  # fmt: skip


# ---------- Facturas ----------


def test_factura_de_proveedor_conocido_se_registra_sola(m):
    tarifa = m.tarifa("4")
    comprar(m, tarifas=[tarifa.id])
    vence = HOY + timedelta(days=30)
    contenido = hacer_zip(
        f_xml=contenedor(xml_factura(vence=vence, item="Hosting &lt;b&gt;")), f_pdf=b"%PDF-1.7 x"
    )
    (r,) = facturas.importar(m.ctx, "a.zip", contenido)
    d = m.ctx.obtener(Documento, r.documento_id)
    assert (d.estado, d.numero, d.subtotal, d.iva) == (
        Estado.RADICADA, "FV-1", Decimal(1000000), Decimal(190000),
    )  # fmt: skip
    assert d.total_retenciones == Decimal(40000) and d.concepto_id == m.gasto.id
    assert d.automatico and d.vence == vence and d.falta_confirmar_recibo
    assert d.descripcion == "Hosting <b>"
    assert d.factura.tiene_pdf
    (otra,) = facturas.importar(m.ctx, "a.zip", contenido)
    assert "ya estaba" in otra.mensaje and otra.documento_id is None
    with pytest.raises(s.ErrorNegocio):
        s.confirmar_recibo(m.ctx, d.id, HOY + timedelta(days=1))
    s.confirmar_recibo(m.ctx, d.id, HOY)
    assert not d.falta_confirmar_recibo


def test_factura_con_dudas_queda_en_la_bandeja(m):
    # Proveedor sin historia.
    (r,) = facturas.importar(m.ctx, "a.xml", xml_factura())
    assert r.bien and r.documento_id is None and "primera" in r.mensaje
    # Con historia, pero con otros cargos en el total.
    comprar(m)
    (r,) = facturas.importar(m.ctx, "b.xml", xml_factura("FV-2", total="1290000.00"))
    assert "otros impuestos" in r.mensaje
    # Con una retención que ya no aplica por la base mínima.
    alta = m.tarifa("4", nombre="Compras", base_minima=Decimal(2000000))
    comprar(m, "FV-9", subtotal=Decimal(3000000), tarifas=[alta.id])
    (r,) = facturas.importar(m.ctx, "c.xml", xml_factura("FV-3"))
    assert "Compras" in r.mensaje and r.documento_id is None


def test_venta_propia_y_factura_ajena(m):
    propia = xml_factura(
        "FE-9", emisor=("900123456", "8", "Empresa"), receptor=("800197268", "4", "Proveedor SAS")
    )
    vender(m, "FE-8")
    (r,) = facturas.importar(m.ctx, "a.xml", propia)
    d = m.ctx.obtener(Documento, r.documento_id)
    assert d.clase == Clase.POR_COBRAR and d.estado == Estado.APROBADA
    (r,) = facturas.importar(m.ctx, "b.xml", xml_factura(receptor=("830000000", "0", "Otra")))
    assert not r.bien and "no es de" in r.mensaje


def test_factura_ya_escrita_a_mano_se_enlaza_o_avisa(m):
    d = comprar(m, "FV-1")
    (r,) = facturas.importar(m.ctx, "a.xml", xml_factura("FV-1"))
    assert r.documento_id == d.id and "enlazó" in r.mensaje
    comprar(m, "FV-2", subtotal=Decimal(999))
    (r,) = facturas.importar(m.ctx, "b.xml", xml_factura("FV-2"))
    assert r.documento_id is None and "no coinciden" in r.mensaje


def test_el_registro_debe_coincidir_con_el_xml(m):
    (r,) = facturas.importar(m.ctx, "a.xml", xml_factura())
    datos = dict(
        tipo=TipoDocumento.FACTURA_RECIBIDA, tercero_id=m.proveedor.id, numero="FV-1",
        iva=Decimal(190000), factura_id=r.factura_id,
    )  # fmt: skip
    with pytest.raises(s.ErrorNegocio, match="factura electrónica"):
        m.radicar(**{**datos, "subtotal": Decimal(5000000)})
    m.ctx.db.rollback()
    d = m.radicar(**datos)
    with pytest.raises(s.ErrorNegocio, match="ya está registrad"):
        m.radicar(**datos)
    m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="factura electrónica"):
        s.guardar_documento(
            m.ctx, m.datos(**{**datos, "numero": "FV-X", "factura_id": None}), documento_id=d.id
        )
    m.ctx.db.rollback()
    # Al anular el documento, la factura vuelve a la bandeja.
    s.anular(m.ctx, d.id, "error")
    assert m.ctx.obtener(FacturaElectronica, r.factura_id).situacion == "pendiente"
    assert m.radicar(**datos).id != d.id


@pytest.mark.parametrize(
    ("contenido", "dice"),
    [
        (b"hola", "no es un XML"),
        (b"", "no es un XML"),
        (b"<?xml version='1.0'?><!DOCTYPE a [<!ENTITY x SYSTEM 'file:///etc/passwd'>]><a>&x;</a>",
         "no es un XML"),
        (b"<!DOCTYPE a [<!ENTITY x 'xx'><!ENTITY y '&x;&x;&x;'>]><a>&y;</a>", "no es un XML"),
        (contenedor(b"<!DOCTYPE a [<!ENTITY x 'xx'>]><a>&x;</a>"), "no es un XML"),
        (contenedor(b""), "no es un XML"),
        (xml_factura(raiz="CreditNote"), "nota crédito"),
        (xml_factura(tipo="05"), "factura de venta"),
        (xml_factura(moneda="USD"), "USD"),
        (xml_factura(cufe="x"), "CUFE"),
        (xml_factura(base="NaN", total="1"), "no se entiende"),
        (xml_factura(base="1e40", total="1"), "no se entiende"),
        (xml_factura(fecha="2026-13-40"), "fecha"),
        (xml_factura(fecha=HOY + timedelta(days=2)), "futura"),
        (xml_factura(emisor=("12", "", "Malo")), "NIT"),
        (b"PK\x03\x04 roto", "ZIP"),
        (hacer_zip(a_txt=b"x"), "ningún XML"),
        (hacer_zip(a_xml=b"0" * (xml_dian.MAXIMO_XML + 1)), "demasiado grande"),
        (hacer_zip(**{f"a{i}_xml": b"x" for i in range(61)}), "más de 60"),
    ],
)  # fmt: skip
def test_archivos_hostiles_o_que_no_sirven(m, contenido, dice):
    comprar(m)
    resultados = facturas.importar(m.ctx, "a.xml", contenido)
    assert not any(r.bien for r in resultados)
    assert dice in resultados[0].mensaje
    assert m.ctx.db.scalar(select(FacturaElectronica)) is None


# ---------- Banco ----------


@pytest.mark.parametrize(
    ("texto", "valor"),
    [("1.234.567,89", "1234567.89"), ("1,234,567.89", "1234567.89"), ("-500", "-500"),
     ("(1.500)", "-1500"), ("$ 2.000", "2000"), ("1234,5", "1234.5"), ("300-", "-300"),
     ("", "0"), (1500.5, "1500.5"), (-20, "-20")],
)  # fmt: skip
def test_importes_del_banco(texto, valor):
    assert banco.leer_importe(texto) == Decimal(valor)


@pytest.mark.parametrize("texto", ["abc", "1.2.3", "1,23,456", "12.3456", float("nan"), "1e9"])
def test_importes_dudosos_se_rechazan(texto):
    with pytest.raises(s.ErrorNegocio):
        banco.leer_importe(texto)


def csv_banco(*filas):
    lineas = "\n".join(f"{HOY:%d/%m/%Y};{d};{v}" for d, v in filas)
    return f"Banco Ejemplo\n\nFecha;Descripción;Valor\n{lineas}\n;Total;0".encode("latin-1")


def test_conciliacion_automatica_y_asistida(m):
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    m.pagar(d, "400000")
    venta = vender(m)
    aviso = banco.importar(
        m.ctx, m.banco.id, "extracto.csv",
        csv_banco(("PAGO ANA", "-400.000"), ("PROVEEDOR SAS", "1.190.000"), ("4X1000", "-1.600")),
    )  # fmt: skip
    assert "nuevos: 3" in aviso and "solos: 1" in aviso
    por_valor = {p.movimiento.valor: p for p in banco.propuestas(m.ctx)}
    entrada, cobro = por_valor[Decimal(1190000)], por_valor[Decimal(-1600)]
    assert [x.id for x in entrada.documentos] == [venta.id]
    with pytest.raises(s.ErrorNegocio, match="contrarios"):
        banco.pagar(m.ctx, cobro.movimiento.id, venta.id, s.uuid.uuid4())
    m.ctx.db.rollback()
    pago = banco.pagar(m.ctx, entrada.movimiento.id, venta.id, s.uuid.uuid4())
    assert entrada.movimiento.pago_id == pago.id
    with pytest.raises(s.ErrorNegocio, match="ya está conciliado"):
        banco.explicar(m.ctx, entrada.movimiento.id, "otra cosa")
    m.ctx.db.rollback()
    banco.explicar(m.ctx, cobro.movimiento.id, "Gravamen 4x1000")
    assert banco.pendientes(m.ctx) == []
    (saldo,) = banco.saldos(m.ctx)
    assert saldo.saldo == Decimal(1190000 - 400000 - 1600)
    banco.importar(m.ctx, m.banco.id, "b.csv", csv_banco(("4x1000", "-20")))
    (nuevo,) = banco.propuestas(m.ctx)
    assert nuevo.motivo == "Gravamen 4x1000"
    banco.explicar(m.ctx, nuevo.movimiento.id, nuevo.motivo)
    # Reversar el pago devuelve el movimiento a pendientes.
    s.reversar_pago(m.ctx, pago.id, "error")
    assert [x.id for x in banco.pendientes(m.ctx)] == [entrada.movimiento.id]


def test_extractos_que_se_cruzan_no_duplican(m):
    igual = ("COMISION", "-5.000")
    banco.importar(m.ctx, m.banco.id, "a.csv", csv_banco(igual, igual))
    aviso = banco.importar(m.ctx, m.banco.id, "b.csv", csv_banco(igual, igual, ("OTRO", "7")))
    assert "nuevos: 1" in aviso and "estaban: 2" in aviso
    with pytest.raises(s.ErrorNegocio, match="ya estaban"):
        banco.importar(m.ctx, m.banco.id, "c.csv", csv_banco(igual))


def test_dos_pagos_iguales_no_se_adivinan(m):
    for numero in ("1", "2"):
        d = m.radicar(numero=numero)
        s.aprobar(m.ctx, d.id)
        m.pagar(d, "1000000")
    banco.importar(m.ctx, m.banco.id, "a.csv", csv_banco(("PAGO", "-1.000.000")))
    (p,) = banco.propuestas(m.ctx)
    assert len(p.pagos) == 2
    banco.unir(m.ctx, p.movimiento.id, p.pagos[0].id)
    extracto = p.movimiento.extracto_id
    with pytest.raises(s.ErrorNegocio, match="deshaz"):
        banco.borrar_extracto(m.ctx, extracto)
    m.ctx.db.rollback()
    banco.deshacer(m.ctx, p.movimiento.id)
    banco.borrar_extracto(m.ctx, extracto)
    assert m.ctx.db.scalar(select(MovimientoBanco)) is None


def test_excel_con_entidades_se_rechaza():
    libro = Workbook()
    libro.active.append(["Fecha", "Detalle", "Valor"])
    salida = io.BytesIO()
    libro.save(salida)
    nuevo = io.BytesIO()
    with zipfile.ZipFile(salida) as viejo, zipfile.ZipFile(nuevo, "w") as z:
        for i in viejo.infolist():
            dato = viejo.read(i)
            if i.filename == "xl/worksheets/sheet1.xml":
                dato = b"<!DOCTYPE a [<!ENTITY x SYSTEM 'file:///etc/passwd'>]>" + dato
            z.writestr(i.filename, dato)
    with pytest.raises(s.ErrorNegocio, match="dañado"):
        banco.leer_extracto(nuevo.getvalue())


def test_extracto_en_excel_con_debito_y_credito(m):
    libro = Workbook()
    libro.active.append(["Fecha", "Detalle", "Documento", "Débito", "Crédito"])
    libro.active.append([HOY, "Compra", 123, 2500.5, None])
    libro.active.append([HOY, "Consignación", "A1", None, 9000])
    salida = io.BytesIO()
    libro.save(salida)
    lineas = banco.leer_extracto(salida.getvalue())
    assert [(x.referencia, x.valor) for x in lineas] == [
        ("123", Decimal("-2500.5")), ("A1", Decimal(9000)),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "contenido",
    [b"", b"a;b\n1;2", b"\x00\x01", b"PK\x03\x04x", hacer_zip(a_xml=b"x"),
     hacer_zip(a_xml=b"0" * (banco.MAXIMO_DESCOMPRIMIDO + 1)),
     b"Fecha;Descripcion;Valor\n31/02/2026;x;5", b"Fecha;Descripcion;Valor\n01/01/2090;x;5",
     b"Fecha;Descripcion;Valor\n"],
)  # fmt: skip
def test_extractos_que_no_sirven(m, contenido):
    with pytest.raises(s.ErrorNegocio):
        banco.importar(m.ctx, m.banco.id, "x", contenido)


# ---------- Contratos y reserva ----------


def contrato(m, reserva=None, **kw):
    return contratos.guardar(
        m.ctx, **{**dict(
            id_=None, tercero_id=m.proveedor.id, numero="C-1", objeto="Desarrollo",
            valor=Decimal(5000000), inicio=HOY, fin=HOY + timedelta(days=90),
            reserva_porcentaje=reserva, activo=True,
        ), **kw},
    )  # fmt: skip


def test_reserva_sobre_lo_cobrado_sin_iva(m):
    contratos.definir_reserva(m.ctx, Decimal(20))
    c = contrato(m)
    d = vender(m, contrato_id=c.id)
    primero = m.pagar(d, "595000")
    assert contratos.saldo_reserva(m.ctx) == Decimal(100000)
    contratos.definir_reserva(m.ctx, None)
    m.pagar(d, "595000")
    assert contratos.saldo_reserva(m.ctx) == Decimal(100000)
    gasto = m.radicar(contrato_id=c.id, subtotal=Decimal(300000))
    s.aprobar(m.ctx, gasto.id)
    (b,) = contratos.balances(m.ctx)
    assert (b.facturado, b.cobrado, b.costos, b.resultado, b.reservado, b.por_facturar) == tuple(
        Decimal(x) for x in (1000000, 1190000, 300000, 700000, 100000, 4000000)
    )
    with pytest.raises(s.ErrorNegocio, match="solo tiene"):
        contratos.mover_reserva(m.ctx, usar=True, valor=Decimal(100001), motivo="x")
    m.ctx.db.rollback()
    contratos.mover_reserva(m.ctx, usar=True, valor=Decimal(30000), motivo="Impuestos")
    s.reversar_pago(m.ctx, primero.id, "error")
    assert contratos.saldo_reserva(m.ctx) == Decimal(-30000)
    with pytest.raises(DBAPIError):
        m.ctx.db.execute(text("DELETE FROM movimientos_reserva"))
    m.ctx.db.rollback()


def test_el_porcentaje_del_contrato_manda(m):
    contratos.definir_reserva(m.ctx, Decimal(20))
    c = contrato(m, reserva=Decimal(0))
    m.pagar(vender(m, contrato_id=c.id), "1190000")
    assert contratos.saldo_reserva(m.ctx) == 0
    with pytest.raises(s.ErrorNegocio, match="otro cliente"):
        otro = m.tercero("Otro", "CC", "99887766", False)
        m.radicar(
            tipo=TipoDocumento.FACTURA_EMITIDA, tercero_id=otro.id, concepto_id=m.ingreso.id,
            contrato_id=c.id, numero="FE-7",
        )  # fmt: skip


# ---------- Cuentas programadas ----------


def programar(m, **kw):
    return programados.crear(
        m.ctx, **{**dict(
            tipo=TipoDocumento.FACTURA_RECIBIDA, tercero_id=m.proveedor.id,
            concepto_id=m.gasto.id, descripcion="Bodega 7", subtotal=Decimal(1000000),
            iva=Decimal(190000), dia=1, plazo=5, hasta=None,
        ), **kw},
    )  # fmt: skip


def test_fechas_programadas():
    p = Programado(desde=date(2026, 11, 20), dia=15, hasta=date(2027, 2, 1))
    assert programados.fechas_pendientes(p, date(2027, 3, 1)) == [
        date(2026, 12, 15), date(2027, 1, 15),
    ]  # fmt: skip
    assert programados.fechas_pendientes(p, date(2026, 12, 14)) == []


def atrasar(m, p):
    """Como si se hubiera programado a comienzos de este mes."""
    p.desde = HOY.replace(day=1)
    m.ctx.db.commit()


def test_programada_se_registra_una_vez_y_espera_el_documento_real(m):
    p = programar(m)
    atrasar(m, p)
    assert tareas.ejecutar() + tareas.ejecutar() in (0, 1)
    (d,) = s.documentos(m.ctx)
    assert d.provisional and d.automatico and d.estado == Estado.RADICADA
    with pytest.raises(s.ErrorNegocio, match="programada"):
        s.aprobar(m.ctx, d.id)
    m.ctx.db.rollback()
    # La factura del mes corrige la cuenta programada en vez de crear otra.
    (r,) = facturas.importar(m.ctx, "a.xml", xml_factura(fecha=HOY))
    assert r.documento_id == d.id
    m.ctx.db.refresh(d)
    assert d.numero == "FV-1" and not d.provisional
    assert tareas.ejecutar() == 0
    s.aprobar(m.ctx, d.id)


def test_programada_no_repite_la_factura_que_llego_antes(m):
    comprar(m, "FV-1", fecha=HOY.replace(day=1), vence=HOY)
    p = programar(m)
    atrasar(m, p)
    tareas.ejecutar()
    assert len(s.documentos(m.ctx)) == 1


def test_programada_que_falla_avisa(m):
    p = programar(m, tipo=TipoDocumento.CUENTA_COBRO, tercero_id=m.contratista.id, iva=Decimal(0))
    for d in s.documentos(m.ctx):  # Si hoy es día 1 ya se registró.
        s.rechazar(m.ctx, d.id, "x")
    p.dia = HOY.day if HOY.day <= 28 else 28
    p.desde = HOY.replace(day=1)
    m.contratista.obligado_a_facturar = True
    m.ctx.db.commit()
    if not s.documentos(m.ctx):
        tareas.ejecutar()
        m.ctx.db.expire_all()
        assert "obligado a facturar" in p.error
        assert any("Bodega 7" in t for t, _ in s.resumen(m.ctx).pendientes)


# ---------- Calendario e informes ----------


def test_calendario_avisa_lo_cercano(m):
    programados.agregar_obligacion(m.ctx, "Retención de enero", HOY + timedelta(days=10))
    programados.agregar_obligacion(m.ctx, "Renta", HOY + timedelta(days=60))
    avisos = [t for t, _ in s.resumen(m.ctx).pendientes]
    assert len(avisos) == 1 and "Retención de enero" in avisos[0]


def test_informes(m):
    m.banco.saldo_inicial = Decimal(500000)
    m.ctx.db.commit()
    vieja = HOY - timedelta(days=45)
    venta = vender(m, fecha=vieja, vence=vieja)
    futura = m.radicar(vence=HOY + timedelta(days=10), subtotal=Decimal(2000000))
    s.aprobar(m.ctx, futura.id)
    f = informes.flujo(m.ctx)
    assert f.en_bancos == Decimal(500000)
    assert f.semanas[0].entra == venta.neto and f.semanas[1].sale == futura.neto
    assert f.semanas[-1].saldo == Decimal(500000 + 1190000 - 2000000)
    (fila,) = informes.cartera(m.ctx, Clase.POR_COBRAR)
    assert fila.tramos == [0, 0, venta.neto, 0, 0]
    r = informes.resultado(m.ctx, vieja, HOY)
    assert r.neto == Decimal(1000000 - 2000000) and r.iva_ventas == Decimal(190000)


def test_cargas_simultaneas_no_duplican(m):
    """Dos personas suben lo mismo a la vez y dos usan el mismo movimiento."""
    d = m.radicar(subtotal=Decimal(100))
    s.aprobar(m.ctx, d.id)
    errores = []

    def a_la_vez(hacer):
        def uno():
            with fabrica()() as db:
                ctx = s.Contexto(
                    db, db.get(Empresa, m.ctx.empresa.id), db.get(Usuario, m.ctx.usuario.id),
                    Rol.ADMINISTRADOR,
                )  # fmt: skip
                try:
                    hacer(ctx)
                except s.ErrorNegocio:
                    pass
                except Exception as e:
                    errores.append(e)

        hilos = [threading.Thread(target=uno) for _ in range(5)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()

    a_la_vez(lambda c: facturas.importar(c, "a.xml", xml_factura()))
    a_la_vez(lambda c: banco.importar(c, m.banco.id, "a.csv", csv_banco(("PAGO", "-50"))))
    a_la_vez(lambda c: banco.pagar(c, 1, d.id, s.uuid.uuid4()))
    m.ctx.db.expire_all()
    assert errores == []
    assert len(m.ctx.db.scalars(select(FacturaElectronica)).all()) == 1
    assert len(m.ctx.db.scalars(select(MovimientoBanco)).all()) == 1
    assert d.pagado == Decimal(50)
