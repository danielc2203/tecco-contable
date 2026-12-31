import threading
import uuid
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app import servicios as s
from app.db import fabrica
from app.dinero import calcular_retencion, leer_porcentaje, leer_valor, pesos
from app.exportar import libro_contador
from app.models import (
    Auditoria,
    BaseRetencion,
    Documento,
    Estado,
    Pago,
    Rol,
    TipoConcepto,
    TipoDocumento,
)
from tests.conftest import CLAVE, nueva_empresa


class Mundo:
    def __init__(self, ctx):
        self.ctx = ctx
        self.contratista = self.tercero("Ana Contratista", "CC", "52000111", False)
        self.proveedor = self.tercero("Proveedor SAS", "NIT", "800197268-4", True)
        self.gasto = self.concepto(TipoConcepto.GASTO, "Honorarios", "51103501")
        self.ingreso = self.concepto(TipoConcepto.INGRESO, "Desarrollo", "41554001")
        self.banco = self.concepto(TipoConcepto.BANCO, "Banco", "11100501")

    def tercero(self, nombre, tipo, numero, obligado):
        return s.guardar_tercero(
            self.ctx, id_=None, tipo_identificacion=tipo, identificacion=numero, nombre=nombre,
            correo="", obligado_a_facturar=obligado, datos_pago="",
        )  # fmt: skip

    def concepto(self, tipo, nombre, cuenta):
        return s.guardar_concepto(
            self.ctx, id_=None, tipo=tipo, nombre=nombre, cuenta=cuenta, activo=True
        )

    def tarifa(self, porcentaje="10", desde=date(2026, 1, 1), nombre="Retefuente", **kw):
        return s.crear_tarifa(
            self.ctx, nombre=nombre, porcentaje=Decimal(porcentaje), desde=desde, cuenta="23651501",
            **{"base": BaseRetencion.SUBTOTAL, "base_minima": Decimal(0), **kw},
        )  # fmt: skip

    def datos(self, **kw):
        base = dict(
            ficha=uuid.uuid4(), tipo=TipoDocumento.CUENTA_COBRO, tercero_id=self.contratista.id,
            concepto_id=self.gasto.id, numero="1", descripcion="Diseño", fecha=s.hoy(),
            vence=s.hoy(), subtotal=Decimal("1000000"), iva=Decimal(0), tarifas=[],
        )  # fmt: skip
        return s.DatosDocumento(**{**base, **kw})

    def radicar(self, **kw):
        return s.guardar_documento(self.ctx, self.datos(**kw))

    def pagar(self, doc, valor, ficha=None, ctx=None):
        return s.registrar_pago(
            ctx or self.ctx, doc.id, ficha=ficha or uuid.uuid4(), banco_id=self.banco.id,
            fecha=s.hoy(), valor=Decimal(valor), referencia="TRX1",
        )  # fmt: skip


@pytest.fixture
def m(ctx):
    return Mundo(ctx)


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("1.250.000", "1250000.00"),
        ("$ 1.250.000,50", "1250000.50"),
        ("1250000", "1250000.00"),
        ("1250000.5", "1250000.50"),
        ("1.250", "1250.00"),
        ("12,5", "12.50"),
    ],
)
def test_leer_valor(texto, esperado):
    assert leer_valor(texto) == Decimal(esperado)


@pytest.mark.parametrize("texto", ["", "abc", "-5", "1,250,000", "1.25.000", "1e9", "1,234"])
def test_leer_valor_rechaza_lo_ambiguo(texto):
    with pytest.raises(ValueError):
        leer_valor(texto)


def test_formato_y_redondeo():
    assert pesos(Decimal("1250000.50")) == "$1.250.000,50"
    assert pesos(Decimal("-1000.00")) == "-$1.000"
    assert calcular_retencion(Decimal("1005"), Decimal("10")) == Decimal("101.00")
    assert leer_porcentaje("6,9 %") == Decimal("6.9")


def test_digito_de_verificacion():
    assert s.digito_verificacion("800197268") == 4  # NIT de la DIAN
    with pytest.raises(s.ErrorNegocio, match="dígito"):
        s.normalizar_identificacion("NIT", "800197268-5")


def test_cuenta_de_cobro_de_obligado_a_facturar_se_rechaza(m):
    with pytest.raises(s.ErrorNegocio, match="factura electrónica"):
        m.radicar(tercero_id=m.proveedor.id)


def test_cuenta_de_cobro_no_lleva_iva(m):
    with pytest.raises(s.ErrorNegocio, match="IVA"):
        m.radicar(iva=Decimal("190000"))


def test_retenciones_y_neto(m):
    fuente = m.tarifa("11")
    reteiva = m.tarifa("15", nombre="ReteIVA", base=BaseRetencion.IVA)
    d = m.radicar(
        tipo=TipoDocumento.FACTURA_RECIBIDA, tercero_id=m.proveedor.id, iva=Decimal("190000"),
        tarifas=[fuente.id, reteiva.id],
    )  # fmt: skip
    assert [r.valor for r in d.retenciones] == [Decimal("110000"), Decimal("28500")]
    assert d.neto == Decimal("1051500")


def test_tarifa_nueva_cierra_la_anterior_y_no_cambia_lo_registrado(m):
    vieja = m.tarifa("10")
    d = m.radicar(tarifas=[vieja.id])
    nueva = m.tarifa("11", desde=s.hoy() + timedelta(days=1))
    assert vieja.hasta == s.hoy()
    assert d.retenciones[0].porcentaje == Decimal("10")
    with pytest.raises(s.ErrorNegocio, match="vigente"):
        m.radicar(numero="2", tarifas=[nueva.id])


def test_base_minima(m):
    tarifa = m.tarifa(base_minima=Decimal("2000000"))
    with pytest.raises(s.ErrorNegocio, match="base"):
        m.radicar(tarifas=[tarifa.id])


def test_doble_envio_no_duplica(m):
    datos = m.datos()
    assert s.guardar_documento(m.ctx, datos).id == s.guardar_documento(m.ctx, datos).id


def test_numero_repetido_solo_si_el_anterior_esta_vivo(m):
    d = m.radicar()
    with pytest.raises(s.ErrorNegocio, match="ya está registrado"):
        m.radicar()
    s.rechazar(m.ctx, d.id, "Valor errado")
    assert m.radicar().radicado == 2


def test_no_se_paga_sin_aprobar(m):
    with pytest.raises(s.ErrorNegocio, match="aprobados"):
        m.pagar(m.radicar(), "1000")


def test_dos_aprobaciones(m, db):
    ana = s.agregar_usuario(
        m.ctx, correo="ana@ejemplo.co", nombre="Ana", rol=Rol.APROBADOR, clave=CLAVE
    )
    s.cambiar_aprobaciones(m.ctx, 2)
    d = m.radicar()
    assert s.aprobar(m.ctx, d.id).estado == Estado.RADICADA
    with pytest.raises(s.ErrorNegocio, match="otra persona"):
        s.aprobar(m.ctx, d.id)
    ctx_ana = s.Contexto(db, m.ctx.empresa, ana, Rol.APROBADOR)
    assert s.aprobar(ctx_ana, d.id).estado == Estado.APROBADA


def test_no_se_exigen_mas_aprobadores_de_los_que_hay(m):
    with pytest.raises(s.ErrorNegocio, match="Solo hay 1"):
        s.cambiar_aprobaciones(m.ctx, 2)


def test_corregir_borra_las_aprobaciones_previas(m):
    s.agregar_usuario(m.ctx, correo="a@b.co", nombre="A", rol=Rol.APROBADOR, clave=CLAVE)
    s.cambiar_aprobaciones(m.ctx, 2)
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    s.guardar_documento(m.ctx, m.datos(subtotal=Decimal("5000000")), documento_id=d.id)
    assert d.aprobaciones == [] and d.neto == Decimal("5000000") and d.radicado == 1


def test_aprobado_no_se_corrige(m):
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    with pytest.raises(s.ErrorNegocio, match="sin aprobar"):
        s.guardar_documento(m.ctx, m.datos(), documento_id=d.id)


def saldo(db, doc):
    db.expire_all()
    return db.get(Documento, doc.id).saldo


def test_abonos_sobrepago_y_reverso(m, db):
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    pago = m.pagar(d, "400000")
    assert saldo(db, d) == Decimal("600000")
    with pytest.raises(s.ErrorNegocio, match="supera el saldo"):
        m.pagar(d, "600000.01")
    with pytest.raises(s.ErrorNegocio, match="reversa los pagos"):
        s.anular(m.ctx, d.id, "x")
    s.reversar_pago(m.ctx, pago.id, "Cuenta equivocada")
    assert saldo(db, d) == Decimal("1000000")
    with pytest.raises(s.ErrorNegocio, match="ya fue reversado"):
        s.reversar_pago(m.ctx, pago.id, "Otra vez")
    s.anular(m.ctx, d.id, "Duplicada")
    assert d.estado == Estado.ANULADA


def test_pago_reenviado_no_duplica(m):
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    ficha = uuid.uuid4()
    assert m.pagar(d, "1000", ficha).id == m.pagar(d, "1000", ficha).id


def en_paralelo(cantidad, tarea):
    """Corre la tarea en hilos con su propia sesión y devuelve los errores."""
    barrera, errores = threading.Barrier(cantidad), []

    def correr(i):
        with fabrica()() as db:
            barrera.wait()
            try:
                tarea(db, i)
            except Exception as e:
                errores.append(e)

    hilos = [threading.Thread(target=correr, args=(i,)) for i in range(cantidad)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    return errores


def test_pagos_simultaneos_no_superan_el_saldo(m, db):
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    errores = en_paralelo(
        5,
        lambda db2, i: m.pagar(
            d, "1000000", ctx=s.Contexto(db2, m.ctx.empresa, m.ctx.usuario, Rol.OPERADOR)
        ),
    )
    assert len(errores) == 4 and all(isinstance(e, s.ErrorNegocio) for e in errores)
    assert saldo(db, d) == 0


def test_radicados_simultaneos_son_consecutivos(m, db):
    errores = en_paralelo(
        5,
        lambda db2, i: s.guardar_documento(
            s.Contexto(db2, m.ctx.empresa, m.ctx.usuario, Rol.OPERADOR), m.datos(numero=f"N{i}")
        ),
    )
    assert errores == []
    assert sorted(db.scalars(select(Documento.radicado))) == [1, 2, 3, 4, 5]


def test_empresas_aisladas(m, db):
    d = m.radicar()
    otra = nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co")
    with pytest.raises(s.NoExiste):
        s.aprobar(otra, d.id)
    assert s.documentos(otra) == []
    # Aunque el código fallara, la base impide enlazar datos de dos empresas.
    with pytest.raises(IntegrityError):
        db.execute(
            text("UPDATE documentos SET empresa_id = :e WHERE id = :d"),
            {"e": otra.empresa.id, "d": d.id},
        )


@pytest.mark.parametrize("tabla", ["auditoria", "pagos"])
@pytest.mark.parametrize("orden", ["DELETE FROM {}", "UPDATE {} SET empresa_id = empresa_id"])
def test_historial_y_pagos_son_inmutables(m, db, tabla, orden):
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    m.pagar(d, "1000")
    with pytest.raises(DBAPIError, match="no admite cambios"):
        db.execute(text(orden.format(tabla)))


@pytest.mark.parametrize(
    ("rol", "accion"),
    [
        (Rol.CONTADOR, lambda m, c, d: s.aprobar(c, d.id)),
        (Rol.CONTADOR, lambda m, c, d: s.guardar_documento(c, m.datos(numero="9"))),
        (Rol.OPERADOR, lambda m, c, d: s.aprobar(c, d.id)),
        (Rol.OPERADOR, lambda m, c, d: s.anular(c, d.id, "x")),
        (Rol.APROBADOR, lambda m, c, d: m.pagar(d, "1", ctx=c)),
        (Rol.APROBADOR, lambda m, c, d: libro_contador(c, d.fecha, d.fecha)),
        (Rol.OPERADOR, lambda m, c, d: s.cambiar_aprobaciones(c, 1)),
    ],
)
def test_permisos(m, db, rol, accion):
    d = m.radicar()
    with pytest.raises(s.SinPermiso):
        accion(m, s.Contexto(db, m.ctx.empresa, m.ctx.usuario, rol), d)


def test_excel_del_contador(m, db):
    tarifa = m.tarifa("10")
    d = m.radicar(tarifas=[tarifa.id], descripcion="=1+1")
    m.radicar(numero="sin aprobar")
    s.aprobar(m.ctx, d.id)
    pago = m.pagar(d, "900000")
    s.reversar_pago(m.ctx, pago.id, "Error")
    venta = m.radicar(
        tipo=TipoDocumento.FACTURA_EMITIDA, tercero_id=m.proveedor.id, concepto_id=m.ingreso.id,
        numero="FE1",
    )  # fmt: skip
    m.pagar(venta, "1000000")
    db.expire_all()
    libro = load_workbook(BytesIO(libro_contador(m.ctx, s.hoy(), s.hoy())))
    docs = list(libro["Documentos"].values)
    assert [f[0] for f in docs[1:]] == ["CXP-00001", "CXC-00003"]
    assert docs[1][8] == "51103501" and docs[1][13] == 900000 and docs[1][14] == "PENDIENTE"
    assert libro["Documentos"]["J2"].data_type == "s"
    assert list(libro["Retenciones"].values)[1][-1] == 100000
    assert [f[7:9] for f in list(libro["Pagos"].values)[1:]] == [
        (None, 900000), (None, -900000), (1000000, None),
    ]  # fmt: skip


def test_resumen_y_documento_soporte(m):
    d = m.radicar(fecha=s.hoy() - timedelta(days=9), vence=s.hoy() - timedelta(days=1))
    assert s.resumen(m.ctx).por_pagar == 0
    s.aprobar(m.ctx, d.id)
    r = s.resumen(m.ctx)
    assert r.por_pagar == r.vencido_por_pagar == Decimal("1000000")
    assert r.sin_documento_soporte == [d]
    s.registrar_documento_soporte(m.ctx, d.id, "DS1")
    assert s.resumen(m.ctx).sin_documento_soporte == []


def test_soporte_valida_contenido(m, tmp_path):
    d = m.radicar()
    with pytest.raises(s.ErrorNegocio, match="PDF"):
        s.adjuntar_soporte(m.ctx, d.id, nombre="x.pdf", contenido=b"<html>", carpeta=tmp_path)
    x = s.adjuntar_soporte(
        m.ctx, d.id, nombre="../../etc/cuenta.exe", contenido=b"%PDF-1.7", carpeta=tmp_path
    )
    assert x.nombre == "cuenta.pdf"
    assert s.ruta_soporte(tmp_path, x).read_bytes() == b"%PDF-1.7"


def test_todo_queda_en_el_historial(m, db):
    d = m.radicar()
    s.aprobar(m.ctx, d.id)
    m.pagar(d, "1000")
    acciones = db.scalars(
        select(Auditoria.accion).where(Auditoria.entidad == "documento").order_by(Auditoria.id)
    ).all()
    assert acciones == ["radicar", "aprobar", "pagar"]
    assert db.scalar(select(Pago)).creado_por == m.ctx.usuario.id
