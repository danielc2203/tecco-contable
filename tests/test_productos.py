import re
import uuid
from decimal import Decimal as D

import pytest

from app import contabilidad, emision, informes, plan, ubl
from app import servicios as s
from app.models import Concepto, Documento, Rol, TipoConcepto
from tests.conftest import nueva_empresa
from tests.test_emision import facturar, preparar
from tests.test_reglas import Mundo


@pytest.fixture
def m(ctx):
    mundo = Mundo(ctx)
    plan.cargar_basico(ctx)
    plan.agregar(ctx, "41554002", "Soporte")
    contabilidad.guardar_papeles(ctx, contabilidad.propuestas(ctx))
    preparar(mundo)
    return mundo


def producto(m, nombre="Soporte", cuenta="41554002", tipo=TipoConcepto.INGRESO, **kw) -> Concepto:
    return s.guardar_concepto(
        m.ctx, id_=None, tipo=tipo, nombre=nombre, cuenta=cuenta, activo=True,
        producto=s.DatosProducto(**kw),
    )  # fmt: skip


def saldos(m) -> dict[str, D]:
    return {x.cuenta: x.final for x in contabilidad.saldos(m.ctx, s.hoy(), s.hoy()) if x.final}


def renglon(p, precio):
    return ubl.Linea(p.nombre, p.codigo, D(1), "94", D(precio), D(19), concepto_id=p.id)


def test_cada_producto_entra_a_su_cuenta(m):
    soporte = producto(m, codigo="SOP", cuenta_devoluciones="41750501")
    e = facturar(m, renglon(m.ingreso, 1000), renglon(soporte, 300), renglon(soporte, 200))
    assert "concepto" not in emision.archivo(m.ctx, e.id, "xml").decode()
    d = emision.registrar(m.ctx, e.id)
    x = saldos(m)
    assert (x["41554001"], x["41554002"], x["24080501"]) == (-1000, -500, -285)
    assert [(c.nombre, v) for c, v in d.reparto] == [("Desarrollo", 1000), ("Soporte", 500)]
    vista = contabilidad.vista_documento(m.ctx, d)
    assert vista.asiento and ("41554002", "Soporte", 0, 500) in vista.partidas
    r = informes.resultado(m.ctx, s.hoy(), s.hoy())
    assert r.ingresos == [("Desarrollo", 1000), ("Soporte", 500)]
    # La nota crédito usa la cuenta de devoluciones de quien la tiene.
    emision.anular(m.ctx, e.id, uuid.uuid4(), "Devolución")
    x = saldos(m)
    assert x == {"41554002": -500, "41750501": 500}


def test_una_anulacion_sin_nota_solo_deshace(m):
    soporte = producto(m, cuenta_devoluciones="41750501")
    d = s.guardar_documento(
        m.ctx, m.datos(tipo=s.TipoDocumento.FACTURA_EMITIDA, tercero_id=m.proveedor.id,
                       concepto_id=soporte.id),
    )  # fmt: skip
    s.anular(m.ctx, d.id, "Error de digitación")
    assert saldos(m) == {}


@pytest.mark.parametrize(
    ("kw", "dice"),
    [
        (dict(cuenta=""), "cuenta contable del producto"),
        (dict(cuenta="415540"), "escoge una de ellas, como 41554001"),
        (dict(cuenta="51959501"), "no sirve"),
        (dict(codigo="<b>"), "solo lleva letras"),
        (dict(unidad="ZZ"), "unidad"),
        (dict(tarifa_iva="16"), "IVA"),
        (dict(precio=D(-1)), "negativo"),
        (dict(cuenta_devoluciones="51959501"), "4175"),
        (dict(cuenta="51959501", tipo=TipoConcepto.BANCO), "no sirve"),
        (dict(cuenta="11050501", tipo=TipoConcepto.BANCO), "no son productos"),
    ],
)
def test_productos_que_no_sirven(m, kw, dice):
    with pytest.raises(s.ErrorNegocio, match=re.escape(dice)):
        producto(m, **kw)


def test_codigo_unico_y_solo_quien_parametriza(m):
    producto(m, codigo="A1")
    with pytest.raises(s.ErrorNegocio, match="ya tiene el código"):
        producto(m, nombre="Otro", codigo="A1")
    m.ctx.db.rollback()
    m.ctx.rol = Rol.OPERADOR
    with pytest.raises(s.SinPermiso):
        producto(m, nombre="Otro")


def test_las_partes_deben_sumar_y_ser_de_la_empresa(m, db):
    ajeno = nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co")
    otro = Mundo(ajeno).ingreso
    base = dict(tipo=s.TipoDocumento.FACTURA_EMITIDA, tercero_id=m.proveedor.id,
                concepto_id=m.ingreso.id)  # fmt: skip
    with pytest.raises(s.ErrorNegocio, match="no suman"):
        s.guardar_documento(m.ctx, m.datos(**base, partes=[(m.ingreso.id, D(1))]))
    for ajena, error in ((otro.id, s.NoExiste), (m.gasto.id, s.ErrorNegocio)):
        with pytest.raises(error):
            s.guardar_documento(m.ctx, m.datos(**base, partes=[(ajena, D(1000000))]))


def test_del_producto_a_la_contabilidad_en_pantalla(nav, m, db):
    """El recorrido que pidió Ronal: cuenta, producto, factura y comprobante."""
    ajeno = nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co")
    otro = Mundo(ajeno).ingreso
    nav.ingresar()
    nav.enviar("/cuentas", codigo="41554003", nombre="Licencias")
    campos = dict(
        tipo="ingreso", codigo="LIC", nombre="Licencia <i>anual</i>", cuenta="41554003",
        precio="500.000", tarifa_iva="19", unidad="94", activo="true",
    )  # fmt: skip
    r = nav.enviar("/productos", **{**campos, "cuenta": "415540"})
    assert r.status_code == 422 and "como 41554001" in r.text
    r = nav.enviar("/productos", **campos)
    assert "Producto guardado" in r.text and "41554003" in r.text and "<i>anual" not in r.text
    p = m.ctx.db.scalar(m.ctx.listar(Concepto, Concepto.codigo == "LIC"))
    assert "LIC" in nav.ver(f"/productos?editar={p.id}").text
    assert nav.ver(f"/productos?editar={otro.id}").status_code == 404
    assert nav.ver(f"/productos?editar={m.banco.id}").status_code == 404
    assert nav.enviar("/productos", id=otro.id, nombre="x").status_code == 404
    assert "(41554003)" in nav.ver("/emision/nueva").text
    assert "(41554003)" in nav.ver("/documentos/nuevo?clase=por_cobrar").text
    # Con solo escoger el producto, lo demás sale de él.
    factura = dict(
        ficha=str(uuid.uuid4()), tercero_id=m.proveedor.id, vence=s.hoy(), medio_pago="47",
        producto=[p.id, ""], descripcion=["", ""], cantidad=["2", ""], unidad=["", ""],
        precio=["", ""], iva=["producto", "producto"],
    )  # fmt: skip
    assert nav.enviar("/emision/nueva", **{**factura, "producto": [otro.id, ""]}).status_code == 404
    r = nav.enviar("/emision/nueva", **factura)
    assert "$1.190.000" in r.text and "cuenta 41554003" in r.text
    r = nav.enviar("/emision/1/registrar")
    assert "Contabilizado en el comprobante" in r.text and "Licencias" in r.text
    assert m.ctx.db.query(Documento).count() == 1
    assert saldos(m)["41554003"] == -1000000
