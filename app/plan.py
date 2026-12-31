"""Plan de cuentas de cada empresa. Se arma desde un Excel o cuenta por cuenta."""

import csv
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from sqlalchemy import select, update

from app import servicios as s
from app.banco import _simple, leer_excel
from app.exportar import _hoja
from app.models import (
    Concepto,
    Cuenta,
    CuentaDeSistema,
    Empresa,
    Partida,
    Retencion,
    TarifaRetencion,
)

NOMBRES = {
    1: "Clase", 2: "Grupo", 4: "Cuenta", 6: "Subcuenta", 8: "Auxiliar", 10: "Subauxiliar",
}  # fmt: skip
NIVELES = tuple(NOMBRES)
# Solo reciben movimientos los auxiliares, como en Siigo.
AUXILIAR = 8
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


def transaccionales(codigos) -> set[str]:
    """Los auxiliares que no tienen otra cuenta debajo."""
    codigos = set(codigos)
    return {c for c in codigos - _grupos(codigos) if len(c) >= AUXILIAR}


def movimiento(ctx: s.Contexto) -> list[Cuenta]:
    """Las que se pueden usar: auxiliares activos y sin otras cuentas debajo."""
    todas = listar(ctx)
    usables = transaccionales(c.codigo for c in todas)
    return [c for c in todas if c.activa and c.codigo in usables]


def sin_auxiliar(cuentas: list[Cuenta]) -> list[Cuenta]:
    """Subcuentas activas que todavía no se pueden usar porque no tienen auxiliar."""
    grupos = _grupos(c.codigo for c in cuentas)
    return [c for c in cuentas if len(c.codigo) == 6 and c.activa and c.codigo not in grupos]


@dataclass
class Nodo:
    cuenta: Cuenta
    hijos: list["Nodo"] = field(default_factory=list)

    @property
    def transaccional(self) -> bool:
        return not self.hijos and len(self.cuenta.codigo) >= AUXILIAR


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
    usos = {}
    for t in ctx.db.scalars(ctx.listar(TarifaRetencion, TarifaRetencion.hasta.is_(None))):
        usos |= {t.cuenta: t.nombre, t.cuenta_a_favor: t.nombre}
    for c in ctx.db.scalars(ctx.listar(Concepto, Concepto.activo)):
        usos |= {c.cuenta: c.nombre, c.cuenta_devoluciones: c.nombre}
    usos |= {c.cuenta: "Contabilidad, Ajustes" for c in ctx.db.scalars(ctx.listar(CuentaDeSistema))}
    usos.pop("", None)
    return usos


def _mover_usos(ctx: s.Contexto, de: str, a: str) -> None:
    """Lo que usaba una cuenta que ahora agrupa otras pasa a su auxiliar."""
    for modelo, campo in (
        (Concepto, "cuenta"), (Concepto, "cuenta_devoluciones"), (CuentaDeSistema, "cuenta"),
        (TarifaRetencion, "cuenta"), (TarifaRetencion, "cuenta_a_favor"),
        (Retencion, "cuenta"), (Retencion, "cuenta_a_favor"),
    ):  # fmt: skip
        ctx.db.execute(
            update(modelo)
            .where(modelo.empresa_id == ctx.empresa.id, getattr(modelo, campo) == de)
            .values({campo: a})
        )
    ctx.auditar("mover", "cuenta", de, a=a)


def _crear(ctx: s.Contexto, nuevas: list[tuple[str, str, bool]]) -> str:
    """Agrega las cuentas y devuelve qué se cambió de cuenta, si algo cambió."""
    existentes = {c.codigo for c in listar(ctx)}
    todas = existentes | {codigo for codigo, _, _ in nuevas}
    for codigo, _, _ in nuevas:
        if len(codigo) > 1 and padre(codigo) not in todas:
            raise s.ErrorNegocio(f"Falta la cuenta {padre(codigo)}, de la que depende {codigo}")
    # Solo importa lo que esta carga convierte en grupo, no lo que ya lo era.
    nuevos_grupos = _grupos(c for c, _, _ in nuevas) - _grupos(existentes)
    con_saldo = ctx.db.scalar(
        select(Partida.cuenta)
        .where(Partida.empresa_id == ctx.empresa.id, Partida.cuenta.in_(nuevos_grupos))
        .order_by(Partida.cuenta)
        .limit(1)
    )
    if con_saldo:
        raise s.ErrorNegocio(
            f"La cuenta {con_saldo} ya tiene movimientos y no se puede dividir. Crea la nueva al "
            f"lado, dentro de {padre(con_saldo)}"
        )
    usos, movidas = _en_uso(ctx), []
    finales = transaccionales(todas)
    for codigo in sorted(nuevos_grupos & usos.keys()):
        debajo = sorted(
            c for c, _, activa in nuevas
            if activa and c in finales and c.startswith(codigo) and c != codigo
        )  # fmt: skip
        if len(debajo) > 1:
            raise s.ErrorNegocio(
                f"«{usos[codigo]}» usa la cuenta {codigo}, que ahora tendría varias debajo. "
                f"Agrega primero solo la {debajo[0]} o cámbiale la cuenta"
            )
        if debajo:
            movidas.append((codigo, debajo[0]))
    ctx.db.add_all(
        Cuenta(empresa_id=ctx.empresa.id, codigo=codigo, nombre=nombre, activa=activa)
        for codigo, nombre, activa in nuevas
    )
    ctx.db.flush()
    for de, a in movidas:
        _mover_usos(ctx, de, a)
    return "".join(f". «{usos[de]}» ahora usa la {a}" for de, a in movidas)


def agregar(ctx: s.Contexto, codigo: str, nombre: str) -> str:
    _bloquear(ctx)
    codigo = _codigo(codigo)
    nombre = s._texto(nombre, "el nombre", 160)
    if ctx.db.scalar(ctx.listar(Cuenta, Cuenta.codigo == codigo)):
        raise s.ErrorNegocio(f"La cuenta {codigo} ya existe")
    movidas = _crear(ctx, [(codigo, nombre, True)])
    ctx.auditar("crear", "cuenta", codigo, nombre=f"{codigo} {nombre}")
    ctx.db.commit()
    s.contabilizar(ctx)
    return f"{NOMBRES[len(codigo)]} {codigo} creada{movidas}"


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
        # El balance de prueba de Siigo los llama «Código cuenta contable».
        titulos = [_simple(c).removesuffix(" cuenta contable") for c in fila]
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
    movidas = _crear(ctx, nuevas)
    ctx.auditar("importar", "cuenta", "", nuevas=len(nuevas), existentes=len(leidas) - len(nuevas))
    ctx.db.commit()
    s.contabilizar(ctx)
    aviso = f"Cuentas agregadas: {len(nuevas)}. Ya estaban: {len(leidas) - len(nuevas)}{movidas}"
    if faltan := len(sin_auxiliar(listar(ctx))):
        aviso += f". Subcuentas sin auxiliar: {faltan}"
    return aviso


def _auxiliares(cuentas: list[tuple[str, str, bool]]) -> list[tuple[str, str, bool]]:
    """El auxiliar 01 de cada subcuenta que no tenga ninguno, con el mismo nombre."""
    grupos = _grupos(c for c, _, _ in cuentas)
    return [(f"{c}01", n, a) for c, n, a in cuentas if len(c) == 6 and c not in grupos]


def crear_auxiliares(ctx: s.Contexto) -> str:
    _bloquear(ctx)
    nuevas = _auxiliares([(c.codigo, c.nombre, c.activa) for c in listar(ctx)])
    movidas = _crear(ctx, nuevas)
    ctx.auditar("importar", "cuenta", "", nuevas=len(nuevas), origen="auxiliares")
    ctx.db.commit()
    s.contabilizar(ctx)
    return f"Auxiliares creados: {len(nuevas)}{movidas}"


def excel(ctx: s.Contexto) -> bytes:
    """El plan con las columnas de Siigo. Se puede corregir y volver a cargar."""
    cuentas = listar(ctx)
    usables = transaccionales(c.codigo for c in cuentas)
    si_no = {True: "Sí", False: "No"}
    libro = Workbook()
    libro.remove(libro.active)
    _hoja(
        libro, "Plan de cuentas", ["Nivel", "Transaccional", "Código", "Nombre", "Activo"],
        [
            [NOMBRES[len(c.codigo)], si_no[c.codigo in usables], c.codigo, c.nombre,
             si_no[c.activa]]
            for c in cuentas
        ],
    )  # fmt: skip
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()


def cargar_basico(ctx: s.Contexto) -> str:
    """Agrega las cuentas más comunes de una empresa de servicios, sin tocar las que existan."""
    _bloquear(ctx)
    existentes = {c.codigo: (c.codigo, c.nombre, c.activa) for c in listar(ctx)}
    with BASICO.open(encoding="utf-8", newline="") as archivo:
        nuevas = [(c, n, True) for c, n in csv.reader(archivo) if c not in existentes]
    nuevas += _auxiliares([*existentes.values(), *nuevas])
    movidas = _crear(ctx, nuevas)
    ctx.auditar("importar", "cuenta", "", nuevas=len(nuevas), origen="plan básico")
    ctx.db.commit()
    s.contabilizar(ctx)
    return f"Cuentas agregadas: {len(nuevas)}{movidas}. Ajústalas antes de contabilizar"
