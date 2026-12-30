"""PDF que ve el cliente. El documento con validez es el XML firmado."""

from decimal import Decimal
from io import BytesIO

import segno
from fpdf import FPDF

from app import ubl
from app.dinero import pesos
from app.models import TipoEmitido as Tipo

TITULO = {
    Tipo.FACTURA: "Factura electrónica de venta",
    Tipo.SOPORTE: "Documento soporte en adquisiciones a no obligados a facturar",
    Tipo.NOTA_CREDITO: "Nota crédito de factura electrónica",
    Tipo.NOTA_AJUSTE: "Nota de ajuste del documento soporte",
}
AZUL, GRIS = (19, 33, 79), (92, 97, 128)


def _latino(texto: object) -> str:
    """Las letras del PDF son las occidentales. Lo demás se cambia por un signo."""
    cambios = str.maketrans(
        {"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "…": "..."}
    )
    return str(texto).translate(cambios).encode("latin-1", "replace").decode("latin-1")


class _Hoja(FPDF):
    prueba = False
    pie = ""

    def header(self) -> None:
        if self.prueba:
            self.set_font("helvetica", "B", 11)
            self.set_text_color(179, 38, 30)
            self.cell(0, 7, "DOCUMENTO DE PRUEBA, SIN VALOR FISCAL", align="C", new_x="LMARGIN",
                      new_y="NEXT")  # fmt: skip
            self.set_text_color(0)
            self.ln(2)

    def footer(self) -> None:
        self.set_y(-14)
        self.set_font("helvetica", "", 8)
        self.set_text_color(*GRIS)
        self.cell(0, 5, _latino(f"{self.pie}   Página {self.page_no()} de {{nb}}"), align="C")
        self.set_text_color(0)

    def renglon(self, texto: str, estilo="", tamano=9.5, alto=5, **kw) -> None:
        self.set_font("helvetica", estilo, tamano)
        self.multi_cell(0, alto, _latino(texto), new_x="LMARGIN", new_y="NEXT", **kw)


def texto_qr(c: ubl.Comprobante, codigo: str) -> str:
    """Contenido del código QR según el anexo técnico."""
    compra = c.tipo.es_compra
    sigla = "DS" if compra else "Fac"
    lineas = [
        f"Num{sigla}: {c.numero}", f"Fec{sigla}: {c.fecha}", f"Hor{sigla}: {c.hora}",
        f"{'NumSNO' if compra else 'NitFac'}: {c.vendedor.identificacion}",
        f"{'DocABS' if compra else 'DocAdq'}: {c.comprador.identificacion}",
        f"Val{sigla}: {c.subtotal:.2f}", f"ValIva: {c.iva:.2f}",
        *([] if compra else ["ValOtroIm: 0.00"]),
        f"ValTol{sigla}: {c.total:.2f}",
        f"{ubl.algoritmo(c.tipo)[:4]}: {codigo}",
        ubl.enlace_consulta(codigo, c.ambiente),
    ]  # fmt: skip
    return "\n".join(lineas)


def crear_pdf(c: ubl.Comprobante, codigo: str, *, prueba: bool) -> bytes:
    hoja = _Hoja(format="letter")
    hoja.prueba = prueba
    hoja.pie = f"{TITULO[c.tipo]} {c.numero}"
    hoja.set_title(_latino(hoja.pie))
    hoja.set_margins(16, 14)
    hoja.set_auto_page_break(True, 20)
    hoja.add_page()

    imagen = BytesIO()
    segno.make(texto_qr(c, codigo), error="m").save(imagen, kind="png", scale=6, border=2)
    arriba = hoja.get_y()
    hoja.image(imagen, x=hoja.w - 16 - 38, y=arriba, w=38)
    hoja.set_right_margin(16 + 42)
    hoja.set_text_color(*AZUL)
    hoja.renglon(c.emisor.nombre, "B", 14, 7)
    hoja.set_text_color(0)
    hoja.renglon(f"NIT {c.emisor.identificacion}-{c.emisor.digito}")
    hoja.renglon(_direccion(c.emisor))
    hoja.renglon(f"{c.emisor.telefono}  {c.emisor.correo}".strip())
    hoja.renglon(_responsabilidad(c.emisor), tamano=8.5)
    hoja.set_right_margin(16)
    hoja.set_y(max(hoja.get_y(), arriba + 40))

    hoja.set_text_color(*AZUL)
    hoja.renglon(f"{TITULO[c.tipo]} {c.numero}", "B", 12, 6)
    hoja.set_text_color(0)
    credito = c.vence > c.momento.date()
    hoja.renglon(f"Generada y firmada: {c.fecha} {c.momento:%H:%M:%S}, hora de Colombia")
    if c.tipo.es_nota:
        hoja.renglon(f"Anula el documento {c.referencia.numero} del {c.referencia.fecha}")
        hoja.renglon(f"Motivo: {c.referencia.motivo}")
    else:
        hoja.renglon(
            f"Forma de pago: {'crédito' if credito else 'contado'}. Vence: {c.vence}. "
            f"Medio: {ubl.MEDIOS_PAGO[c.medio_pago]}"
        )
    hoja.ln(2)
    hoja.renglon("Vendedor" if c.tipo.es_compra else "Cliente", "B")
    digito = f"-{c.tercero.digito}" if c.tercero.tipo_identificacion == "31" else ""
    hoja.renglon(f"{c.tercero.nombre}. Identificación {c.tercero.identificacion}{digito}")
    if c.tercero.municipio:
        hoja.renglon(_direccion(c.tercero))
    if c.tercero.correo:
        hoja.renglon(c.tercero.correo)
    hoja.ln(3)
    _tabla(hoja, c)
    hoja.ln(3)
    for nombre, valor, fuerte in (
        ("Subtotal", c.subtotal, False), ("IVA", c.iva, False), ("Total", c.total, True),
    ):  # fmt: skip
        hoja.set_font("helvetica", "B" if fuerte else "", 11 if fuerte else 9.5)
        hoja.cell(140, 6, nombre, align="R")
        hoja.cell(0, 6, pesos(valor), align="R", new_x="LMARGIN", new_y="NEXT")
    hoja.ln(3)
    if c.nota:
        hoja.renglon(c.nota)
        hoja.ln(2)
    if a := c.autorizacion:
        hoja.renglon(
            f"Autorización de numeración DIAN {a.numero}, del {a.inicio} al {a.fin}, "
            f"prefijo {a.prefijo or 'ninguno'}, del {a.desde} al {a.hasta}.", tamano=8,
        )  # fmt: skip
    hoja.renglon(f"{ubl.algoritmo(c.tipo)[:4]}: {codigo}", tamano=8, alto=4)
    hoja.renglon(
        "Representación gráfica del documento electrónico. Software propio.", tamano=8, alto=5
    )
    return bytes(hoja.output())


def _direccion(p: ubl.Parte) -> str:
    lugares = ubl.lugares()
    return (
        f"{p.direccion}, {lugares['municipios'][p.municipio]}, "
        f"{lugares['departamentos'][p.municipio[:2]]}"
    )


def _responsabilidad(p: ubl.Parte) -> str:
    iva = "Responsable de IVA" if p.responsable_iva else "No responsable de IVA"
    otras = [ubl.RESPONSABILIDADES[x] for x in p.responsabilidades.split(";") if x != "R-99-PN"]
    return ". ".join([iva, *otras])


def _tabla(hoja: _Hoja, c: ubl.Comprobante) -> None:
    hoja.set_font("helvetica", "", 9)
    with hoja.table(
        col_widths=(8, 74, 22, 32, 14, 34), line_height=5,
        text_align=("CENTER", "LEFT", "RIGHT", "RIGHT", "RIGHT", "RIGHT"),
        borders_layout="HORIZONTAL_LINES",
    ) as tabla:  # fmt: skip
        tabla.row(["N.", "Descripción", "Cantidad", "Valor unitario", "IVA", "Valor"])
        for i, x in enumerate(c.lineas, 1):
            iva = "-" if x.tarifa_iva is None else f"{x.tarifa_iva:f} %"
            tabla.row(
                [
                    str(i),
                    _latino(x.descripcion),
                    f"{_cantidad(x.cantidad)} {ubl.UNIDADES[x.unidad].lower()}",
                    pesos(x.precio),
                    iva,
                    pesos(x.subtotal),
                ]
            )


def _cantidad(valor: Decimal) -> str:
    return f"{valor.normalize():f}".replace(".", ",")


def crear_desprendible(
    *, empresa: str, nit: str, titulo: str, borrador: str, datos: list[tuple[str, str]], r
) -> bytes:
    """Comprobante que recibe el empleado, con lo que se le pagó y lo que se le descontó."""
    hoja = _Hoja(format="letter")
    hoja.pie = titulo
    hoja.set_title(_latino(titulo))
    hoja.set_margins(16, 14)
    hoja.set_auto_page_break(True, 20)
    hoja.add_page()
    if borrador != "aprobada":
        hoja.set_text_color(179, 38, 30)
        hoja.renglon(borrador.upper() + ", NO VÁLIDO COMO COMPROBANTE", "B", 11, 7)
    hoja.set_text_color(*AZUL)
    hoja.renglon(empresa, "B", 14, 7)
    hoja.set_text_color(0)
    hoja.renglon(f"NIT {nit}")
    hoja.ln(3)
    hoja.renglon(titulo, "B", 12, 7)
    for nombre, valor in datos:
        hoja.renglon(f"{nombre}: {valor}")
    ancho = hoja.w - 32

    def tabla(encabezado: str, renglones, total: str, suma: Decimal) -> None:
        hoja.ln(4)
        hoja.set_fill_color(*AZUL)
        hoja.set_text_color(255)
        hoja.set_font("helvetica", "B", 9.5)
        hoja.cell(ancho, 7, _latino(encabezado), fill=True, new_x="LMARGIN", new_y="NEXT")
        hoja.set_text_color(0)
        for x in [*renglones, None]:
            hoja.set_font("helvetica", "" if x else "B", 9.5)
            nombre = f"{x.nombre} ({x.cantidad})" if x and x.cantidad else x.nombre if x else total
            hoja.cell(ancho - 45, 6.5, _latino(nombre), border="B")
            hoja.cell(45, 6.5, pesos(x.valor if x else suma), border="B", align="R",
                      new_x="LMARGIN", new_y="NEXT")  # fmt: skip

    tabla("Devengado", r.devengos, "Total devengado", r.devengado)
    if r.deducciones:
        tabla("Deducciones", r.deducciones, "Total deducciones", r.deducido)
    hoja.ln(5)
    hoja.renglon(f"Neto a pagar: {pesos(r.neto)}", "B", 13, 8)
    hoja.ln(3)
    hoja.set_text_color(*GRIS)
    hoja.renglon(
        "Comprobante interno. No reemplaza el documento soporte de pago de nómina electrónica.",
        tamano=8,
    )
    return bytes(hoja.output())
