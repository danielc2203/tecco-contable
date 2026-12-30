"""Rutas de los borradores de declaraciones y de la información exógena."""

from decimal import Decimal as D
from decimal import InvalidOperation

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app import exogena, impuestos, legales
from app import servicios as s
from app.contabilidad import MESES
from app.dinero import leer_valor
from app.web import Ctx, _entero, pagina

router = APIRouter()
EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _periodo(ano: str, numero: str, meses: int) -> tuple[int, int]:
    """Sin escoger, el último periodo que ya terminó."""
    if ano or numero:
        return _entero(ano, "Escribe el año"), _entero(numero, "Escoge el periodo")
    dia = s.hoy()
    actual = (dia.month - 1) // meses + 1
    return (dia.year, actual - 1) if actual > 1 else (dia.year - 1, 12 // meses)


def _meses(texto: str, validas: tuple[int, ...]) -> int:
    meses = _entero(texto, "Escoge cada cuánto se declara")
    if meses not in validas:
        raise s.ErrorNegocio("Escoge cada cuánto se declara")
    return meses


def _nombres(meses: int) -> list[str]:
    if meses == 12:
        return ["Todo el año"]
    if meses == 1:
        return [m.capitalize() for m in MESES]
    return [f"{MESES[i].capitalize()} a {MESES[i + meses - 1]}" for i in range(0, 12, meses)]


def _tarifa(texto: str, maximo: int) -> D:
    try:
        valor = D((texto or "0").strip().replace(",", "."))
    except InvalidOperation:
        valor = D(-1)
    if not valor.is_finite() or not 0 <= valor <= maximo:
        raise s.ErrorNegocio(f"La tarifa va de 0 a {maximo}. Escríbela así: 9,66")
    return valor


def _valor(texto: str) -> D:
    try:
        return leer_valor(texto) if texto.strip() else D(0)
    except ValueError as e:
        raise s.ErrorNegocio(str(e)) from e


def _responder(request, ctx, cual: str, x, excel: str, ano: int, numero: int, meses: int, **datos):
    if excel:
        contenido = impuestos.excel(x)
        ctx.auditar("exportar", "declaracion", ctx.empresa.id, cual=cual, desde=x.desde,
                    hasta=x.hasta)  # fmt: skip
        ctx.db.commit()
        return _descarga(contenido, f"{cual}-{x.desde}-a-{x.hasta}")
    return pagina(
        request, "impuestos.html", ctx, x=x, cual=cual, ano=ano, numero=numero, meses=meses,
        periodos=_nombres(meses), frecuencias=impuestos.FRECUENCIAS, **datos,
    )  # fmt: skip


def _descarga(contenido: bytes, nombre: str) -> Response:
    return Response(
        contenido, media_type=EXCEL,
        headers={"Content-Disposition": f'attachment; filename="{nombre}.xlsx"'},
    )  # fmt: skip


@router.get("/impuestos")
def ver_iva(
    request: Request, ctx: Ctx, ano: str = "", numero: str = "", meses: str = "4",
    anterior: str = "", excel: str = "",
):  # fmt: skip
    ctx.exigir("libros")
    cada = _meses(meses, (2, 4, 12))
    a, n = _periodo(ano, numero, cada)
    n = min(n, 12 // cada)
    x = impuestos.iva(ctx, *impuestos.periodo(a, n, cada), saldo_anterior=_valor(anterior))
    return _responder(request, ctx, "iva", x, excel, a, n, cada, anterior=anterior)


@router.get("/impuestos/retencion")
def ver_retencion(
    request: Request, ctx: Ctx, ano: str = "", numero: str = "", tarifa: str = "", excel: str = ""
):
    ctx.exigir("libros")
    a, n = _periodo(ano, numero, 1)
    x = impuestos.retencion(ctx, a, n, autorretencion=_tarifa(tarifa, 100))
    return _responder(request, ctx, "retencion", x, excel, a, n, 1, tarifa=tarifa)


@router.get("/impuestos/ica")
def ver_ica(
    request: Request, ctx: Ctx, ano: str = "", numero: str = "", meses: str = "2",
    tarifa: str = "", fuera: str = "", tableros: str = "", excel: str = "",
):  # fmt: skip
    ctx.exigir("libros")
    cada = _meses(meses, (2, 12))
    a, n = _periodo(ano, numero, cada)
    n = min(n, 12 // cada)
    x = impuestos.ica(
        ctx, *impuestos.periodo(a, n, cada), tarifa=_tarifa(tarifa, 100), fuera=_valor(fuera),
        avisos_tableros=bool(tableros),
    )  # fmt: skip
    return _responder(
        request, ctx, "ica", x, excel, a, n, cada, tarifa=tarifa, fuera=fuera, tableros=tableros
    )


@router.get("/impuestos/exogena")
def ver_exogena(request: Request, ctx: Ctx, ano: str = "", excel: str = ""):
    ctx.exigir("libros")
    a = _entero(ano, "Escribe el año") if ano else max(s.hoy().year - 1, min(legales.ANOS))
    if a not in legales.ANOS:
        raise s.ErrorNegocio(
            f"Hay valores de UVT para {', '.join(map(str, legales.ANOS))}, no para {a}"
        )
    if excel:
        contenido = exogena.excel(ctx, a)
        ctx.auditar("exportar", "exogena", ctx.empresa.id, ano=a)
        ctx.db.commit()
        return _descarga(contenido, f"exogena-{a}")
    return pagina(
        request, "exogena.html", ctx, x=exogena.armar(ctx, a), ano=a, anos=sorted(legales.ANOS),
        uvt=legales.ANOS[a].uvt,
    )  # fmt: skip
