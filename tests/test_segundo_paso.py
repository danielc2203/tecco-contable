import re

import pytest
from sqlalchemy import select

from app.administrador import dar_acceso
from app.db import fabrica
from app.models import Auditoria, Usuario
from tests.conftest import CLAVE, Navegador, codigo_actual

CORREO = "daniel@ejemplo.co"


def contrasena(nav, clave=CLAVE):
    return nav.enviar("/ingresar", desde="/ingresar", correo=CORREO, clave=clave)


@pytest.fixture
def sin_activar(ctx):
    ctx.usuario.totp_activo = False
    ctx.usuario.totp_secreto = None
    ctx.db.commit()


def test_la_contrasena_sola_no_da_acceso(nav, ctx):
    assert contrasena(nav).url.path == "/ingresar/codigo"
    for ruta in ("/", "/documentos", "/equipo", "/clave", "/segundo-paso"):
        assert nav.ver(ruta).url.path == "/ingresar"


def test_un_codigo_no_sirve_dos_veces(nav, ctx):
    contrasena(nav)
    codigo = codigo_actual(CORREO)
    assert nav.enviar_codigo(codigo).url.path == "/"
    otro = Navegador()
    contrasena(otro)
    assert otro.enviar_codigo(codigo).status_code == 401


def test_repetir_la_contrasena_no_reinicia_los_intentos(nav, ctx):
    for _ in range(5):
        contrasena(nav)
        assert nav.enviar_codigo("000-malo").status_code == 401
    assert contrasena(nav).status_code == 401  # cuenta bloqueada
    ctx.db.refresh(ctx.usuario)
    assert ctx.usuario.bloqueado_hasta


def test_el_codigo_vence(nav, ctx, monkeypatch):
    contrasena(nav)
    monkeypatch.setattr("app.web.MINUTOS_PARA_EL_CODIGO", -1)
    assert nav.ver("/ingresar/codigo").url.path == "/ingresar"
    assert nav.enviar_codigo(codigo_actual(CORREO)).url.path == "/ingresar"


def test_activacion_y_codigos_de_recuperacion(nav, sin_activar, db):
    otra_sesion = Navegador()
    contrasena(otra_sesion)
    assert contrasena(nav).url.path == "/segundo-paso"
    svg = re.search(r"<svg[^>]*>", nav.ver("/segundo-paso").text)[0]
    assert "viewBox" in svg and "width" not in svg  # si no, el QR sale recortado
    assert nav.enviar("/segundo-paso", desde="/segundo-paso", codigo="12").status_code == 422
    r = nav.activar_segundo_paso(CORREO)
    codigos = re.findall(r"<li>([a-z2-9]{5}-[a-z2-9]{5})</li>", r.text)
    assert len(set(codigos)) == 8
    assert nav.ver("/").url.path == "/"
    assert otra_sesion.ver("/segundo-paso").url.path == "/ingresar"

    usuario = db.scalar(select(Usuario).execution_options(populate_existing=True))
    guardado = usuario.totp_secreto + "".join(usuario.codigos_recuperacion)
    assert not any(c.replace("-", "") in guardado for c in codigos)

    perdido = Navegador()
    contrasena(perdido)
    assert perdido.enviar_codigo(codigos[0].upper()).url.path == "/"
    repetido = Navegador()
    contrasena(repetido)
    assert repetido.enviar_codigo(codigos[0]).status_code == 401
    acciones = set(db.scalars(select(Auditoria.accion).where(Auditoria.entidad == "segundo paso")))
    assert acciones == {"activar", "usar_codigo_de_recuperacion"}


def test_cambiar_de_celular_exige_un_codigo(nav, ctx):
    nav.ingresar()
    ruta = "/segundo-paso/cambiar"
    assert nav.enviar(ruta, desde="/segundo-paso", codigo="nada").status_code == 422
    with fabrica()() as db:
        antes = db.scalar(select(Usuario)).totp_secreto
    r = nav.enviar(ruta, desde="/segundo-paso", codigo=codigo_actual(CORREO))
    assert "Protege tu ingreso" in r.text
    assert nav.ver("/").url.path == "/segundo-paso"
    with fabrica()() as db:
        assert db.scalar(select(Usuario)).totp_secreto != antes


def test_el_administrador_puede_quitarlo_por_consola(nav, ctx, db):
    datos = dict(nit=ctx.empresa.nit, correo=CORREO, nombre="")
    clave = dar_acceso(db, **datos)
    assert contrasena(nav, clave).url.path == "/ingresar/codigo"
    clave = dar_acceso(db, **datos, quitar_segundo_paso=True)
    assert contrasena(nav, clave).url.path == "/clave"
