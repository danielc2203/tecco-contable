"""Recorre todas las rutas: ingreso, token, permisos, separación de empresas y cabeceras."""

import uuid
from decimal import Decimal

import pytest
from fastapi.routing import APIRoute

from app import (
    banco,
    caja,
    contabilidad,
    contratos,
    facturas,
    nomina,
    nomina_electronica,
    plan,
    programados,
    web,
    web_automatizacion,
    web_contabilidad,
    web_emision,
    web_impuestos,
    web_nomina,
    web_nomina_electronica,
    web_productos,
)
from app import servicios as s
from app.models import (
    Documento,
    Extracto,
    FacturaElectronica,
    MovimientoBanco,
    Rol,
    TipoCaja,
    TipoDocumento,
    TipoNomina,
)
from tests.conftest import CLAVE, Navegador, nueva_empresa
from tests.test_automatizacion import contrato, csv_banco, programar, xml_factura
from tests.test_emision import facturar, preparar
from tests.test_nomina import emplear
from tests.test_reglas import Mundo

RUTAS = [
    (metodo, r.path)
    for modulo in (
        web,
        web_automatizacion,
        web_emision,
        web_contabilidad,
        web_nomina,
        web_impuestos,
        web_nomina_electronica,
        web_productos,
    )
    for r in modulo.router.routes
    if isinstance(r, APIRoute)
    for metodo in r.methods
]
PUBLICAS = {"/ingresar", "/ingresar/codigo", "/salir"}
PROPIAS = PUBLICAS | {"/clave", "/segundo-paso", "/segundo-paso/cambiar"}


def concreta(ruta: str, id_="1") -> str:
    if ruta.startswith("/soportes/"):
        return f"/soportes/{uuid.uuid4()}"
    return ruta.replace("{formato}", "xml").replace("{id_}", id_).replace(
        "{pago_id}", "1").replace("{usuario_id}", "999999")  # fmt: skip


@pytest.fixture
def m(ctx):
    return Mundo(ctx)


@pytest.fixture
def datos(m):
    """Un registro de cada clase."""
    c = contrato(m)
    facturas.importar(m.ctx, "a.xml", xml_factura())
    banco.importar(m.ctx, m.banco.id, "a.csv", csv_banco(("PAGO", "-5")))
    p = programar(m)
    programados.agregar_obligacion(m.ctx, "Renta secreto", s.hoy())
    contratos.mover_reserva(m.ctx, usar=False, valor=Decimal(5), motivo="x")
    d = m.radicar()
    preparar(m)
    facturar(m)
    plan.cargar_basico(m.ctx)
    caja.registrar(
        m.ctx, ficha=uuid.uuid4(), tipo=TipoCaja.ENTRADA, fecha=s.hoy(), banco_id=m.banco.id,
        valor=Decimal(9), descripcion="Aporte secreto", cuenta="31051501",
    )  # fmt: skip
    contabilidad.registrar_manual(
        m.ctx, ficha=uuid.uuid4(), fecha=s.hoy(), descripcion="Ajuste secreto",
        renglones=[
            contabilidad.Renglon("51959501", None, Decimal(7), Decimal(0)),
            contabilidad.Renglon("11050501", None, Decimal(0), Decimal(7)),
        ],
    )  # fmt: skip
    empleada = m.tercero("Empleada secreto", "CC", "1000222", False)
    empleada.primer_nombre, empleada.primer_apellido = "EMPLEADA", "SECRETO"
    m.ctx.db.commit()
    emplear(m, empleada)
    dia = s.hoy()
    n = nomina.crear(m.ctx, TipoNomina.MENSUAL, dia.year, dia.month)
    nomina.aprobar(m.ctx, n.id)
    assert nomina_electronica.generar(m.ctx, dia.year, dia.month) == (1, [])
    return {"contrato": c, "programado": p, "documento": d}


def test_todo_exige_ingresar(nav):
    for metodo, ruta in RUTAS:
        if ruta in PUBLICAS:
            continue
        r = nav.http.request(metodo, concreta(ruta), follow_redirects=False)
        # Un POST sin sesión cae en el token; un GET, en el ingreso.
        assert (r.status_code == 403) or r.headers.get("location") == "/ingresar", (metodo, ruta)


def test_todo_envio_exige_el_token(nav, datos):
    nav.ingresar()
    envios = [r for metodo, r in RUTAS if metodo == "POST"]
    assert len(envios) > 30
    for ruta in envios:
        for cuerpo in ({}, {"csrf": "falso"}):
            assert nav.http.post(concreta(ruta), data=cuerpo).status_code == 403, ruta


def test_cada_rol_solo_hace_lo_suyo(m, datos):
    ctx = m.ctx
    prohibidas = {
        Rol.CONTADOR: [
            "/facturas/1/descartar", "/banco/movimientos/1/explicar", "/contratos", "/programados",
            "/programados/1", "/reserva/porcentaje", "/reserva/movimientos",
            "/banco/movimientos/1/deshacer", "/banco/extractos/1/borrar", "/documentos/1/recibo",
            "/emision/nueva", "/emision/1/firmar", "/emision/1/enviar", "/emision/1/registrar",
            "/emision/1/anular", "/emision/software", "/emision/preparar-pruebas",
            "/movimientos", "/movimientos/1/reversar", "/contabilidad/reabrir",
            "/banco/movimientos/1/unir-caja", "/nomina/1/aprobar", "/nomina/1/anular",
            "/nomina/1/pagar", "/nomina/1/planilla", "/nomina-electronica/software",
            "/nomina-electronica/preparar",
        ],
        Rol.APROBADOR: [
            "/nomina", "/nomina/empleados", "/nomina/empleados/1/liquidar", "/nomina/exoneracion",
            "/nomina/volantes/1", "/nomina/volantes/1/quitar", "/nomina/1/recalcular",
            "/nomina/1/borrar", "/nomina/1/anular", "/nomina/1/pagar", "/nomina/1/planilla",
            "/movimientos", "/movimientos/1/reversar", "/contabilidad/reabrir", "/cuentas/basico",
            "/cuentas/auxiliares", "/productos", "/cuentas",
            "/contabilidad/contabilizar", "/contabilidad/ajustes", "/contabilidad/cerrar",
            "/contabilidad/cerrar-ano", "/contabilidad/comprobantes",
            "/contabilidad/comprobantes/1/reversar",
            "/facturas/1/descartar", "/banco/movimientos/1/explicar", "/contratos", "/programados",
            "/reserva/movimientos", "/calendario", "/calendario/1", "/calendario/1/borrar",
            "/emision/nueva", "/emision/1/registrar", "/emision/ajustes", "/emision/numeraciones",
            "/nomina-electronica", "/nomina-electronica/software", "/nomina-electronica/preparar",
            "/nomina-electronica/1/ajustar", "/nomina-electronica/1/firmar",
            "/nomina-electronica/1/enviar", "/nomina-electronica/1/consultar",
            "/nomina-electronica/1/destrabar",
        ],
        Rol.OPERADOR: [
            "/nomina", "/nomina/empleados", "/nomina/empleados/1/liquidar", "/nomina/exoneracion",
            "/nomina/volantes/1", "/nomina/volantes/1/quitar", "/nomina/1/recalcular",
            "/nomina/1/borrar", "/nomina/1/anular", "/nomina/1/pagar", "/nomina/1/planilla",
            "/nomina/1/aprobar",
            "/movimientos/1/reversar", "/contabilidad/reabrir", "/cuentas/basico",
            "/cuentas/auxiliares", "/productos", "/cuentas",
            "/contabilidad/contabilizar", "/contabilidad/ajustes", "/contabilidad/cerrar",
            "/contabilidad/cerrar-ano", "/contabilidad/comprobantes",
            "/contabilidad/comprobantes/1/reversar",
            "/reserva/porcentaje", "/reserva/movimientos", "/calendario", "/calendario/1/borrar",
            "/documentos/1/aprobar", "/equipo/1", "/aprobaciones", "/emision/ajustes",
            "/emision/software", "/emision/numeraciones", "/emision/preparar-pruebas",
            "/emision/1/anular", "/emision/1/destrabar",
            "/nomina-electronica", "/nomina-electronica/software", "/nomina-electronica/preparar",
            "/nomina-electronica/1/ajustar", "/nomina-electronica/1/firmar",
            "/nomina-electronica/1/enviar", "/nomina-electronica/1/consultar",
            "/nomina-electronica/1/destrabar",
        ],
    }  # fmt: skip
    campos = {
        "motivo": "x", "reserva": "10", "accion": "usar", "valor": "1",
        "tercero_id": m.proveedor.id, "numero": "9", "objeto": "x", "inicio": s.hoy(),
        "fin": s.hoy(), "tipo": "factura_recibida",
        "concepto_id": m.gasto.id, "descripcion": "x", "subtotal": "5", "dia": "1", "nombre": "x",
        "vence": s.hoy(), "fecha": s.hoy(), "rol": "administrador", "cantidad": "1",
        "ficha": str(uuid.uuid4()), "primero": "1", "ultimo": "2",
        "ano": "2025", "caja_id": "1",
    }  # fmt: skip
    for rol, rutas in prohibidas.items():
        correo = f"{rol.value}@ejemplo.co"
        usuario = s.agregar_usuario(ctx, correo=correo, nombre="X", rol=rol, clave=CLAVE)
        usuario.debe_cambiar_clave = False
        ctx.db.commit()
        nav = Navegador()
        nav.ingresar(correo)
        nav.activar_segundo_paso(correo)
        for ruta in rutas:
            assert nav.enviar(ruta, **campos).status_code == 403, (rol, ruta)
        for metodo, ruta in RUTAS:
            if metodo == "GET" and ruta not in PROPIAS and "{" not in ruta:
                assert nav.ver(ruta).status_code in (200, 403), (rol, ruta)
    # Quien solo registra no ve sueldos ni libros.
    nav = Navegador()
    nav.ingresar("operador@ejemplo.co")
    for ruta in (
        "/nomina", "/nomina/1", "/nomina/volantes/1", "/nomina/volantes/1/pdf", "/nomina/1/excel",
        "/nomina/empleados", "/contabilidad", "/contabilidad/diario", "/contabilidad/excel",
        "/contabilidad/comprobantes/1", "/contabilidad/auxiliar", "/contabilidad/estados",
        "/impuestos", "/impuestos/retencion", "/impuestos/ica", "/impuestos/exogena",
        "/nomina-electronica", "/nomina-electronica/1", "/nomina-electronica/1/xml",
        "/nomina/1/pila",
    ):  # fmt: skip
        assert nav.ver(ruta).status_code == 403, ruta
    assert ctx.db.get(Documento, datos["documento"].id).estado.value == "radicada"
    # Un operador crea contratos, pero no decide cuánto se guarda.
    nav = Navegador()
    nav.ingresar("operador@ejemplo.co")
    assert nav.enviar("/contratos", **campos).status_code == 403
    assert "Contrato guardado" in nav.enviar("/contratos", **{**campos, "reserva": ""}).text


def test_otra_empresa_no_ve_ni_toca_nada(m, datos, db):
    ajeno = nueva_empresa(db, nit="800197268-4", correo="otra@ejemplo.co")
    nav = Navegador()
    nav.ingresar("otra@ejemplo.co")
    campos = {
        "motivo": "x", "ficha": str(uuid.uuid4()), "documento_id": "1", "pago_id": "1",
        "cumplida": "true", "fecha": str(s.hoy()), "numero": "1", "rol": "contador",
        "caja_id": "1",
    }  # fmt: skip
    for metodo, ruta in RUTAS:
        if "{" not in ruta:
            if metodo == "GET" and ruta not in PROPIAS:
                texto = nav.ver(ruta).text
                for secreto in (
                    "Proveedor SAS",
                    "C-1",
                    "Bodega 7",
                    "FV-1",
                    "SETP990",
                    "secreto",
                ):
                    assert secreto not in texto, (ruta, secreto)
            continue
        if metodo == "GET":
            r = nav.ver(concreta(ruta))
        else:
            archivos = {"archivo": ("a.pdf", b"%PDF-", "x")} if "soportes" in ruta else None
            r = nav.enviar(concreta(ruta), archivos=archivos, **campos)
        assert r.status_code == 404, (metodo, ruta)
    # En los impuestos del periodo en curso, donde la primera empresa sí tiene datos.
    dia = s.hoy()
    for ruta in (
        f"/impuestos?ano={dia.year}&numero=1&meses=12",
        f"/impuestos/retencion?ano={dia.year}&numero={dia.month}",
        f"/impuestos/ica?ano={dia.year}&numero=1&meses=12",
        f"/impuestos/exogena?ano={dia.year}",
        f"/nomina-electronica?ano={dia.year}&mes={dia.month}",
    ):
        texto = nav.ver(ruta).text
        assert "Proveedor SAS" not in texto and "secreto" not in texto.lower(), ruta
    # Tampoco usando sus registros dentro de un formulario propio.
    for modelo, id_ in ((MovimientoBanco, 1), (Extracto, 1), (FacturaElectronica, 1)):
        with pytest.raises(s.NoExiste):
            ajeno.obtener(modelo, id_)
    suyo = Mundo(ajeno)
    for campo in ({"contrato_id": 1}, {"factura_id": 1}, {"tercero_id": m.proveedor.id}):
        with pytest.raises(s.NoExiste):
            suyo.radicar(**campo)
        db.rollback()
    with pytest.raises(s.NoExiste):
        banco.importar(ajeno, m.banco.id, "a.csv", csv_banco(("X", "5")))


def test_paginas_nuevas_y_texto_ajeno_sin_ejecutar(nav, m):
    nav.ingresar()
    malo = "&lt;script&gt;alert(1)&lt;/script&gt;"
    xml = xml_factura(emisor=("830000000", "0", malo), item=malo)
    r = nav.enviar(
        "/facturas", archivos=[("archivos", ("<img src=x>.xml", xml, "text/xml")),
                               ("archivos", ("<img src=x>.zip", b"nada", "text/xml"))],
    )  # fmt: skip
    assert "Por revisar" in r.text and "No se cargó" in r.text and "<img src=x>" not in r.text
    r = nav.ver("/facturas/1/registrar")
    assert "tercero nuevo" in r.text and "<script>" not in r.text and "&lt;script&gt;" in r.text
    descarga = nav.ver("/facturas/1/xml")
    assert descarga.content == xml
    assert descarga.headers["content-disposition"].startswith("attachment")
    assert descarga.headers["x-content-type-options"] == "nosniff"
    assert nav.ver("/facturas/1/pdf").status_code == 404
    r = nav.enviar(
        "/banco/extractos", banco_id=m.banco.id,
        archivos={"archivo": ("a.csv", csv_banco(("<script>x</script>", "-5")), "text/csv")},
    )  # fmt: skip
    assert "nuevos: 1" in r.text and "<script>" not in r.text


def test_recorrido_de_factura_nueva(nav, m):
    """Tercero desconocido: crear tercero, volver a la factura, registrar y aprobar."""
    nav.ingresar()
    nav.enviar("/facturas", archivos={"archivos": ("a.xml", xml_factura(
        emisor=("830000000", "0", "Nuevo SAS")), "text/xml")})  # fmt: skip
    r = nav.enviar(
        "/terceros", factura_id="1", tipo_identificacion="NIT",
        identificacion=f"830000000-{s.digito_verificacion('830000000')}", nombre="Nuevo SAS",
        obligado_a_facturar="si",
    )  # fmt: skip
    assert r.url.path == "/facturas/1/registrar" and "1.000.000" in r.text
    tercero = m.ctx.db.scalar(s.select(s.Tercero.id).where(s.Tercero.nombre == "Nuevo SAS"))
    dia = s.hoy().isoformat()
    campos = dict(
        clase="por_pagar", ficha=str(uuid.uuid4()), tipo=TipoDocumento.FACTURA_RECIBIDA.value,
        tercero_id=tercero, concepto_id=m.gasto.id, numero="FV-1", descripcion="Hosting",
        fecha=dia, vence=dia, iva="190.000", factura_id="1",
    )  # fmt: skip
    r = nav.enviar("/documentos/guardar", subtotal="2.000.000", **campos)
    assert r.status_code == 422 and "factura electrónica" in r.text
    r = nav.enviar("/documentos/guardar", subtotal="1.000.000", **campos)
    assert "comprobar en la DIAN" in r.text
    assert "No hay facturas por registrar" in nav.ver("/facturas").text
    assert "Aprobada" in r.text or "Aprobación" in r.text


def test_entradas_absurdas_no_dan_error_del_servidor(nav, datos):
    nav.ingresar()
    for ruta in ("/facturas/99999999999999999999/xml", "/contratos/99999999999999999999",
                 "/contratos?editar=99999999999", "/informes?desde=x&hasta=y", "/informes?desde=9",
                 "/facturas/1/html", "/contabilidad/diario?desde=9",
                 "/contabilidad/auxiliar?cuenta=%00",
                 "/contabilidad/auxiliar?cuenta=1&tercero=x", "/movimientos?desde=x",
                 "/nomina/99999999999999999999",
                 "/nomina/empleados?editar=9999", "/nomina/volantes/99999999999/pdf",
                 "/contabilidad/balance?nivel=x", "/contabilidad/excel?desde=x",
                 "/contabilidad/comprobantes/99999999999999999999", "/contratos/-1",
                 "/impuestos?meses=5", "/impuestos?ano=1&numero=1", "/impuestos?ano=x",
                 "/impuestos?anterior=x", "/impuestos?ano=2026&numero=99999999999",
                 "/impuestos/retencion?tarifa=NaN", "/impuestos/retencion?tarifa=1e999999",
                 "/impuestos/ica?fuera=-1", "/impuestos/ica?tarifa=<b>",
                 "/impuestos/exogena?ano=1999", "/impuestos/exogena?ano=x",
                 "/nomina-electronica?ano=x&mes=13", "/nomina-electronica/99999999999999999999",
                 "/documentos?q=%00"):  # fmt: skip
        assert nav.ver(ruta).status_code in (200, 404, 422), ruta
    basura = {k: "\x00'\"><x" for k in (
        "banco_id", "tercero_id", "concepto_id", "valor", "subtotal", "iva", "dia", "plazo",
        "hasta", "vence", "inicio", "fin", "reserva", "motivo", "nombre", "numero", "objeto",
        "tipo", "accion", "ficha", "documento_id", "pago_id", "descripcion", "factura_id",
        "contrato_id", "id", "correo", "clave", "referencia", "fecha", "cantidad", "precio",
        "unidad", "codigo", "tarifas", "medio_pago", "municipio", "primero", "ultimo",
        "software_id", "pin", "cuenta", "papel", "debito", "credito", "tercero", "detalle", "ano",
        "destino_id", "caja_id", "salario", "riesgo", "mes", "vivienda", "tipo_contrato",
        "dias_vacaciones", "horas_extra_diurna", "valores_comisiones", "cargo",
    )}  # fmt: skip
    for metodo, ruta in RUTAS:
        if metodo == "POST" and ruta not in PROPIAS:
            for cuerpo in (basura, {}):
                r = nav.enviar(concreta(ruta), **cuerpo)
                assert r.status_code < 500, (ruta, r.status_code)
