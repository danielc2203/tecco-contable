"""Nómina electrónica: un documento por contrato y mes, su firma, su envío y sus ajustes.

Reúne todo lo aprobado en el mes: sueldo, prima, cesantías e intereses y liquidación final. Se
informa dentro de los diez primeros días del mes siguiente. El envío sigue las mismas llaves de la
factura: apagado mientras el servidor no lo permita.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload, undefer

from app import dian, emision, firma, legales, nomina, ubl, xml_nomina
from app import servicios as s
from app.cifrado import descifrar
from app.dinero import CENTAVO
from app.liquidacion import AUSENCIAS, CERO, VALORES, Resultado, dias_360, peso
from app.models import (
    DatosFiscales,
    Empleado,
    EstadoEmitido,
    EstadoNomina,
    Nomina,
    NominaElectronica,
    TipoNomina,
    TipoNominaElectronica,
    Volante,
)

Tipo = TipoNominaElectronica
PREFIJO = {Tipo.INDIVIDUAL: "NE", Tipo.REEMPLAZAR: "NA", Tipo.ELIMINAR: "NA"}
CONTRATO = {"fijo": "1", "indefinido": "2", "obra": "3"}
# Tabla 5.5.5 del anexo. El porcentaje es el que rige ese día, como aclaró la DIAN en el concepto
# 13840 de 2025.
HORAS = {
    "extra_diurna": "HED", "extra_nocturna": "HEN", "recargo_nocturno": "HRN",
    "extra_dominical": "HEDDF", "recargo_dominical": "HRDDF",
    "extra_dominical_nocturna": "HENDF", "recargo_dominical_nocturno": "HRNDF",
}  # fmt: skip
# Días de ausencia: elemento y, en las incapacidades, su tipo.
DIAS = {
    "vacaciones": ("Vacaciones/VacacionesComunes", ""),
    "incapacidad_comun": ("Incapacidades/Incapacidad", "1"),
    "incapacidad_laboral": ("Incapacidades/Incapacidad", "3"),
    "licencia_paternidad": ("Licencias/LicenciaMP", ""),
    "licencia_remunerada": ("Licencias/LicenciaR", ""),
}


# ---------- Contenido ----------


def _dinero(valor: D) -> str:
    return str(valor.quantize(CENTAVO))


def _numero(cantidad: str) -> D:
    """«7,5 días» o «7.5 horas»."""
    return D(cantidad.split()[0].replace(",", "."))


def _entero(cantidad: str) -> str:
    """El esquema solo recibe días completos."""
    return str(max(_numero(cantidad).quantize(D(1), ROUND_HALF_UP), D(1)))


def _trabajador(e: Empleado, fiscales: DatosFiscales) -> dict[str, str]:
    t = e.tercero
    if not (t.primer_nombre and t.primer_apellido):
        raise s.ErrorNegocio(
            f"Separa en Terceros los nombres y los apellidos de {t.nombre}: la DIAN los pide así"
        )
    numero = t.identificacion.partition("-")[0]
    if not numero.isdigit():
        raise s.ErrorNegocio(f"La DIAN solo recibe números en la identificación de {t.nombre}")
    return {
        "TipoTrabajador": "01", "SubTipoTrabajador": "01" if e.pensionado else "00",
        "AltoRiesgoPension": "false",
        "TipoDocumento": emision.CODIGO_IDENTIFICACION[t.tipo_identificacion],
        "NumeroDocumento": numero, "PrimerApellido": t.primer_apellido,
        "SegundoApellido": t.segundo_apellido, "PrimerNombre": t.primer_nombre,
        **({"OtrosNombres": t.otros_nombres} if t.otros_nombres else {}),
        "LugarTrabajoPais": "CO", "LugarTrabajoDepartamentoEstado": fiscales.municipio[:2],
        "LugarTrabajoMunicipioCiudad": fiscales.municipio,
        "LugarTrabajoDireccion": fiscales.direccion,
        "SalarioIntegral": "true" if e.integral else "false",
        "TipoContrato": CONTRATO[e.tipo_contrato], "Sueldo": _dinero(e.salario),
        "CodigoTrabajador": str(e.id),
    }  # fmt: skip


def _sumar(renglones: list, ruta: str, **valores: D) -> None:
    """Junta en un solo elemento lo que el esquema admite una sola vez."""
    atributos = next((x[1] for x in renglones if x[0] == ruta), None)
    if atributos is None:
        atributos = {}
        renglones.append([ruta, atributos, ""])
    for nombre, valor in valores.items():
        atributos[nombre] = _dinero(D(atributos.get(nombre, 0)) + valor)


def _sumar_texto(renglones: list, ruta: str, valor: D) -> None:
    for x in renglones:
        if x[0] == ruta:
            x[2] = _dinero(D(x[2]) + valor)
            return
    renglones.append([ruta, {}, _dinero(valor)])


def _devengar(renglones: list, v: Volante, r: Resultado) -> None:
    clases = {nombre: (k, veces) for k, (nombre, veces) in legales.horas(v.nomina.hasta).items()}
    ausencias = {nombre: k for k, (nombre, *_) in AUSENCIAS.items()}
    for x in r.devengos:
        if x.nombre in clases and x.clave == "extras":
            clave, veces = clases[x.nombre]
            porcentaje = (veces - 1 if clave.startswith("extra") else veces) * 100
            renglones.append([
                f"{HORAS[clave]}s/{HORAS[clave]}",
                {"Cantidad": f"{_numero(x.cantidad):f}", "Porcentaje": _dinero(porcentaje),
                 "Pago": _dinero(x.valor)}, "",
            ])  # fmt: skip
        elif x.nombre in ausencias:
            ruta, tipo = DIAS[ausencias[x.nombre]]
            atributos = {"Cantidad": _entero(x.cantidad), "Pago": _dinero(x.valor)}
            renglones.append([ruta, atributos | ({"Tipo": tipo} if tipo else {}), ""])
        elif x.clave == "sueldos":
            renglones[0][1].update(
                DiasTrabajados=_entero(x.cantidad), SueldoTrabajado=_dinero(x.valor)
            )
        elif x.clave == "auxilio":
            _sumar(renglones, "Transporte", AuxilioTransporte=x.valor)
        elif x.clave == "comisiones":
            renglones.append(["Comisiones/Comision", {}, _dinero(x.valor)])
        elif x.clave == "bonificaciones":
            salarial = x.nombre == VALORES["bonificacion_salarial"]
            campo = "BonificacionS" if salarial else "BonificacionNS"
            renglones.append(["Bonificaciones/Bonificacion", {campo: _dinero(x.valor)}, ""])
        elif x.clave == "prima":
            _sumar(renglones, "Primas", Pago=x.valor)
            [primas] = [y[1] for y in renglones if y[0] == "Primas"]
            primas["Cantidad"] = str(int(primas.get("Cantidad", 0)) + int(_entero(x.cantidad)))
        elif x.clave == "cesantias":
            _sumar(renglones, "Cesantias", Pago=x.valor, PagoIntereses=CERO)
        elif x.clave == "intereses":
            _sumar(renglones, "Cesantias", Pago=CERO, PagoIntereses=x.valor)
        elif x.clave == "vacaciones":
            renglones.append([
                "Vacaciones/VacacionesCompensadas",
                {"Cantidad": _entero(x.cantidad), "Pago": _dinero(x.valor)}, "",
            ])  # fmt: skip
        elif x.clave == "indemnizaciones":
            _sumar_texto(renglones, "Indemnizacion", x.valor)
        else:
            raise s.ErrorNegocio(f"«{x.nombre}» no tiene un campo en la nómina electrónica")
    if v.nomina.tipo == TipoNomina.CESANTIAS:
        _sumar(renglones, "Cesantias", Pago=r.planilla[0].valor, PagoIntereses=CERO)
    for x in renglones:
        if x[0] == "Cesantias":
            x[1]["Porcentaje"] = "12.00"
    if sin_sueldo := D(v.novedades.get("dias", {}).get("licencia_no_remunerada", 0)):
        renglones.append(["Licencias/LicenciaNR", {"Cantidad": str(int(sin_sueldo))}, ""])


def _deducir(renglones: list, e: Empleado, v: Volante, r: Resultado) -> None:
    for x in r.deducciones:
        if x.clave == "retencion":
            _sumar_texto(renglones, "RetencionFuente", x.valor)
        elif x.clave == "otras_deducciones":
            renglones.append(["OtrasDeducciones/OtraDeduccion", {}, _dinero(x.valor)])
        elif x.clave == "salud":
            p = legales.parametros(v.nomina.hasta)
            tarifa = legales.salud_trabajador(D(r.datos["ibc"]), p)
            renglones[0][1].update(Porcentaje=_dinero(tarifa), Deduccion=_dinero(x.valor))
        elif x.nombre.startswith("Pensión"):
            renglones[1][1].update(
                Porcentaje=_dinero(legales.PENSION_TRABAJADOR), Deduccion=_dinero(x.valor)
            )
        else:
            # Medio punto va a solidaridad y el resto a subsistencia.
            minimo = legales.parametros(v.nomina.hasta).minimo
            tarifa = legales.solidaridad(D(r.datos["ibc"]), minimo)
            solidaridad = peso(x.valor * D("0.5") / tarifa)
            renglones.append([
                "FondoSP",
                {"Porcentaje": "0.50", "DeduccionSP": _dinero(solidaridad),
                 "PorcentajeSub": _dinero(tarifa - D("0.5")),
                 "DeduccionSub": _dinero(x.valor - solidaridad)}, "",
            ])  # fmt: skip


def total(renglones: list) -> D:
    suma = CERO
    for _, atributos, texto in renglones:
        suma += D(texto or 0)
        suma += sum(
            (
                D(v)
                for k, v in atributos.items()
                if k.startswith(("Pago", "Deduccion", "Bonificacion", "Auxilio", "SueldoTrab"))
            ),
            CERO,
        )
    return suma


def contenido(
    ctx: s.Contexto, volantes: list[Volante], ano: int, mes: int, fiscales: DatosFiscales
) -> dict:
    """Lo que se informa de un contrato en el mes. Si dos veces da igual, nada cambió."""
    e = volantes[0].empleado
    desde, hasta = nomina.periodo(TipoNomina.MENSUAL, ano, mes)
    fin = e.fin if e.fin and e.fin <= hasta else None
    devengados = [["Basico", {"DiasTrabajados": "0", "SueldoTrabajado": "0.00"}, ""]]
    deducciones = [
        ["Salud", {"Porcentaje": "0.00", "Deduccion": "0.00"}, ""],
        ["FondoPension", {"Porcentaje": "0.00", "Deduccion": "0.00"}, ""],
    ]
    devengado = deducido = CERO
    fechas = set()
    for v in volantes:
        r = Resultado.leer(v.calculo)
        _devengar(devengados, v, r)
        _deducir(deducciones, e, v, r)
        devengado += r.devengado
        deducido += r.deducido
        if v.nomina.tipo == TipoNomina.CESANTIAS:
            devengado += r.planilla[0].valor
        pago = nomina.pagos_vigentes(ctx, v.nomina).get(v.caja_id)
        fechas.add(str(pago.fecha if pago else v.nomina.hasta))
    if (total(devengados), total(deducciones)) != (devengado, deducido):
        raise AssertionError(f"La nómina electrónica no cuadra: contrato {e.id}, {ano}-{mes}")
    return {
        "periodo": {
            "FechaIngreso": str(e.inicio), **({"FechaRetiro": str(fin)} if fin else {}),
            "FechaLiquidacionInicio": str(desde), "FechaLiquidacionFin": str(hasta),
            "TiempoLaborado": str(dias_360(e.inicio, fin or hasta)),
        },
        "trabajador": _trabajador(e, fiscales),
        # Contado, por transferencia.
        "pago": {"Forma": "1", "Metodo": "47"},
        "fechas": sorted(fechas), "devengados": devengados, "deducciones": deducciones,
        "devengado": _dinero(devengado), "deducido": _dinero(deducido),
    }  # fmt: skip


# ---------- El mes ----------


@dataclass
class Fila:
    empleado: Empleado
    contenido: dict | None = None
    falta: str = ""
    vigente: NominaElectronica | None = None
    historia: list[NominaElectronica] = field(default_factory=list)

    @property
    def situacion(self) -> str:
        """nueva, al_dia, cambio o sobra."""
        if self.vigente is None:
            return "nueva"
        if self.contenido is None:
            return "falta" if self.falta else "sobra"
        return "al_dia" if self.vigente.contenido == self.contenido else "cambio"

    @property
    def devengado(self) -> D:
        return D(self.contenido["devengado"]) if self.contenido else CERO

    @property
    def deducido(self) -> D:
        return D(self.contenido["deducido"]) if self.contenido else CERO


def limite(ano: int, mes: int) -> date:
    """Décimo día del mes siguiente."""
    return date(ano + mes // 12, mes % 12 + 1, 10)


def _ambiente(datos: DatosFiscales | None) -> str:
    return datos.nomina_ambiente if datos else ubl.PRUEBAS


def del_mes(ctx: s.Contexto, ano: int, mes: int) -> list[Fila]:
    ctx.exigir("ver_nomina")
    desde, hasta = nomina.periodo(TipoNomina.MENSUAL, ano, mes)
    datos = emision.fiscales(ctx)
    filas: dict[int, Fila] = {}
    grupos: dict[int, list[Volante]] = {}
    for v in ctx.db.scalars(
        select(Volante)
        .join(Nomina, Nomina.id == Volante.nomina_id)
        .where(
            Volante.empresa_id == ctx.empresa.id, Nomina.estado == EstadoNomina.APROBADA,
            Nomina.hasta.between(desde, hasta),
        )
        .options(
            selectinload(Volante.nomina).selectinload(Nomina.volantes),
            selectinload(Volante.empleado).selectinload(Empleado.tercero),
        )
        .order_by(Volante.id)
        .execution_options(populate_existing=True)
    ):  # fmt: skip
        grupos.setdefault(v.empleado_id, []).append(v)
    for id_, volantes in grupos.items():
        fila = filas[id_] = Fila(volantes[0].empleado)
        try:
            if datos is None or not datos.municipio:
                raise s.ErrorNegocio("Primero guarda los datos fiscales de la empresa")
            fila.contenido = contenido(ctx, volantes, ano, mes, datos)
        except s.ErrorNegocio as e:
            fila.falta = str(e)
    for x in ctx.db.scalars(
        ctx.listar(
            NominaElectronica, NominaElectronica.ano == ano, NominaElectronica.mes == mes,
            NominaElectronica.ambiente == _ambiente(datos),
        )
        .options(selectinload(NominaElectronica.empleado).selectinload(Empleado.tercero))
        .order_by(NominaElectronica.id)
    ):  # fmt: skip
        fila = filas.setdefault(x.empleado_id, Fila(x.empleado))
        fila.historia.append(x)
        # Cada documento nuevo deja sin efecto al anterior.
        fila.vigente = None if x.tipo == Tipo.ELIMINAR else x
    return sorted(filas.values(), key=lambda f: (f.empleado.tercero.nombre, f.empleado.id))


def pendientes(ctx: s.Contexto) -> list[str]:
    """Lo que falta para firmar nómina electrónica."""
    datos = emision.fiscales(ctx)
    if datos is None:
        return ["Datos fiscales de la empresa", "Software de nómina", "Certificado"]
    falta = []
    if not (datos.nomina_software_id and datos.nomina_pin):
        falta.append("Identificador y PIN del software de nómina")
    if not datos.titular:
        falta.append("Certificado para firmar")
    return falta


# ---------- Firmar ----------


def _bloquear_fiscales(ctx: s.Contexto) -> DatosFiscales:
    """Una sola persona firma a la vez: así el consecutivo no se repite."""
    datos = ctx.db.scalar(ctx.listar(DatosFiscales).with_for_update())
    if datos is None:
        raise s.ErrorNegocio("Primero guarda los datos fiscales de la empresa")
    return datos


def _firmar(ctx: s.Contexto, x: NominaElectronica, datos: DatosFiscales, dato: dict) -> None:
    if not (datos.nomina_software_id and datos.nomina_pin):
        raise s.ErrorNegocio("Falta el identificador y el PIN del software de nómina")
    certificado = emision.abrir_certificado(datos, x.ambiente)
    nit, digito = emision._separar(ctx.empresa.nit, "NIT")
    predecesor = None
    if x.predecesor_id:
        p = ctx.obtener(NominaElectronica, x.predecesor_id)
        predecesor = xml_nomina.Predecesor(
            p.numero, p.codigo, p.momento.astimezone(s.BOGOTA).date()
        )
    momento = datetime.now(s.BOGOTA).replace(microsecond=0)
    d = xml_nomina.Documento(
        tipo=x.tipo, prefijo=x.prefijo, consecutivo=x.consecutivo, momento=momento,
        ambiente=x.ambiente,
        empleador={
            "RazonSocial": ctx.empresa.nombre, "NIT": nit, "DV": digito, "Pais": "CO",
            "DepartamentoEstado": datos.municipio[:2], "MunicipioCiudad": datos.municipio,
            "Direccion": datos.direccion,
        },
        software_id=datos.nomina_software_id,
        pin=descifrar(emision.USO, datos.nomina_pin).decode(), contenido=dato,
        devengado=D(dato.get("devengado", 0)), deducido=D(dato.get("deducido", 0)),
        predecesor=predecesor, nota=x.nota,
    )  # fmt: skip
    x.codigo, x.momento = xml_nomina.cune(d), momento
    x.contenido, x.devengado, x.deducido = dato, d.devengado, d.deducido
    x.de_prueba = certificado.de_prueba
    x.xml = firma.firmar(xml_nomina.armar(d, x.codigo), certificado, momento)
    x.estado, x.seguimiento, x.respuesta = EstadoEmitido.FIRMADO, "", ""


def _crear(
    ctx: s.Contexto, datos: DatosFiscales, *, empleado_id: int, ano: int, mes: int, tipo: Tipo,
    dato: dict, predecesor: NominaElectronica | None = None, nota: str = "",
) -> NominaElectronica:  # fmt: skip
    prefijo = PREFIJO[tipo]
    ultimo = ctx.db.scalar(
        select(func.max(NominaElectronica.consecutivo)).where(
            NominaElectronica.empresa_id == ctx.empresa.id,
            NominaElectronica.ambiente == datos.nomina_ambiente,
            NominaElectronica.prefijo == prefijo,
        )
    )
    siguiente = (ultimo or 0) + 1
    x = NominaElectronica(
        empresa_id=ctx.empresa.id, empleado_id=empleado_id, ano=ano, mes=mes, tipo=tipo,
        ambiente=datos.nomina_ambiente, prefijo=prefijo, consecutivo=siguiente,
        numero=f"{prefijo}{siguiente}", predecesor_id=predecesor.id if predecesor else None,
        nota=nota, creado_por=ctx.usuario.id,
    )  # fmt: skip
    _firmar(ctx, x, datos, dato)
    ctx.db.add(x)
    ctx.db.flush()
    ctx.auditar(
        "emitir", "nomina electronica", x.id, tipo=tipo.value, numero=x.numero, ano=ano, mes=mes,
        codigo=x.codigo, ambiente=x.ambiente,
    )  # fmt: skip
    return x


def _se_firma_de_nuevo(x: NominaElectronica) -> bool:
    return x.estado in (EstadoEmitido.FIRMADO, EstadoEmitido.RECHAZADO)


def generar(ctx: s.Contexto, ano: int, mes: int) -> tuple[int, list[str]]:
    """Firma lo que falte del mes y actualiza lo que cambió y no se ha enviado.

    Devuelve cuántos firmó y lo que no pudo.
    """
    ctx.exigir("nomina")
    datos = _bloquear_fiscales(ctx)
    firmados, faltas = 0, []
    for f in del_mes(ctx, ano, mes):
        if f.falta:
            faltas.append(f.falta)
        elif f.situacion == "nueva":
            _crear(
                ctx, datos, empleado_id=f.empleado.id, ano=ano, mes=mes, tipo=Tipo.INDIVIDUAL,
                dato=f.contenido,
            )  # fmt: skip
            firmados += 1
        elif f.situacion == "cambio" and _se_firma_de_nuevo(f.vigente):
            _firmar(ctx, f.vigente, datos, f.contenido)
            ctx.auditar(
                "firmar_de_nuevo", "nomina electronica", f.vigente.id, numero=f.vigente.numero
            )
            firmados += 1
        elif f.situacion == "cambio":
            faltas.append(
                f"{f.empleado.tercero.nombre}: la nómina cambió después de enviarla. Haz la nota "
                "de ajuste"
            )
    ctx.db.commit()
    return firmados, faltas


def _fila(ctx: s.Contexto, x: NominaElectronica) -> Fila:
    return next(f for f in del_mes(ctx, x.ano, x.mes) if f.empleado.id == x.empleado_id)


def ajustar(ctx: s.Contexto, id_: int, *, eliminar: bool, motivo: str) -> NominaElectronica:
    """Nota de ajuste: reemplaza el documento por lo que hoy dice la nómina, o lo elimina."""
    ctx.exigir("nomina")
    datos = _bloquear_fiscales(ctx)
    x = ctx.obtener(NominaElectronica, id_, bloquear=True)
    if x.ambiente != datos.nomina_ambiente:
        raise s.ErrorNegocio("El documento es de otro ambiente")
    fila = _fila(ctx, x)
    if fila.vigente is None or fila.vigente.id != x.id:
        raise s.ErrorNegocio("Este documento ya tiene una nota de ajuste")
    if x.ambiente == ubl.PRODUCCION and x.estado != EstadoEmitido.ACEPTADO:
        raise s.ErrorNegocio("Solo se ajusta lo que la DIAN ya aceptó")
    if not eliminar:
        if fila.contenido is None:
            raise s.ErrorNegocio(fila.falta or "Ya no hay nómina de ese mes: elimina el documento")
        if fila.situacion == "al_dia":
            raise s.ErrorNegocio("La nómina no ha cambiado: no hay nada que ajustar")
    motivo = re.sub(r"[\x00-\x1f\x7f]+", " ", s._texto(motivo, "el motivo", 300))
    nota = _crear(
        ctx, datos, empleado_id=x.empleado_id, ano=x.ano, mes=x.mes,
        tipo=Tipo.ELIMINAR if eliminar else Tipo.REEMPLAZAR,
        dato={} if eliminar else fila.contenido, predecesor=x, nota=motivo,
    )  # fmt: skip
    ctx.db.commit()
    return nota


def refirmar(ctx: s.Contexto, id_: int) -> NominaElectronica:
    """Firma de nuevo, con el mismo número y la fecha de hoy, lo rechazado o sin enviar."""
    ctx.exigir("nomina")
    datos = _bloquear_fiscales(ctx)
    x = ctx.obtener(NominaElectronica, id_, bloquear=True)
    if not _se_firma_de_nuevo(x):
        raise s.ErrorNegocio("Consulta primero qué respondió la DIAN sobre este documento")
    if x.ambiente != datos.nomina_ambiente:
        raise s.ErrorNegocio("El documento es de otro ambiente")
    fila = _fila(ctx, x)
    if fila.historia[-1].id != x.id:
        raise s.ErrorNegocio("Este documento ya tiene una nota de ajuste")
    if x.tipo != Tipo.ELIMINAR and fila.contenido is None:
        raise s.ErrorNegocio(fila.falta or "Ya no hay nómina aprobada de ese mes")
    _firmar(ctx, x, datos, {} if x.tipo == Tipo.ELIMINAR else fila.contenido)
    ctx.auditar("firmar_de_nuevo", "nomina electronica", x.id, numero=x.numero)
    ctx.db.commit()
    return x


# ---------- DIAN ----------


def nombre_archivo(ctx: s.Contexto, x: NominaElectronica) -> str:
    nit = ctx.empresa.nit.split("-")[0]
    clase = "nie" if x.tipo == Tipo.INDIVIDUAL else "niae"
    return f"{clase}{nit:0>10}{x.momento.astimezone(s.BOGOTA):%y}{x.id:08x}"


def _cargar(ctx: s.Contexto, id_: int) -> NominaElectronica:
    ctx.exigir("nomina")
    x = ctx.db.scalar(
        ctx.listar(NominaElectronica, NominaElectronica.id == id_)
        .options(undefer(NominaElectronica.xml))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if x is None:
        raise s.NoExiste
    if razon := emision.puede_enviar(x):
        raise s.ErrorNegocio(razon)
    return x


def enviar(ctx: s.Contexto, id_: int, transporte=None) -> NominaElectronica:
    x = _cargar(ctx, id_)
    if x.estado != EstadoEmitido.FIRMADO:
        raise s.ErrorNegocio("Este documento ya se envió. Consulta su estado")
    if x.momento.astimezone(s.BOGOTA).date() != s.hoy():
        raise s.ErrorNegocio("Se firmó otro día. Fírmalo de nuevo antes de enviarlo")
    if x.predecesor_id and x.ambiente == ubl.PRODUCCION:
        anterior = ctx.obtener(NominaElectronica, x.predecesor_id)
        if anterior.estado != EstadoEmitido.ACEPTADO:
            raise s.ErrorNegocio(f"Primero la DIAN debe aceptar {anterior.numero}")
    datos = emision._fiscales(ctx)
    servicio = dian.Servicio(emision.abrir_certificado(datos, x.ambiente), x.ambiente, transporte)
    # Queda marcado antes de llamar: si algo se corta, se consulta en vez de repetir el envío.
    x.estado = EstadoEmitido.ENVIADO
    ctx.auditar("enviar", "nomina electronica", x.id, numero=x.numero, ambiente=x.ambiente)
    nombre, xml = nombre_archivo(ctx, x), x.xml
    set_pruebas = datos.nomina_set_pruebas if x.ambiente == ubl.PRUEBAS else ""
    ctx.db.commit()
    try:
        respuesta = servicio.enviar(nombre, xml, set_pruebas, nomina=True)
    except dian.SinRespuesta as error:
        respuesta = dian.Respuesta(None, str(error))
    return _anotar(ctx, id_, respuesta)


def consultar(ctx: s.Contexto, id_: int, transporte=None) -> NominaElectronica:
    x = _cargar(ctx, id_)
    if x.estado != EstadoEmitido.ENVIADO:
        raise s.ErrorNegocio("Este documento no está esperando respuesta")
    certificado = emision.abrir_certificado(emision._fiscales(ctx), x.ambiente)
    codigo, seguimiento, ambiente = x.codigo, x.seguimiento, x.ambiente
    ctx.db.commit()
    try:
        respuesta = dian.Servicio(certificado, ambiente, transporte).consultar(codigo, seguimiento)
    except dian.SinRespuesta as error:
        respuesta = dian.Respuesta(None, str(error))
    return _anotar(ctx, id_, respuesta)


def _anotar(ctx: s.Contexto, id_: int, r: dian.Respuesta) -> NominaElectronica:
    x = ctx.obtener(NominaElectronica, id_, bloquear=True)
    if x.estado == EstadoEmitido.ENVIADO:
        x.respuesta = r.texto.replace("\x00", "")[:5000]
        x.seguimiento = r.seguimiento or x.seguimiento
        if r.valido is not None:
            x.estado = EstadoEmitido.ACEPTADO if r.valido else EstadoEmitido.RECHAZADO
        ctx.auditar(
            "respuesta_dian", "nomina electronica", x.id, numero=x.numero, estado=x.estado.value
        )
    ctx.db.commit()
    return x


def destrabar(ctx: s.Contexto, id_: int) -> None:
    """Permite reenviar algo que la DIAN no encuentra después de un corte."""
    ctx.exigir("administrar")
    x = ctx.obtener(NominaElectronica, id_, bloquear=True)
    if x.estado != EstadoEmitido.ENVIADO:
        raise s.ErrorNegocio("Este documento no está esperando respuesta")
    x.estado = EstadoEmitido.FIRMADO
    ctx.auditar("permitir_reenvio", "nomina electronica", x.id, numero=x.numero)
    ctx.db.commit()


def archivo(ctx: s.Contexto, id_: int) -> tuple[str, bytes]:
    ctx.exigir("ver_nomina")
    x = ctx.db.scalar(
        ctx.listar(NominaElectronica, NominaElectronica.id == id_).options(
            undefer(NominaElectronica.xml)
        )
    )
    if x is None:
        raise s.NoExiste
    return nombre_archivo(ctx, x), x.xml
