"""Nómina electrónica: CUNE, esquemas, firma, montos, ajustes y envío."""

import re
import zipfile
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest
from lxml import etree
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import emision, nomina, ubl, xml_nomina
from app import nomina_electronica as ne
from app import servicios as s
from app.config import config
from app.db import fabrica
from app.models import EstadoEmitido, Rol, TipoNominaElectronica, Volante
from tests.test_emision import (
    DianFalsa,
    con_certificado,
    preparar,
    responde,
    verificar_firma,
)
from tests.test_nomina import emplear, liquidar
from tests.test_reglas import Mundo

NOMBRES = dict(
    primer_nombre="LAURA", otros_nombres="INÉS", primer_apellido="PEÑA", segundo_apellido="GÓMEZ"
)


@pytest.fixture(scope="module")
def esquemas(tmp_path_factory):
    carpeta = tmp_path_factory.mktemp("xsd-nomina")
    archivo = Path(__file__).parent / "esquemas" / "nomina-1.0.6-dian.zip"
    zipfile.ZipFile(archivo).extractall(carpeta)
    return {
        clase: etree.XMLSchema(etree.parse(carpeta / f"maindoc/{clase}ElectronicaXSDV1.0.6.xsd"))
        for clase in ("NominaIndividual", "NominaIndividualDeAjuste")
    }


@pytest.fixture
def m(ctx, monkeypatch):
    monkeypatch.setattr(s, "hoy", lambda: date(2027, 1, 5))
    mundo = Mundo(ctx)
    preparar(mundo)
    return mundo


@pytest.fixture
def envio():
    config().dian_envio = True
    yield
    config().dian_envio = config().dian_produccion = False


def persona(m, nombre="Laura Peña", numero="1000222", **kw):
    t = m.tercero(nombre, "CC", numero, False)
    for campo, valor in NOMBRES.items():
        setattr(t, campo, valor)
    m.ctx.db.commit()
    return emplear(m, t, **kw)


def novedades(m, e, mes=12, ano=2026, **grupos):
    n = liquidar(m, mes=mes, ano=ano, aprobar=False)
    v = next(v for v in n.volantes if v.empleado_id == e.id)
    nomina.guardar_novedades(
        m.ctx, v.id, {g: {k: D(x) for k, x in d.items()} for g, d in grupos.items()}
    )
    return nomina.aprobar(m.ctx, n.id)


def firmar(m, mes=12, ano=2026) -> ne.Fila:
    firmados, faltas = ne.generar(m.ctx, ano, mes)
    assert not faltas and firmados
    [fila] = ne.del_mes(m.ctx, ano, mes)
    return fila


def leer(m, x, esquemas) -> etree._Element:
    _, xml = ne.archivo(m.ctx, x.id)
    raiz = etree.fromstring(xml)
    clase = "NominaIndividual" + ("" if x.tipo.value == "individual" else "DeAjuste")
    assert esquemas[clase].validate(raiz), esquemas[clase].error_log
    verificar_firma(xml)
    return raiz


def nodo(raiz, nombre):
    [x] = [x for x in raiz.iter() if isinstance(x.tag, str) and x.tag.endswith("}" + nombre)]
    return x


# ---------- Código ----------


def test_composicion_del_cune(monkeypatch):
    """Numeral 8.1 del anexo técnico, con los datos de su ejemplo.

    El resultado impreso en el anexo no sale de la cadena que el mismo anexo publica, así que se
    comprueba la cadena. La DIAN confirma el código en la habilitación.
    """
    monkeypatch.setattr(xml_nomina, "_sha384", lambda *partes: "".join(partes))
    monkeypatch.setattr(xml_nomina.Documento, "numero", "N00001")
    d = xml_nomina.Documento(
        tipo=TipoNominaElectronica.INDIVIDUAL, prefijo="N", consecutivo=1,
        momento=datetime(2020, 1, 16, 10, 53, 10), ambiente="1", empleador={"NIT": "700085371"},
        software_id="x", pin="693", contenido={"trabajador": {"NumeroDocumento": "800199436"}},
        devengado=D("3500000"), deducido=D("1000000"),
    )  # fmt: skip
    assert xml_nomina.cune(d) == (
        "N000012020-01-1610:53:10-05:003500000.001000000.002500000.007000853718001994361026931"
    )
    d.tipo, d.contenido, d.devengado, d.deducido = TipoNominaElectronica.ELIMINAR, {}, D(0), D(0)
    assert xml_nomina.cune(d).endswith("-05:000.000.000.0070008537101036931")


# ---------- Contenido ----------


def test_mes_completo_cumple_el_esquema(m, esquemas):
    e = persona(m, salario=D(9000000))
    novedades(
        m, e,
        dias={"vacaciones": 2, "incapacidad_comun": 3, "incapacidad_laboral": 1,
              "licencia_paternidad": 1, "licencia_remunerada": 1, "licencia_no_remunerada": 1},
        horas={k: "1.5" for k in ne.HORAS},
        valores={"comisiones": 100000, "bonificacion_salarial": 50000, "bonificacion": 70000,
                 "otras_deducciones": 30000},
    )  # fmt: skip
    liquidar(m, "prima", 12, 2026)
    liquidar(m, "cesantias", 12, 2026)
    fila = firmar(m)
    raiz = leer(m, fila.vigente, esquemas)
    assert nodo(raiz, "Basico").attrib["DiasTrabajados"] == "21"
    # Lo que rige en diciembre de 2026: 90 % por domingo o festivo.
    porcentajes = {
        x.tag.rpartition("}")[2]: x.get("Porcentaje") for x in raiz.iter() if x.get("Cantidad")
        and x.get("Porcentaje")
    }  # fmt: skip
    assert porcentajes == {
        "HED": "25.00", "HEN": "75.00", "HRN": "35.00", "HEDDF": "115.00", "HRDDF": "90.00",
        "HENDF": "165.00", "HRNDF": "125.00",
    }  # fmt: skip
    fondo = nodo(raiz, "FondoSP").attrib
    assert (fondo["Porcentaje"], fondo["PorcentajeSub"]) == ("0.50", "0.50")
    cesantias = nodo(raiz, "Cesantias").attrib
    assert D(cesantias["Pago"]) > 0 < D(cesantias["PagoIntereses"])
    volantes = list(m.ctx.db.scalars(m.ctx.listar(Volante)))
    assert D(nodo(raiz, "ComprobanteTotal").text) == sum(v.neto for v in volantes) + D(
        cesantias["Pago"]
    )
    total = D(nodo(raiz, "DevengadosTotal").text) - D(nodo(raiz, "DeduccionesTotal").text)
    assert total == D(nodo(raiz, "ComprobanteTotal").text)
    quien = nodo(raiz, "Trabajador").attrib
    assert (quien["PrimerApellido"], quien["OtrosNombres"]) == ("PEÑA", "INÉS")
    assert nodo(raiz, "InformacionGeneral").get("CUNE") == fila.vigente.codigo
    assert fila.vigente.codigo in nodo(raiz, "CodigoQR").text
    assert fila.vigente.numero == "NE1"


def test_liquidacion_final_va_en_el_mismo_documento(m, esquemas):
    e = persona(m, inicio=date(2026, 12, 1), fin=date(2026, 12, 20))
    novedades(m, e)
    n = nomina.crear_final(m.ctx, e.id)
    nomina.guardar_novedades(m.ctx, n.volantes[0].id, {"valores": {"indemnizacion": D(500000)}})
    nomina.aprobar(m.ctx, n.id)
    raiz = leer(m, firmar(m).vigente, esquemas)
    assert nodo(raiz, "Periodo").get("FechaRetiro") == "2026-12-20"
    assert nodo(raiz, "Periodo").get("TiempoLaborado") == "20"
    assert nodo(raiz, "Indemnizacion").text == "500000.00"
    assert nodo(raiz, "Primas").get("Cantidad") == "20"
    assert int(nodo(raiz, "VacacionesCompensadas").get("Cantidad")) == 1


def test_pensionado_y_salario_integral(m, esquemas):
    e = persona(m, salario=D(30000000), integral=True, pensionado=True, tipo_contrato="obra")
    novedades(m, e)
    raiz = leer(m, firmar(m).vigente, esquemas)
    quien = nodo(raiz, "Trabajador").attrib
    assert (quien["SubTipoTrabajador"], quien["SalarioIntegral"], quien["TipoContrato"]) == (
        "01", "true", "3",
    )  # fmt: skip
    assert nodo(raiz, "FondoPension").attrib == {"Porcentaje": "0.00", "Deduccion": "0.00"}


# ---------- Reglas ----------


def test_faltan_los_nombres(m):
    emplear(m, m.contratista)
    liquidar(m, mes=12, ano=2026)
    firmados, [falta] = ne.generar(m.ctx, 2026, 12)
    assert firmados == 0 and "Separa en Terceros" in falta


def test_generar_dos_veces_no_repite(m):
    persona(m)
    liquidar(m, mes=12, ano=2026)
    x = firmar(m).vigente
    assert ne.generar(m.ctx, 2026, 12) == (0, [])
    # Llega la prima del mismo mes: cambia el documento, que aún no se ha enviado.
    liquidar(m, "prima", 12, 2026)
    [fila] = ne.del_mes(m.ctx, 2026, 12)
    assert fila.situacion == "cambio"
    codigo = x.codigo
    assert ne.generar(m.ctx, 2026, 12) == (1, [])
    m.ctx.db.refresh(x)
    assert x.numero == "NE1" and x.codigo != codigo
    assert ne.limite(2026, 12) == date(2027, 1, 10)


def test_notas_de_ajuste(m, esquemas):
    persona(m)
    liquidar(m, mes=12, ano=2026)
    x = firmar(m).vigente
    with pytest.raises(s.ErrorNegocio, match="no ha cambiado"):
        ne.ajustar(m.ctx, x.id, eliminar=False, motivo="Prima")
    m.ctx.db.rollback()
    liquidar(m, "prima", 12, 2026)
    nota = ne.ajustar(m.ctx, x.id, eliminar=False, motivo="Faltaba la prima & <más>")
    raiz = leer(m, nota, esquemas)
    assert nodo(raiz, "TipoNota").text == "1"
    assert nodo(raiz, "ReemplazandoPredecesor").attrib["CUNEPred"] == x.codigo
    assert D(nodo(raiz, "Primas").get("Pago")) > 0
    with pytest.raises(s.ErrorNegocio, match="ya tiene una nota"):
        ne.ajustar(m.ctx, x.id, eliminar=True, motivo="Otra vez")
    m.ctx.db.rollback()
    fin = ne.ajustar(m.ctx, nota.id, eliminar=True, motivo="No era de este mes")
    raiz = leer(m, fin, esquemas)
    assert nodo(raiz, "TipoNota").text == "2"
    assert not [y for y in raiz.iter() if str(y.tag).endswith("}Trabajador")]
    [fila] = ne.del_mes(m.ctx, 2026, 12)
    assert fila.situacion == "nueva" and [y.numero for y in fila.historia] == ["NE1", "NA1", "NA2"]
    # Después de eliminar se informa otra vez, con otro número.
    assert firmar(m).vigente.numero == "NE2"


def test_nomina_anulada_despues_de_firmar(m):
    persona(m)
    n = liquidar(m, mes=12, ano=2026)
    firmar(m)
    nomina.anular(m.ctx, n.id, "Error")
    [fila] = ne.del_mes(m.ctx, 2026, 12)
    assert fila.situacion == "sobra"
    with pytest.raises(s.ErrorNegocio, match="elimina"):
        ne.ajustar(m.ctx, fila.vigente.id, eliminar=False, motivo="x")


def test_envio(m, envio):
    con_certificado(m)
    persona(m)
    liquidar(m, mes=12, ano=2026)
    x = firmar(m).vigente
    falsa = DianFalsa(responde("false", "99", "Con errores", ["Regla: NIE024"]), responde())
    transporte = httpx.MockTransport(falsa)
    x.momento = datetime(2027, 1, 5, 12, tzinfo=s.BOGOTA)
    m.ctx.db.commit()
    ne.enviar(m.ctx, x.id, transporte)
    assert x.estado == EstadoEmitido.RECHAZADO and "NIE024" in x.respuesta
    ne.refirmar(m.ctx, x.id)
    x.momento = datetime(2027, 1, 5, 12, tzinfo=s.BOGOTA)
    m.ctx.db.commit()
    ne.enviar(m.ctx, x.id, transporte)
    assert x.estado == EstadoEmitido.ACEPTADO and falsa.llamadas == ["SendNominaSync"] * 2
    # Aceptado, solo cambia con una nota de ajuste.
    liquidar(m, "prima", 12, 2026)
    firmados, [falta] = ne.generar(m.ctx, 2026, 12)
    assert firmados == 0 and "nota de ajuste" in falta
    with pytest.raises(s.ErrorNegocio, match="Consulta primero"):
        ne.refirmar(m.ctx, x.id)
    m.ctx.db.rollback()
    with pytest.raises(DBAPIError, match="no cambia"):
        m.ctx.db.execute(text("UPDATE nominas_electronicas SET nota = 'x'"))
    m.ctx.db.rollback()
    with pytest.raises(DBAPIError, match="no se borra"):
        m.ctx.db.execute(text("DELETE FROM nominas_electronicas"))


def test_no_envia_sin_llave_ni_con_certificado_de_prueba(m):
    persona(m)
    liquidar(m, mes=12, ano=2026)
    x = firmar(m).vigente
    with pytest.raises(s.ErrorNegocio, match="apagado"):
        ne.enviar(m.ctx, x.id)
    m.ctx.db.rollback()
    config().dian_envio = True
    try:
        with pytest.raises(s.ErrorNegocio, match="certificado de prueba"):
            ne.enviar(m.ctx, x.id)
    finally:
        config().dian_envio = False
    assert re.fullmatch(r"nie0900123456\d\d[0-9a-f]{8}", ne.nombre_archivo(m.ctx, x))


def test_software_de_nomina_aparte(m):
    otro = "11111111-2222-3333-4444-555555555555"
    emision.guardar_software(
        m.ctx, software_id=otro, pin="54321", set_pruebas="", ambiente=ubl.PRUEBAS, nomina=True
    )
    datos = emision.fiscales(m.ctx)
    assert datos.nomina_software_id == otro != datos.software_id


def test_permisos(m):
    persona(m)
    liquidar(m, mes=12, ano=2026)
    x = firmar(m).vigente
    with fabrica()() as db:
        for rol in (Rol.OPERADOR, Rol.APROBADOR):
            otro = s.Contexto(db, m.ctx.empresa, m.ctx.usuario, rol)
            for hacer in (
                lambda o=otro: ne.generar(o, 2026, 12),
                lambda o=otro: ne.ajustar(o, x.id, eliminar=True, motivo="x"),
                lambda o=otro: ne.enviar(o, x.id),
            ):
                with pytest.raises(s.SinPermiso):
                    hacer()
        with pytest.raises(s.SinPermiso):
            ne.archivo(s.Contexto(db, m.ctx.empresa, m.ctx.usuario, Rol.OPERADOR), x.id)


def test_recorrido_en_pantalla(nav, m):
    persona(m)
    liquidar(m, mes=12, ano=2026)
    nav.ingresar()
    r = nav.enviar("/nomina-electronica", ano="2026", mes="12")
    assert "Documentos firmados: 1" in r.text and "NE1" in r.text
    r = nav.ver("/nomina-electronica/1")
    assert r.status_code == 200 and "Sueldo" in r.text and "diciembre de 2026" in r.text
    assert "attachment" in nav.ver("/nomina-electronica/1/xml").headers["content-disposition"]
    assert "Firmado de nuevo" in nav.enviar("/nomina-electronica/1/firmar").text
    r = nav.enviar("/nomina-electronica/1/ajustar", que="eliminar", motivo="")
    assert r.status_code == 422
    r = nav.enviar("/nomina-electronica/1/ajustar", que="nada", motivo="x")
    assert "reemplaza o elimina" in r.text
    # Sin permiso del servidor nada sale hacia la DIAN.
    assert nav.enviar("/nomina-electronica/1/enviar").status_code == 422
