import pytest

from app.administrador import dar_acceso
from tests.conftest import Navegador


def test_da_acceso_temporal_y_lo_restablece(db, ctx):
    datos = dict(nit=ctx.empresa.nit, correo="Admin@Ejemplo.co", nombre="Administrador")
    primera = dar_acceso(db, **datos)
    nav = Navegador()
    assert nav.ingresar("admin@ejemplo.co", primera).url.path == "/clave"
    assert nav.ver("/equipo").url.path == "/clave"  # no avanza sin cambiarla

    segunda = dar_acceso(db, **datos)
    assert nav.ver("/clave").url.path == "/ingresar"  # la sesión anterior se cierra
    assert nav.ingresar("admin@ejemplo.co", primera).status_code == 401
    nav.ingresar("admin@ejemplo.co", segunda)
    nueva = "una-clave-propia-larga"
    nav.enviar("/clave", actual=segunda, nueva=nueva, repetida=nueva)
    nav.activar_segundo_paso("admin@ejemplo.co")
    assert nav.ver("/equipo").status_code == 200


def test_exige_una_empresa_existente(db):
    with pytest.raises(ValueError):
        dar_acceso(db, nit="900000000-0", correo="a@b.co", nombre="A")
