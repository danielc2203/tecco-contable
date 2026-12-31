"""Cálculo de nómina y prestaciones. No lee ni escribe en la base de datos."""

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP
from decimal import Decimal as D

from app import legales
from app.dinero import pesos
from app.servicios import ErrorNegocio

CERO = D(0)


def peso(valor: D) -> D:
    return valor.quantize(D(1), ROUND_HALF_UP)


def centena(valor: D) -> D:
    """La planilla de seguridad social sube cada aporte al siguiente múltiplo de 100."""
    return (valor / 100).quantize(D(1), ROUND_CEILING) * 100


# Días que no se trabajan: nombre, parte del salario que se paga y cuenta de gasto.
AUSENCIAS = {
    "vacaciones": ("Vacaciones disfrutadas", D(1), "vacaciones_pagadas"),
    "incapacidad_comun": ("Incapacidad por enfermedad general", D(2) / 3, "incapacidades"),
    "incapacidad_laboral": ("Incapacidad por accidente laboral", D(1), "incapacidades"),
    "licencia_paternidad": ("Licencia de maternidad o paternidad", D(1), "incapacidades"),
    "licencia_remunerada": ("Licencia remunerada", D(1), "sueldos"),
    "licencia_no_remunerada": ("Licencia no remunerada", CERO, ""),
}
VALORES = {
    "comisiones": "Comisiones",
    "bonificacion_salarial": "Bonificación que es salario",
    "bonificacion": "Bonificación que no es salario",
    "otras_deducciones": "Otras deducciones autorizadas",
}


@dataclass(frozen=True)
class Persona:
    """Lo que se necesita saber del empleado el día de la liquidación."""

    salario: D
    inicio: date
    fin: date | None
    integral: bool = False
    riesgo: int = 1
    auxilio: bool = True
    pensionado: bool = False
    dependientes: bool = False
    vivienda: D = CERO
    prepagada: D = CERO


@dataclass
class Novedades:
    dias: dict[str, D] = field(default_factory=dict)
    horas: dict[str, D] = field(default_factory=dict)
    valores: dict[str, D] = field(default_factory=dict)


@dataclass
class Renglon:
    clave: str
    nombre: str
    valor: D
    cantidad: str = ""


@dataclass
class Resultado:
    devengos: list[Renglon] = field(default_factory=list)
    deducciones: list[Renglon] = field(default_factory=list)
    aportes: list[Renglon] = field(default_factory=list)
    provisiones: list[Renglon] = field(default_factory=list)
    # Lo que se paga en la planilla de seguridad social: trabajador más empleador.
    planilla: list[Renglon] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    datos: dict[str, str] = field(default_factory=dict)

    @property
    def devengado(self) -> D:
        return sum((r.valor for r in self.devengos), CERO)

    @property
    def deducido(self) -> D:
        return sum((r.valor for r in self.deducciones), CERO)

    @property
    def neto(self) -> D:
        return self.devengado - self.deducido

    @property
    def costo(self) -> D:
        return self.devengado + sum((r.valor for r in self.aportes + self.provisiones), CERO)

    def guardar(self) -> dict:
        return {
            k: [{**r, "valor": str(r["valor"])} for r in v] if k not in ("avisos", "datos") else v
            for k, v in asdict(self).items()
        }

    @classmethod
    def leer(cls, dato: dict) -> "Resultado":
        return cls(
            **{
                k: [Renglon(**{**r, "valor": D(r["valor"])}) for r in v]
                if k not in ("avisos", "datos")
                else v
                for k, v in dato.items()
            }
        )


def dias_360(desde: date, hasta: date) -> int:
    """Días entre dos fechas, ambas incluidas, con meses de 30 días."""
    if hasta < desde:
        return 0
    ultimo = 30 if (hasta + timedelta(days=1)).day == 1 else hasta.day
    return (
        (hasta.year - desde.year) * 360
        + (hasta.month - desde.month) * 30
        + ultimo
        - min(desde.day, 30)
        + 1
    )


def _retencion(pagos: D, no_gravados: D, persona: Persona | None, p: legales.Parametros) -> D:
    """Procedimiento 1. Los topes de cada beneficio están en UVT al mes."""
    base = max(pagos - no_gravados, CERO)
    beneficios = CERO
    if persona:
        if persona.dependientes:
            beneficios += min(pagos / 10, 32 * p.uvt)
        beneficios += min(persona.vivienda, 100 * p.uvt) + min(persona.prepagada, 16 * p.uvt)
    exento = min(max(base - beneficios, CERO) / 4, p.tope_exento * p.uvt)
    beneficios = min(beneficios + exento, base * 40 / 100, p.tope_beneficios * p.uvt)
    return peso(legales.retencion(base - beneficios, p))


def mensual(
    persona: Persona, desde: date, hasta: date, n: Novedades, *, exonerado: bool
) -> Resultado:
    p, r = legales.parametros(hasta), Resultado()
    contrato = dias_360(max(desde, persona.inicio), min(hasta, persona.fin or hasta))
    if contrato <= 0:
        raise ErrorNegocio("El contrato no estaba vigente en este periodo")
    contrato = min(contrato, 30)
    ausentes = sum(n.dias.values(), CERO)
    if any(v < 0 or v != v.to_integral() for v in n.dias.values()):
        raise ErrorNegocio("Los días van en números enteros")
    if ausentes > contrato:
        raise ErrorNegocio(f"Los días de ausencia pasan de los {contrato} del periodo")
    trabajados = contrato - ausentes
    if persona.integral and any(n.horas.values()):
        raise ErrorNegocio("El salario integral ya incluye las horas extras y los recargos")
    if n.horas.get("recargo_nocturno", CERO) > 300 or any(v > 200 for v in n.horas.values()):
        raise ErrorNegocio("Revisa las horas: son demasiadas para un mes")
    if persona.salario < p.minimo:
        raise ErrorNegocio(f"El salario está por debajo del mínimo de {p.ano}, {pesos(p.minimo)}")
    diario = persona.salario / 30

    def devenga(clave: str, nombre: str, valor: D, cantidad: str = "") -> D:
        valor = peso(valor)
        if valor:
            r.devengos.append(Renglon(clave, nombre, valor, cantidad))
        return valor

    sueldo = devenga("sueldos", "Sueldo", diario * trabajados, f"{trabajados} días")
    extras = CERO
    clases = legales.horas(hasta)
    por_hora = persona.salario / legales.horas_mes(hasta)
    for clave, cantidad in n.horas.items():
        nombre, veces = clases[clave]
        extras += devenga("extras", nombre, por_hora * veces * cantidad, f"{cantidad} horas")
    comisiones = devenga("comisiones", VALORES["comisiones"], n.valores.get("comisiones", CERO))
    salarial = n.valores.get("bonificacion_salarial", CERO)
    bono_salarial = devenga("bonificaciones", VALORES["bonificacion_salarial"], salarial)
    no_salarial = devenga(
        "bonificaciones", VALORES["bonificacion"], n.valores.get("bonificacion", CERO)
    )
    ausencias = {}
    for clave, dias in n.dias.items():
        nombre, parte, cuenta = AUSENCIAS[clave]
        valor = diario * parte
        if clave == "incapacidad_comun":
            # El auxilio no puede ser menor que el salario mínimo diario.
            valor = max(valor, min(p.minimo / 30, diario))
        if cuenta:
            ausencias[clave] = devenga(cuenta, nombre, valor * dias, f"{dias} días")
    del_trabajo = sueldo + extras + comisiones + bono_salarial
    salario_del_mes = del_trabajo + sum(ausencias.values(), CERO)

    auxilio = CERO
    if persona.auxilio and not persona.integral and salario_del_mes <= 2 * p.minimo:
        auxilio = devenga(
            "auxilio", "Auxilio de transporte", p.auxilio / 30 * trabajados, f"{trabajados} días"
        )

    # ---------- Seguridad social ----------
    exceso = max(no_salarial - (salario_del_mes + no_salarial) * 40 / 100, CERO)
    if exceso:
        r.avisos.append(
            f"Lo que no es salario pasa del 40 % del total: {pesos(peso(exceso))} suman a la base "
            "de aportes"
        )
    parte = D("0.7") if persona.integral else D(1)
    sin_sueldo = n.dias.get("licencia_no_remunerada", CERO)
    cotizados = contrato - sin_sueldo

    def acotar(valor: D, dias: D) -> D:
        minimo, maximo = p.minimo / 30 * dias, 25 * p.minimo / 30 * dias
        return peso(min(max(valor, minimo), maximo))

    ibc = acotar(salario_del_mes * parte + exceso, cotizados)
    ibc_riesgos = acotar(del_trabajo * parte + exceso, trabajados)
    incapacidades = sum(
        (v for k, v in ausencias.items() if k.startswith("inc") or k == "licencia_paternidad"), CERO
    )
    ibc_caja = peso((salario_del_mes - incapacidades) * parte + exceso)
    tarifa_salud = legales.salud_trabajador(ibc, p)
    salud = peso(ibc * tarifa_salud / 100)
    pension = fondo = CERO
    if not persona.pensionado:
        pension = peso(ibc * legales.PENSION_TRABAJADOR / 100)
        fondo = peso(ibc * legales.solidaridad(ibc, p.minimo) / 100)

    def deduce(clave: str, nombre: str, valor: D) -> None:
        if valor:
            r.deducciones.append(Renglon(clave, nombre, valor))

    deduce("salud", f"Salud, {_tasa(tarifa_salud)} %", salud)
    deduce("pension", "Pensión, 4 %", pension)
    deduce("pension", "Fondo de solidaridad pensional", fondo)

    exceso_ibc = CERO
    if not exonerado:
        base_salud = base_otros = None
        tarifas = (legales.SALUD_EMPLEADOR, legales.SENA, legales.ICBF)
    elif p.aporta_solo_exceso:
        exceso_ibc = max(ibc - p.exonerado_hasta * p.minimo, CERO)
        base_salud, base_otros = exceso_ibc, min(exceso_ibc, ibc_caja)
        tarifas = (legales.SALUD_EXCESO, legales.SENA_EXCESO, legales.ICBF_EXCESO)
    elif r.devengado < p.exonerado_hasta * p.minimo:
        base_salud, base_otros, tarifas = CERO, CERO, (CERO, CERO, CERO)
    else:
        base_salud = base_otros = None
        tarifas = (legales.SALUD_EMPLEADOR, legales.SENA, legales.ICBF)
    base_salud = ibc if base_salud is None else base_salud
    base_otros = ibc_caja if base_otros is None else base_otros

    def planilla(clave: str, nombre: str, total: D, del_trabajador: D = CERO) -> None:
        """Lo que sube la planilla al redondear lo asume la empresa."""
        if not total:
            return
        r.planilla.append(Renglon(clave, nombre, total))
        if total != del_trabajador:
            r.aportes.append(Renglon(clave, nombre, total - del_trabajador))

    planilla("salud", "Salud", centena(ibc * tarifa_salud / 100 + base_salud * tarifas[0] / 100),
             salud)  # fmt: skip
    if not persona.pensionado:
        total = centena(ibc * legales.PENSION / 100) + centena(fondo)
        planilla("pension", "Pensión y solidaridad", total, pension + fondo)
    planilla(
        "riesgos", "Riesgos laborales", centena(ibc_riesgos * legales.RIESGOS[persona.riesgo] / 100)
    )
    planilla("caja", "Caja de compensación", centena(ibc_caja * legales.CAJA / 100))
    planilla("sena", "SENA", centena(base_otros * tarifas[1] / 100))
    planilla("icbf", "ICBF", centena(base_otros * tarifas[2] / 100))

    # ---------- Retención en la fuente y otras deducciones ----------
    retenido = _retencion(r.devengado, salud + pension + fondo, persona, p)
    deduce("retencion", "Retención en la fuente", retenido)
    otras = peso(n.valores.get("otras_deducciones", CERO))
    deduce("otras_deducciones", VALORES["otras_deducciones"], otras)
    if r.neto < 0:
        raise ErrorNegocio("Las deducciones pasan de lo devengado")
    if otras and r.neto < p.minimo / 30 * contrato:
        r.avisos.append("Con las deducciones queda por debajo del salario mínimo: revísalo")

    # ---------- Prestaciones que se van acumulando ----------
    salario_base = del_trabajo + sum(
        (v for k, v in ausencias.items() if AUSENCIAS[k][1] and k != "licencia_no_remunerada"), CERO
    )
    if "incapacidad_comun" in ausencias:
        # Las prestaciones se acumulan sobre el salario, no sobre el auxilio de incapacidad.
        salario_base += peso(diario * n.dias["incapacidad_comun"]) - ausencias["incapacidad_comun"]
    base = salario_base + (peso(p.auxilio / 30 * (contrato - sin_sueldo)) if auxilio else CERO)

    def provisiona(clave: str, nombre: str, valor: D) -> None:
        if valor := peso(valor):
            r.provisiones.append(Renglon(clave, nombre, valor))

    if not persona.integral:
        provisiona("cesantias", "Cesantías", base / 12)
        provisiona("intereses", "Intereses sobre las cesantías", base / 100)
        provisiona("prima", "Prima de servicios", base / 12)
    provisiona("vacaciones", "Vacaciones", (salario_base - extras) / 24)

    if sin_sueldo:
        r.avisos.append(
            "En la licencia no remunerada la empresa sigue aportando a salud y pensión. Ese aporte "
            "no está en este cálculo"
        )
    if n.dias.get("incapacidad_comun", CERO) > 2:
        r.avisos.append("Desde el tercer día la incapacidad se le cobra a la EPS")
    if hasta >= date(2027, 4, 1):
        r.avisos.append(
            "La reforma pensional prevé reglas nuevas desde abril de 2027. Este cálculo usa las "
            "anteriores"
        )
    variable = extras + comisiones + bono_salarial
    r.datos = {
        "salario": str(persona.salario), "dias": str(contrato), "trabajados": str(trabajados),
        "sin_sueldo": str(sin_sueldo), "vacaciones": str(n.dias.get("vacaciones", CERO)),
        "ibc": str(ibc), "ibc_riesgos": str(ibc_riesgos), "ibc_caja": str(ibc_caja),
        "variable": str(variable), "variable_sin_extras": str(comisiones + bono_salarial),
        "auxilio": "si" if auxilio else "",
    }  # fmt: skip
    return r


def _tasa(valor: D) -> str:
    return f"{valor.normalize():f}".replace(".", ",")


@dataclass(frozen=True)
class Historia:
    """Promedios de lo ya liquidado en el periodo de la prestación."""

    salario: D
    # Extras, comisiones y bonificaciones salariales, en promedio al mes.
    variable: D = CERO
    variable_sin_extras: D = CERO
    sin_sueldo: int = 0


def _base_prestaciones(persona: Persona, h: Historia, p: legales.Parametros) -> D:
    base = h.salario + h.variable
    if persona.auxilio and base <= 2 * p.minimo:
        base += p.auxilio
    return base


def prima(persona: Persona, desde: date, hasta: date, h: Historia) -> Resultado:
    p, r = legales.parametros(hasta), Resultado()
    if persona.integral:
        raise ErrorNegocio("El salario integral ya incluye la prima")
    dias = dias_360(max(desde, persona.inicio), min(hasta, persona.fin or hasta))
    base = _base_prestaciones(persona, h, p)
    valor = peso(base * dias / 360)
    r.devengos.append(Renglon("prima", "Prima de servicios", valor, f"{dias} días"))
    if retenido := _retencion(valor, CERO, None, p):
        r.deducciones.append(Renglon("retencion", "Retención en la fuente", retenido))
    r.datos = {"dias": str(dias), "base": str(peso(base))}
    return r


def cesantias(persona: Persona, desde: date, hasta: date, h: Historia) -> Resultado:
    """Las cesantías van al fondo; al trabajador se le pagan los intereses."""
    p, r = legales.parametros(hasta), Resultado()
    if persona.integral:
        raise ErrorNegocio("El salario integral ya incluye las cesantías")
    dias = dias_360(max(desde, persona.inicio), min(hasta, persona.fin or hasta)) - h.sin_sueldo
    base = _base_prestaciones(persona, h, p)
    valor = peso(base * dias / 360)
    r.devengos.append(
        Renglon("intereses", "Intereses sobre las cesantías",
                peso(valor * dias * 12 / 100 / 360), f"{dias} días")
    )  # fmt: skip
    r.planilla.append(Renglon("cesantias", "Cesantías para el fondo", valor))
    r.datos = {"dias": str(dias), "base": str(peso(base))}
    return r


def dias_vacaciones(persona: Persona, hasta: date, sin_sueldo: int, tomados: D) -> D:
    dias = dias_360(persona.inicio, min(hasta, persona.fin or hasta)) - sin_sueldo
    return (D(dias) * 15 / 360).quantize(D("0.01")) - tomados


def final(
    persona: Persona, h_cesantias: Historia, h_prima: Historia, vacaciones: D,
    indemnizacion: D, otras_deducciones: D,
) -> Resultado:  # fmt: skip
    """Prestaciones pendientes al terminar el contrato. El sueldo va en la nómina del mes."""
    fin = persona.fin
    p, r = legales.parametros(fin), Resultado()
    if not persona.integral:
        inicio = date(fin.year, 1, 1)
        c = cesantias(persona, inicio, fin, h_cesantias)
        r.devengos.append(
            Renglon("cesantias", "Cesantías", c.planilla[0].valor, f"{c.datos['dias']} días")
        )
        r.devengos += c.devengos
        semestre = date(fin.year, 1 if fin.month <= 6 else 7, 1)
        q = prima(persona, semestre, fin, h_prima)
        r.devengos += q.devengos
        r.deducciones += q.deducciones
        r.datos = {"base_cesantias": c.datos["base"], "base_prima": q.datos["base"]}
    base = h_cesantias.salario + h_cesantias.variable_sin_extras
    if valor := peso(base / 30 * max(vacaciones, CERO)):
        cuantos = _tasa(vacaciones)
        r.devengos.append(Renglon("vacaciones", "Vacaciones pendientes", valor, f"{cuantos} días"))
    if vacaciones < 0:
        r.avisos.append(f"Disfrutó {_tasa(-vacaciones)} días de vacaciones más de los causados")
    if indemnizacion := peso(indemnizacion):
        r.devengos.append(Renglon("indemnizaciones", "Indemnización", indemnizacion))
        # Artículo 401-3: 20 % cuando el trabajador gana más de 204 UVT al mes.
        if base > 204 * p.uvt:
            exento = min(indemnizacion / 4, p.tope_exento * p.uvt)
            retenido = peso((indemnizacion - exento) * 20 / 100)
            r.deducciones.append(Renglon("retencion", "Retención sobre la indemnización", retenido))
    if otras := peso(otras_deducciones):
        r.deducciones.append(Renglon("otras_deducciones", VALORES["otras_deducciones"], otras))
    if r.neto < 0:
        raise ErrorNegocio("Las deducciones pasan de lo que se le debe")
    return r
