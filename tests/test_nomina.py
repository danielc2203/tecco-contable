from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app import caja, contabilidad, legales, liquidacion, nomina, plan
from app import servicios as s
from app.liquidacion import Historia, Novedades, Persona
from app.models import EstadoNomina, MovimientoCaja, TipoNomina, Volante
from tests.test_reglas import Mundo

MINIMO_27 = D(1927746)
ENERO = (date(2027, 1, 1), date(2027, 1, 31))
DICIEMBRE = (date(2026, 12, 1), date(2026, 12, 31))


def persona(salario=MINIMO_27, **kw) -> Persona:
    return Persona(**{"salario": D(salario), "inicio": date(2026, 1, 1), "fin": None, **kw})


def calcular(p: Persona, periodo=ENERO, exonerado=True, **n):
    grupos = {g: {k: D(v) for k, v in n.get(g, {}).items()} for g in ("dias", "horas", "valores")}
    return liquidacion.mensual(p, *periodo, Novedades(**grupos), exonerado=exonerado)


def por_nombre(lista) -> dict[str, D]:
    return {x.nombre.split(",")[0]: x.valor for x in lista}


# ---------- Cálculos ----------


def test_minimo_2027():
    r = calcular(persona())
    assert por_nombre(r.devengos) == {"Sueldo": 1927746, "Auxilio de transporte": 294254}
    assert por_nombre(r.deducciones) == {"Salud": 77110, "Pensión": 77110}
    assert r.neto == 2067780
    # Exonerada: la empresa solo pone pensión, riesgos y caja, más el redondeo de la planilla.
    assert por_nombre(r.planilla) == {
        "Salud": 77200, "Pensión y solidaridad": 308500, "Riesgos laborales": 10100,
        "Caja de compensación": 77200,
    }  # fmt: skip
    assert por_nombre(r.provisiones) == {
        "Cesantías": 185167, "Intereses sobre las cesantías": 22220,
        "Prima de servicios": 185167, "Vacaciones": 80323,
    }  # fmt: skip


def test_cuatro_minimos_2027_con_la_ley_nueva():
    r = calcular(persona(4 * MINIMO_27))
    assert por_nombre(r.deducciones) == {
        "Salud": 346994, "Pensión": 308439, "Fondo de solidaridad pensional": 77110,
        "Retención en la fuente": 145358,
    }  # fmt: skip
    assert r.neto == 6833083
    aportes = por_nombre(r.planilla)
    # 15, 3 y 5 % sobre lo que pasa de tres salarios mínimos.
    assert aportes["SENA"] == 57900 and aportes["ICBF"] == 96400
    assert aportes["Salud"] == 636200
    # Lo que se paga en la planilla es exactamente lo descontado más lo que pone la empresa.
    del_trabajador = 346994 + 308439 + 77110
    assert sum(aportes.values()) == del_trabajador + sum(x.valor for x in r.aportes)


def test_misma_persona_en_2026():
    r = calcular(persona(7000000), DICIEMBRE)
    d = por_nombre(r.deducciones)
    assert d["Salud"] == 280000 and "SENA" not in por_nombre(r.planilla)
    # (7.000.000 - 560.000) x 75 % = 4.830.000, son 92,22 UVT de 52.374: no llega a 95.
    assert "Retención en la fuente" not in d
    r = calcular(persona(9000000), DICIEMBRE)
    # IBC de 5,14 mínimos: solidaridad de 1 %. Base: 8.190.000 x 75 % = 117,28 UVT.
    esperada = (D(8190000) * D("0.75") - 95 * D(52374)) * D("0.19")
    assert por_nombre(r.deducciones)["Retención en la fuente"] == liquidacion.peso(esperada)
    # Desde diez mínimos la exoneración de 2026 no aplica.
    r = calcular(persona(18000000), DICIEMBRE)
    assert por_nombre(r.planilla)["SENA"] == 360000


def test_no_exonerada():
    p = por_nombre(calcular(persona(), exonerado=False).planilla)
    assert p["Salud"] == liquidacion.centena(MINIMO_27 * D("0.125"))
    assert (p["SENA"], p["ICBF"]) == (38600, 57900)


@pytest.mark.parametrize(
    ("veces", "tarifa"),
    [("1", "4"), ("3", "4"), ("3.01", "4.5"), ("4", "4.5"), ("4.01", "5.5"), ("10", "5.5"),
     ("10.1", "6"), ("20", "6"), ("20.1", "6.5"), ("25", "6.5")],
)  # fmt: skip
def test_rangos_de_salud_2027(veces, tarifa):
    p = legales.parametros(ENERO[1])
    assert legales.salud_trabajador(p.minimo * D(veces), p) == D(tarifa)


@pytest.mark.parametrize(
    ("veces", "tarifa"),
    [("3.99", "0"), ("4", "1"), ("15.9", "1"), ("16", "1.2"), ("17", "1.4"), ("18", "1.6"),
     ("19", "1.8"), ("20", "1.8"), ("20.1", "2")],
)  # fmt: skip
def test_fondo_de_solidaridad(veces, tarifa):
    assert legales.solidaridad(D(veces) * 1000, D(1000)) == D(tarifa)


@pytest.mark.parametrize("ano", legales.ANOS)
def test_la_tabla_de_retencion_no_da_saltos(ano):
    """En cada límite, el valor de un rango continúa en el siguiente (con el redondeo oficial)."""
    p = legales.ANOS[ano]
    for desde, _, _ in p.retencion:
        antes, despues = (
            legales.retencion(D(desde) * p.uvt + extra, p) / p.uvt for extra in (0, 1)
        )
        assert abs(despues - antes) <= 1, desde


def test_horas_extras_y_recargos():
    p = persona(2100000, auxilio=False)
    r = calcular(p, horas={"extra_diurna": 2, "recargo_nocturno": 10, "extra_dominical": 1})
    # La hora vale 10.000 pesos: 2.100.000 entre 210.
    assert por_nombre(r.devengos) == {
        "Sueldo": 2100000, "Hora extra diurna": 25000, "Recargo nocturno": 35000,
        "Hora extra diurna en domingo o festivo": 21500,
    }  # fmt: skip
    assert r.datos["ibc"] == "2181500"
    assert legales.horas_mes(date(2026, 6, 30)) == 220
    assert [legales.dominical(date(a, m, 1)) for a, m in ((2026, 6), (2026, 7), (2027, 7))] == [
        D("0.8"), D("0.9"), D(1),
    ]  # fmt: skip
    # El auxilio se pierde si con las extras pasa de dos mínimos.
    alto = calcular(persona(2 * MINIMO_27), horas={"extra_diurna": 1})
    assert "Auxilio de transporte" not in por_nombre(alto.devengos)
    assert "Auxilio de transporte" in por_nombre(calcular(persona(2 * MINIMO_27)).devengos)


def test_dias_no_trabajados():
    p = persona(3000000)
    r = calcular(p, dias={"vacaciones": 10, "incapacidad_comun": 3, "licencia_no_remunerada": 2})
    d = por_nombre(r.devengos)
    assert d["Sueldo"] == 1500000 and d["Vacaciones disfrutadas"] == 1000000
    assert d["Incapacidad por enfermedad general"] == 200000
    assert d["Auxilio de transporte"] == liquidacion.peso(D(294254) / 2)
    assert "Licencia no remunerada" not in d and len(r.avisos) == 2
    assert r.datos["ibc"] == "2700000"
    assert r.datos["ibc_riesgos"] == "1500000" and r.datos["ibc_caja"] == "2500000"
    # La incapacidad de quien gana el mínimo no baja del mínimo.
    r = calcular(persona(), dias={"incapacidad_comun": 30})
    assert por_nombre(r.devengos) == {"Incapacidad por enfermedad general": 1927746}
    assert "Riesgos laborales" not in por_nombre(r.planilla)
    assert "Caja de compensación" not in por_nombre(r.planilla)


def test_quien_entra_o_sale_a_mitad_de_mes():
    r = calcular(persona(inicio=date(2027, 1, 16)))
    assert r.datos["dias"] == "15" and por_nombre(r.devengos)["Sueldo"] == 963873
    r = calcular(persona(fin=date(2027, 1, 10)))
    assert r.datos["dias"] == "10"
    with pytest.raises(s.ErrorNegocio):
        calcular(persona(fin=date(2026, 12, 31)))


def test_pagos_que_no_son_salario():
    r = calcular(persona(3000000), valores={"bonificacion": 3000000})
    # 40 % de 6.000.000 son 2.400.000: los otros 600.000 cotizan.
    assert r.datos["ibc"] == "3600000" and "40 %" in r.avisos[0]
    assert por_nombre(r.provisiones)["Vacaciones"] == 125000


def test_salario_integral_y_pensionado():
    r = calcular(persona(30000000, integral=True, pensionado=True))
    assert r.datos["ibc"] == "21000000"
    assert set(por_nombre(r.deducciones)) == {"Salud", "Retención en la fuente"}
    assert set(por_nombre(r.provisiones)) == {"Vacaciones"}
    assert calcular(persona(100000000, integral=True)).datos["ibc"] == str(25 * MINIMO_27)
    with pytest.raises(s.ErrorNegocio, match="integral"):
        calcular(persona(30000000, integral=True), horas={"extra_diurna": 1})


def test_retencion_con_deducciones():
    base = persona(12000000)
    sin = por_nombre(calcular(base).deducciones)["Retención en la fuente"]
    con = replace(base, dependientes=True, vivienda=D(500000), prepagada=D(5000000))
    r = calcular(con)
    p = legales.parametros(ENERO[1])
    neto = D(12000000) - sum(v for k, v in por_nombre(r.deducciones).items() if k[0] in "SPF")
    beneficios = 1200000 + 500000 + 16 * p.uvt
    exento = min((neto - beneficios) / 4, D("52.5") * p.uvt)
    total = min(beneficios + exento, neto * D("0.4"), D(1180) / 12 * p.uvt)
    esperada = liquidacion.peso(legales.retencion(neto - total, p))
    assert por_nombre(r.deducciones)["Retención en la fuente"] == esperada < sin


@pytest.mark.parametrize(
    "malo",
    [dict(dias={"vacaciones": 31}), dict(dias={"vacaciones": "1.5"}),
     dict(dias={"vacaciones": 20, "incapacidad_comun": 11}), dict(horas={"extra_diurna": 201}),
     dict(valores={"otras_deducciones": 9000000})],
)  # fmt: skip
def test_novedades_imposibles(malo):
    with pytest.raises(s.ErrorNegocio):
        calcular(persona(), **malo)


def test_dias_con_meses_de_treinta():
    d = liquidacion.dias_360
    assert d(date(2027, 1, 1), date(2027, 12, 31)) == 360
    assert d(date(2027, 1, 1), date(2027, 6, 30)) == 180
    assert d(date(2027, 2, 1), date(2027, 2, 28)) == 30
    assert d(date(2028, 2, 1), date(2028, 2, 29)) == 30
    assert d(date(2028, 2, 1), date(2028, 2, 28)) == 28
    assert d(date(2027, 1, 31), date(2027, 1, 31)) == 1
    assert d(date(2027, 3, 15), date(2027, 3, 14)) == 0


def test_prestaciones():
    p = persona(3000000)
    r = liquidacion.prima(p, date(2027, 1, 1), date(2027, 6, 30), Historia(D(3000000), D(60000)))
    assert r.neto == (3060000 + 294254) / 2
    c = liquidacion.cesantias(
        p, date(2027, 1, 1), date(2027, 12, 31), Historia(D(3000000), sin_sueldo=30)
    )
    base = D(3294254)
    assert c.planilla[0].valor == liquidacion.peso(base * 330 / 360)
    assert c.neto == liquidacion.peso(c.planilla[0].valor * 330 * D("0.12") / 360)
    assert liquidacion.dias_vacaciones(p, date(2026, 12, 31), 0, D(5)) == 10


# ---------- Con la base de datos ----------


@pytest.fixture
def m(ctx, monkeypatch):
    monkeypatch.setattr(s, "hoy", lambda: date(2027, 9, 15))
    plan.cargar_basico(ctx)
    m = Mundo(ctx)
    contabilidad.guardar_papeles(ctx, contabilidad.propuestas(ctx))
    m.ana = m.tercero("Ana Empleada", "CC", "1000001", False)
    m.luis = m.tercero("Luis Empleado", "CC", "1000002", False)
    return m


def emplear(m, tercero, id_=None, **kw):
    datos = dict(
        cargo="Desarrollo", tipo_contrato="indefinido", inicio=date(2026, 1, 1), fin=None,
        salario=D(3000000), integral=False, riesgo=1, auxilio=True, pensionado=False,
        dependientes=False, vivienda=D(0), prepagada=D(0), eps="EPS", fondo_pension="Fondo",
        fondo_cesantias="Fondo",
    )  # fmt: skip
    return nomina.guardar_empleado(m.ctx, id_=id_, tercero_id=tercero.id, **{**datos, **kw})


def liquidar(m, tipo="mensual", mes=1, ano=2027, aprobar=True):
    n = nomina.crear(m.ctx, TipoNomina(tipo), ano, mes)
    return nomina.aprobar(m.ctx, n.id) if aprobar else n


def saldos(m):
    dia = s.hoy()
    return {x.cuenta: x.final for x in contabilidad.saldos(m.ctx, dia, dia) if x.final}


def pagar(m, n, planilla=True, dia=None):
    pago = dict(banco_id=m.banco.id, fecha=dia or s.hoy(), referencia="T1")
    nomina.pagar(m.ctx, n.id, **pago)
    if planilla:
        nomina.pagar_planilla(m.ctx, n.id, **pago)


def test_nomina_de_principio_a_fin(m):
    emplear(m, m.ana)
    emplear(m, m.luis, salario=4 * MINIMO_27)
    n = liquidar(m, aprobar=False)
    assert saldos(m) == {}
    n = nomina.aprobar(m.ctx, n.id)
    netos = sum(v.neto for v in n.volantes)
    x = saldos(m)
    assert x["25050501"] == -netos and x["51050601"] == 3000000 + 4 * MINIMO_27
    assert contabilidad.contabilizar(m.ctx) == []
    pagar(m, n)
    x = saldos(m)
    # Pagado todo, solo queda lo que se acumula y la retención por declarar.
    assert not {"25050501", "23700501", "23700601", "23701001", "23803001"} & x.keys()
    assert x["23650501"] < 0 and x["25101001"] < 0 and sum(x.values()) == 0
    salidas = m.ctx.db.scalars(select(MovimientoCaja)).all()
    assert len(salidas) == 3 and x["11100501"] == -sum(q.valor for q in salidas)
    for _ in range(2):
        with pytest.raises(s.ErrorNegocio):
            pagar(m, n)
        m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="Reversa primero"):
        nomina.anular(m.ctx, n.id, "x")
    m.ctx.db.rollback()
    for q in salidas:
        caja.reversar(m.ctx, q.id, "Error")
    nomina.anular(m.ctx, n.id, "Error")
    assert saldos(m) == {}
    assert liquidar(m).id != n.id  # Después de anular se puede repetir el mes.


def test_no_se_repite_ni_cambia_lo_aprobado(m):
    e = emplear(m, m.ana)
    n = liquidar(m, aprobar=False)
    with pytest.raises(s.ErrorNegocio, match="Ya existe"):
        liquidar(m)
    # Si cambia el contrato, hay que volver a revisar antes de aprobar.
    emplear(m, m.ana, id_=e.id, salario=D(3500000))
    with pytest.raises(s.ErrorNegocio, match="Recalcula"):
        nomina.aprobar(m.ctx, n.id)
    m.ctx.db.rollback()
    nomina.recalcular(m.ctx, n.id)
    v = nomina.aprobar(m.ctx, n.id).volantes[0]
    for accion in (
        lambda: nomina.guardar_novedades(m.ctx, v.id, {}), lambda: nomina.recalcular(m.ctx, n.id),
        lambda: nomina.borrar(m.ctx, n.id), lambda: nomina.aprobar(m.ctx, n.id),
    ):  # fmt: skip
        with pytest.raises(s.ErrorNegocio, match="borrador"):
            accion()
        m.ctx.db.rollback()
    for sql in (
        "UPDATE volantes SET neto = 1", "DELETE FROM volantes", "DELETE FROM nominas",
        "UPDATE nominas SET estado = 'borrador'", "UPDATE nominas SET hasta = hasta + 1",
    ):  # fmt: skip
        with pytest.raises(DBAPIError):
            m.ctx.db.execute(text(sql))
        m.ctx.db.rollback()


def test_novedades_y_borrador(m):
    emplear(m, m.ana)
    emplear(m, m.luis)
    n = liquidar(m, aprobar=False)
    v = nomina.guardar_novedades(
        m.ctx, n.volantes[0].id,
        {"dias": {"vacaciones": D(3), "inventada": D(4)}, "valores": {"comisiones": D(100000)}},
    )  # fmt: skip
    assert v.novedades == {
        "dias": {"vacaciones": "3"}, "horas": {}, "valores": {"comisiones": "100000"},
    }  # fmt: skip
    nomina.quitar_volante(m.ctx, n.volantes[1].id)
    with pytest.raises(s.ErrorNegocio, match="único"):
        nomina.quitar_volante(m.ctx, v.id)
    m.ctx.db.rollback()
    nomina.recalcular(m.ctx, n.id)
    assert len(n.volantes) == 2 and n.volantes[0].novedades["dias"] == {"vacaciones": "3"}
    nomina.aprobar(m.ctx, n.id)
    assert nomina.vacaciones_pendientes(m.ctx, n.volantes[0].empleado, ENERO[1]) == D("13.25")
    otra = liquidar(m, mes=2, aprobar=False)
    nomina.borrar(m.ctx, otra.id)
    assert len(m.ctx.db.scalars(select(Volante)).all()) == 2


def test_contratos_validos(m):
    e = emplear(m, m.ana)
    for malo in (
        dict(salario=D(1000000)), dict(integral=True), dict(riesgo=9), dict(cargo=""),
        dict(tipo_contrato="x"), dict(fin=date(2025, 1, 1)),
    ):  # fmt: skip
        with pytest.raises(s.ErrorNegocio):
            emplear(m, m.luis, **malo)
        m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="cédula"):
        emplear(m, m.proveedor)
    with pytest.raises(s.ErrorNegocio, match="ya tiene un contrato"):
        emplear(m, m.ana, inicio=date(2027, 1, 1))
    m.ctx.db.rollback()
    liquidar(m)
    with pytest.raises(s.ErrorNegocio, match="inicio no cambia"):
        emplear(m, m.ana, id_=e.id, inicio=date(2026, 2, 1))


def test_un_ano_completo_y_liquidacion_final(m):
    """Todo lo acumulado queda en cero cuando la persona se va."""
    e = emplear(m, m.ana, inicio=date(2026, 9, 1))
    for mes in range(9, 13):
        pagar(m, liquidar(m, mes=mes, ano=2026))
    pagar(m, liquidar(m, "prima", 12, 2026), planilla=False)
    final_antes = dict(inicio=date(2026, 9, 1), fin=date(2027, 8, 15))
    emplear(m, m.ana, id_=e.id, **final_antes)
    with pytest.raises(s.ErrorNegocio, match="último mes"):
        nomina.crear_final(m.ctx, e.id)
    m.ctx.db.rollback()
    for mes in range(1, 9):
        n = liquidar(m, mes=mes)
        if mes == 3:
            assert "ibc" in n.volantes[0].calculo["datos"]
        pagar(m, n)
    with pytest.raises(s.ErrorNegocio, match="cesantías de 2026"):
        nomina.crear_final(m.ctx, e.id)
    m.ctx.db.rollback()
    # Las cesantías de 2026 se liquidan con el contrato ya terminado en 2027.
    c = liquidar(m, "cesantias", 12, 2026)
    with pytest.raises(s.ErrorNegocio, match="prima|consignación"):
        nomina.crear_final(m.ctx, e.id)
    m.ctx.db.rollback()
    pagar(m, c)
    pagar(m, liquidar(m, "prima", 6), planilla=False)
    f = nomina.crear_final(m.ctx, e.id)
    r = nomina.resumir(m.ctx, nomina.Nomina.id == f.id)[0].resultados[f.volantes[0].id]
    d = {x.clave: x.valor for x in r.devengos}
    base = D(3294254)
    assert d["cesantias"] == liquidacion.peso(base * 225 / 360)
    assert d["prima"] == liquidacion.peso(base * 45 / 360)
    # 345 días de contrato dan 14,38 días de vacaciones.
    assert d["vacaciones"] == liquidacion.peso(D(100000) * D("14.38"))
    nomina.guardar_novedades(m.ctx, f.volantes[0].id, {"valores": {"indemnizacion": D(500000)}})
    f = nomina.aprobar(m.ctx, f.id)
    pagar(m, f, planilla=False)
    x = saldos(m)
    assert not [c for c in x if c.startswith("25")], x
    assert x["51056001"] == 500000 and sum(x.values()) == 0
    with pytest.raises(s.ErrorNegocio, match="ya tiene liquidación final"):
        nomina.crear_final(m.ctx, e.id)
    m.ctx.db.rollback()
    with pytest.raises(s.ErrorNegocio, match="liquidación final"):
        emplear(m, m.ana, id_=e.id, inicio=date(2026, 9, 1), fin=None)


def test_promedios_cuando_cambia_el_salario(m):
    e = emplear(m, m.ana, inicio=date(2027, 1, 1))
    for mes in range(1, 4):
        liquidar(m, mes=mes)
    emplear(m, m.ana, id_=e.id, inicio=date(2027, 1, 1), salario=D(3600000))
    with pytest.raises(s.ErrorNegocio, match="mínimo de 2027"):
        calcular(persona(1750905))
    for mes in range(4, 7):
        liquidar(m, mes=mes)
    primero, junio = date(2027, 1, 1), date(2027, 6, 30)
    assert nomina.historia(m.ctx, e, primero, junio).salario == 3300000
    # En cesantías, si no cambió en los últimos tres meses, vale el último salario.
    assert nomina.historia(m.ctx, e, primero, junio, ultimos=3).salario == 3600000


def test_sin_cuentas_la_nomina_espera(ctx, monkeypatch):
    monkeypatch.setattr(s, "hoy", lambda: date(2027, 2, 15))
    plan.cargar_basico(ctx)
    m = Mundo(ctx)
    emplear(m, m.tercero("Ana Empleada", "CC", "1000001", False))
    n = liquidar(m)
    assert n.estado == EstadoNomina.APROBADA
    [p] = contabilidad.contabilizar(ctx, guardar=False)
    assert p.enlace == f"/nomina/{n.id}" and "Define la cuenta" in p.razon
    with pytest.raises(s.ErrorNegocio, match="Define la cuenta"):
        nomina.pagar(ctx, n.id, banco_id=m.banco.id, fecha=s.hoy(), referencia="")


def test_recorrido_en_pantalla(nav, m, monkeypatch):
    hoy = date.today()
    monkeypatch.setattr(s, "hoy", lambda: hoy)
    nav.ingresar()
    datos = dict(
        tercero_id=m.ana.id, cargo="<b>Diseño</b>", tipo_contrato="indefinido",
        inicio=hoy.replace(day=1) - timedelta(days=60), salario="3.000.000", riesgo="1",
        auxilio="true",
    )  # fmt: skip
    r = nav.enviar("/nomina/empleados", **{**datos, "salario": "100"})
    assert r.status_code == 422 and "salario mínimo" in r.text
    r = nav.enviar("/nomina/empleados", **datos)
    assert "Contrato guardado" in r.text and "<b>Diseño" not in r.text
    r = nav.enviar("/nomina", tipo="mensual", ano=hoy.year, mes=hoy.month)
    assert "Borrador listo" in r.text and r.url.path == "/nomina/1"
    r = nav.enviar("/nomina/volantes/1", dias_vacaciones="40", valores_comisiones="50.000")
    assert r.status_code == 422 and 'value="40"' in r.text
    r = nav.enviar("/nomina/volantes/1", horas_extra_diurna="2,5", valores_comisiones="50.000")
    assert "Novedades guardadas" in r.text and 'value="2,5"' in r.text and "Comisiones" in r.text
    assert nav.ver("/nomina/volantes/1/pdf").content.startswith(b"%PDF")
    assert "contabilizada" in nav.enviar("/nomina/1/aprobar").text
    pago = dict(banco_id=m.banco.id, fecha=hoy, referencia="1")
    assert "una salida por empleado" in nav.enviar("/nomina/1/pagar", **pago).text
    assert "Pagado" in nav.enviar("/nomina/1/planilla", **pago).text
    libro = load_workbook(BytesIO(nav.ver("/nomina/1/excel").content))
    assert libro.sheetnames == ["Nómina", "Aportes"]
    fila = dict(zip(*[[c.value for c in f] for f in libro["Nómina"].iter_rows()], strict=True))
    assert fila["Neto"] == fila["Total devengado"] - fila["Total deducido"]
    assert "Todos los documentos" in nav.ver("/contabilidad").text
