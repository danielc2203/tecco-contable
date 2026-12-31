"""Arma el XML de la nómina electrónica y de su nota de ajuste, y calcula el CUNE.

Sigue el anexo técnico 1.0 del documento soporte de pago de nómina electrónica y sus esquemas
1.0.6. Aquí no hay base de datos: recibe los datos ya validados.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from lxml import etree

from app.models import TipoNominaElectronica as Tipo
from app.ubl import NS, _dos, _sha384, codigo_seguridad, enlace_consulta

RAIZ = "dian:gov:co:facturaelectronica:"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
VERSION = {
    "102": "V1.0: Documento Soporte de Pago de Nómina Electrónica",
    "103": "V1.0: Nota de Ajuste de Documento Soporte de Pago de Nómina Electrónica",
}
MENSUAL = "5"
# Orden que exige el esquema.
DEVENGADOS = (
    "Basico", "Transporte", "HEDs/HED", "HENs/HEN", "HRNs/HRN", "HEDDFs/HEDDF", "HRDDFs/HRDDF",
    "HENDFs/HENDF", "HRNDFs/HRNDF", "Vacaciones/VacacionesComunes",
    "Vacaciones/VacacionesCompensadas", "Primas", "Cesantias", "Incapacidades/Incapacidad",
    "Licencias/LicenciaMP", "Licencias/LicenciaR", "Licencias/LicenciaNR",
    "Bonificaciones/Bonificacion", "Comisiones/Comision", "Indemnizacion",
)  # fmt: skip
DEDUCCIONES = ("Salud", "FondoPension", "FondoSP", "OtrasDeducciones/OtraDeduccion",
               "RetencionFuente")  # fmt: skip


@dataclass
class Predecesor:
    numero: str
    codigo: str
    fecha: date


@dataclass
class Documento:
    tipo: Tipo
    prefijo: str
    consecutivo: int
    momento: datetime
    ambiente: str
    empleador: dict[str, str]
    software_id: str
    pin: str
    # Periodo, Trabajador, Pago, fechas, devengados y deducciones. Vacío al eliminar.
    contenido: dict
    devengado: Decimal = Decimal(0)
    deducido: Decimal = Decimal(0)
    predecesor: Predecesor | None = None
    nota: str = ""

    @property
    def numero(self) -> str:
        return f"{self.prefijo}{self.consecutivo}"

    @property
    def tipo_xml(self) -> str:
        return "102" if self.tipo == Tipo.INDIVIDUAL else "103"

    @property
    def fecha(self) -> str:
        return self.momento.strftime("%Y-%m-%d")

    @property
    def hora(self) -> str:
        return self.momento.strftime("%H:%M:%S") + "-05:00"


def cune(d: Documento) -> str:
    elimina = d.tipo == Tipo.ELIMINAR
    return _sha384(
        d.numero, d.fecha, d.hora, _dos(d.devengado), _dos(d.deducido),
        _dos(d.devengado - d.deducido), d.empleador["NIT"],
        "0" if elimina else d.contenido["trabajador"]["NumeroDocumento"],
        d.tipo_xml, d.pin, d.ambiente,
    )  # fmt: skip


def _renglones(padre, grupo: str, orden: tuple[str, ...], renglones: list) -> None:
    """Cada renglón es [ruta, atributos, texto]. Los del mismo grupo van juntos."""
    raiz = _sub(padre, grupo)
    for ruta, atributos, texto in sorted(renglones, key=lambda x: orden.index(x[0])):
        contenedor, _, nombre = ruta.rpartition("/")
        destino = raiz
        if contenedor:
            destino = raiz.find(contenedor, raiz.nsmap)
            if destino is None:
                destino = _sub(raiz, contenedor)
        _sub(destino, nombre, texto or None, **atributos)


def _sub(padre, nombre: str, texto: str | None = None, **atributos: str):
    hijo = etree.SubElement(padre, f"{{{padre.nsmap[None]}}}{nombre}", atributos)
    hijo.text = texto
    return hijo


def armar(d: Documento, codigo: str) -> etree._Element:
    """Devuelve el documento sin firmar, con el espacio de la firma reservado."""
    ajuste = "" if d.tipo == Tipo.INDIVIDUAL else "DeAjuste"
    espacio = f"{RAIZ}NominaIndividual{ajuste}"
    raiz = etree.Element(
        f"{{{espacio}}}NominaIndividual{ajuste}",
        {
            "SchemaLocation": "",
            f"{{{XSI}}}schemaLocation": f"{espacio} NominaIndividual{ajuste}ElectronicaXSD.xsd",
        },
        nsmap={
            None: espacio, "xs": XSI, **{k: NS[k] for k in ("ds", "ext", "xades", "xades141")}
        },
    )  # fmt: skip
    extension = etree.SubElement(raiz, f"{{{NS['ext']}}}UBLExtensions")
    for nombre in ("UBLExtension", "ExtensionContent"):
        extension = etree.SubElement(extension, f"{{{NS['ext']}}}{nombre}")
    cuerpo = raiz
    if d.tipo != Tipo.INDIVIDUAL:
        reemplaza = d.tipo == Tipo.REEMPLAZAR
        _sub(raiz, "TipoNota", "1" if reemplaza else "2")
        cuerpo = _sub(raiz, "Reemplazar" if reemplaza else "Eliminar")
        _sub(
            cuerpo, "ReemplazandoPredecesor" if reemplaza else "EliminandoPredecesor",
            NumeroPred=d.predecesor.numero, CUNEPred=d.predecesor.codigo,
            FechaGenPred=str(d.predecesor.fecha),
        )  # fmt: skip
    completo = d.tipo != Tipo.ELIMINAR
    if completo:
        _sub(cuerpo, "Periodo", **d.contenido["periodo"], FechaGen=d.fecha)
    _sub(
        cuerpo, "NumeroSecuenciaXML", Prefijo=d.prefijo, Consecutivo=str(d.consecutivo),
        Numero=d.numero,
    )  # fmt: skip
    e = d.empleador
    _sub(
        cuerpo, "LugarGeneracionXML", Pais="CO", DepartamentoEstado=e["DepartamentoEstado"],
        MunicipioCiudad=e["MunicipioCiudad"], Idioma="es",
    )  # fmt: skip
    _sub(
        cuerpo, "ProveedorXML", RazonSocial=e["RazonSocial"], NIT=e["NIT"], DV=e["DV"],
        SoftwareID=d.software_id, SoftwareSC=codigo_seguridad(d.software_id, d.pin, d.numero),
    )  # fmt: skip
    _sub(cuerpo, "CodigoQR", enlace_consulta(codigo, d.ambiente))
    _sub(
        cuerpo, "InformacionGeneral", Version=VERSION[d.tipo_xml], Ambiente=d.ambiente,
        TipoXML=d.tipo_xml, CUNE=codigo, EncripCUNE="CUNE-SHA384", FechaGen=d.fecha,
        HoraGen=d.hora, **({"PeriodoNomina": MENSUAL, "TipoMoneda": "COP"} if completo else {}),
    )  # fmt: skip
    if d.nota:
        _sub(cuerpo, "Notas", d.nota)
    _sub(cuerpo, "Empleador", **e)
    if not completo:
        return raiz
    _sub(cuerpo, "Trabajador", **d.contenido["trabajador"])
    _sub(cuerpo, "Pago", **d.contenido["pago"])
    fechas = _sub(cuerpo, "FechasPagos")
    for fecha in d.contenido["fechas"]:
        _sub(fechas, "FechaPago", fecha)
    _renglones(cuerpo, "Devengados", DEVENGADOS, d.contenido["devengados"])
    _renglones(cuerpo, "Deducciones", DEDUCCIONES, d.contenido["deducciones"])
    _sub(cuerpo, "DevengadosTotal", _dos(d.devengado))
    _sub(cuerpo, "DeduccionesTotal", _dos(d.deducido))
    _sub(cuerpo, "ComprobanteTotal", _dos(d.devengado - d.deducido))
    return raiz
