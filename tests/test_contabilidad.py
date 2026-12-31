import threading
import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app import banco, caja, contabilidad, emision, plan, tareas
from app import servicios as s
from app.db import fabrica
from app.models import (
    Asiento,
    Empresa,
    MovimientoBanco,
    Partida,
    TipoAsiento,
    TipoCaja,
    TipoDocumento,
    Usuario,
)
from tests.test_automatizacion import csv_banco
from tests.test_emision import FISCALES
from tests.test_reglas import Mundo

HOY = s.hoy()


@pytest.fixture
def m(ctx):
    """Una empresa con el plan básico y todas las cuentas definidas."""
    plan.cargar_basico(ctx)
    m = Mundo(ctx)
    contabilidad.guardar_papeles(ctx, contabilidad.propuestas(ctx))
    return m


def tarifa(m, **kw):
    return s.crear_tarifa(
        m.ctx, nombre="Honorarios", porcentaje=D(10), desde=date(2020, 1, 1), cuenta="23651501",
        base=s.BaseRetencion.SUBTOTAL, base_minima=D(0), **kw,
    )  # fmt: skip


def saldos(ctx, dia=None):
    dia = dia or s.hoy()
    return {x.cuenta: x.final for x in contabilidad.saldos(ctx, dia, dia) if x.final}


def mover(m, tipo, valor, cuenta="", fecha=HOY, **kw):
    return caja.registrar(
        m.ctx, ficha=uuid.uuid4(), tipo=TipoCaja(tipo), fecha=fecha, banco_id=m.banco.id,
        valor=D(valor), descripcion="Movimiento", cuenta=cuenta, **kw,
    )  # fmt: skip


def manual(m, *renglones, fecha=HOY, ctx=None):
    return contabilidad.registrar_manual(
        ctx or m.ctx, ficha=uuid.uuid4(), fecha=fecha, descripcion="Ajuste",
        renglones=[contabilidad.Renglon(c, None, D(d), D(h)) for c, d, h in renglones],
    )  # fmt: skip


def venta(m, subtotal=1000000, iva=190000, tarifas=()):
    d = m.radicar(
        tipo=TipoDocumento.FACTURA_EMITIDA, tercero_id=m.proveedor.id, concepto_id=m.ingreso.id,
        numero=str(uuid.uuid4())[:8], subtotal=D(subtotal), iva=D(iva), tarifas=list(tarifas),
    )  # fmt: skip
    return s.aprobar(m.ctx, d.id) if d.estado == s.Estado.RADICADA else d


def test_cuenta_de_cobro_de_principio_a_fin(m):
    d = m.radicar(tarifas=[tarifa(m).id])
    assert saldos(m.ctx) == {}  # Sin aprobar no es una deuda.
    s.aprobar(m.ctx, d.id)
    assert saldos(m.ctx) == {"51103501": 1000000, "23651501": -100000, "23352501": -900000}
    pago = m.pagar(d, 400000)
    assert saldos(m.ctx)["11100501"] == -400000 and saldos(m.ctx)["23352501"] == -500000
    s.reversar_pago(m.ctx, pago.id, "Error")
    assert saldos(m.ctx) == {"51103501": 1000000, "23651501": -100000, "23352501": -900000}
    s.anular(m.ctx, d.id, "Duplicada")
    assert saldos(m.ctx) == {}
    numeros = m.ctx.db.scalars(select(Asiento.numero).order_by(Asiento.id)).all()
    assert numeros == [1, 2, 3, 4]
    assert contabilidad.contabilizar(m.ctx) == []
    assert len(m.ctx.db.scalars(select(Asiento)).all()) == 4


def test_factura_de_compra_y_de_venta(m):
    compra = m.radicar(
        tipo=TipoDocumento.FACTURA_RECIBIDA, tercero_id=m.proveedor.id, subtotal=D(100),
        iva=D(19), numero="F1",
    )  # fmt: skip
    s.aprobar(m.ctx, compra.id)
    assert saldos(m.ctx) == {"51103501": 100, "24081001": 19, "22050501": -119}
    v = venta(m, tarifas=[tarifa(m).id])
    x = saldos(m.ctx)
    assert (x["13050501"], x["13551501"], x["41554001"], x["24080501"]) == (
        1090000,
        100000,
        -1000000,
        -190000,
    )
    m.pagar(v, 1090000)
    x = saldos(m.ctx)
    assert "13050501" not in x and x["11100501"] == 1090000
    r = contabilidad.estado_de_resultados(m.ctx, HOY, HOY)
    assert (r.ingresos.total, r.gastos.total, r.neta) == (1000000, 100, 999900)
    f = contabilidad.situacion_financiera(m.ctx, HOY)
    assert f.diferencia == 0 and f.resultado == 999900


def test_iva_que_no_se_descuenta_es_costo(m):
    emision.guardar_fiscales(m.ctx, **{**FISCALES, "responsable_iva": False})
    compra = m.radicar(
        tipo=TipoDocumento.FACTURA_RECIBIDA, tercero_id=m.proveedor.id, subtotal=D(100),
        iva=D(19), numero="F1",
    )  # fmt: skip
    s.aprobar(m.ctx, compra.id)
    assert saldos(m.ctx) == {"51103501": 119, "22050501": -119}


def test_entradas_salidas_y_traslados(m):
    ahorros = m.concepto(s.TipoConcepto.BANCO, "Ahorros", "11200501")
    aporte = mover(m, "entrada", 5000000, "31051501")
    mover(m, "salida", 4000, "51151001")
    mover(m, "traslado", 1000000, destino_id=ahorros.id)
    esperado = {"11100501": 3996000, "11200501": 1000000, "51151001": 4000, "31051501": -5000000}
    assert saldos(m.ctx) == esperado
    assert {x.banco.nombre: x.saldo for x in banco.saldos(m.ctx)} == {
        "Banco": 3996000, "Ahorros": 1000000,
    }  # fmt: skip
    caja.reversar(m.ctx, aporte.id, "Error")
    assert saldos(m.ctx)["11100501"] == -1004000 and "31051501" not in saldos(m.ctx)
    for intento in (aporte.id, aporte.id + 3):
        with pytest.raises(s.ErrorNegocio):
            caja.reversar(m.ctx, intento, "Otra vez")
        m.ctx.db.rollback()
    for malo in (
        dict(tipo="entrada", valor=5), dict(tipo="salida", valor=0, cuenta="51151001"),
        dict(tipo="salida", valor=5, cuenta="5115"), dict(tipo="traslado", valor=5),
        dict(tipo="traslado", valor=5, destino_id=m.banco.id),
        dict(tipo="entrada", valor=5, cuenta="31051501", fecha=HOY + timedelta(days=1)),
        dict(tipo="entrada", valor=5, cuenta="31051501",
             contrapartidas=[("31051501", D(4), None)]),
    ):  # fmt: skip
        with pytest.raises((s.ErrorNegocio, s.NoExiste)):
            mover(m, **malo)
        m.ctx.db.rollback()


def test_el_extracto_se_une_con_entradas_y_salidas(m):
    ahorros = m.concepto(s.TipoConcepto.BANCO, "Ahorros", "11200501")
    mover(m, "traslado", 70, destino_id=ahorros.id)
    banco.importar(m.ctx, m.banco.id, "a.csv", csv_banco(("PASO", "-70"), ("CUOTA", "-9")))
    banco.importar(m.ctx, ahorros.id, "b.csv", csv_banco(("PASO", "70")))
    # Las dos caras del traslado quedaron unidas al mismo registro.
    pasos = m.ctx.db.scalars(select(MovimientoBanco).where(MovimientoBanco.descripcion == "PASO"))
    assert len({x.caja_id for x in pasos}) == 1
    [cuota] = banco.pendientes(m.ctx)
    banco.explicar(m.ctx, cuota.id, "Cuota de manejo", "53050501")
    assert saldos(m.ctx) == {"11100501": -79, "11200501": 70, "53050501": 9}
    assert contabilidad.contabilizar(m.ctx) == []
    banco.importar(m.ctx, m.banco.id, "c.csv", csv_banco(("CUOTA", "-11")))
    [p] = banco.propuestas(m.ctx)
    assert (p.motivo, p.cuenta) == ("Cuota de manejo", "53050501")
    # Al deshacer, el registro sigue y se puede volver a unir.
    banco.deshacer(m.ctx, cuota.id)
    p = next(x for x in banco.propuestas(m.ctx) if x.movimiento.id == cuota.id)
    banco.unir_caja(m.ctx, cuota.id, p.cajas[0].id)
    assert saldos(m.ctx)["53050501"] == 9
    for nombre, control, libros in contabilidad.pares_de_banco(m.ctx):
        assert control == libros, nombre
    # Sin cuenta contable se cierra, pero avisa que falta en los libros.
    [otra] = banco.pendientes(m.ctx)
    banco.explicar(m.ctx, otra.id, "No sé qué es")
    assert "sin cuenta contable" in contabilidad.contabilizar(m.ctx)[0].razon


def test_lo_que_no_tiene_cuenta_espera_sin_bloquear(m):
    sin = m.concepto(s.TipoConcepto.GASTO, "Sin cuenta", "")
    d = m.radicar(concepto_id=sin.id)
    s.aprobar(m.ctx, d.id)
    [p] = contabilidad.contabilizar(m.ctx, guardar=False)
    assert p.enlace == f"/documentos/{d.id}" and "Sin cuenta" in p.razon
    with pytest.raises(s.ErrorNegocio, match="sin contabilizar"):
        contabilidad.cerrar_periodo(m.ctx, HOY - timedelta(days=1))
    m.ctx.db.rollback()
    s.guardar_concepto(
        m.ctx, id_=sin.id, tipo=sin.tipo, nombre="Sin cuenta", cuenta="51959501", activo=True
    )
    assert saldos(m.ctx)["51959501"] == 1000000


def test_comprobante_manual(m):
    a = manual(m, ("11100501", 100, 0), ("31051501", 0, 100))
    assert a.numero == 1
    for malo in (
        [("11100501", 100, 0), ("31051501", 0, 99)], [("11100501", 100, 0)],
        [("11100501", 100, 100), ("31051501", 0, 0)], [("1110", 1, 0), ("31051501", 0, 1)],
        [("999999", 1, 0), ("31051501", 0, 1)], [("", 1, 0), ("31051501", 0, 1)],
        [("11100501", -1, 0), ("31051501", 0, -1)],
    ):  # fmt: skip
        with pytest.raises(s.ErrorNegocio):
            manual(m, *malo)
        m.ctx.db.rollback()
    r = contabilidad.reversar(m.ctx, a.id, "Error")
    assert r.numero == 2 and saldos(m.ctx) == {}
    for id_ in (a.id, r.id):
        with pytest.raises(s.ErrorNegocio):
            contabilidad.reversar(m.ctx, id_, "Otra vez")
        m.ctx.db.rollback()
    # La cuenta con movimientos ya no se puede dividir.
    with pytest.raises(s.ErrorNegocio, match="ya tiene movimientos"):
        plan.agregar(m.ctx, "3105150101", "Socio")


def test_la_base_de_datos_protege_los_libros(m):
    a = manual(m, ("11100501", 100, 0), ("31051501", 0, 100))
    empresa = m.ctx.empresa.id
    nuevo = (
        "INSERT INTO asientos (empresa_id, numero, tipo, ficha, fecha, descripcion) "
        f"VALUES ({empresa}, 99, 'manual', gen_random_uuid(), now(), 'x')"
    )
    partida = (
        "INSERT INTO partidas (empresa_id, asiento_id, cuenta, detalle, debito, credito) "
        f"VALUES ({empresa}, %s, '111005', '', 5, 0), ({empresa}, %s, '111005', '', 0, 5)"
    )
    for sql in (
        "UPDATE asientos SET descripcion = 'x'", "DELETE FROM partidas",
        "UPDATE partidas SET debito = 5 WHERE debito > 0", "DELETE FROM movimientos_caja",
        nuevo, partida % (a.id, a.id),
        nuevo + "; " + partida.replace("0, 5)", "0, 4)") % ((a.id + 0,) * 2),
    ):  # fmt: skip
        if "movimientos_caja" in sql:
            mover(m, "entrada", 5, "31051501")
        with pytest.raises(DBAPIError):
            m.ctx.db.execute(text(sql))
            m.ctx.db.commit()
        m.ctx.db.rollback()


def test_cierre_de_periodo(m):
    ayer = HOY - timedelta(days=1)
    contabilidad.cerrar_periodo(m.ctx, ayer)
    with pytest.raises(s.ErrorNegocio, match="cerrada"):
        manual(m, ("11100501", 1, 0), ("31051501", 0, 1), fecha=ayer)
    m.ctx.db.rollback()
    # Un documento atrasado entra el primer día abierto y lo dice.
    mover(m, "entrada", 5, "31051501", fecha=ayer)
    a = m.ctx.db.scalar(select(Asiento))
    assert a.fecha == HOY and "periodo cerrado" in a.descripcion
    contabilidad.reabrir_periodo(m.ctx, ayer, "Corregir")
    assert manual(m, ("11100501", 1, 0), ("31051501", 0, 1), fecha=ayer).fecha == ayer


def test_cierre_anual(m):
    ano = HOY.year - 1
    dia = date(ano, 6, 1)
    manual(m, ("11100501", 100, 0), ("41554001", 0, 100), fecha=date(ano - 1, 6, 1))
    manual(m, ("11100501", 100, 0), ("41554001", 0, 100), fecha=dia)
    manual(m, ("51959501", 150, 0), ("11100501", 0, 150), fecha=dia)
    manual(m, ("11100501", 9, 0), ("41554001", 0, 9))
    with pytest.raises(s.ErrorNegocio, match=f"primero el año {ano - 1}"):
        contabilidad.cerrar_ano(m.ctx, ano)
    m.ctx.db.rollback()
    contabilidad.cerrar_ano(m.ctx, ano - 1)
    contabilidad.cerrar_ano(m.ctx, ano)
    x = saldos(m.ctx, date(ano, 12, 31))
    assert x == {"11100501": 50, "36050501": -100, "36100501": 50}
    # El estado de resultados del año cerrado sigue mostrando cómo le fue.
    r = contabilidad.estado_de_resultados(m.ctx, date(ano, 1, 1), date(ano, 12, 31))
    assert (r.ingresos.total, r.gastos.total, r.neta) == (100, 150, -50)
    f = contabilidad.situacion_financiera(m.ctx, HOY)
    assert f.diferencia == 0 and f.resultado == 9 and f.patrimonio.total == 50
    for accion in (
        lambda: contabilidad.cerrar_ano(m.ctx, ano),
        lambda: contabilidad.cerrar_ano(m.ctx, HOY.year),
        lambda: contabilidad.reabrir_periodo(m.ctx, dia, "x"),
    ):
        with pytest.raises(s.ErrorNegocio):
            accion()
        m.ctx.db.rollback()


def test_libros_cuadran_entre_si(m):
    d = m.radicar(tarifas=[tarifa(m).id])
    s.aprobar(m.ctx, d.id)
    m.pagar(d, 900000)
    venta(m)
    mover(m, "entrada", 5000000, "31051501")
    inicio = HOY - timedelta(days=5)
    hojas = contabilidad.balance_de_prueba(m.ctx, inicio, HOY)
    clases = [x for x in hojas if len(x.cuenta) == 1]
    assert sum(x.final for x in clases) == 0
    assert sum(x.final for x in hojas if x.de_movimiento) == 0
    assert sum(x.debitos for x in clases) == sum(x.creditos for x in clases)
    for x in hojas:
        inicial, filas = contabilidad.auxiliar(m.ctx, x.cuenta, inicio, HOY)
        assert inicial == 0 and filas[-1].saldo == x.final
    libro = load_workbook(BytesIO(contabilidad.libros_excel(m.ctx, inicio, HOY)))
    assert libro.sheetnames == [
        "Libro diario", "Mayor y auxiliares", "Balance de prueba", "Resultados",
        "Situación financiera",
    ]  # fmt: skip
    diario = list(libro["Libro diario"].iter_rows(min_row=2, values_only=True))
    assert sum(f[9] or 0 for f in diario) == sum(f[10] or 0 for f in diario) > 0
    tercero = {f.partida.tercero_id for f in contabilidad.auxiliar(
        m.ctx, "2", inicio, HOY, m.contratista.id)[1]}  # fmt: skip
    assert tercero == {m.contratista.id}


def test_plan_cargado_despues_recoge_lo_anterior(ctx):
    m = Mundo(ctx)
    d = m.radicar()
    s.aprobar(ctx, d.id)
    assert contabilidad.contabilizar(ctx) == []  # Sin plan no hay contabilidad.
    plan.cargar_basico(ctx)
    contabilidad.guardar_papeles(ctx, contabilidad.propuestas(ctx))
    assert saldos(ctx) == {"51103501": 1000000, "23352501": -1000000}
    tareas.contabilizar()
    assert ctx.db.scalar(select(s.func.count()).select_from(Partida)) == 2


def test_recorrido_en_pantalla(nav, m):
    nav.ingresar()
    r = nav.enviar(
        "/movimientos", ficha=str(uuid.uuid4()), tipo="entrada", fecha=HOY, banco_id=m.banco.id,
        valor="5.000.000", cuenta="31051501", descripcion="<b>Aporte</b> de socios",
    )  # fmt: skip
    assert "Movimiento registrado" in r.text and "<b>Aporte</b>" not in r.text
    r = nav.enviar(
        "/contabilidad/comprobantes", ficha=str(uuid.uuid4()), fecha=HOY, descripcion="Papelería",
        cuenta=["51953001", "11050501", ""], tercero=["", "", ""], detalle=["Resmas", "", ""],
        debito=["50.000", "", ""], credito=["", "40.000", ""],
    )  # fmt: skip
    assert r.status_code == 422 and "sobran débitos por $10.000" in r.text and "Resmas" in r.text
    r = nav.enviar(
        "/contabilidad/comprobantes", ficha=str(uuid.uuid4()), fecha=HOY, descripcion="Papelería",
        cuenta=["51953001", "11050501"], tercero=["", ""], detalle=["Resmas", ""],
        debito=["50.000", ""], credito=["", "50.000"],
    )  # fmt: skip
    assert "Comprobante guardado" in r.text and "Sumas iguales" in r.text
    assert "Aporte" in nav.ver("/contabilidad/diario").text
    assert "Todos los documentos" in nav.ver("/contabilidad").text
    assert "$5.000.000" in nav.ver("/contabilidad/auxiliar?cuenta=1110").text
    assert "Capital suscrito" in nav.ver("/contabilidad/balance").text
    assert "Pasivo más patrimonio" in nav.ver("/contabilidad/estados").text
    assert "No cuadra" not in nav.ver("/contabilidad/estados").text
    assert nav.ver("/contabilidad/excel").content.startswith(b"PK")
    assert m.ctx.db.scalar(select(Asiento.tipo).where(Asiento.numero == 2)) == TipoAsiento.MANUAL


def test_dos_a_la_vez_no_duplican_comprobantes(m):
    d = m.radicar()
    d.estado = s.Estado.APROBADA
    m.ctx.db.commit()
    empresa, usuario = m.ctx.empresa.id, m.ctx.usuario.id
    barrera, errores = threading.Barrier(4), []

    def correr():
        with fabrica()() as db:
            ctx = s.Contexto(db, db.get(Empresa, empresa), db.get(Usuario, usuario), m.ctx.rol)
            barrera.wait()
            try:
                contabilidad.contabilizar(ctx)
            except Exception as e:
                errores.append(e)

    hilos = [threading.Thread(target=correr) for _ in range(4)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert not errores
    assert m.ctx.db.scalars(select(Asiento.numero)).all() == [1]
