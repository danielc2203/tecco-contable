"""Cartera por edades, flujo de caja previsto y resultado del periodo."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from app import banco, contratos
from app import servicios as s
from app.models import Clase, Documento, Estado, Programado

CERO = Decimal(0)
EDADES = ("Al día", "1 a 30 días", "31 a 60 días", "61 a 90 días", "Más de 90 días")
SEMANAS = 8


@dataclass
class Edad:
    tercero: str
    tramos: list[Decimal]

    @property
    def total(self) -> Decimal:
        return sum(self.tramos, CERO)


def _tramo(vence: date, dia: date) -> int:
    dias = (dia - vence).days
    return 0 if dias <= 0 else min((dias - 1) // 30 + 1, 4)


def cartera(ctx: s.Contexto, clase: Clase) -> list[Edad]:
    dia, filas = s.hoy(), {}
    for d in s.documentos(ctx, Documento.estado == Estado.APROBADA, Documento.clase == clase):
        if d.saldo > 0:
            fila = filas.setdefault(d.tercero_id, Edad(d.tercero.nombre, [CERO] * len(EDADES)))
            fila.tramos[_tramo(d.vence, dia)] += d.saldo
    return sorted(filas.values(), key=lambda f: -f.total)


@dataclass
class Semana:
    desde: date
    hasta: date
    entra: Decimal
    sale: Decimal
    saldo: Decimal


@dataclass
class Flujo:
    en_bancos: Decimal
    reserva: Decimal
    semanas: list[Semana]

    @property
    def disponible(self) -> Decimal:
        return self.en_bancos - self.reserva


def flujo(ctx: s.Contexto) -> Flujo:
    """Supone que todo se cobra y se paga el día que vence. Lo vencido cae en esta semana."""
    dia = s.hoy()
    fin = dia + timedelta(days=7 * SEMANAS - 1)
    eventos: list[tuple[date, Decimal]] = []
    vivos = s.documentos(ctx, Documento.estado.in_([Estado.RADICADA, Estado.APROBADA]))
    for d in vivos:
        # Lo que falta aprobar también va a salir del banco.
        falta = d.saldo if d.estado == Estado.APROBADA else d.neto
        if falta > 0:
            eventos.append((d.vence, falta if d.clase == Clase.POR_COBRAR else -falta))
    for p in ctx.db.scalars(ctx.listar(Programado, Programado.activo)):
        fecha = dia.replace(day=p.dia)
        while fecha <= fin:
            if fecha > dia and fecha <= (p.hasta or fin):
                eventos.append((fecha + timedelta(days=p.plazo), -(p.subtotal + p.iva)))
            fecha = (fecha.replace(day=1) + timedelta(days=32)).replace(day=p.dia)
    en_bancos = sum((x.saldo for x in banco.saldos(ctx)), CERO)
    saldo, semanas = en_bancos, []
    for i in range(SEMANAS):
        desde = dia + timedelta(days=7 * i)
        hasta = desde + timedelta(days=6)
        valores = [v for f, v in eventos if f <= hasta and (i == 0 or f >= desde)]
        entra = sum((v for v in valores if v > 0), CERO)
        sale = -sum((v for v in valores if v < 0), CERO)
        saldo += entra - sale
        semanas.append(Semana(desde, hasta, entra, sale, saldo))
    return Flujo(en_bancos, contratos.saldo_reserva(ctx), semanas)


@dataclass
class Resultado:
    ingresos: list[tuple[str, Decimal]]
    gastos: list[tuple[str, Decimal]]
    iva_ventas: Decimal
    iva_compras: Decimal
    retenciones_practicadas: Decimal
    retenciones_que_nos_hicieron: Decimal

    @property
    def total_ingresos(self) -> Decimal:
        return sum((v for _, v in self.ingresos), CERO)

    @property
    def total_gastos(self) -> Decimal:
        return sum((v for _, v in self.gastos), CERO)

    @property
    def neto(self) -> Decimal:
        return self.total_ingresos - self.total_gastos


def resultado(ctx: s.Contexto, desde: date, hasta: date) -> Resultado:
    """Por fecha del documento, pagado o no. Es un control interno, no un estado financiero."""
    lista = s.documentos(
        ctx, Documento.estado == Estado.APROBADA, Documento.fecha.between(desde, hasta)
    )

    def por_concepto(clase: Clase) -> list[tuple[str, Decimal]]:
        suma: dict[str, Decimal] = {}
        for d in lista:
            for c, valor in d.reparto if d.clase == clase else ():
                suma[c.nombre] = suma.get(c.nombre, CERO) + valor
        return sorted(suma.items(), key=lambda x: -x[1])

    def total(clase: Clase, campo: str) -> Decimal:
        return sum((getattr(d, campo) for d in lista if d.clase == clase), CERO)

    return Resultado(
        ingresos=por_concepto(Clase.POR_COBRAR),
        gastos=por_concepto(Clase.POR_PAGAR),
        iva_ventas=total(Clase.POR_COBRAR, "iva"),
        iva_compras=total(Clase.POR_PAGAR, "iva"),
        retenciones_practicadas=total(Clase.POR_PAGAR, "total_retenciones"),
        retenciones_que_nos_hicieron=total(Clase.POR_COBRAR, "total_retenciones"),
    )
