"""Excel mensual para el contador."""

from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import selectinload

from app.models import Clase, Documento, Estado, Pago
from app.servicios import Contexto, documentos

ETIQUETA_TIPO = {
    "cuenta_cobro": "Cuenta de cobro",
    "factura_recibida": "Factura recibida",
    "factura_emitida": "Factura emitida",
}


def _hoja(libro: Workbook, titulo: str, columnas: list[str], filas: list[list]) -> None:
    hoja = libro.create_sheet(titulo)
    hoja.append(columnas)
    for celda in hoja[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="11142E")
    for fila in filas:
        hoja.append(fila)
        for celda in hoja[hoja.max_row]:
            if isinstance(celda.value, str):
                # Un texto que empiece por "=" no debe ejecutarse como fórmula.
                celda.data_type = "s"
            elif isinstance(celda.value, date):
                celda.number_format = "yyyy-mm-dd"
            elif celda.value is not None:
                celda.number_format = "#,##0.00"
    for i, columna in enumerate(columnas, 1):
        largo = max([len(columna), *(len(str(f[i - 1] or "")) for f in filas)])
        hoja.column_dimensions[get_column_letter(i)].width = min(largo + 3, 50)
    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = hoja.dimensions


def libro_contador(ctx: Contexto, desde: date, hasta: date) -> bytes:
    ctx.exigir("exportar")
    lista = documentos(
        ctx,
        Documento.estado == Estado.APROBADA,
        Documento.fecha.between(desde, hasta),
    )[::-1]
    pagos = ctx.db.scalars(
        ctx.listar(Pago, Pago.fecha.between(desde, hasta))
        .options(
            selectinload(Pago.documento).selectinload(Documento.tercero), selectinload(Pago.banco)
        )
        .order_by(Pago.fecha, Pago.id)
    ).all()

    libro = Workbook()
    libro.remove(libro.active)
    _hoja(
        libro,
        "Documentos",
        [
            "Radicado",
            "Tipo",
            "Número",
            "Fecha",
            "Vence",
            "Identificación",
            "Tercero",
            "Producto",
            "Cuenta",
            "Descripción",
            "Subtotal",
            "IVA",
            "Retenciones",
            "Neto",
            "Documento soporte DIAN",
            "CUFE",
            "Contrato",
        ],
        [
            [
                d.codigo,
                ETIQUETA_TIPO[d.tipo.value],
                d.numero,
                d.fecha,
                d.vence,
                f"{d.tercero.tipo_identificacion} {d.tercero.identificacion}",
                d.tercero.nombre,
                ", ".join(c.nombre for c, _ in d.reparto),
                ", ".join(dict.fromkeys(c.cuenta for c, _ in d.reparto)),
                d.descripcion,
                d.subtotal,
                d.iva,
                d.total_retenciones,
                d.neto,
                "PENDIENTE" if d.falta_documento_soporte else d.documento_soporte,
                d.factura.cufe if d.factura else "",
                d.contrato.numero if d.contrato else "",
            ]
            for d in lista
        ],
    )
    _hoja(
        libro,
        "Retenciones",
        [
            "Radicado",
            "Sentido",
            "Fecha",
            "Identificación",
            "Tercero",
            "Retención",
            "Cuenta",
            "Base",
            "Porcentaje",
            "Valor",
        ],
        [
            [
                d.codigo,
                "Practicada" if d.clase == Clase.POR_PAGAR else "Que nos practicaron",
                d.fecha,
                f"{d.tercero.tipo_identificacion} {d.tercero.identificacion}",
                d.tercero.nombre,
                r.nombre,
                r.cuenta,
                r.base,
                r.porcentaje,
                r.valor,
            ]
            for d in lista
            for r in d.retenciones
        ],
    )
    _hoja(
        libro,
        "Pagos",
        [
            "Fecha",
            "Movimiento",
            "Radicado",
            "Tercero",
            "Banco o caja",
            "Cuenta",
            "Referencia",
            "Entrada",
            "Salida",
            "Motivo del reverso",
        ],
        [
            [
                p.fecha,
                "Reverso" if p.reversa_de else "Pago",
                p.documento.codigo,
                p.documento.tercero.nombre,
                p.banco.nombre,
                p.banco.cuenta,
                p.referencia,
                p.valor if p.documento.clase == Clase.POR_COBRAR else None,
                p.valor if p.documento.clase == Clase.POR_PAGAR else None,
                p.motivo,
            ]
            for p in pagos
        ],
    )
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()
