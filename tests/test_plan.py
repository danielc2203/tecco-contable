import io

import pytest
from openpyxl import Workbook

from app import plan
from app import servicios as s
from app.models import BaseRetencion, Cuenta, Rol, TipoConcepto
from tests.conftest import nueva_empresa
from tests.test_reglas import Mundo


@pytest.fixture
def m(ctx):
    return Mundo(ctx)


def excel(*filas, encabezado=()):
    libro = Workbook()
    for f in encabezado:
        libro.active.append(f)
    libro.active.append(["Código", "Nombre", "Categoría", "Activo"])
    for codigo, nombre, *activa in filas:
        libro.active.append([codigo, nombre, "", *(activa or ["Sí"])])
    libro.active.append([])
    libro.active.append(["Procesado en diciembre 29 2026"])
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


BASE = (("5", "Gastos"), ("51", "Administrativos"), (5195, "Diversos"), ("519595", "Otros"))


def test_importar_arma_el_arbol_y_no_pisa_lo_existente(m):
    assert "agregadas: 4" in plan.importar(m.ctx, excel(*BASE))
    cuenta = m.ctx.db.scalar(m.ctx.listar(Cuenta, Cuenta.codigo == "5195"))
    plan.editar(m.ctx, cuenta.id, "Varios", True)
    aviso = plan.importar(m.ctx, excel(*BASE, ("51959501", "Software"), ("51959502", "X", "No")))
    assert "agregadas: 2" in aviso and "estaban: 4" in aviso
    assert cuenta.nombre == "Varios"
    (raiz,) = plan.arbol(plan.listar(m.ctx))
    assert [h.cuenta.codigo for h in raiz.hijos[0].hijos[0].hijos] == ["519595"]
    assert [c.codigo for c in plan.movimiento(m.ctx)] == ["51959501"]
    assert [c.codigo for c in plan.buscar(plan.listar(m.ctx), "sóft")] == ["51959501"]


@pytest.mark.parametrize(
    ("contenido", "dice"),
    [
        (b"Codigo;Nombre", "Excel"),
        (b"PK\x03\x04roto", "dañado"),
        (excel(("5", "Gastos"), ("5195", "Diversos")), "Falta la cuenta 51"),
        (excel(("5", "Gastos"), ("5", "Otra")), "repetida"),
        (excel(("519", "Mala")), "no es válido"),
        (excel(("=1+1", "Mala")), "no es válido"),
        (excel(), "no trae cuentas"),
    ],
)
def test_excel_que_no_sirve_no_deja_nada(m, contenido, dice):
    with pytest.raises(s.ErrorNegocio, match=dice):
        plan.importar(m.ctx, contenido)
    m.ctx.db.rollback()
    assert plan.listar(m.ctx) == []


def test_excel_de_otra_empresa_pide_confirmar(m):
    ajeno = excel(*BASE, encabezado=[["Cuentas contables"], ["Otra SAS"], ["901000000"]])
    with pytest.raises(s.ErrorNegocio, match="otra empresa"):
        plan.importar(m.ctx, ajeno)
    m.ctx.db.rollback()
    assert "agregadas: 4" in plan.importar(m.ctx, ajeno, es_modelo=True)
    propio = excel(("4", "Ingresos"), encabezado=[["Empresa"], ["900.123.456-8"]])
    assert "agregadas: 1" in plan.importar(m.ctx, propio)


def test_los_conceptos_solo_usan_cuentas_del_ultimo_nivel(m):
    plan.importar(m.ctx, excel(*BASE))
    for mala in ("5195", "777777"):
        with pytest.raises(s.ErrorNegocio, match=mala):
            m.concepto(TipoConcepto.GASTO, "Otro", mala)
        with pytest.raises(s.ErrorNegocio, match=mala):
            s.crear_tarifa(
                m.ctx, nombre="Otra", base=BaseRetencion.SUBTOTAL, porcentaje=s.Decimal(4),
                base_minima=s.Decimal(0), cuenta=mala, desde=s.hoy(),
            )  # fmt: skip
        m.ctx.db.rollback()
    c = m.concepto(TipoConcepto.GASTO, "Otro", "519595")
    cuenta = m.ctx.db.scalar(m.ctx.listar(Cuenta, Cuenta.codigo == "519595"))
    with pytest.raises(s.ErrorNegocio, match="usa esta cuenta"):
        plan.editar(m.ctx, cuenta.id, "Otros", False)
    m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="antes de dividirla"):
        plan.agregar(m.ctx, "51959501", "Software")
    m.ctx.db.rollback()
    # Lo que ya tenía una cuenta de antes se puede seguir editando.
    s.guardar_concepto(
        m.ctx,
        id_=m.gasto.id,
        tipo=m.gasto.tipo,
        nombre="Honorarios 2",
        cuenta="511035",
        activo=True,
    )
    s.guardar_concepto(m.ctx, id_=c.id, tipo=c.tipo, nombre="Otro", cuenta="", activo=True)
    plan.agregar(m.ctx, "51959501", "Software")


def test_plan_en_pantalla_y_separado_por_empresa(nav, m, db):
    ajeno = nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co")
    plan.importar(ajeno, excel(("5", "Secreto")))
    nav.ingresar()
    assert "Secreto" not in nav.ver("/cuentas").text
    cuenta = ajeno.db.scalar(ajeno.listar(Cuenta))
    assert nav.ver(f"/cuentas?editar={cuenta.id}").status_code == 404
    assert nav.enviar("/cuentas", id=cuenta.id, nombre="x").status_code == 404
    malo = excel(("5", "<script>alert(1)</script>"), ("51", "Administrativos"))
    r = nav.enviar("/cuentas/importar", archivos={"archivo": ("a.xlsx", malo, "x")})
    assert "agregadas: 2" in r.text and "<script>" not in r.text
    assert "51" in nav.ver("/cuentas?q=administra").text
    assert nav.enviar("/cuentas", codigo="12345", nombre="x").status_code == 422
    assert "Administrativos" in nav.ver("/parametros").text


def test_solo_quien_parametriza_cambia_el_plan(m):
    operador = s.Contexto(m.ctx.db, m.ctx.empresa, m.ctx.usuario, Rol.OPERADOR)
    for hacer in (
        lambda: plan.agregar(operador, "5", "Gastos"),
        lambda: plan.importar(operador, excel(*BASE)),
        lambda: plan.editar(operador, 1, "x", True),
    ):
        with pytest.raises(s.SinPermiso):
            hacer()
