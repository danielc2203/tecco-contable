"""Plan de cuentas de cada empresa. Se arma desde un Excel o cuenta por cuenta."""

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select

from app import servicios as s
from app.banco import _simple, leer_excel
from app.models import Concepto, Cuenta, CuentaDeSistema, Empresa, Partida, TarifaRetencion

NIVELES = (1, 2, 4, 6, 8, 10)
MAXIMO_CUENTAS = 5000
BASICO = Path(__file__).parent / "datos" / "plan_basico.csv"


def padre(codigo: str) -> str:
    """El código del nivel anterior. Vacío en las clases."""
    return codigo[: NIVELES[NIVELES.index(len(codigo)) - 1]] if len(codigo) > 1 else ""


def _codigo(texto: object) -> str:
    codigo = str(texto if texto is not None else "").strip()
    if not re.fullmatch(r"[1-9][0-9]*", codigo) or len(codigo) not in NIVELES:
        raise s.ErrorNegocio(
            f"El código «{codigo[:20]}» no es válido: lleva 1, 2, 4, 6, 8 o 10 números"
        )
    return codigo


def listar(ctx: s.Contexto) -> list[Cuenta]:
    return list(ctx.db.scalars(ctx.listar(Cuenta).order_by(Cuenta.codigo.collate("C"))))


def _grupos(codigos) -> set[str]:
    return {padre(c) for c in codigos}


def movimiento(ctx: s.Contexto) -> list[Cuenta]:
    """Las que se pueden usar: activas y sin otras debajo."""
    todas = listar(ctx)
    grupos = _grupos(c.codigo for c in todas)
    return [c for c in todas if c.activa and c.codigo not in grupos]


@dataclass
class Nodo:
    cuenta: Cuenta
    hijos: list["Nodo"] = field(default_factory=list)


def arbol(cuentas: list[Cuenta]) -> list[Nodo]:
    nodos = {c.codigo: Nodo(c) for c in cuentas}
    raices = []
    for codigo, nodo in nodos.items():
        (nodos[padre(codigo)].hijos if padre(codigo) in nodos else raices).append(nodo)
    return raices


def buscar(cuentas: list[Cuenta], q: str) -> list[Cuenta]:
    texto = _simple(q)
    return [c for c in cuentas if c.codigo.startswith(texto) or texto in _simple(c.nombre)][:200]


def _bloquear(ctx: s.Contexto) -> None:
    """Dos personas a la vez no deben dejar cuentas repetidas ni un grupo en uso."""
    ctx.exigir("parametrizar")
    ctx.db.scalar(select(Empresa.id).where(Empresa.id == ctx.empresa.id).with_for_update())


def _en_uso(ctx: s.Contexto) -> dict[str, str]:
    usos = {t.cuenta: t.nombre for t in ctx.db.scalars(ctx.listar(TarifaRetencion)) if not t.hasta}
    usos |= {c.cuenta: c.nombre for c in ctx.db.scalars(ctx.listar(Concepto, Concepto.activo))}
    usos |= {c.cuenta: "Contabilidad, Ajustes" for c in ctx.db.scalars(ctx.listar(CuentaDeSistema))}
    usos.pop("", None)
    return usos


def _crear(ctx: s.Contexto, nuevas: list[tuple[str, str, bool]]) -> None:
    existentes = {c.codigo for c in listar(ctx)}
    todas = existentes | {codigo for codigo, _, _ in nuevas}
    for codigo, _, _ in nuevas:
        if len(codigo) > 1 and padre(codigo) not in todas:
            raise s.ErrorNegocio(f"Falta la cuenta {padre(codigo)}, de la que depende {codigo}")
    usos = _en_uso(ctx)
    # Solo importa lo que esta carga convierte en grupo, no lo que ya lo era.
    for codigo in sorted((_grupos(c for c, _, _ in nuevas) - _grupos(existentes)) & usos.keys()):
        raise s.ErrorNegocio(
            f"«{usos[codigo]}» usa la cuenta {codigo}. Cámbiale la cuenta antes de dividirla"
        )
    nuevos_grupos = _grupos(c for c, _, _ in nuevas) - _grupos(existentes)
    con_saldo = ctx.db.scalar(
        select(Partida.cuenta)
        .where(Partida.empresa_id == ctx.empresa.id, Partida.cuenta.in_(nuevos_grupos))
        .limit(1)
    )
    if con_saldo:
        raise s.ErrorNegocio(f"La cuenta {con_saldo} ya tiene movimientos y no se puede dividir")
    ctx.db.add_all(
        Cuenta(empresa_id=ctx.empresa.id, codigo=codigo, nombre=nombre, activa=activa)
        for codigo, nombre, activa in nuevas
    )
    ctx.db.flush()


def agregar(ctx: s.Contexto, codigo: str, nombre: str) -> None:
    _bloquear(ctx)
    codigo = _codigo(codigo)
    nombre = s._texto(nombre, "el nombre", 160)
    if ctx.db.scalar(ctx.listar(Cuenta, Cuenta.codigo == codigo)):
        raise s.ErrorNegocio(f"La cuenta {codigo} ya existe")
    _crear(ctx, [(codigo, nombre, True)])
    ctx.auditar("crear", "cuenta", codigo, nombre=f"{codigo} {nombre}")
    ctx.db.commit()


def editar(ctx: s.Contexto, id_: int, nombre: str, activa: bool) -> None:
    _bloquear(ctx)
    cuenta = ctx.obtener(Cuenta, id_)
    if not activa and (uso := _en_uso(ctx).get(cuenta.codigo)):
        raise s.ErrorNegocio(f"«{uso}» usa esta cuenta. Cámbiale la cuenta antes de desactivarla")
    cuenta.nombre, cuenta.activa = s._texto(nombre, "el nombre", 160), activa
    ctx.auditar(
        "editar", "cuenta", cuenta.codigo, nombre=f"{cuenta.codigo} {cuenta.nombre}", activa=activa
    )
    ctx.db.commit()


def importar(ctx: s.Contexto, contenido: bytes, *, es_modelo: bool = False) -> str:
    """Agrega las cuentas que falten. No cambia ni borra las que ya existen.

    Lee el Excel que exporta Siigo o cualquiera con las columnas Código y Nombre.
    """
    _bloquear(ctx)
    if not contenido.startswith(b"PK\x03\x04"):
        raise s.ErrorNegocio("El plan de cuentas debe ser un Excel (.xlsx)")
    filas = leer_excel(contenido, MAXIMO_CUENTAS + 50)
    columnas, inicio = {}, 0
    for i, fila in enumerate(filas[:20]):
        titulos = [_simple(c) for c in fila]
        if "codigo" in titulos and "nombre" in titulos:
            columnas = {t: n for n, t in enumerate(titulos) if t in ("codigo", "nombre", "activo")}
            inicio = i + 1
            break
    if not columnas:
        raise s.ErrorNegocio("No encontré las columnas Código y Nombre")
    propio = ctx.empresa.nit.split("-")[0]
    for fila in filas[: inicio - 1]:
        for dato in fila:
            nit = re.fullmatch(r"(\d{9})(-?\d)?", re.sub(r"[.\s]", "", str(dato or "")))
            if nit and nit[1] != propio and not es_modelo:
                raise s.ErrorNegocio(
                    "El Excel es de otra empresa y puede traer sus bancos y terceros. "
                    "Revísalo y marca la casilla para usarlo como modelo"
                )
    existentes = {c.codigo for c in listar(ctx)}
    leidas: dict[str, tuple[str, str, bool]] = {}
    for numero, fila in enumerate(filas[inicio:], inicio + 1):
        dato = {k: fila[n] if n < len(fila) else None for k, n in columnas.items()}
        if not str(dato["nombre"] or "").strip():
            continue  # Renglones en blanco y el pie con la fecha del informe.
        try:
            codigo = _codigo(dato["codigo"])
            nombre = re.sub(r"[\x00-\x1f\s]+", " ", str(dato["nombre"])).strip()
            nombre = s._texto(nombre, "el nombre", 160)
        except s.ErrorNegocio as e:
            raise s.ErrorNegocio(f"Renglón {numero}: {e}") from e
        if codigo in leidas:
            raise s.ErrorNegocio(f"Renglón {numero}: la cuenta {codigo} está repetida")
        leidas[codigo] = (codigo, nombre, _simple(dato.get("activo")) != "no")
    if not leidas:
        raise s.ErrorNegocio("El Excel no trae cuentas")
    if len(leidas) > MAXIMO_CUENTAS:
        raise s.ErrorNegocio(f"El Excel trae más de {MAXIMO_CUENTAS} cuentas")
    nuevas = [c for codigo, c in leidas.items() if codigo not in existentes]
    _crear(ctx, nuevas)
    ctx.auditar("importar", "cuenta", "", nuevas=len(nuevas), existentes=len(leidas) - len(nuevas))
    ctx.db.commit()
    return f"Cuentas agregadas: {len(nuevas)}. Ya estaban: {len(leidas) - len(nuevas)}"


def cargar_basico(ctx: s.Contexto) -> str:
    """Agrega las cuentas más comunes de una empresa de servicios, sin tocar las que existan."""
    _bloquear(ctx)
    existentes = {c.codigo for c in listar(ctx)}
    with BASICO.open(encoding="utf-8", newline="") as archivo:
        nuevas = [(c, n, True) for c, n in csv.reader(archivo) if c not in existentes]
    _crear(ctx, nuevas)
    ctx.auditar("importar", "cuenta", "", nuevas=len(nuevas), origen="plan básico")
    ctx.db.commit()
    return f"Cuentas agregadas: {len(nuevas)}. Ajústalas antes de contabilizar"
