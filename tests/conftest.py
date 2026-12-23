import os
import re

os.environ.update(
    DATABASE_URL=os.environ.get(
        "DATABASE_URL_PRUEBAS",
        "postgresql+psycopg://contable:contable@localhost:5432/contable_pruebas",
    ),
    SECRET_KEY="clave-solo-para-pruebas-0123456789abcdef",
    COOKIE_SEGURA="false",
)

import pytest
from alembic import command
from alembic.config import Config as ConfigAlembic
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app import servicios as s
from app.config import config
from app.db import fabrica
from app.main import crear_app
from app.models import Rol

CLAVE = "una-clave-de-prueba"


@pytest.fixture(scope="session", autouse=True)
def esquema():
    url = config().database_url
    assert url.endswith("_pruebas"), "Las pruebas borran la base: debe terminar en _pruebas"
    with create_engine(url).begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    command.upgrade(ConfigAlembic("alembic.ini"), "head")


@pytest.fixture(autouse=True)
def limpia(tmp_path):
    config().carpeta_soportes = tmp_path
    with fabrica()() as db:
        # TRUNCATE no dispara los triggers por fila que protegen pagos y auditoría.
        db.execute(text("TRUNCATE empresas, usuarios RESTART IDENTITY CASCADE"))
        db.commit()


@pytest.fixture
def db():
    with fabrica()() as sesion:
        yield sesion


def nueva_empresa(db, nit="900123456-8", correo="daniel@ejemplo.co") -> s.Contexto:
    empresa, usuario = s.crear_empresa(
        db, nombre=f"Empresa {nit}", nit=nit, correo=correo, nombre_usuario="Daniel", clave=CLAVE
    )
    return s.Contexto(db, empresa, usuario, Rol.ADMINISTRADOR)


@pytest.fixture
def ctx(db):
    return nueva_empresa(db)


class Navegador:
    """Cliente que envía el token CSRF como lo haría un navegador."""

    def __init__(self):
        self.http = TestClient(crear_app(), follow_redirects=True)

    def ver(self, ruta, **kw):
        return self.http.get(ruta, **kw)

    def enviar(self, ruta, desde="/clave", archivos=None, **datos):
        html = self.http.get(desde).text
        csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
        return self.http.post(ruta, data={"csrf": csrf, **datos}, files=archivos)

    def ingresar(self, correo="daniel@ejemplo.co", clave=CLAVE):
        return self.enviar("/ingresar", desde="/ingresar", correo=correo, clave=clave)


@pytest.fixture
def nav():
    return Navegador()
