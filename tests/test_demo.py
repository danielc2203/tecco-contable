from datetime import date

import pytest

from app import banco, contabilidad, emision, nomina
from app import servicios as s
from app.demo import CORREO, cargar, mes_completo
from app.models import Documento, Empresa, MovimientoCaja, Pago, Rol, TipoNomina, Usuario
from app.seguridad import autenticar
from tests.conftest import CLAVE


def test_la_demostracion_se_carga_una_sola_vez(db):
    cargar(db, CLAVE)
    assert autenticar(db, CORREO, CLAVE)
    assert db.query(Documento).count() == 4
    assert db.query(Pago).count() == 1
    with pytest.raises(s.ErrorNegocio):
        cargar(db, CLAVE)


@pytest.mark.parametrize("hoy", [date(2026, 12, 30), date(2027, 1, 5), date(2027, 6, 30)])
def test_un_mes_completo_cuadra(db, monkeypatch, hoy):
    monkeypatch.setattr(s, "hoy", lambda: hoy)
    cargar(db, CLAVE)
    ctx = s.Contexto(db, db.query(Empresa).one(), db.query(Usuario).one(), Rol.ADMINISTRADOR, True)
    assert "sin contabilizar: 0" in mes_completo(ctx)
    for nombre, control, libros in contabilidad.pares_de_banco(ctx):
        assert control == libros, nombre
    assert contabilidad.situacion_financiera(ctx, hoy).diferencia == 0
    pasivo = {x.cuenta: x.final for x in contabilidad.saldos(ctx, hoy, hoy)}
    assert pasivo["250505"] == 0  # Los sueldos pagados no quedan debiéndose.
    r = contabilidad.estado_de_resultados(ctx, date(2026, 1, 1), hoy)
    assert r.ingresos.total > 50000000 and r.gastos.total > 10000000 and r.neta > 0
    # Del mes solo quedan las dos líneas de práctica y las que ya traía el ejemplo.
    assert {m.descripcion for m in banco.pendientes(ctx)} <= {
        "GMF 4X1000", "CUOTA DE MANEJO", "PROVEEDOR DE EJEMPLO SAS",
    }  # fmt: skip
    assert db.query(MovimientoCaja).count() >= 8 and len(emision.listar(ctx)) == 2
    primas = [x for x in nomina.resumir(ctx) if x.nomina.tipo == TipoNomina.PRIMA]
    assert len(primas) == 1 and primas[0].pagada
    with pytest.raises(s.ErrorNegocio):
        mes_completo(ctx)
