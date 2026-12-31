"""Borradores de declaraciones, información exógena y datos de la PILA."""

import uuid
from datetime import date
from decimal import Decimal as D
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app import contabilidad, exogena, impuestos, nomina
from app import servicios as s
from app.models import BaseRetencion, TipoCaja, TipoConcepto, TipoDocumento
from tests.test_contabilidad import manual, mover
from tests.test_emision import facturar, linea, preparar
from tests.test_nomina import emplear, liquidar
from tests.test_reglas import Mundo

ENERO = date(2027, 1, 1), date(2027, 1, 31)
FEBRERO = date(2027, 2, 1), date(2027, 2, 28)


@pytest.fixture
def m(ctx, monkeypatch):
    ir_a(monkeypatch, date(2027, 1, 20))
    mundo = Mundo(ctx)
    from app import plan

    plan.cargar_basico(ctx)
    cuentas = {mundo.gasto: "51103501", mundo.ingreso: "41554001", mundo.banco: "11100501"}
    for c, cuenta in cuentas.items():
        s.guardar_concepto(ctx, id_=c.id, tipo=c.tipo, nombre=c.nombre, cuenta=cuenta, activo=True)
    contabilidad.guardar_papeles(ctx, contabilidad.propuestas(ctx))
    return mundo


def ir_a(monkeypatch, dia):
    monkeypatch.setattr(s, "hoy", lambda: dia)


def documento(m, tipo, quien, subtotal, iva=0, tarifas=(), concepto=None, numero=None):
    d = s.guardar_documento(
        m.ctx,
        s.DatosDocumento(
            ficha=uuid.uuid4(), tipo=tipo, tercero_id=quien.id,
            concepto_id=(concepto or m.gasto).id, numero=numero or uuid.uuid4().hex[:8],
            descripcion="x", fecha=s.hoy(), vence=s.hoy(), subtotal=D(subtotal), iva=D(iva),
            tarifas=[t.id for t in tarifas],
        ),
    )  # fmt: skip
    if d.estado == s.Estado.RADICADA:
        s.aprobar(m.ctx, d.id)
    return d


def vender(m, subtotal, iva=0, tarifas=()):
    return documento(
        m, TipoDocumento.FACTURA_EMITIDA, m.proveedor, subtotal, iva, tarifas, m.ingreso
    )


def comprar(m, subtotal, iva=0, tarifas=(), concepto=None):
    return documento(
        m, TipoDocumento.FACTURA_RECIBIDA, m.proveedor, subtotal, iva, tarifas, concepto
    )


def crear_tarifa(m, nombre, porcentaje, cuenta, a_favor="13551501", base=BaseRetencion.SUBTOTAL):
    return s.crear_tarifa(
        m.ctx, nombre=nombre, base=base, porcentaje=D(porcentaje), base_minima=D(0),
        cuenta=cuenta, cuenta_a_favor=a_favor, desde=date(2026, 1, 1),
    )  # fmt: skip


def gasto(m, nombre, cuenta):
    return s.guardar_concepto(
        m.ctx, id_=None, tipo=TipoConcepto.GASTO, nombre=nombre, cuenta=cuenta, activo=True
    )


def casillas(x) -> dict[int, int]:
    return {c.numero: int(c.valor) for _, grupo in x.partes for c in grupo if c.valor}


# ---------- IVA ----------


def test_iva_del_periodo(m):
    reteiva = crear_tarifa(m, "ReteIVA", "15", "23670501", "13551701", BaseRetencion.IVA)
    vender(m, 10000000, 1900000, [reteiva])
    vender(m, 2000000, 100000)
    vender(m, 500000)
    comprar(m, 3000000, 570000)
    comprar(m, 1000000, 190000, concepto=gasto(m, "Papelería", "51953001"))
    comprar(m, 400000)
    x = impuestos.iva(m.ctx, *ENERO, saldo_anterior=D(200000))
    assert casillas(x) == {
        27: 2000000, 28: 10000000, 39: 500000, 41: 12500000, 43: 12500000,
        51: 1000000, 53: 3000000, 54: 400000, 55: 4400000, 57: 4400000,
        58: 100000, 59: 1900000, 67: 2000000, 72: 190000, 75: 570000, 77: 760000, 81: 760000,
        82: 1240000, 84: 200000, 85: 285000, 88: 755000,
    }  # fmt: skip
    # El borrador coincide con los libros.
    assert not any("En los libros" in a for a in x.avisos)
    assert not casillas(impuestos.iva(m.ctx, *FEBRERO))


def test_iva_de_lo_anulado(m, monkeypatch):
    del_mes, de_antes = vender(m, 1000000, 190000), vender(m, 3000000, 570000)
    compra = comprar(m, 2000000, 380000)
    s.anular(m.ctx, del_mes.id, "error")
    assert casillas(impuestos.iva(m.ctx, *ENERO))[28] == 3000000
    ir_a(monkeypatch, date(2027, 2, 3))
    s.anular(m.ctx, de_antes.id, "error")
    s.anular(m.ctx, compra.id, "error")
    # Enero no cambia; en febrero se descuenta la venta y se devuelve la compra.
    enero, febrero = (casillas(impuestos.iva(m.ctx, *p)) for p in (ENERO, FEBRERO))
    assert (enero[28], enero[59], enero[75]) == (3000000, 570000, 380000)
    assert (febrero[42], febrero[79], febrero[56], febrero[66]) == (
        3000000, 570000, 2000000, 380000,
    )  # fmt: skip
    assert febrero[83] == febrero[89] == 190000
    juntos = casillas(impuestos.iva(m.ctx, ENERO[0], FEBRERO[1]))
    assert juntos == {}


def test_iva_mezclado_lo_reparte_y_lo_avisa(m):
    d = comprar(m, 1500000, 190000)
    x = impuestos.iva(m.ctx, *ENERO)
    assert (casillas(x)[53], casillas(x)[54]) == (1000000, 500000)
    assert any(d.codigo in a for a in x.avisos)


def test_iva_por_tarifa_de_la_factura_emitida(m):
    preparar(m)
    e = facturar(m, linea("1000000", "19"), linea("1000000", "5"), linea("1000000", None))
    d = m.ctx.db.get(s.Documento, e.documento_id) if e.documento_id else None
    if d is None:
        from app import emision

        d = emision.registrar(m.ctx, e.id)
    if d.estado == s.Estado.RADICADA:
        s.aprobar(m.ctx, d.id)
    hoy = e.momento.astimezone(s.BOGOTA).date()
    dia = min(d.fecha, hoy)
    x = impuestos.iva(m.ctx, date(dia.year, 1, 1), date(2027, 12, 31))
    c = casillas(x)
    assert (c[27], c[28], c[39], c[58], c[59]) == (1000000, 1000000, 1000000, 50000, 190000)


def test_no_responsable_no_descuenta(m):
    preparar(m)
    from app import emision

    emision.fiscales(m.ctx).responsable_iva = False
    m.ctx.db.commit()
    comprar(m, 1000000, 190000)
    x = impuestos.iva(m.ctx, *ENERO)
    assert casillas(x)[54] == 1000000 and 77 not in casillas(x)
    # En la exógena ese IVA es mayor valor del costo.
    f = exogena.armar(m.ctx, 2027).formato("1001")
    [fila] = f.filas
    assert fila[f.columnas.index("Pago deducible")] == 1000000
    assert fila[f.columnas.index("IVA mayor valor deducible")] == 190000


# ---------- Retención ----------


def test_retencion_del_mes(m, monkeypatch):
    honorarios = crear_tarifa(m, "Honorarios", "10", "23651501")
    servicios = crear_tarifa(m, "Servicios", "4", "23652501")
    reteiva = crear_tarifa(m, "ReteIVA", "15", "23670501", "13551701", BaseRetencion.IVA)
    reteica = crear_tarifa(m, "ReteICA", "0.966", "23680501", "13551801")
    natural = documento(m, TipoDocumento.CUENTA_COBRO, m.contratista, 2000000, 0, [honorarios])
    comprar(m, 5000000, 950000, [servicios, reteiva, reteica])
    e = emplear(m, m.tercero("Laura Peña", "CC", "1000222", False), salario=D(12000000))
    n = liquidar(m)
    x = impuestos.retencion(m.ctx, 2027, 1)
    c = casillas(x)
    assert (c[79], c[95]) == (2000000, 200000)
    assert (c[31], c[44]) == (5000000, 200000)
    # 15 % de 950.000 son 142.500: al múltiplo de mil más cercano.
    assert c[131] == c[134] == 143000
    retenido = next(
        r.valor for r in nomina.resumir(m.ctx)[0].resultados[n.volantes[0].id].deducciones
        if r.clave == "retencion"
    )  # fmt: skip
    assert c[93] == impuestos.redondear(retenido) > 0 and c[77] < 12000000
    assert c[130] == 400000 + c[93] and c[138] == c[136] == c[130] + c[134]
    assert any("ICA" in a for a in x.avisos) and not any("En los libros" in a for a in x.avisos)
    assert e.id
    # La autorretención especial se calcula sobre los ingresos.
    vender(m, 10000000)
    c = casillas(impuestos.retencion(m.ctx, 2027, 1, autorretencion=D("1.1")))
    assert (c[59], c[68]) == (10000000, 110000)
    ir_a(monkeypatch, date(2027, 2, 3))
    s.anular(m.ctx, natural.id, "error")
    c = casillas(impuestos.retencion(m.ctx, 2027, 2))
    assert c[129] == 200000 and c[130] == -200000


def test_retencion_vacia_dice_que_no_se_presenta(m):
    x = impuestos.retencion(m.ctx, 2027, 1)
    assert x.vacia and any("no hay que presentar" in a for a in x.avisos)


# ---------- ICA ----------


def test_ica(m):
    reteica = crear_tarifa(m, "ReteICA", "0.966", "23680501", "13551801")
    vender(m, 10000000, 1900000, [reteica])
    comprar(m, 1000000, 190000, [reteica])
    mover(m, TipoCaja.ENTRADA, 50000, "42100501", fecha=s.hoy())
    x = impuestos.ica(
        m.ctx, *ENERO, tarifa=D(10), fuera=D(1000000), avisos_tableros=True
    )  # fmt: skip
    valores = {c.nombre.split(",")[0]: int(c.valor) for _, g in x.partes for c in g}
    assert valores["Ingresos brutos del periodo"] == 10050000
    assert valores["Base gravable"] == 9050000
    assert valores["Industria y comercio"] == 91000 and valores["Avisos y tableros"] == 14000
    assert valores["Menos ICA que nos retuvieron"] == 97000
    assert valores["Saldo a pagar"] == 8000
    assert valores["Se declaran aparte en Bogotá"] == 10000
    with pytest.raises(s.ErrorNegocio, match="otros municipios"):
        impuestos.ica(m.ctx, *ENERO, fuera=D(99000000))


# ---------- Exógena ----------


def columna(f, nombre) -> list:
    return [fila[f.columnas.index(nombre)] for fila in f.filas]


def fila_de(f, concepto, numero) -> dict:
    [fila] = [
        x for x in f.filas
        if x[0] == concepto and x[f.columnas.index("Número")] == numero
    ]  # fmt: skip
    return dict(zip(f.columnas, fila, strict=True))


def test_exogena(m):
    honorarios = crear_tarifa(m, "Honorarios", "10", "23651501")
    reteiva = crear_tarifa(m, "ReteIVA", "15", "23670501", "13551701", BaseRetencion.IVA)
    documento(m, TipoDocumento.CUENTA_COBRO, m.contratista, 100000, 0, [honorarios])
    nube = gasto(m, "Nube", "51355501")
    comprar(m, 5000000, 950000, [reteiva], nube)
    chico = m.tercero("Chico SAS", "NIT", f"900111222-{s.digito_verificacion('900111222')}", True)
    documento(m, TipoDocumento.FACTURA_RECIBIDA, chico, 50000, 9500, (), nube)
    vender(m, 20000000, 3800000, [honorarios, reteiva])
    mover(m, TipoCaja.ENTRADA, 70000, "42100501", fecha=s.hoy())
    emplear(m, m.tercero("Laura Peña", "CC", "1000222", False), eps="Salud Vida",
            salario=D(8000000))  # fmt: skip
    liquidar(m)
    x = exogena.armar(m.ctx, 2027)

    pagos = x.formato("1001")
    numero = m.contratista.identificacion
    # Con retención se informa aunque sea poco.
    fila = fila_de(pagos, "5002", numero)
    assert (fila["Pago deducible"], fila["Retención de renta"]) == (100000, 10000)
    nit = m.proveedor.identificacion.partition("-")[0]
    fila = fila_de(pagos, "5004", nit)
    assert (fila["Pago deducible"], fila["Retención de IVA a responsables"]) == (5000000, 142500)
    assert fila["Razón social"] == m.proveedor.nombre
    # Menos de tres UVT y sin retención: cuantías menores.
    fila = fila_de(pagos, "5004", exogena.MENORES)
    assert fila["Pago deducible"] == 50000 and fila["Tipo de documento"] == "43"
    assert "900111222" not in columna(pagos, "Número")
    salud = [f for f in pagos.filas if f[0] == "5011" and "SALUD VIDA" in f]
    assert salud and any("NIT de Salud Vida" in a for a in x.faltan)
    # Los sueldos van solo en el 2276.
    assert "1000222" not in columna(pagos, "Número")
    laboral = x.formato("2276")
    assert columna(laboral, "Número") == ["1000222"]
    r = next(iter(nomina.resumir(m.ctx)[0].resultados.values()))
    assert columna(laboral, "Total ingresos brutos") == [r.devengado]
    assert any("Laura Peña" in a for a in x.faltan)

    favor = x.formato("1003")
    assert sorted(columna(favor, "Concepto")) == ["1303", "1309"]
    # En la retención de IVA la base es el IVA.
    assert fila_de(favor, "1309", nit)["Pago sujeto a retención"] == 3800000
    assert columna(x.formato("1005"), "IVA descontable") in ([950000, 9500], [9500, 950000])
    assert columna(x.formato("1006"), "IVA generado") == [3800000]
    ingresos = x.formato("1007")
    assert dict(zip(columna(ingresos, "Concepto"), columna(ingresos, "Ingresos brutos"),
                    strict=True)) == {"4001": 20000000, "4003": 70000}  # fmt: skip
    # Al 31 de diciembre siguen pendientes.
    [cobrar] = x.formato("1008").filas
    assert cobrar[0] == "1315" and cobrar[-1] == 20000000 + 3800000 - 2000000 - 570000
    pasivos = x.formato("1009")
    assert fila_de(pasivos, "2201", nit)["Saldo"] == 5000000 + 950000 - 142500
    assert {"2204", "2214", "2215"} <= set(columna(pasivos, "Concepto"))


def test_exogena_cuadra_con_los_libros(m):
    comprar(m, 5000000, 950000)
    d = comprar(m, 700000)
    s.anular(m.ctx, d.id, "error")
    manual(m, ("51151001", 40000, 0), ("11100501", 0, 40000), fecha=s.hoy())
    manual(m, ("51602001", 90000, 0), ("15922001", 0, 90000), fecha=s.hoy())
    manual(m, ("15280501", 800000, 0), ("31050501", 0, 800000), fecha=s.hoy())
    x = exogena.armar(m.ctx, 2027)
    f = x.formato("1001")
    # Los saldos iniciales no son compras.
    assert any("800.000" in a and "saldos iniciales" in a for a in x.faltan)
    # Lo anulado queda en cero y la depreciación no se le paga a nadie.
    assert {(x[0], x[2]): x[f.columnas.index("Pago deducible")] for x in f.filas} == {
        ("5002", m.proveedor.identificacion.partition("-")[0]): 5000000,
        ("5101", exogena.COMPLETAR): 40000,
    }


def test_excel_de_exogena_y_declaraciones(nav, m):
    s.guardar_tercero(
        m.ctx, id_=None, tipo_identificacion="CC", identificacion="1000777", nombre="=1+1",
        correo="", obligado_a_facturar=False, datos_pago="",
    )  # fmt: skip
    malo = m.ctx.db.scalar(m.ctx.listar(s.Tercero, s.Tercero.identificacion == "1000777"))
    documento(m, TipoDocumento.CUENTA_COBRO, malo, 9000000)
    nav.ingresar()
    libro = load_workbook(BytesIO(nav.ver("/impuestos/exogena?ano=2027&excel=si").content))
    assert libro.sheetnames == [
        "Por completar", "1001 v11", "1003 v7", "1005 v9", "1006 v8", "1007 v9", "1008 v7",
        "1009 v7", "2276 v4", "Cuentas y conceptos",
    ]  # fmt: skip
    textos = [c for fila in libro["1001 v11"].iter_rows() for c in fila if c.value == "=1+1"]
    assert textos and all(c.data_type == "s" for c in textos)
    for ruta in (
        "/impuestos?ano=2027&numero=1&meses=2", "/impuestos/retencion?ano=2027&numero=1",
        "/impuestos/ica?ano=2027&numero=1&tarifa=9,66",
    ):  # fmt: skip
        assert nav.ver(ruta).status_code == 200
        r = nav.ver(ruta + "&excel=si")
        assert load_workbook(BytesIO(r.content)).sheetnames == [
            "Borrador", "Soporte", "Por revisar",
        ]  # fmt: skip
    assert nav.ver("/impuestos/exogena?ano=2027").status_code == 200


# ---------- PILA ----------


def test_pila(m, monkeypatch):
    laura = m.tercero("Laura Peña", "CC", "1000222", False)
    emplear(m, laura, salario=D(10000000), eps="Salud Vida")
    n = liquidar(m)
    libro = load_workbook(BytesIO(nomina.pila(m.ctx, n.id)))
    titulos, fila = libro["Cotizantes"].iter_rows(values_only=True)
    x = dict(zip(titulos, fila, strict=True))
    total = sum(nomina.planilla(n).values())
    assert x["Total"] == total
    partes = [
        "Cotización pensión (47)", "Fondo de solidaridad (51)", "Fondo de subsistencia (52)",
        "Cotización salud (55)", "Cotización riesgos (63)", "Aporte caja (65)", "Aporte SENA (67)",
        "Aporte ICBF (69)",
    ]  # fmt: skip
    assert sum(x[p] for p in partes) == total
    assert x["Base pensión (42)"] == 10000000 and x["Cotización pensión (47)"] == 1600000
    assert (x["Fondo de solidaridad (51)"], x["Fondo de subsistencia (52)"]) == (50000, 50000)
    assert x["Días pensión (36)"] == 30 and x["EPS (33)"] == "Salud Vida"
    ir_a(monkeypatch, date(2027, 2, 20))
    borrador = liquidar(m, mes=2, aprobar=False)
    with pytest.raises(s.ErrorNegocio, match="aprobada"):
        nomina.pila(m.ctx, borrador.id)
