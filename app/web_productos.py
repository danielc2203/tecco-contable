"""Ruta de productos y servicios: lo que se vende y lo que se compra, con su cuenta contable."""

from typing import Annotated

from fastapi import APIRouter, Form, Request

from app import plan, ubl
from app import servicios as s
from app.dinero import leer_valor
from app.models import Concepto, TipoConcepto
from app.web import CSRF, Ctx, _entero, pagina
from app.web_automatizacion import _intentar

router = APIRouter()
TIPOS = {"ingreso": "Lo que vendemos", "gasto": "Lo que compramos"}
IVA = {"19": "19\u00a0%", "5": "5\u00a0%", "0": "Exento", "": "Excluido o no causa"}


def _productos(request, ctx, error=None, editando=None, v=None):
    return pagina(
        request, "productos.html", ctx, estado=422 if error else 200, error=error, tipos=TIPOS,
        productos=ctx.db.scalars(
            ctx.listar(Concepto, Concepto.tipo != TipoConcepto.BANCO).order_by(
                Concepto.activo.desc(), Concepto.codigo, Concepto.nombre
            )
        ).all(),
        nombres={c.codigo: c.nombre for c in plan.listar(ctx)}, cuentas=plan.movimiento(ctx),
        unidades=ubl.UNIDADES, tarifas_iva=IVA, editando=editando, v=v or editando or {},
    )  # fmt: skip


@router.get("/productos")
def ver_productos(request: Request, ctx: Ctx, editar: int | None = None):
    editando = ctx.obtener(Concepto, editar) if editar else None
    if editando and editando.tipo == TipoConcepto.BANCO:
        raise s.NoExiste
    return _productos(request, ctx, editando=editando)


@router.post("/productos", dependencies=[CSRF])
def guardar_producto(
    request: Request,
    ctx: Ctx,
    id_: Annotated[str, Form(alias="id")] = "",
    tipo: Annotated[str, Form()] = "",
    codigo: Annotated[str, Form()] = "",
    nombre: Annotated[str, Form()] = "",
    cuenta: Annotated[str, Form()] = "",
    cuenta_devoluciones: Annotated[str, Form()] = "",
    unidad: Annotated[str, Form()] = "94",
    precio: Annotated[str, Form()] = "",
    tarifa_iva: Annotated[str, Form()] = "",
    activo: Annotated[bool, Form()] = False,
):
    ctx.exigir("parametrizar")
    editando = ctx.obtener(Concepto, _entero(id_, "Producto no válido")) if id_ else None

    def hacer():
        if not editando and tipo not in TIPOS:
            raise s.ErrorNegocio("Escoge si se vende o se compra")
        s.guardar_concepto(
            ctx, id_=editando.id if editando else None,
            tipo=editando.tipo if editando else TipoConcepto(tipo), nombre=nombre, cuenta=cuenta,
            activo=activo,
            producto=s.DatosProducto(
                codigo=codigo, unidad=unidad, tarifa_iva=tarifa_iva,
                precio=leer_valor(precio) if precio.strip() else s.Decimal(0),
                cuenta_devoluciones=cuenta_devoluciones,
            ),
        )  # fmt: skip

    def ver(request, ctx, error):
        v = dict(
            tipo=tipo, codigo=codigo, nombre=nombre, cuenta=cuenta, unidad=unidad, precio=precio,
            tarifa_iva=tarifa_iva, activo=activo, cuenta_devoluciones=cuenta_devoluciones,
        )  # fmt: skip
        return _productos(request, ctx, error, editando, v)

    return _intentar(request, ctx, hacer, "/productos", "Producto guardado", ver)
