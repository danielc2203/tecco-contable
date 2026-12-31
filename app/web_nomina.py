"""Rutas de nómina: contratos de trabajo, liquidaciones, novedades, pagos y desprendibles."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response

from app import banco, legales, nomina
from app import servicios as s
from app.dinero import leer_valor
from app.liquidacion import AUSENCIAS, VALORES
from app.models import Empleado, Nomina, TipoNomina, Volante
from app.web import CSRF, Ctx, _entero, _fecha, ir, pagina
from app.web_automatizacion import _intentar, _terceros

router = APIRouter()
EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _inicio(request, ctx, error=None):
    ctx.exigir("ver_nomina")
    dia = s.hoy()
    lista = nomina.empleados(ctx)
    return pagina(
        request, "nomina.html", ctx, estado=422 if error else 200, error=error,
        lista=nomina.resumir(ctx)[:60], empleados=lista, contratos=nomina.CONTRATOS,
        vacaciones={e.id: nomina.vacaciones_pendientes(ctx, e, dia) for e in lista},
        tipos={"mensual": "Nómina del mes", "prima": "Prima de servicios",
               "cesantias": "Cesantías e intereses del año"},
        ano=dia.year, mes=dia.month, legales=legales.ANOS.values(),
    )  # fmt: skip


@router.get("/nomina")
def ver_nominas(request: Request, ctx: Ctx):
    return _inicio(request, ctx)


@router.post("/nomina", dependencies=[CSRF])
def crear_nomina(
    request: Request,
    ctx: Ctx,
    tipo: Annotated[str, Form()] = "",
    ano: Annotated[str, Form()] = "",
    mes: Annotated[str, Form()] = "",
):
    ctx.exigir("nomina")
    try:
        if tipo not in list(TipoNomina):
            raise s.ErrorNegocio("Escoge qué vas a liquidar")
        n = nomina.crear(
            ctx, TipoNomina(tipo), _entero(ano, "Escribe el año"), _entero(mes, "Escoge el mes")
        )
    except (s.ErrorNegocio, ValueError) as e:
        ctx.db.rollback()
        return _inicio(request, ctx, str(e))
    return ir(request, f"/nomina/{n.id}", "Borrador listo. Revisa las novedades de cada persona")


@router.post("/nomina/exoneracion", dependencies=[CSRF])
def definir_exoneracion(request: Request, ctx: Ctx, exonerada: Annotated[bool, Form()] = False):
    return _intentar(
        request, ctx, lambda: nomina.definir_exoneracion(ctx, exonerada), "/nomina",
        "Guardado. Rige para lo que se calcule desde ahora", _inicio,
    )  # fmt: skip


# ---------- Contratos ----------


def _empleado(request, ctx, error=None, editando=None, v=None):
    ctx.exigir("nomina")
    return pagina(
        request, "empleado.html", ctx, estado=422 if error else 200, error=error,
        editando=editando, v=v or {"riesgo": "1", "auxilio": True}, contratos=nomina.CONTRATOS,
        riesgos=legales.RIESGOS,
        terceros=[t for t in _terceros(ctx) if t.tipo_identificacion != "NIT"],
    )  # fmt: skip


@router.get("/nomina/empleados")
def ver_empleado(request: Request, ctx: Ctx, editar: int | None = None):
    ctx.exigir("nomina")
    e = ctx.obtener(Empleado, editar) if editar else None
    v = e and {
        "tercero_id": str(e.tercero_id), "cargo": e.cargo, "tipo_contrato": e.tipo_contrato,
        "inicio": e.inicio, "fin": e.fin or "", "salario": s.pesos(e.salario).lstrip("$"),
        "integral": e.integral, "riesgo": str(e.riesgo), "auxilio": e.auxilio,
        "pensionado": e.pensionado, "dependientes": e.dependientes,
        "vivienda": s.pesos(e.vivienda).lstrip("$"),
        "prepagada": s.pesos(e.prepagada).lstrip("$"),
        "eps": e.eps, "fondo_pension": e.fondo_pension, "fondo_cesantias": e.fondo_cesantias,
    }  # fmt: skip
    return _empleado(request, ctx, editando=e, v=v)


@router.post("/nomina/empleados", dependencies=[CSRF])
def guardar_empleado(
    request: Request,
    ctx: Ctx,
    id_: Annotated[str, Form(alias="id")] = "",
    tercero_id: Annotated[str, Form()] = "",
    cargo: Annotated[str, Form()] = "",
    tipo_contrato: Annotated[str, Form()] = "",
    inicio: Annotated[str, Form()] = "",
    fin: Annotated[str, Form()] = "",
    salario: Annotated[str, Form()] = "",
    integral: Annotated[bool, Form()] = False,
    riesgo: Annotated[str, Form()] = "",
    auxilio: Annotated[bool, Form()] = False,
    pensionado: Annotated[bool, Form()] = False,
    dependientes: Annotated[bool, Form()] = False,
    vivienda: Annotated[str, Form()] = "",
    prepagada: Annotated[str, Form()] = "",
    eps: Annotated[str, Form()] = "",
    fondo_pension: Annotated[str, Form()] = "",
    fondo_cesantias: Annotated[str, Form()] = "",
):
    ctx.exigir("nomina")
    editando = ctx.obtener(Empleado, _entero(id_, "Contrato no válido")) if id_ else None

    def hacer():
        nomina.guardar_empleado(
            ctx, id_=editando.id if editando else None,
            tercero_id=editando.tercero_id if editando
            else _entero(tercero_id, "Escoge a la persona"),
            cargo=cargo, tipo_contrato=tipo_contrato,
            inicio=_fecha(inicio, "la fecha de inicio"),
            fin=_fecha(fin, "la fecha final") if fin else None,
            salario=leer_valor(salario), integral=integral,
            riesgo=_entero(riesgo, "Escoge la clase de riesgo"), auxilio=auxilio,
            pensionado=pensionado, dependientes=dependientes,
            vivienda=leer_valor(vivienda or "0"), prepagada=leer_valor(prepagada or "0"),
            eps=eps, fondo_pension=fondo_pension, fondo_cesantias=fondo_cesantias,
        )  # fmt: skip

    def ver(request, ctx, error):
        v = dict(
            tercero_id=tercero_id, cargo=cargo, tipo_contrato=tipo_contrato, inicio=inicio,
            fin=fin, salario=salario, integral=integral, riesgo=riesgo, auxilio=auxilio,
            pensionado=pensionado, dependientes=dependientes, vivienda=vivienda,
            prepagada=prepagada, eps=eps, fondo_pension=fondo_pension,
            fondo_cesantias=fondo_cesantias,
        )  # fmt: skip
        return _empleado(request, ctx, error, editando, v)

    return _intentar(request, ctx, hacer, "/nomina", "Contrato guardado", ver)


@router.post("/nomina/empleados/{id_}/liquidar", dependencies=[CSRF])
def liquidar_contrato(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    ctx.obtener(Empleado, id_)
    try:
        n = nomina.crear_final(ctx, id_)
    except s.ErrorNegocio as e:
        ctx.db.rollback()
        return _inicio(request, ctx, str(e))
    return ir(request, f"/nomina/{n.id}", "Borrador de la liquidación final listo")


# ---------- Volantes ----------


def _volante(request, ctx, id_, error=None, escrito=None):
    v = ctx.obtener(Volante, id_)
    [x] = nomina.resumir(ctx, Nomina.id == v.nomina_id)
    final = v.nomina.tipo == TipoNomina.FINAL
    return pagina(
        request, "volante.html", ctx, estado=422 if error else 200, error=error, x=x, v=v,
        r=x.resultados[v.id], edita=v.nomina.estado.value == "borrador"
        and v.nomina.tipo in (TipoNomina.MENSUAL, TipoNomina.FINAL),
        dias={} if final else AUSENCIAS, horas={} if final else legales.horas(v.nomina.hasta),
        valores={"indemnizacion": "Indemnización",
                 "otras_deducciones": VALORES["otras_deducciones"]} if final else VALORES,
        escrito=escrito or {
            f"{grupo}_{k}": (
                s.pesos(s.Decimal(n)).lstrip("$") if grupo == "valores"
                else f"{s.Decimal(n).normalize():f}".replace(".", ",")
            )
            for grupo, claves in v.novedades.items() for k, n in claves.items()
        },
    )  # fmt: skip


@router.get("/nomina/volantes/{id_}")
def ver_volante(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("ver_nomina")
    return _volante(request, ctx, id_)


def _cantidad(texto: str) -> s.Decimal:
    valor = leer_valor(texto or "0")
    if valor > 300:
        raise s.ErrorNegocio(f"«{texto}» es demasiado para un mes")
    return valor


@router.post("/nomina/volantes/{id_}", dependencies=[CSRF])
async def guardar_novedades(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    v = ctx.obtener(Volante, id_)
    crudo = {k: str(x)[:30] for k, x in (await request.form()).items() if k != "csrf"}

    def hacer():
        nomina.guardar_novedades(
            ctx, v.id,
            {
                grupo: {
                    k.removeprefix(f"{grupo}_"): leer(x)
                    for k, x in crudo.items() if k.startswith(f"{grupo}_")
                }
                for grupo, leer in (
                    ("dias", _cantidad), ("horas", _cantidad),
                    ("valores", lambda x: leer_valor(x or "0")),
                )
            },
        )  # fmt: skip

    return _intentar(
        request, ctx, hacer, f"/nomina/volantes/{v.id}", "Novedades guardadas",
        lambda r, c, error: _volante(r, c, id_, error, crudo),
    )  # fmt: skip


@router.post("/nomina/volantes/{id_}/quitar", dependencies=[CSRF])
def quitar_volante(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    v = ctx.obtener(Volante, id_)
    return _intentar(
        request, ctx, lambda: nomina.quitar_volante(ctx, id_) and None, f"/nomina/{v.nomina_id}",
        "Empleado retirado de esta nómina", lambda r, c, error: _volante(r, c, id_, error),
    )  # fmt: skip


@router.get("/nomina/volantes/{id_}/pdf")
def descargar_desprendible(ctx: Ctx, id_: int):
    return Response(
        nomina.desprendible(ctx, id_),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="desprendible-{id_}.pdf"'},
    )


# ---------- Una nómina ----------


def _detalle(request, ctx, id_, error=None):
    ctx.exigir("ver_nomina")
    ctx.obtener(Nomina, id_)
    [x] = nomina.resumir(ctx, Nomina.id == id_)
    return pagina(
        request, "nomina_detalle.html", ctx, estado=422 if error else 200, error=error, x=x,
        n=x.nomina, planilla=nomina.planilla(x.nomina),
        nombres={q.clave: q.nombre for r in x.resultados.values() for q in r.planilla},
        bancos=[b.banco for b in banco.saldos(ctx) if b.banco.activo],
    )  # fmt: skip


@router.get("/nomina/{id_}")
def ver_nomina(request: Request, ctx: Ctx, id_: int):
    return _detalle(request, ctx, id_)


def _accion(request, ctx, id_, hacer, aviso, volver=""):
    ctx.obtener(Nomina, id_)
    return _intentar(
        request, ctx, hacer, volver or f"/nomina/{id_}", aviso,
        lambda r, c, error: _detalle(r, c, id_, error),
    )  # fmt: skip


@router.post("/nomina/{id_}/recalcular", dependencies=[CSRF])
def recalcular(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    return _accion(
        request, ctx, id_, lambda: nomina.recalcular(ctx, id_), "Nómina recalculada"
    )  # fmt: skip


@router.post("/nomina/{id_}/borrar", dependencies=[CSRF])
def borrar(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("nomina")
    return _accion(
        request, ctx, id_, lambda: nomina.borrar(ctx, id_), "Borrador eliminado", "/nomina"
    )


@router.post("/nomina/{id_}/aprobar", dependencies=[CSRF])
def aprobar(request: Request, ctx: Ctx, id_: int):
    ctx.exigir("aprobar")
    return _accion(
        request, ctx, id_, lambda: nomina.aprobar(ctx, id_) and None,
        "Nómina aprobada y contabilizada",
    )  # fmt: skip


@router.post("/nomina/{id_}/anular", dependencies=[CSRF])
def anular(request: Request, ctx: Ctx, id_: int, motivo: Annotated[str, Form()] = ""):
    ctx.exigir("administrar")
    return _accion(
        request, ctx, id_, lambda: nomina.anular(ctx, id_, motivo), "Nómina anulada"
    )  # fmt: skip


def _pago(banco_id: str, fecha: str, referencia: str) -> dict:
    dia: date = _fecha(fecha, "la fecha del pago")
    return dict(
        banco_id=_entero(banco_id, "Escoge la cuenta de banco"), fecha=dia, referencia=referencia
    )


@router.post("/nomina/{id_}/pagar", dependencies=[CSRF])
def pagar(
    request: Request,
    ctx: Ctx,
    id_: int,
    banco_id: Annotated[str, Form()] = "",
    fecha: Annotated[str, Form()] = "",
    referencia: Annotated[str, Form()] = "",
):
    ctx.exigir("ver_nomina")
    ctx.exigir("pagar")
    return _accion(
        request, ctx, id_,
        lambda: nomina.pagar(ctx, id_, **_pago(banco_id, fecha, referencia)) and None,
        "Pago registrado, una salida por empleado",
    )  # fmt: skip


@router.post("/nomina/{id_}/planilla", dependencies=[CSRF])
def pagar_planilla(
    request: Request,
    ctx: Ctx,
    id_: int,
    banco_id: Annotated[str, Form()] = "",
    fecha: Annotated[str, Form()] = "",
    referencia: Annotated[str, Form()] = "",
):
    ctx.exigir("ver_nomina")
    ctx.exigir("pagar")
    return _accion(
        request, ctx, id_,
        lambda: nomina.pagar_planilla(ctx, id_, **_pago(banco_id, fecha, referencia)),
        "Pago registrado",
    )  # fmt: skip


@router.get("/nomina/{id_}/excel")
def descargar_excel(ctx: Ctx, id_: int):
    ctx.exigir("ver_nomina")
    return Response(
        nomina.excel(ctx, id_), media_type=EXCEL,
        headers={"Content-Disposition": f'attachment; filename="nomina-{id_}.xlsx"'},
    )  # fmt: skip


@router.get("/nomina/{id_}/pila")
def descargar_pila(ctx: Ctx, id_: int):
    ctx.exigir("ver_nomina")
    return Response(
        nomina.pila(ctx, id_), media_type=EXCEL,
        headers={"Content-Disposition": f'attachment; filename="pila-{id_}.xlsx"'},
    )  # fmt: skip
