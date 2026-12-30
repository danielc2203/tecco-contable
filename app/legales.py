"""Valores y reglas de nómina en Colombia, por fecha.

Se tomaron de publicaciones tributarias y laborales que coinciden entre sí. El contador debe
confirmarlos con el texto oficial antes de pagar una nómina real.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal as D

from app.servicios import ErrorNegocio

# Límite superior del rango, porcentaje y UVT que se suman.
Tabla = tuple[tuple[int, int, int], ...]


@dataclass(frozen=True)
class Parametros:
    ano: int
    minimo: D
    auxilio: D
    uvt: D
    # Artículo 383 del Estatuto Tributario: desde cuántas UVT, tarifa y UVT que se suman.
    retencion: Tabla
    # Topes de la retención, en UVT al mes.
    tope_exento: D
    tope_beneficios: D
    # Salud a cargo del trabajador: desde cuántos salarios mínimos rige cada tarifa.
    salud: tuple[tuple[int, D], ...]
    # Desde 2027 el empleador exonerado aporta sobre lo que pase de este número de mínimos.
    exonerado_hasta: int
    aporta_solo_exceso: bool
    fuentes: tuple[tuple[str, str], ...]


ANOS = {
    2026: Parametros(
        2026, D(1750905), D(249095), D(52374),
        ((95, 19, 0), (150, 28, 10), (360, 33, 69), (640, 35, 162), (945, 37, 268),
         (2300, 39, 770)),
        D(790) / 12, D(1340) / 12, ((0, D(4)),), 10, False,
        (("UVT 2026, Resolución DIAN 000238 de 2025",
          "https://normograma.dian.gov.co/dian/compilacion/docs/resolucion_dian_0238_2025.htm"),),
    ),
    2027: Parametros(
        2027, D(1927746), D(294254), D(55673),
        ((65, 9, 0), (95, 19, 3), (150, 28, 13), (360, 33, 72), (640, 35, 164), (945, 37, 271),
         (2300, 39, 772)),
        D("52.5"), D(1180) / 12,
        ((0, D(4)), (3, D("4.5")), (4, D("5.5")), (10, D(6)), (20, D("6.5"))), 3, True,
        (("Salario mínimo y auxilio 2027",
          "https://siemprealdia.co/colombia/impuestos/salario-minimo-2027/"),
         ("Aportes a salud 2027",
          "https://siemprealdia.co/colombia/impuestos/aportes-a-salud-2027-reforma-tributaria/"),
         ("UVT 2027", "https://siemprealdia.co/colombia/impuestos/uvt-2027/"),
         ("Retención sobre salarios 2027",
          "https://actualicese.com/retencion-fuente-rentas-trabajo-ley-rescate-economico/")),
    ),
}  # fmt: skip

RIESGOS = {1: D("0.522"), 2: D("1.044"), 3: D("2.436"), 4: D("4.350"), 5: D("6.960")}
PENSION, PENSION_TRABAJADOR, CAJA = D(16), D(4), D(4)
SALUD_EMPLEADOR, SENA, ICBF = D("8.5"), D(2), D(3)
# Tarifas del empleador exonerado sobre el exceso, desde 2027.
SALUD_EXCESO, SENA_EXCESO, ICBF_EXCESO = D(15), D(3), D(5)


def parametros(dia: date) -> Parametros:
    if dia.year not in ANOS:
        raise ErrorNegocio(f"No están cargados el salario mínimo ni la UVT de {dia.year}")
    return ANOS[dia.year]


def horas_mes(dia: date) -> int:
    """Horas que divide el salario mensual: 42 horas a la semana desde el 15 de julio de 2026."""
    return 210 if dia >= date(2026, 7, 15) else 220


def dominical(dia: date) -> D:
    if dia >= date(2027, 7, 1):
        return D("1.00")
    return D("0.90") if dia >= date(2026, 7, 1) else D("0.80")


def horas(dia: date) -> dict[str, tuple[str, D]]:
    """Cada clase de hora, con cuántas veces se paga la hora ordinaria."""
    d = dominical(dia)
    return {
        "extra_diurna": ("Hora extra diurna", D("1.25")),
        "extra_nocturna": ("Hora extra nocturna", D("1.75")),
        "extra_dominical": ("Hora extra diurna en domingo o festivo", D("1.25") + d),
        "extra_dominical_nocturna": ("Hora extra nocturna en domingo o festivo", D("1.75") + d),
        "recargo_nocturno": ("Recargo nocturno", D("0.35")),
        "recargo_dominical": ("Recargo de domingo o festivo", d),
        "recargo_dominical_nocturno": ("Recargo nocturno en domingo o festivo", D("0.35") + d),
    }


def solidaridad(ibc: D, minimo: D) -> D:
    """Porcentaje del fondo de solidaridad pensional según los salarios mínimos cotizados."""
    veces = ibc / minimo
    if veces < 4:
        return D(0)
    for hasta, tarifa in ((16, "1"), (17, "1.2"), (18, "1.4"), (19, "1.6"), (20, "1.8")):
        if veces < hasta or (hasta == 20 and veces == 20):
            return D(tarifa)
    return D(2)


def salud_trabajador(ibc: D, p: Parametros) -> D:
    tarifa = p.salud[0][1]
    for desde, valor in p.salud:
        if ibc > desde * p.minimo:
            tarifa = valor
    return tarifa


def retencion(base: D, p: Parametros) -> D:
    """Retención del artículo 383 sobre una base mensual ya depurada."""
    en_uvt, valor = base / p.uvt, D(0)
    for desde, tarifa, mas in p.retencion:
        if en_uvt > desde:
            valor = ((en_uvt - desde) * tarifa / 100 + mas) * p.uvt
    return valor
