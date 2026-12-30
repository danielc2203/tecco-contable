"""Rutas de la nómina electrónica del mes: firma, notas de ajuste, envío y archivos."""

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response

from app import emision, ubl
from app import nomina_electronica as ne
from app import servicios as s
from app.contabilidad import MESES
from app.models import NominaElectronica
from app.web import CSRF, Ctx, _entero, ir, pagina
from app.web_automatizacion import _intentar

router = APIRouter()


def _periodo(ano: str, mes: str) -> tuple[int, int]:
    """Sin escoger, el mes que se informa ahora: el anterior hasta el día 10."""
    dia = s.hoy()
    if ano and mes:
        a, m = _entero(ano, "Escribe el año"), _entero(mes, "Escoge el mes")
        if not (2000 <= a <= 2100 and 1 <= m <= 12):
            raise s.ErrorNegocio("Revisa el año y el mes")
        return a, m
    if dia.day > 10:
        return dia.year, dia.month
    return (dia.year, dia.month - 1) if dia.month > 1 else (dia.year - 1, 12)


def _mes(request, ctx, ano: int, mes: int, error=None):
    filas = ne.del_mes(ctx, ano, mes)
    return pagina(
        request, "nomina_electronica.html", ctx, estado=422 if error else 200, error=error,
        ano=ano, mes=mes, titulo=f"{MESES[mes - 1]} de {ano}", meses=MESES, filas=filas,
        limite=ne.limite(ano, mes), faltan=ne.pendientes(ctx), datos=emision.fiscales(ctx),
        no_envia={f.vigente.id: emision.puede_enviar(f.vigente) for f in filas if f.vigente},
    )  # fmt: skip


@router.get("/nomina-electronica")
def ver_mes(request: Request, ctx: Ctx, ano: str = "", mes: str = ""):
    ctx.exigir("ver_nomina")
    return _mes(request, ctx, *_periodo(ano, mes))


@router.post("/nomina-electronica", dependencies=[CSRF])
def generar(
    request: Request, ctx: Ctx, ano: Annotated[str, Form()] = "", mes: Annotated[str, Form()] = ""
):
    ctx.exigir("nomina")
    a, m = _periodo(ano, mes)
    try:
        firmados, faltas = ne.generar(ctx, a, m)
    except s.ErrorNegocio as e:
        ctx.db.rollback()
        return _mes(request, ctx, a, m, str(e))
    if faltas:
        return _mes(request, ctx, a, m, " ".join(f"{x.rstrip('.')}." for x in faltas))
    aviso = f"Documentos firmados: {firmados}" if firmados else "Todo estaba al día"
    return ir(request, f"/nomina-electronica?ano={a}&mes={m}", aviso)


@router.post("/nomina-electronica/software", dependencies=[CSRF])
def guardar_software(
    request: Request,
    ctx: Ctx,
    software_id: Annotated[str, Form()] = "",
    pin: Annotated[str, Form()] = "",
    set_pruebas: Annotated[str, Form()] = "",
    ambiente: Annotated[str, Form()] = "",
):
    ctx.exigir("administrar")
    return _intentar(
        request, ctx,
        lambda: emision.guardar_software(
            ctx, software_id=software_id, pin=pin, set_pruebas=set_pruebas, ambiente=ambiente,
            nomina=True,
        ),
        "/nomina-electronica", "Software de nómina guardado",
        lambda r, c, error: _mes(r, c, *_periodo("", ""), error),
    )  # fmt: skip


@router.post("/nomina-electronica/preparar", dependencies=[CSRF])
def preparar(request: Request, ctx: Ctx):
    ctx.exigir("administrar")
    return _intentar(
        request, ctx, lambda: emision.preparar_pruebas(ctx), "/nomina-electronica",
        "Listo para ensayar con un certificado de prueba",
        lambda r, c, error: _mes(r, c, *_periodo("", ""), error),
    )  # fmt: skip


def _accion(request, ctx, id_, hacer, aviso):
    ctx.exigir("ver_nomina")
    x = ctx.obtener(NominaElectronica, id_)
    ano, mes = x.ano, x.mes
    return _intentar(
        request, ctx, hacer, f"/nomina-electronica?ano={ano}&mes={mes}", aviso,
        lambda r, c, error: _mes(r, c, ano, mes, error),
    )  # fmt: skip


@router.post("/nomina-electronica/{id_}/ajustar", dependencies=[CSRF])
def ajustar(
    request: Request, ctx: Ctx, id_: int, que: Annotated[str, Form()] = "",
    motivo: Annotated[str, Form()] = "",
):  # fmt: skip
    ctx.exigir("nomina")

    def hacer():
        if que not in ("reemplazar", "eliminar"):
            raise s.ErrorNegocio("Escoge si la nota reemplaza o elimina")
        ne.ajustar(ctx, id_, eliminar=que == "eliminar", motivo=motivo)

    return _accion(request, ctx, id_, hacer, "Nota de ajuste firmada")


@router.post("/nomina-electronica/{id_}/firmar", dependencies=[CSRF])
def firmar(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    return _accion(request, ctx, id_, lambda: ne.refirmar(ctx, id_), "Firmado de nuevo")


@router.post("/nomina-electronica/{id_}/enviar", dependencies=[CSRF])
def enviar(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    return _accion(
        request, ctx, id_, lambda: f"Respuesta de la DIAN: {ne.enviar(ctx, id_).estado.value}", ""
    )


@router.post("/nomina-electronica/{id_}/consultar", dependencies=[CSRF])
def consultar(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    return _accion(
        request, ctx, id_,
        lambda: f"Respuesta de la DIAN: {ne.consultar(ctx, id_).estado.value}", "",
    )  # fmt: skip


@router.post("/nomina-electronica/{id_}/destrabar", dependencies=[CSRF])
def destrabar(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("administrar")
    return _accion(request, ctx, id_, lambda: ne.destrabar(ctx, id_), "Ya se puede enviar de nuevo")


@router.get("/nomina-electronica/{id_}/xml")
def descargar(ctx: Ctx, id_: int):
    nombre, xml = ne.archivo(ctx, id_)
    return Response(
        xml, media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{nombre}.xml"'},
    )  # fmt: skip


@router.get("/nomina-electronica/{id_}")
def ver_documento(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("ver_nomina")
    x = ctx.obtener(NominaElectronica, id_)
    return pagina(
        request, "nomina_electronica_documento.html", ctx, x=x,
        periodo=f"{MESES[x.mes - 1]} de {x.ano}",
        consulta=ubl.enlace_consulta(x.codigo, x.ambiente),
        grupos=[
            (titulo, [_renglon(*r) for r in x.contenido.get(clave, ())])
            for titulo, clave in (("Devengado", "devengados"), ("Deducido", "deducciones"))
        ],
    )  # fmt: skip


ELEMENTOS = {
    "Basico": "Sueldo", "Transporte": "Auxilio de transporte", "HED": "Horas extras diurnas",
    "HEN": "Horas extras nocturnas", "HRN": "Recargo nocturno",
    "HEDDF": "Extras diurnas en domingo o festivo", "HRDDF": "Recargo de domingo o festivo",
    "HENDF": "Extras nocturnas en domingo o festivo",
    "HRNDF": "Recargo nocturno en domingo o festivo",
    "VacacionesComunes": "Vacaciones disfrutadas", "VacacionesCompensadas": "Vacaciones en dinero",
    "Primas": "Prima de servicios", "Cesantias": "Cesantías e intereses",
    "Incapacidad": "Incapacidad", "LicenciaMP": "Licencia de maternidad o paternidad",
    "LicenciaR": "Licencia remunerada", "LicenciaNR": "Licencia no remunerada",
    "Bonificacion": "Bonificación", "Comision": "Comisiones", "Indemnizacion": "Indemnización",
    "Salud": "Salud", "FondoPension": "Pensión", "FondoSP": "Solidaridad y subsistencia",
    "OtraDeduccion": "Otras deducciones", "RetencionFuente": "Retención en la fuente",
}  # fmt: skip


def _renglon(ruta: str, atributos: dict, texto: str) -> tuple[str, str, s.Decimal]:
    detalle = []
    if cantidad := atributos.get("Cantidad") or atributos.get("DiasTrabajados"):
        horas = ruta.startswith("H")
        detalle.append(f"{cantidad} {'horas' if horas else 'días'}".replace(".", ","))
    if porcentaje := atributos.get("Porcentaje"):
        numero = f"{s.Decimal(porcentaje).normalize():f}".replace(".", ",")
        detalle.append(f"{numero} %")
    return (
        ELEMENTOS[ruta.rpartition("/")[2]], ", ".join(detalle), ne.total([[ruta, atributos, texto]])
    )  # fmt: skip
