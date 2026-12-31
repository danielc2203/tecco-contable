import re
import uuid

import pytest
from sqlalchemy import select

from app import servicios as s
from app.models import Documento, Rol
from tests.conftest import CLAVE, Navegador, nueva_empresa
from tests.test_reglas import Mundo


@pytest.fixture
def m(ctx):
    return Mundo(ctx)


def formulario(m, **kw):
    dia = s.hoy().isoformat()
    return {
        "clase": "por_pagar", "ficha": str(uuid.uuid4()), "tipo": "cuenta_cobro",
        "tercero_id": m.contratista.id, "concepto_id": m.gasto.id, "numero": "7",
        "descripcion": "Diseño de la página", "fecha": dia, "vence": dia,
        "subtotal": "1.200.000", "iva": "0", **kw,
    }  # fmt: skip


def test_sin_ingresar_no_se_ve_nada(nav):
    for ruta in ("/", "/documentos", "/documentos/1", "/terceros", "/parametros", "/exportar",
                 "/equipo", f"/soportes/{uuid.uuid4()}"):  # fmt: skip
        assert nav.ver(ruta).url.path == "/ingresar"


def test_recorrido_completo(nav, m):
    assert nav.ingresar().url.path == "/"
    r = nav.enviar("/documentos/guardar", **formulario(m))
    assert "CXP-00001 registrado" in r.text and "$1.200.000" in r.text
    ruta = r.url.path
    r = nav.enviar(
        f"{ruta}/soportes", archivos={"archivo": ("cuenta.pdf", b"%PDF-1.7 x", "text/html")}
    )
    soporte = re.search(r"/soportes/[0-9a-f-]+", r.text)[0]
    archivo = nav.ver(soporte)
    assert archivo.content == b"%PDF-1.7 x"
    assert archivo.headers["content-disposition"].startswith("attachment")
    assert "Aprobación registrada" in nav.enviar(f"{ruta}/aprobar").text
    r = nav.enviar(
        f"{ruta}/pagos", ficha=str(uuid.uuid4()), banco_id=m.banco.id, valor="1.200.000",
        fecha=s.hoy().isoformat(), referencia="TRX",
    )  # fmt: skip
    assert "Pagada" in r.text
    excel = nav.ver("/exportar", params={"desde": s.hoy(), "hasta": s.hoy()})
    assert excel.content[:2] == b"PK"
    for pagina in ("/", "/documentos?q=diseño", "/documentos?clase=por_cobrar", "/terceros",
                   "/parametros", "/equipo", "/exportar",
                   "/documentos/nuevo?clase=por_cobrar"):  # fmt: skip
        assert nav.ver(pagina).status_code == 200


def test_error_conserva_lo_escrito(nav, m):
    nav.ingresar()
    r = nav.enviar("/documentos/guardar", **formulario(m, subtotal="1,2,3"))
    assert r.status_code == 422
    assert "no es un valor válido" in r.text and "Diseño de la página" in r.text


def test_formulario_vacio_no_rompe(nav, m):
    nav.ingresar()
    r = nav.enviar("/documentos/guardar", clase="por_pagar", ficha=str(uuid.uuid4()))
    assert r.status_code == 422 and "Escoge el tipo" in r.text


def test_sin_token_se_rechaza(nav, m, db):
    nav.ingresar()
    assert nav.http.post("/documentos/guardar", data=formulario(m)).status_code == 403
    assert db.scalar(select(Documento)) is None


def test_no_se_ve_otra_empresa(nav, m, db):
    d = m.radicar()
    soporte = s.adjuntar_soporte(
        m.ctx, d.id, nombre="a.pdf", contenido=b"%PDF-", carpeta=s.Path("/tmp")
    )
    nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co")
    nav.ingresar("otra@ejemplo.co")
    assert nav.ver(f"/documentos/{d.id}").status_code == 404
    assert nav.ver(f"/soportes/{soporte.id}").status_code == 404
    assert nav.enviar(f"/documentos/{d.id}/aprobar").status_code == 404
    assert nav.enviar("/empresa-activa", empresa=m.ctx.empresa.id).status_code == 404


def test_texto_del_usuario_no_se_ejecuta(nav, m):
    m.radicar(descripcion="<script>alert(1)</script>")
    nav.ingresar()
    r = nav.ver("/documentos/1")
    assert "<script>" not in r.text and "&lt;script&gt;" in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]


def test_bloqueo_por_intentos(nav, ctx):
    for _ in range(5):
        assert nav.ingresar(clave="equivocada").status_code == 401
    assert nav.ingresar().status_code == 401


def test_usuario_nuevo_cambia_la_clave_y_pierde_acceso_al_retirarlo(m):
    ana = s.agregar_usuario(
        m.ctx, correo="ana@ejemplo.co", nombre="Ana", rol=Rol.CONTADOR, clave=CLAVE
    )
    nav, otra_sesion = Navegador(), Navegador()
    assert nav.ingresar("ana@ejemplo.co").url.path == "/clave"
    otra_sesion.ingresar("ana@ejemplo.co")
    nueva = "otra-clave-mas-larga"
    nav.enviar("/clave", actual=CLAVE, nueva=nueva, repetida=nueva)
    assert nav.ver("/").url.path == "/segundo-paso"
    nav.activar_segundo_paso("ana@ejemplo.co")
    assert nav.ver("/").url.path == "/"
    assert otra_sesion.ver("/").url.path == "/ingresar"
    assert nav.ver("/equipo").status_code == 403
    assert nav.ver("/documentos/nuevo").status_code == 403
    s.cambiar_membresia(m.ctx, ana.id, rol=Rol.CONTADOR, activa=False)
    assert nav.ver("/").url.path == "/ingresar"
