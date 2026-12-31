import io
import uuid

import pytest
from openpyxl import Workbook, load_workbook

from app import contabilidad, plan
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


def test_los_productos_solo_usan_auxiliares(m):
    plan.importar(m.ctx, excel(*BASE))
    for mala in ("5195", "519595", "777777"):
        with pytest.raises(s.ErrorNegocio, match=mala):
            m.concepto(TipoConcepto.GASTO, "Otro", mala)
        with pytest.raises(s.ErrorNegocio, match=mala):
            s.crear_tarifa(
                m.ctx, nombre="Otra", base=BaseRetencion.SUBTOTAL, porcentaje=s.Decimal(4),
                base_minima=s.Decimal(0), cuenta=mala, desde=s.hoy(),
            )  # fmt: skip
        m.ctx.db.rollback()
    assert "Auxiliar 51959501 creada" in plan.agregar(m.ctx, "51959501", "Otros")
    m.concepto(TipoConcepto.GASTO, "Otro", "51959501")
    with pytest.raises(s.ErrorNegocio, match="no sirve"):
        m.concepto(TipoConcepto.INGRESO, "Venta", "51959501")
    cuenta = m.ctx.db.scalar(m.ctx.listar(Cuenta, Cuenta.codigo == "51959501"))
    with pytest.raises(s.ErrorNegocio, match="usa esta cuenta"):
        plan.editar(m.ctx, cuenta.id, "Otros", False)
    m.ctx.db.rollback()
    # Lo que ya tenía una cuenta de antes se puede seguir editando.
    s.guardar_concepto(
        m.ctx,
        id_=m.gasto.id,
        tipo=m.gasto.tipo,
        nombre="Honorarios 2",
        cuenta=m.gasto.cuenta,
        activo=True,
    )


def test_el_primer_auxiliar_recibe_lo_que_usaba_la_subcuenta(m):
    """El caso de Ronal: la cuenta de ahorros usaba 112005 y no dejaba crear 11200501."""
    ahorros = m.concepto(TipoConcepto.BANCO, "Cuenta de ahorros", "112005")
    tarifa = m.tarifa("10")
    tarifa.cuenta, tarifa.cuenta_a_favor = "236515", "135515"
    m.ctx.db.commit()
    base = [("1", "A"), ("11", "D"), ("1120", "Ahorros"), ("112005", "Bancos"), ("13", "x"),
            ("1355", "x"), ("135515", "x"), ("2", "x"), ("23", "x"), ("2365", "x"),
            ("236515", "x")]  # fmt: skip
    aviso = plan.importar(m.ctx, excel(*base))
    assert "Subcuentas sin auxiliar: 3" in aviso
    aviso = plan.agregar(m.ctx, "11200501", "Bancolombia ahorros")
    assert "«Cuenta de ahorros» ahora usa la 11200501" in aviso
    m.ctx.db.refresh(ahorros)
    assert ahorros.cuenta == "11200501"
    # Una segunda al lado no mueve nada.
    assert "ahora usa" not in plan.agregar(m.ctx, "11200502", "Otro banco")
    assert "Auxiliares creados: 2" in plan.crear_auxiliares(m.ctx)
    m.ctx.db.refresh(tarifa)
    assert (tarifa.cuenta, tarifa.cuenta_a_favor) == ("23651501", "13551501")
    assert not plan.sin_auxiliar(plan.listar(m.ctx))


def test_dividir_un_auxiliar(m):
    plan.cargar_basico(m.ctx)
    c = m.concepto(TipoConcepto.GASTO, "Otro", "51959501")
    dos = excel(("5195950101", "Uno"), ("5195950102", "Dos"))
    with pytest.raises(s.ErrorNegocio, match="varias debajo"):
        plan.importar(m.ctx, dos)
    m.ctx.db.rollback()
    plan.agregar(m.ctx, "5195950101", "Uno")
    m.ctx.db.refresh(c)
    assert c.cuenta == "5195950101"
    contabilidad.registrar_manual(
        m.ctx, ficha=uuid.uuid4(), fecha=s.hoy(), descripcion="x",
        renglones=[
            contabilidad.Renglon("11050501", None, s.Decimal(5), s.Decimal(0)),
            contabilidad.Renglon("31050501", None, s.Decimal(0), s.Decimal(5)),
        ],
    )  # fmt: skip
    with pytest.raises(s.ErrorNegocio, match="ya tiene movimientos"):
        plan.agregar(m.ctx, "1105050101", "Caja 1")


def test_plan_basico_y_excel_de_ida_y_vuelta(m, db):
    plan.cargar_basico(m.ctx)
    cuentas = plan.listar(m.ctx)
    assert all(len(c.codigo) == 8 for c in plan.movimiento(m.ctx))
    assert not plan.sin_auxiliar(cuentas)
    hoja = load_workbook(io.BytesIO(plan.excel(m.ctx))).active
    filas = list(hoja.iter_rows(values_only=True))
    assert filas[0] == ("Nivel", "Transaccional", "Código", "Nombre", "Activo")
    assert filas[1][:3] == ("Clase", "No", "1")
    assert ("Auxiliar", "Sí", "11050501", "Caja general", "Sí") in filas
    otra = nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co")
    assert f"agregadas: {len(cuentas)}" in plan.importar(otra, plan.excel(m.ctx))


def test_lee_el_balance_de_prueba_de_siigo(m):
    """Solo toma el código y el nombre, nunca los saldos."""
    libro = Workbook()
    libro.active.append(["Nivel", "Transaccional", "Código cuenta contable",
                         "Nombre cuenta contable", "Saldo final"])  # fmt: skip
    for fila in (["Clase", "No", "1", "Activo", 5], ["Grupo", "No", "11", "Efectivo", 5]):
        libro.active.append(fila)
    libro.active.append(["Total general", None, None, None, 5])
    salida = io.BytesIO()
    libro.save(salida)
    assert "agregadas: 2" in plan.importar(m.ctx, salida.getvalue())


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
    assert "Administrativos" in nav.ver("/cuentas").text


def test_solo_quien_parametriza_cambia_el_plan(m):
    operador = s.Contexto(m.ctx.db, m.ctx.empresa, m.ctx.usuario, Rol.OPERADOR)
    for hacer in (
        lambda: plan.agregar(operador, "5", "Gastos"),
        lambda: plan.importar(operador, excel(*BASE)),
        lambda: plan.editar(operador, 1, "x", True),
        lambda: plan.crear_auxiliares(operador),
    ):
        with pytest.raises(s.SinPermiso):
            hacer()


def test_auxiliares_en_pantalla(nav, m):
    plan.importar(m.ctx, excel(("1", "Activo"), ("11", "D"), ("1120", "Ahorros"), ("112005", "B")))
    nav.ingresar()
    assert "1 subcuenta no tiene" in nav.ver("/cuentas").text
    r = nav.enviar("/cuentas", codigo="11200502", nombre="<b>Mi banco</b>")
    assert "Auxiliar 11200502 creada" in r.text and "<b>Mi" not in r.text
    assert "transaccional" in r.text and "no tiene" not in r.text
    r = nav.ver("/cuentas/excel")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert "Auxiliares creados: 0" in nav.enviar("/cuentas/auxiliares").text
