"""Valores en pesos. Siempre Decimal, nunca float."""

import re
from decimal import ROUND_HALF_UP, Decimal

CENTAVO = Decimal("0.01")
PESO = Decimal("1")
MAXIMO = Decimal("9999999999999.99")


def leer_valor(texto: str) -> Decimal:
    """Lee un valor escrito a la colombiana: 1.250.000 o 1.250.000,50.

    También acepta 1250000 y 1250000.50. Rechaza lo ambiguo en vez de adivinar.
    """
    limpio = re.sub(r"[\s$]", "", texto or "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d{1,2})?", limpio):
        limpio = limpio.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{1,2}", limpio):
        limpio = limpio.replace(",", ".")
    elif not re.fullmatch(r"\d+(\.\d{1,2})?", limpio):
        raise ValueError(f"«{texto}» no es un valor válido. Escríbelo así: 1.250.000")
    valor = Decimal(limpio).quantize(CENTAVO)
    if valor > MAXIMO:
        raise ValueError("El valor es demasiado grande")
    return valor


def leer_porcentaje(texto: str) -> Decimal:
    limpio = (texto or "").replace("%", "").replace(",", ".").strip()
    if not re.fullmatch(r"\d{1,3}(\.\d{1,4})?", limpio) or not 0 < Decimal(limpio) <= 100:
        raise ValueError(f"«{texto}» no es un porcentaje válido")
    return Decimal(limpio)


def calcular_retencion(base: Decimal, porcentaje: Decimal) -> Decimal:
    """Retención redondeada al peso."""
    return (base * porcentaje / 100).quantize(PESO, ROUND_HALF_UP).quantize(CENTAVO)


def pesos(valor: Decimal) -> str:
    signo = "-" if valor < 0 else ""
    entero, _, decimales = f"{abs(valor):,.2f}".partition(".")
    entero = entero.replace(",", ".")
    return f"{signo}${entero}" + (f",{decimales}" if decimales != "00" else "")


def porcentaje(valor: Decimal) -> str:
    return f"{valor.normalize():f}".replace(".", ",") + " %"
