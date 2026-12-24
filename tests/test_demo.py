import pytest

from app import servicios as s
from app.demo import CORREO, cargar
from app.models import Documento, Pago
from app.seguridad import autenticar
from tests.conftest import CLAVE


def test_la_demostracion_se_carga_una_sola_vez(db):
    cargar(db, CLAVE)
    assert autenticar(db, CORREO, CLAVE)
    assert db.query(Documento).count() == 4
    assert db.query(Pago).count() == 1
    with pytest.raises(s.ErrorNegocio):
        cargar(db, CLAVE)
