"""Conciliación: lee el extracto del banco y busca a qué pago corresponde cada línea."""

import csv
import hashlib
import re
import unicodedata
import uuid
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO, StringIO

from defusedxml.ElementTree import ParseError
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app import caja
from app import servicios as s
from app.dinero import CENTAVO, MAXIMO
from app.models import (
    Clase,
    Concepto,
    Documento,
    Estado,
    Extracto,
    MovimientoBanco,
    MovimientoCaja,
    Pago,
    TipoCaja,
    TipoConcepto,
)

MAXIMO_FILAS = 5000
MAXIMO_DESCOMPRIMIDO = 40 * 1024 * 1024
DIAS_DE_DIFERENCIA = 4

COLUMNAS = {
    "fecha": ("fecha", "fecha movimiento", "fecha de movimiento", "fecha transaccion"),
    "descripcion": ("descripcion", "detalle", "concepto", "transaccion", "movimiento"),
    "referencia": ("referencia", "documento", "numero de documento", "referencia 1"),
    "valor": ("valor", "monto", "importe", "valor total"),
    "debito": ("debito", "debitos", "cargo", "cargos", "retiros", "salidas", "valor debito"),
    "credito": ("credito", "creditos", "abono", "abonos", "depositos", "entradas", "valor credito"),
}


def _simple(texto: object) -> str:
    plano = unicodedata.normalize("NFKD", str(texto if texto is not None else ""))
    plano = "".join(c for c in plano if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", plano).strip()


def leer_importe(dato: object) -> Decimal:
    """Acepta los formatos de los bancos: 1.234.567,89, 1,234,567.89, -500 y (500)."""
    if isinstance(dato, int | float) and not isinstance(dato, bool):
        valor = Decimal(str(dato))
        texto = str(dato)
    else:
        texto = str(dato if dato is not None else "").strip()
        limpio = re.sub(r"[\s$]|COP", "", texto).replace("−", "-")
        negativo = limpio.startswith("-") or limpio.endswith("-") or limpio.startswith("(")
        limpio = limpio.strip("-+()")
        if not limpio:
            return Decimal(0)
        for miles, decimales in ((r"\.", ","), (",", r"\.")):
            if re.fullmatch(rf"\d{{1,3}}({miles}\d{{3}})*({decimales}\d{{1,2}})?", limpio):
                limpio = re.sub(miles, "", limpio).replace(",", ".")
                break
        else:
            if not re.fullmatch(r"\d+([.,]\d{1,2})?", limpio):
                raise s.ErrorNegocio(f"No entiendo el valor «{texto[:30]}»")
            limpio = limpio.replace(",", ".")
        valor = -Decimal(limpio) if negativo else Decimal(limpio)
    if not valor.is_finite() or abs(valor) > MAXIMO:
        raise s.ErrorNegocio(f"No entiendo el valor «{texto[:30]}»")
    return valor.quantize(CENTAVO)


def leer_fecha(dato: object) -> date:
    if isinstance(dato, datetime):
        return dato.date()
    if isinstance(dato, date):
        return dato
    texto = str(dato or "").strip().split(" ")[0]
    for formato in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y%m%d"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            continue
    raise s.ErrorNegocio(f"No entiendo la fecha «{texto[:30]}». Usa día/mes/año")


def leer_excel(contenido: bytes, maximo: int) -> list[list[object]]:
    """Primera hoja de un .xlsx. El archivo viene de afuera: se acota antes de abrirlo."""
    try:
        with zipfile.ZipFile(BytesIO(contenido)) as z:
            if sum(i.file_size for i in z.infolist()) > MAXIMO_DESCOMPRIMIDO:
                raise s.ErrorNegocio("El Excel es demasiado grande")
        libro = load_workbook(BytesIO(contenido), read_only=True, data_only=True)
        hoja = libro.worksheets[0]
        return [list(f) for f in hoja.iter_rows(max_row=maximo, values_only=True)]
    except (zipfile.BadZipFile, InvalidFileException, ParseError, KeyError, IndexError) as e:
        raise s.ErrorNegocio("El Excel está dañado o no se puede leer") from e
    except (ValueError, TypeError, AttributeError) as e:
        # defusedxml y openpyxl avisan así de un archivo manipulado.
        raise s.ErrorNegocio("El Excel está dañado o no se puede leer") from e


def _filas(contenido: bytes) -> list[list[object]]:
    if contenido.startswith(b"PK\x03\x04"):
        return leer_excel(contenido, MAXIMO_FILAS + 50)
    if b"\x00" in contenido:
        raise s.ErrorNegocio("El extracto debe ser CSV o Excel (.xlsx)")
    try:
        texto = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = contenido.decode("latin-1")
    inicio = texto[:5000]
    separador = max(";\t|,", key=inicio.count)
    try:
        return [list(f) for f in csv.reader(StringIO(texto), delimiter=separador)]
    except csv.Error as e:
        raise s.ErrorNegocio("El CSV está dañado o no se puede leer") from e


@dataclass
class Linea:
    fecha: date
    descripcion: str
    referencia: str
    valor: Decimal


def leer_extracto(contenido: bytes) -> list[Linea]:
    filas = _filas(contenido)
    posicion: dict[str, int] = {}
    inicio = 0
    for i, fila in enumerate(filas[:40]):
        titulos = [_simple(c) for c in fila]
        posicion = {
            campo: titulos.index(nombre)
            for campo, nombres in COLUMNAS.items()
            if (nombre := next((n for n in nombres if n in titulos), None))
        }
        if {"fecha", "descripcion"} <= posicion.keys() and (
            "valor" in posicion or {"debito", "credito"} <= posicion.keys()
        ):
            inicio = i
            break
    else:
        raise s.ErrorNegocio(
            "No encontré los títulos. El extracto necesita las columnas Fecha, Descripción y "
            "Valor, o Fecha, Descripción, Débito y Crédito"
        )
    lineas = []
    for numero, fila in enumerate(filas[inicio + 1 :], inicio + 2):

        def celda(campo: str, fila=fila) -> object:
            i = posicion.get(campo)
            return fila[i] if i is not None and i < len(fila) else None

        if not str(celda("fecha") or "").strip():
            continue  # Totales y renglones en blanco.
        try:
            fecha = leer_fecha(celda("fecha"))
            if "valor" in posicion:
                valor = leer_importe(celda("valor"))
            else:
                valor = abs(leer_importe(celda("credito"))) - abs(leer_importe(celda("debito")))
        except s.ErrorNegocio as e:
            raise s.ErrorNegocio(f"Renglón {numero}: {e}") from e
        if valor:
            limpio = {
                c: re.sub(r"[\x00-\x1f\s]+", " ", str(celda(c) or "")).strip()
                for c in ("descripcion", "referencia")
            }
            lineas.append(
                Linea(fecha, limpio["descripcion"][:300], limpio["referencia"][:80], valor)
            )
    if not lineas:
        raise s.ErrorNegocio("El extracto no trae movimientos")
    if len(lineas) > MAXIMO_FILAS:
        raise s.ErrorNegocio(f"El extracto trae más de {MAXIMO_FILAS} movimientos. Divídelo")
    if any(x.fecha > s.hoy() for x in lineas):
        raise s.ErrorNegocio("El extracto trae fechas futuras. Revisa que sean día/mes/año")
    return lineas


def _banco(ctx: s.Contexto, banco_id: int) -> Concepto:
    banco = ctx.obtener(Concepto, banco_id)
    if banco.tipo != TipoConcepto.BANCO:
        raise s.ErrorNegocio("Escoge la cuenta de banco")
    return banco


def importar(ctx: s.Contexto, banco_id: int, nombre: str, contenido: bytes) -> str:
    """Guarda los movimientos nuevos y concilia los que no dejan duda."""
    ctx.exigir("pagar")
    banco = _banco(ctx, banco_id)
    lineas = leer_extracto(contenido)
    # Dos cargas a la vez del mismo banco no deben duplicar movimientos.
    ctx.obtener(Concepto, banco.id, bloquear=True)
    conocidas = set(
        ctx.db.scalars(
            select(MovimientoBanco.huella).where(
                MovimientoBanco.empresa_id == ctx.empresa.id, MovimientoBanco.banco_id == banco.id
            )
        )
    )
    extracto = Extracto(
        empresa_id=ctx.empresa.id,
        banco_id=banco.id,
        nombre=re.sub(r"[^\w .()-]", "_", nombre or "extracto")[:200],
        creado_por=ctx.usuario.id,
    )
    repetidas: Counter = Counter()
    nuevas = []
    for x in lineas:
        clave = (x.fecha.isoformat(), x.descripcion, x.referencia, str(x.valor))
        # Dos cobros idénticos el mismo día son dos movimientos, no uno repetido.
        repetidas[clave] += 1
        huella = hashlib.sha256("\x1f".join((*clave, str(repetidas[clave]))).encode()).hexdigest()
        if huella not in conocidas:
            nuevas.append((x, huella))
    if not nuevas:
        raise s.ErrorNegocio("Todos los movimientos de ese extracto ya estaban cargados")
    ctx.db.add(extracto)
    ctx.db.flush()
    ctx.db.add_all(
        MovimientoBanco(
            empresa_id=ctx.empresa.id, extracto_id=extracto.id, banco_id=banco.id, fecha=x.fecha,
            descripcion=x.descripcion, referencia=x.referencia, valor=x.valor, huella=huella,
        )
        for x, huella in nuevas
    )  # fmt: skip
    ctx.db.flush()
    conciliados = _conciliar_solos(ctx)
    ctx.auditar(
        "cargar_extracto", "extracto", extracto.id, banco=banco.nombre,
        nuevos=len(nuevas), repetidos=len(lineas) - len(nuevas), conciliados=conciliados,
    )  # fmt: skip
    ctx.db.commit()
    return (
        f"Movimientos nuevos: {len(nuevas)}. Ya estaban: {len(lineas) - len(nuevas)}. "
        f"Conciliados solos: {conciliados}"
    )


def pendientes(ctx: s.Contexto) -> list[MovimientoBanco]:
    return list(
        ctx.db.scalars(
            ctx.listar(MovimientoBanco, *MovimientoBanco.abiertos())
            .options(selectinload(MovimientoBanco.banco))
            .order_by(MovimientoBanco.fecha.desc(), MovimientoBanco.id.desc())
        )
    )


def _pagos_libres(ctx: s.Contexto) -> list[Pago]:
    """Pagos vigentes que ningún movimiento del banco ha respaldado."""
    cerrados = select(Pago.reversa_de).where(
        Pago.empresa_id == ctx.empresa.id, Pago.reversa_de.is_not(None)
    )
    usados = select(MovimientoBanco.pago_id).where(
        MovimientoBanco.empresa_id == ctx.empresa.id, MovimientoBanco.pago_id.is_not(None)
    )
    return list(
        ctx.db.scalars(
            ctx.listar(
                Pago, Pago.reversa_de.is_(None), Pago.id.not_in(cerrados), Pago.id.not_in(usados)
            ).options(selectinload(Pago.documento).selectinload(Documento.tercero))
        )
    )


def _coincide(movimiento: MovimientoBanco, pago: Pago) -> bool:
    signo = 1 if pago.documento.clase == Clase.POR_COBRAR else -1
    return (
        pago.banco_id == movimiento.banco_id
        and signo * pago.valor == movimiento.valor
        and abs(pago.fecha - movimiento.fecha) <= timedelta(days=DIAS_DE_DIFERENCIA)
    )


def _caja_libre(ctx: s.Contexto) -> list[MovimientoCaja]:
    """Entradas, salidas y traslados vigentes. Los que ya respaldan una línea se descartan luego."""
    reversados = select(MovimientoCaja.reversa_de).where(
        MovimientoCaja.empresa_id == ctx.empresa.id, MovimientoCaja.reversa_de.is_not(None)
    )
    return caja.listar(
        ctx, MovimientoCaja.reversa_de.is_(None), MovimientoCaja.id.not_in(reversados)
    )


def _usados_de_caja(ctx: s.Contexto) -> set[tuple[int, int]]:
    return set(
        tuple(x)
        for x in ctx.db.execute(
            select(MovimientoBanco.caja_id, MovimientoBanco.banco_id).where(
                MovimientoBanco.empresa_id == ctx.empresa.id, MovimientoBanco.caja_id.is_not(None)
            )
        )
    )


def _coincide_caja(m: MovimientoBanco, c: MovimientoCaja, usados: set[tuple[int, int]]) -> bool:
    return (
        (c.id, m.banco_id) not in usados
        and caja.efecto(c, m.banco_id) == m.valor
        and abs(c.fecha - m.fecha) <= timedelta(days=DIAS_DE_DIFERENCIA)
    )


def _conciliar_solos(ctx: s.Contexto) -> int:
    """Une movimiento y registro cuando cada uno es la única opción del otro."""
    movimientos, pagos = pendientes(ctx), _pagos_libres(ctx)
    cajas, usados = _caja_libre(ctx), _usados_de_caja(ctx)
    por_movimiento = {
        m.id: [("pago", p.id) for p in pagos if _coincide(m, p)]
        + [(f"caja-{m.banco_id}", c.id) for c in cajas if _coincide_caja(m, c, usados)]
        for m in movimientos
    }
    veces = Counter(x for lista in por_movimiento.values() for x in lista)
    unidos = 0
    for m in movimientos:
        opciones = por_movimiento[m.id]
        if len(opciones) == 1 and veces[opciones[0]] == 1:
            clase, id_ = opciones[0]
            if clase == "pago":
                m.pago_id = id_
            else:
                m.caja_id = id_
            unidos += 1
    ctx.db.flush()
    return unidos


@dataclass
class Propuesta:
    movimiento: MovimientoBanco
    pagos: list[Pago] = field(default_factory=list)
    documentos: list[Documento] = field(default_factory=list)
    # Para un abono: documentos con saldo mayor que el movimiento.
    otros: list[Documento] = field(default_factory=list)
    cajas: list[MovimientoCaja] = field(default_factory=list)
    # Con lo que se cerró la última vez un movimiento con la misma descripción.
    motivo: str = ""
    cuenta: str = ""


def propuestas(ctx: s.Contexto, limite: int = 100) -> list[Propuesta]:
    pagos = _pagos_libres(ctx)
    abiertos = [d for d in s.documentos(ctx, Documento.estado == Estado.APROBADA) if d.saldo > 0]
    cajas, usados = _caja_libre(ctx), _usados_de_caja(ctx)
    motivos = {}
    for m in ctx.db.scalars(
        ctx.listar(
            MovimientoBanco, (MovimientoBanco.motivo != "") | MovimientoBanco.caja_id.is_not(None)
        )
        .options(selectinload(MovimientoBanco.caja))
        .order_by(MovimientoBanco.id)
    ):
        if m.caja and len(m.caja.contrapartidas) == 1:
            cierre = (m.caja.descripcion, m.caja.contrapartidas[0]["cuenta"])
        else:
            cierre = (m.motivo, "")
        if cierre[0]:
            motivos[_simple(m.descripcion)] = cierre
    salida = []
    for m in pendientes(ctx)[:limite]:
        clase = Clase.POR_COBRAR if m.valor > 0 else Clase.POR_PAGAR
        texto = set(_simple(f"{m.descripcion} {m.referencia}").split())

        def parecido(d: Documento, texto=texto) -> int:
            nombre = {p for p in _simple(d.tercero.nombre).split() if len(p) > 3}
            return len(texto & (nombre | set(_simple(d.numero).split())))

        lado = sorted(
            (d for d in abiertos if d.clase == clase and d.fecha <= m.fecha),
            key=lambda d: (-parecido(d), d.vence),
        )
        salida.append(
            Propuesta(
                m,
                pagos=[p for p in pagos if _coincide(m, p)],
                documentos=[d for d in lado if d.saldo == abs(m.valor)][:3],
                otros=[d for d in lado if d.saldo > abs(m.valor)],
                cajas=[c for c in cajas if _coincide_caja(m, c, usados)],
                motivo=motivos.get(_simple(m.descripcion), ("", ""))[0],
                cuenta=motivos.get(_simple(m.descripcion), ("", ""))[1],
            )
        )
    return salida


def _abierto(ctx: s.Contexto, movimiento_id: int) -> MovimientoBanco:
    ctx.exigir("pagar")
    movimiento = ctx.obtener(MovimientoBanco, movimiento_id, bloquear=True)
    if movimiento.conciliado:
        raise s.ErrorNegocio("Ese movimiento ya está conciliado")
    return movimiento


def unir(ctx: s.Contexto, movimiento_id: int, pago_id: int) -> None:
    movimiento = _abierto(ctx, movimiento_id)
    pago = next((p for p in _pagos_libres(ctx) if p.id == pago_id), None)
    if pago is None or not _coincide(movimiento, pago):
        raise s.ErrorNegocio("Ese pago ya no corresponde al movimiento")
    movimiento.pago_id = pago.id
    ctx.auditar("conciliar", "movimiento", movimiento.id, pago=pago.id, valor=movimiento.valor)
    ctx.db.commit()


def pagar(ctx: s.Contexto, movimiento_id: int, documento_id: int, ficha) -> Pago:
    """Registra el pago de un documento con los datos del movimiento."""
    movimiento = _abierto(ctx, movimiento_id)
    documento = ctx.obtener(Documento, documento_id)
    if (documento.clase == Clase.POR_COBRAR) != (movimiento.valor > 0):
        raise s.ErrorNegocio("El movimiento y el documento van en sentidos contrarios")
    return s.registrar_pago(
        ctx,
        documento.id,
        ficha=ficha,
        banco_id=movimiento.banco_id,
        fecha=movimiento.fecha,
        valor=abs(movimiento.valor),
        referencia=movimiento.referencia or movimiento.descripcion[:80] or "Extracto",
        movimiento_id=movimiento.id,
    )


def unir_caja(ctx: s.Contexto, movimiento_id: int, caja_id: int) -> None:
    movimiento = _abierto(ctx, movimiento_id)
    elegido = next((c for c in _caja_libre(ctx) if c.id == caja_id), None)
    if elegido is None or not _coincide_caja(movimiento, elegido, _usados_de_caja(ctx)):
        raise s.ErrorNegocio("Ese registro ya no corresponde al movimiento")
    movimiento.caja_id = elegido.id
    ctx.auditar("conciliar", "movimiento", movimiento.id, caja=elegido.id, valor=movimiento.valor)
    ctx.db.commit()


def explicar(ctx: s.Contexto, movimiento_id: int, motivo: str, cuenta: str = "") -> None:
    """Cierra lo que no es de un documento. Con la cuenta contable queda en los libros."""
    movimiento = _abierto(ctx, movimiento_id)
    motivo = s._texto(motivo, "el motivo", 300)
    if cuenta.strip():
        registro = caja.registrar(
            ctx, ficha=uuid.uuid4(), fecha=movimiento.fecha, banco_id=movimiento.banco_id,
            tipo=TipoCaja.ENTRADA if movimiento.valor > 0 else TipoCaja.SALIDA,
            valor=abs(movimiento.valor), descripcion=motivo, cuenta=cuenta,
            referencia=movimiento.referencia, confirmar=False,
        )  # fmt: skip
        movimiento.caja_id = registro.id
    else:
        movimiento.motivo = motivo
    ctx.auditar("explicar", "movimiento", movimiento.id, motivo=motivo, valor=movimiento.valor)
    ctx.db.commit()
    s.contabilizar(ctx)


def deshacer(ctx: s.Contexto, movimiento_id: int) -> None:
    """Vuelve a dejar pendiente el movimiento. El pago o registro de caja no se toca."""
    ctx.exigir("pagar")
    movimiento = ctx.obtener(MovimientoBanco, movimiento_id, bloquear=True)
    ctx.auditar(
        "deshacer_conciliacion", "movimiento", movimiento.id,
        pago=movimiento.pago_id or "", caja=movimiento.caja_id or "", motivo=movimiento.motivo,
    )  # fmt: skip
    movimiento.pago_id, movimiento.caja_id, movimiento.motivo = None, None, ""
    ctx.db.commit()


def borrar_extracto(ctx: s.Contexto, extracto_id: int) -> None:
    """Para un archivo cargado en el banco equivocado. Solo si nada quedó conciliado."""
    ctx.exigir("pagar")
    extracto = ctx.obtener(Extracto, extracto_id, bloquear=True)
    movimientos = ctx.db.scalars(
        ctx.listar(MovimientoBanco, MovimientoBanco.extracto_id == extracto.id).with_for_update()
    ).all()
    if any(m.conciliado for m in movimientos):
        raise s.ErrorNegocio("Primero deshaz las conciliaciones de ese extracto")
    ctx.auditar(
        "borrar_extracto", "extracto", extracto.id, nombre=extracto.nombre, lineas=len(movimientos)
    )
    for m in movimientos:
        ctx.db.delete(m)
    ctx.db.flush()
    ctx.db.delete(extracto)
    ctx.db.commit()


@dataclass
class SaldoBanco:
    banco: Concepto
    saldo: Decimal


def saldos(ctx: s.Contexto) -> list[SaldoBanco]:
    """Saldo inicial, más pagos registrados, más movimientos explicados sin documento."""
    signo = func.sum(Pago.valor)
    pagos = {
        (banco, clase): total
        for banco, clase, total in ctx.db.execute(
            select(Pago.banco_id, Documento.clase, signo)
            .join(Documento, Documento.id == Pago.documento_id)
            .where(Pago.empresa_id == ctx.empresa.id)
            .group_by(Pago.banco_id, Documento.clase)
        )
    }
    explicados = dict(
        ctx.db.execute(
            select(MovimientoBanco.banco_id, func.sum(MovimientoBanco.valor))
            .where(MovimientoBanco.empresa_id == ctx.empresa.id, MovimientoBanco.motivo != "")
            .group_by(MovimientoBanco.banco_id)
        ).all()
    )
    de_caja: dict[int, Decimal] = {}
    for m in caja.listar(ctx):
        for id_ in (m.banco_id, m.destino_id):
            if id_:
                de_caja[id_] = de_caja.get(id_, Decimal(0)) + caja.efecto(m, id_)
    return [
        SaldoBanco(
            b,
            b.saldo_inicial
            + pagos.get((b.id, Clase.POR_COBRAR), Decimal(0))
            - pagos.get((b.id, Clase.POR_PAGAR), Decimal(0))
            + explicados.get(b.id, Decimal(0))
            + de_caja.get(b.id, Decimal(0)),
        )
        for b in ctx.db.scalars(
            ctx.listar(Concepto, Concepto.tipo == TipoConcepto.BANCO).order_by(Concepto.nombre)
        )
    ]
