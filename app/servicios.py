"""Reglas de negocio. Las rutas web solo leen formularios y llaman estas funciones."""

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app import ubl
from app.dinero import calcular_retencion, pesos, porcentaje
from app.models import (
    Aprobacion,
    Auditoria,
    BaseRetencion,
    Clase,
    Concepto,
    Contrato,
    Cuenta,
    Documento,
    Emitido,
    Empresa,
    Estado,
    EstadoEmitido,
    FacturaElectronica,
    Membresia,
    MovimientoBanco,
    MovimientoReserva,
    Obligacion,
    Pago,
    ParteDocumento,
    Programado,
    Retencion,
    Rol,
    Soporte,
    TarifaRetencion,
    Tercero,
    TipoConcepto,
    TipoDocumento,
    Usuario,
)
from app.seguridad import cifrar_clave, normalizar_correo, puede

BOGOTA = ZoneInfo("America/Bogota")
TIPOS_IDENTIFICACION = ("NIT", "CC", "CE", "PAS", "PPT")


class ErrorNegocio(Exception):
    """El mensaje se le muestra tal cual al usuario."""


class SinPermiso(Exception):
    pass


class NoExiste(Exception):
    pass


def hoy() -> date:
    return datetime.now(BOGOTA).date()


@dataclass
class Contexto:
    """Quién actúa y en qué empresa. Toda consulta pasa por aquí."""

    db: Session
    empresa: Empresa
    usuario: Usuario
    rol: Rol
    # Lo hace una tarea: el historial no se lo atribuye a la persona.
    automatico: bool = False

    def exigir(self, permiso: str) -> None:
        if not puede(self.rol, permiso):
            raise SinPermiso

    def obtener(self, modelo, id_, *, bloquear: bool = False):
        consulta = select(modelo).where(modelo.empresa_id == self.empresa.id, modelo.id == id_)
        if bloquear:
            consulta = consulta.with_for_update().execution_options(populate_existing=True)
        encontrado = self.db.scalar(consulta)
        if encontrado is None:
            raise NoExiste
        return encontrado

    def listar(self, modelo, *filtros):
        return select(modelo).where(modelo.empresa_id == self.empresa.id, *filtros)

    def auditar(self, accion: str, entidad: str, entidad_id: object, **detalle: object) -> None:
        self.db.add(
            Auditoria(
                empresa_id=self.empresa.id,
                usuario_id=None if self.automatico else self.usuario.id,
                accion=accion,
                entidad=entidad,
                entidad_id=str(entidad_id),
                detalle={
                    k: v if isinstance(v, (bool, list)) else str(v) for k, v in detalle.items()
                },
            )
        )


def _texto(valor: str, nombre: str, maximo: int, *, obligatorio: bool = True) -> str:
    valor = (valor or "").strip()
    if obligatorio and not valor:
        raise ErrorNegocio(f"Falta {nombre}")
    if len(valor) > maximo:
        raise ErrorNegocio(f"{nombre.capitalize()} admite máximo {maximo} caracteres")
    return valor


def contabilizar(ctx: Contexto) -> None:
    """Arma los comprobantes que falten. Se llama después de guardar la operación."""
    from app import contabilidad

    contabilidad.contabilizar(ctx)


# ---------- Terceros y parámetros ----------


def digito_verificacion(nit: str) -> int:
    pesos_dian = (3, 7, 13, 17, 19, 23, 29, 37, 41, 43, 47, 53, 59, 67, 71)
    suma = sum(int(d) * p for d, p in zip(reversed(nit), pesos_dian, strict=False))
    resto = suma % 11
    return resto if resto < 2 else 11 - resto


def normalizar_identificacion(tipo: str, numero: str) -> str:
    if tipo not in TIPOS_IDENTIFICACION:
        raise ErrorNegocio("Escoge un tipo de identificación")
    numero = re.sub(r"[.\s]", "", numero or "").upper()
    if tipo == "NIT":
        partes = re.fullmatch(r"(\d{6,15})-(\d)", numero)
        if not partes:
            raise ErrorNegocio("Escribe el NIT con dígito de verificación, por ejemplo 900123456-8")
        if digito_verificacion(partes[1]) != int(partes[2]):
            raise ErrorNegocio("El dígito de verificación no corresponde a ese NIT")
    elif not re.fullmatch(r"[A-Z0-9]{4,20}", numero):
        raise ErrorNegocio("El número de identificación no es válido")
    return numero


def validar_nombres(**partes: str) -> dict[str, str]:
    """Nombres y apellidos por separado: o van el primero de cada uno, o ninguno."""
    limpias = {
        k: _texto(v, k.replace("_", " "), 60, obligatorio=False).upper() for k, v in partes.items()
    }
    if any(limpias.values()) and not (limpias["primer_nombre"] and limpias["primer_apellido"]):
        raise ErrorNegocio("Escribe por separado al menos el primer nombre y el primer apellido")
    return limpias


def guardar_tercero(
    ctx: Contexto,
    *,
    id_: int | None,
    tipo_identificacion: str,
    identificacion: str,
    nombre: str,
    correo: str,
    obligado_a_facturar: bool,
    datos_pago: str,
    dian: dict[str, object] | None = None,
) -> Tercero:
    ctx.exigir("registrar")
    identificacion = normalizar_identificacion(tipo_identificacion, identificacion)
    if correo.strip():
        try:
            correo = normalizar_correo(correo)
        except ValueError as e:
            raise ErrorNegocio(str(e)) from e
    repetido = ctx.db.scalar(
        ctx.listar(
            Tercero,
            Tercero.tipo_identificacion == tipo_identificacion,
            Tercero.identificacion == identificacion,
            Tercero.id != (id_ or 0),
        )
    )
    if repetido:
        raise ErrorNegocio(f"Esa identificación ya está registrada: {repetido.nombre}")
    tercero = ctx.obtener(Tercero, id_) if id_ else Tercero(empresa_id=ctx.empresa.id)
    cambio_pago = bool(id_) and tercero.datos_pago != datos_pago.strip()
    tercero.tipo_identificacion = tipo_identificacion
    tercero.identificacion = identificacion
    tercero.nombre = _texto(nombre, "el nombre", 200)
    tercero.correo = correo.strip()
    tercero.obligado_a_facturar = obligado_a_facturar
    tercero.datos_pago = _texto(datos_pago, "los datos de pago", 300, obligatorio=False)
    for campo, valor in (dian or {}).items():
        setattr(tercero, campo, valor)
    ctx.db.add(tercero)
    ctx.db.flush()
    ctx.auditar(
        "editar" if id_ else "crear",
        "tercero",
        tercero.id,
        nombre=tercero.nombre,
        obligado_a_facturar=obligado_a_facturar,
        cambio_datos_pago=cambio_pago,
    )
    ctx.db.commit()
    return tercero


def validar_cuenta(ctx: Contexto, codigo: str) -> str:
    """Con un plan de cuentas cargado, solo se usan cuentas activas y del último nivel."""
    codigo = codigo.strip()
    if codigo and not re.fullmatch(r"[0-9]{1,20}", codigo):
        raise ErrorNegocio("La cuenta contable solo lleva números")
    if not codigo or not ctx.db.scalar(ctx.listar(Cuenta).limit(1)):
        return codigo
    cuenta = ctx.db.scalar(ctx.listar(Cuenta, Cuenta.codigo == codigo))
    if cuenta is None or not cuenta.activa:
        raise ErrorNegocio(f"La cuenta {codigo} no está activa en el plan de cuentas")
    debajo = ctx.db.scalar(
        ctx.listar(Cuenta, Cuenta.codigo.startswith(codigo), Cuenta.codigo != codigo)
        .order_by(func.length(Cuenta.codigo).desc(), Cuenta.codigo)
        .limit(1)
    )
    if debajo:
        raise ErrorNegocio(
            f"La cuenta {codigo} agrupa otras: escoge una de ellas, como {debajo.codigo}"
        )
    if len(codigo) < 8:
        raise ErrorNegocio(
            f"La cuenta {codigo} no recibe movimientos: usa un auxiliar de 8 números"
            + (f", como {codigo}01" if len(codigo) == 6 else "")
        )
    return codigo


# Clases del plan que puede mover cada tipo y la explicación si se escoge otra.
CLASES_DE_CUENTA = {
    TipoConcepto.INGRESO: ("24", "lo que se vende va a una de ingresos, que empieza por 4"),
    TipoConcepto.GASTO: ("12567", "lo que se compra va a un gasto, un costo o un activo"),
    TipoConcepto.BANCO: ("12", "un banco o una caja es del activo, como 11100501"),
}


@dataclass
class DatosProducto:
    """Lo que la factura propone al escoger el producto."""

    codigo: str = ""
    unidad: str = "94"
    precio: Decimal = Decimal(0)
    tarifa_iva: str = "19"
    cuenta_devoluciones: str = ""


def guardar_concepto(
    ctx: Contexto,
    *,
    id_: int | None,
    tipo: TipoConcepto,
    nombre: str,
    cuenta: str,
    activo: bool,
    saldo_inicial: Decimal | None = None,
    producto: DatosProducto | None = None,
) -> Concepto:
    ctx.exigir("parametrizar")
    nombre = _texto(nombre, "el nombre", 120)
    if id_:
        concepto = ctx.obtener(Concepto, id_)
    else:
        concepto = Concepto(empresa_id=ctx.empresa.id, tipo=tipo)
    if ctx.db.scalar(
        ctx.listar(
            Concepto,
            Concepto.tipo == concepto.tipo,
            Concepto.nombre == nombre,
            Concepto.id != (id_ or 0),
        )
    ):
        raise ErrorNegocio("Ya hay uno con ese nombre")
    if cuenta.strip() != (concepto.cuenta or ""):
        cuenta = validar_cuenta(ctx, cuenta)
        clases, que = CLASES_DE_CUENTA[concepto.tipo]
        if cuenta and cuenta[0] not in clases:
            raise ErrorNegocio(f"La cuenta {cuenta} no sirve: {que}")
    concepto.nombre, concepto.cuenta, concepto.activo = nombre, cuenta.strip(), activo
    if saldo_inicial is not None and concepto.tipo == TipoConcepto.BANCO:
        concepto.saldo_inicial = saldo_inicial
    if producto:
        _guardar_producto(ctx, concepto, producto)
    ctx.db.add(concepto)
    ctx.db.flush()
    ctx.auditar(
        "editar" if id_ else "crear",
        "concepto",
        concepto.id,
        nombre=nombre,
        cuenta=cuenta,
        activo=activo,
        saldo_inicial=concepto.saldo_inicial or 0,
    )
    ctx.db.commit()
    contabilizar(ctx)
    return concepto


def _guardar_producto(ctx: Contexto, concepto: Concepto, p: DatosProducto) -> None:
    if concepto.tipo == TipoConcepto.BANCO:
        raise ErrorNegocio("Los bancos no son productos")
    if not concepto.cuenta and ctx.db.scalar(ctx.listar(Cuenta).limit(1)):
        raise ErrorNegocio("Escribe la cuenta contable del producto")
    codigo = _texto(p.codigo, "el código", 30, obligatorio=False)
    if not re.fullmatch(r"[\w .-]*", codigo):
        raise ErrorNegocio("El código solo lleva letras, números, puntos y guiones")
    if codigo and (
        otro := ctx.db.scalar(
            ctx.listar(Concepto, Concepto.codigo == codigo, Concepto.id != (concepto.id or 0))
        )
    ):
        raise ErrorNegocio(f"«{otro.nombre}» ya tiene el código {codigo}")
    if p.unidad not in ubl.UNIDADES:
        raise ErrorNegocio("Escoge la unidad")
    if p.tarifa_iva not in ubl.TARIFAS_IVA:
        raise ErrorNegocio("Escoge el IVA")
    if p.precio < 0:
        raise ErrorNegocio("El precio no puede ser negativo")
    concepto.codigo, concepto.unidad = codigo, p.unidad
    concepto.precio, concepto.tarifa_iva = p.precio, p.tarifa_iva
    if concepto.tipo == TipoConcepto.INGRESO:
        devoluciones = p.cuenta_devoluciones.strip()
        if devoluciones != (concepto.cuenta_devoluciones or ""):
            validar_cuenta(ctx, devoluciones)
            if devoluciones and devoluciones[0] not in "24":
                raise ErrorNegocio("Las devoluciones en ventas van a una cuenta de la 4175")
        concepto.cuenta_devoluciones = devoluciones


def crear_tarifa(
    ctx: Contexto,
    *,
    nombre: str,
    base: BaseRetencion,
    porcentaje: Decimal,
    base_minima: Decimal,
    cuenta: str,
    desde: date,
    cuenta_a_favor: str = "",
) -> TarifaRetencion:
    """Crea una tarifa. Si ya hay una vigente con el mismo nombre, la cierra el día anterior."""
    ctx.exigir("parametrizar")
    cuenta = validar_cuenta(ctx, cuenta)
    cuenta_a_favor = validar_cuenta(ctx, cuenta_a_favor)
    nombre = _texto(nombre, "el nombre", 120)
    # Bloquea la empresa para que dos cambios simultáneos no dejen vigencias cruzadas.
    ctx.db.scalar(select(Empresa.id).where(Empresa.id == ctx.empresa.id).with_for_update())
    anterior = ctx.db.scalar(
        ctx.listar(TarifaRetencion, TarifaRetencion.nombre == nombre)
        .order_by(TarifaRetencion.desde.desc())
        .limit(1)
    )
    if anterior:
        if anterior.desde >= desde:
            raise ErrorNegocio("Ya hay una tarifa con ese nombre desde esa fecha o una posterior")
        if anterior.hasta is None or anterior.hasta >= desde:
            anterior.hasta = date.fromordinal(desde.toordinal() - 1)
    tarifa = TarifaRetencion(
        empresa_id=ctx.empresa.id,
        nombre=nombre,
        base=base,
        porcentaje=porcentaje,
        base_minima=base_minima,
        cuenta=cuenta,
        cuenta_a_favor=cuenta_a_favor,
        desde=desde,
    )
    ctx.db.add(tarifa)
    ctx.db.flush()
    ctx.auditar("crear", "tarifa", tarifa.id, nombre=nombre, porcentaje=porcentaje, desde=desde)
    ctx.db.commit()
    return tarifa


# ---------- Documentos ----------


@dataclass
class DatosDocumento:
    ficha: uuid.UUID
    tipo: TipoDocumento
    tercero_id: int
    concepto_id: int
    numero: str
    descripcion: str
    fecha: date
    vence: date
    subtotal: Decimal
    iva: Decimal
    tarifas: list[int] = field(default_factory=list)
    contrato_id: int | None = None
    # Concepto y valor, si la factura lleva varios productos. Debe sumar el subtotal.
    partes: list[tuple[int, Decimal]] = field(default_factory=list)
    # Factura electrónica de la bandeja que este documento registra.
    factura_id: int | None = None


def guardar_documento(
    ctx: Contexto, datos: DatosDocumento, *, documento_id: int | None = None
) -> Documento:
    """Radica un documento o corrige uno que todavía no está aprobado."""
    ctx.exigir("registrar")
    if documento_id is None:
        previo = ctx.db.scalar(ctx.listar(Documento, Documento.ficha == datos.ficha))
        if previo:
            return previo

    clase = Clase.POR_COBRAR if datos.tipo == TipoDocumento.FACTURA_EMITIDA else Clase.POR_PAGAR
    tercero = ctx.obtener(Tercero, datos.tercero_id)
    concepto = ctx.obtener(Concepto, datos.concepto_id)
    esperado = TipoConcepto.INGRESO if clase == Clase.POR_COBRAR else TipoConcepto.GASTO
    if concepto.tipo != esperado:
        raise ErrorNegocio("El producto no corresponde a este tipo de documento")
    if datos.partes:
        if sum((v for _, v in datos.partes), Decimal(0)) != datos.subtotal:
            raise ErrorNegocio("Los productos no suman el subtotal")
        for id_, _ in datos.partes:
            if ctx.obtener(Concepto, id_).tipo != esperado:
                raise ErrorNegocio("Un producto no corresponde a este tipo de documento")
    if datos.tipo == TipoDocumento.CUENTA_COBRO:
        if tercero.obligado_a_facturar:
            raise ErrorNegocio(
                f"{tercero.nombre} está obligado a facturar: pídele factura electrónica, "
                "no cuenta de cobro"
            )
        if datos.iva:
            raise ErrorNegocio("Una cuenta de cobro no lleva IVA")
    if datos.subtotal <= 0:
        raise ErrorNegocio("El subtotal debe ser mayor que cero")
    if datos.vence < datos.fecha:
        raise ErrorNegocio("El vencimiento no puede ser anterior a la fecha del documento")
    if datos.fecha > hoy():
        raise ErrorNegocio("La fecha del documento no puede ser futura")
    numero = _texto(datos.numero, "el número del documento", 40)
    descripcion = _texto(datos.descripcion, "la descripción", 2000)
    _validar_contrato(ctx, datos.contrato_id, clase, tercero)

    # Serializa los radicados de la empresa: consecutivo sin huecos ni repetidos.
    empresa = ctx.db.scalar(
        select(Empresa)
        .where(Empresa.id == ctx.empresa.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ctx.db.scalar(
        ctx.listar(
            Documento,
            Documento.tercero_id == tercero.id,
            Documento.tipo == datos.tipo,
            Documento.numero == numero,
            Documento.estado.in_([Estado.RADICADA, Estado.APROBADA]),
            Documento.id != (documento_id or 0),
        )
    ):
        raise ErrorNegocio(f"El documento {numero} de {tercero.nombre} ya está registrado")

    if documento_id is None:
        empresa.ultimo_radicado += 1
        documento = Documento(
            empresa_id=ctx.empresa.id,
            radicado=empresa.ultimo_radicado,
            ficha=datos.ficha,
            clase=clase,
            # Lo que TECCO vende no pasa por aprobación interna.
            estado=Estado.APROBADA if clase == Clase.POR_COBRAR else Estado.RADICADA,
            creado_por=ctx.usuario.id,
        )
    else:
        documento = ctx.obtener(Documento, documento_id, bloquear=True)
        if documento.estado != Estado.RADICADA:
            raise ErrorNegocio("Solo se corrigen documentos sin aprobar")
        if documento.clase != clase:
            raise ErrorNegocio("No se puede cambiar una cuenta por pagar en una por cobrar")
        if documento.factura and datos.factura_id not in (None, documento.factura.id):
            raise ErrorNegocio("Este documento ya tiene otra factura electrónica")
        # Lo aprobado era otro contenido: quien aprobó debe volver a mirarlo.
        documento.aprobaciones.clear()
        documento.retenciones.clear()
        documento.partes.clear()
        ctx.db.flush()

    factura = None
    if datos.factura_id:
        factura = ctx.obtener(FacturaElectronica, datos.factura_id, bloquear=True)
        if factura.situacion == "registrada" and factura.documento_id != documento.id:
            raise ErrorNegocio(f"Esa factura ya está registrada en {factura.documento.codigo}")
    elif documento_id:
        factura = documento.factura
    if factura and (
        factura.tipo != datos.tipo
        or factura.numero != numero
        or factura.fecha != datos.fecha
        or (factura.tipo_identificacion, factura.identificacion)
        != (tercero.tipo_identificacion, tercero.identificacion)
        or factura.subtotal + factura.iva != datos.subtotal + datos.iva
    ):
        raise ErrorNegocio(
            "El tercero, el número, la fecha y el total deben ser los de la factura electrónica"
        )

    retenciones = _calcular_retenciones(ctx, datos.tarifas, datos.fecha, datos.subtotal, datos.iva)
    documento.tipo = datos.tipo
    documento.tercero_id = tercero.id
    documento.concepto_id = concepto.id
    documento.contrato_id = datos.contrato_id
    documento.automatico = ctx.automatico
    documento.numero = numero
    documento.descripcion = descripcion
    documento.fecha = datos.fecha
    documento.vence = datos.vence
    documento.subtotal = datos.subtotal
    documento.iva = datos.iva
    documento.retenciones = retenciones
    documento.partes = [
        ParteDocumento(empresa_id=ctx.empresa.id, concepto_id=c, valor=v) for c, v in datos.partes
    ]
    documento.total_retenciones = sum((r.valor for r in retenciones), Decimal(0))
    documento.neto = datos.subtotal + datos.iva - documento.total_retenciones
    if documento.neto <= 0:
        raise ErrorNegocio("Las retenciones superan el valor del documento")
    ctx.db.add(documento)
    ctx.db.flush()
    if factura:
        factura.documento_id, factura.descartada = documento.id, False
    ctx.auditar(
        "corregir" if documento_id else "radicar",
        "documento",
        documento.id,
        codigo=documento.codigo,
        tercero=tercero.nombre,
        numero=numero,
        subtotal=datos.subtotal,
        iva=datos.iva,
        neto=documento.neto,
        retenciones=[f"{r.nombre}: {r.valor}" for r in retenciones],
    )
    ctx.db.commit()
    contabilizar(ctx)
    return documento


def _validar_contrato(
    ctx: Contexto, contrato_id: int | None, clase: Clase, tercero: Tercero
) -> None:
    contrato = ctx.obtener(Contrato, contrato_id) if contrato_id else None
    if contrato and clase == Clase.POR_COBRAR and contrato.tercero_id != tercero.id:
        raise ErrorNegocio(f"El contrato {contrato.numero} es de otro cliente")


def revisar_venta(
    ctx: Contexto,
    tercero: Tercero,
    contrato_id: int | None,
    tarifas: list[int],
    subtotal: Decimal,
    iva: Decimal,
) -> None:
    """Las mismas reglas de una venta registrada, antes de firmar la factura."""
    _validar_contrato(ctx, contrato_id, Clase.POR_COBRAR, tercero)
    retenciones = _calcular_retenciones(ctx, tarifas, hoy(), subtotal, iva)
    if sum((r.valor for r in retenciones), Decimal(0)) >= subtotal + iva:
        raise ErrorNegocio("Las retenciones superan el valor del documento")


def _calcular_retenciones(
    ctx: Contexto, tarifas: list[int], fecha: date, subtotal: Decimal, iva: Decimal
) -> list[Retencion]:
    retenciones = []
    for tarifa_id in dict.fromkeys(tarifas):
        tarifa = ctx.obtener(TarifaRetencion, tarifa_id)
        if tarifa.desde > fecha or (tarifa.hasta and tarifa.hasta < fecha):
            raise ErrorNegocio(f"{tarifa.nombre} no estaba vigente en la fecha del documento")
        base = subtotal if tarifa.base == BaseRetencion.SUBTOTAL else iva
        if base < tarifa.base_minima:
            raise ErrorNegocio(
                f"{tarifa.nombre} no aplica: la base es menor a {pesos(tarifa.base_minima)}"
            )
        valor = calcular_retencion(base, tarifa.porcentaje)
        if valor == 0:
            raise ErrorNegocio(f"{tarifa.nombre} da cero para este documento")
        retenciones.append(
            Retencion(
                empresa_id=ctx.empresa.id,
                tarifa_id=tarifa.id,
                nombre=tarifa.nombre,
                cuenta=tarifa.cuenta,
                cuenta_a_favor=tarifa.cuenta_a_favor,
                base=base,
                porcentaje=tarifa.porcentaje,
                valor=valor,
            )
        )
    return retenciones


def aprobar(ctx: Contexto, documento_id: int) -> Documento:
    ctx.exigir("aprobar")
    documento = ctx.obtener(Documento, documento_id, bloquear=True)
    if documento.estado != Estado.RADICADA:
        raise ErrorNegocio("Este documento ya no está pendiente de aprobación")
    if any(a.usuario_id == ctx.usuario.id for a in documento.aprobaciones):
        raise ErrorNegocio("Ya lo aprobaste. Falta la aprobación de otra persona")
    if documento.provisional:
        raise ErrorNegocio(
            "Es una cuenta programada. Antes de aprobar, corrige los datos con el número "
            "del documento que entregó el proveedor"
        )
    documento.aprobaciones.append(Aprobacion(empresa_id=ctx.empresa.id, usuario_id=ctx.usuario.id))
    if len(documento.aprobaciones) >= ctx.empresa.aprobaciones_requeridas:
        documento.estado = Estado.APROBADA
    ctx.auditar(
        "aprobar",
        "documento",
        documento.id,
        codigo=documento.codigo,
        neto=documento.neto,
        estado=documento.estado.value,
    )
    ctx.db.commit()
    contabilizar(ctx)
    return documento


def rechazar(ctx: Contexto, documento_id: int, motivo: str) -> Documento:
    ctx.exigir("aprobar")
    documento = ctx.obtener(Documento, documento_id, bloquear=True)
    if documento.estado != Estado.RADICADA:
        raise ErrorNegocio("Este documento ya no está pendiente de aprobación")
    documento.motivo = _texto(motivo, "el motivo del rechazo", 500)
    documento.estado = Estado.RECHAZADA
    ctx.auditar(
        "rechazar", "documento", documento.id, codigo=documento.codigo, motivo=documento.motivo
    )
    ctx.db.commit()
    return documento


def anular(ctx: Contexto, documento_id: int, motivo: str, *, sistema: bool = False) -> Documento:
    """Con sistema en verdadero, la anulación viene de una nota crédito ya autorizada."""
    if not sistema:
        ctx.exigir("administrar")
        if ctx.db.scalar(
            ctx.listar(
                Emitido,
                Emitido.documento_id == documento_id,
                (Emitido.ambiente == "2")
                | Emitido.estado.in_([EstadoEmitido.ENVIADO, EstadoEmitido.ACEPTADO]),
                ~Emitido.nota_que_anula.has(),
            )
        ):
            raise ErrorNegocio("Lo emitiste desde aquí: anúlalo con una nota en Emisión")
    documento = ctx.obtener(Documento, documento_id, bloquear=True)
    if documento.estado not in (Estado.RADICADA, Estado.APROBADA):
        raise ErrorNegocio("Este documento ya está cerrado")
    if _total_pagado(ctx, documento.id) != 0:
        raise ErrorNegocio("Primero reversa los pagos de este documento")
    documento.motivo = _texto(motivo, "el motivo de la anulación", 500)
    documento.estado = Estado.ANULADA
    ctx.auditar(
        "anular", "documento", documento.id, codigo=documento.codigo, motivo=documento.motivo
    )
    ctx.db.commit()
    contabilizar(ctx)
    return documento


def registrar_documento_soporte(ctx: Contexto, documento_id: int, numero: str) -> None:
    """Anota el número del documento soporte emitido en la DIAN."""
    ctx.exigir("registrar")
    documento = ctx.obtener(Documento, documento_id, bloquear=True)
    if documento.tipo != TipoDocumento.CUENTA_COBRO:
        raise ErrorNegocio("Solo las cuentas de cobro llevan documento soporte")
    if documento.estado not in (Estado.RADICADA, Estado.APROBADA):
        raise ErrorNegocio("Este documento ya está cerrado")
    anterior = documento.documento_soporte
    documento.documento_soporte = _texto(numero, "el número del documento soporte", 40)
    ctx.auditar(
        "documento_soporte",
        "documento",
        documento.id,
        codigo=documento.codigo,
        anterior=anterior,
        numero=documento.documento_soporte,
    )
    ctx.db.commit()


def confirmar_recibo(ctx: Contexto, documento_id: int, fecha: date) -> None:
    """Anota que ya se enviaron a la DIAN el acuse de la factura y el recibo de lo comprado."""
    ctx.exigir("registrar")
    documento = ctx.obtener(Documento, documento_id, bloquear=True)
    if not documento.falta_confirmar_recibo:
        raise ErrorNegocio("Este documento no tiene confirmaciones pendientes")
    if not documento.fecha <= fecha <= hoy():
        raise ErrorNegocio("La fecha debe estar entre la de la factura y hoy")
    documento.recibo_confirmado = fecha
    ctx.auditar("confirmar_recibo", "documento", documento.id, codigo=documento.codigo, fecha=fecha)
    ctx.db.commit()


# ---------- Pagos ----------


def _total_pagado(ctx: Contexto, documento_id: int) -> Decimal:
    return ctx.db.scalar(
        select(func.coalesce(func.sum(Pago.valor), 0)).where(
            Pago.empresa_id == ctx.empresa.id, Pago.documento_id == documento_id
        )
    )


def registrar_pago(
    ctx: Contexto,
    documento_id: int,
    *,
    ficha: uuid.UUID,
    banco_id: int,
    fecha: date,
    valor: Decimal,
    referencia: str,
    movimiento_id: int | None = None,
) -> Pago:
    """Registra el pago. Con movimiento_id queda conciliado con esa línea del extracto."""
    ctx.exigir("pagar")
    # El bloqueo evita que dos pagos simultáneos superen el saldo.
    documento = ctx.obtener(Documento, documento_id, bloquear=True)
    previo = ctx.db.scalar(ctx.listar(Pago, Pago.ficha == ficha))
    if previo:
        return previo
    if documento.estado != Estado.APROBADA:
        raise ErrorNegocio("Solo se pagan documentos aprobados")
    banco = ctx.obtener(Concepto, banco_id)
    if banco.tipo != TipoConcepto.BANCO:
        raise ErrorNegocio("Escoge la cuenta de banco o caja")
    if valor <= 0:
        raise ErrorNegocio("El valor debe ser mayor que cero")
    if fecha > hoy():
        raise ErrorNegocio("La fecha del pago no puede ser futura")
    saldo = documento.neto - _total_pagado(ctx, documento.id)
    if valor > saldo:
        raise ErrorNegocio(f"El pago supera el saldo pendiente de {pesos(saldo)}")
    signo = 1 if documento.clase == Clase.POR_COBRAR else -1
    movimiento = None
    if movimiento_id:
        movimiento = ctx.obtener(MovimientoBanco, movimiento_id, bloquear=True)
        if movimiento.conciliado:
            raise ErrorNegocio("Ese movimiento del banco ya está conciliado")
        if (movimiento.banco_id, movimiento.valor) != (banco.id, signo * valor):
            raise ErrorNegocio("El movimiento del banco no corresponde a este pago")
    pago = Pago(
        empresa_id=ctx.empresa.id,
        documento_id=documento.id,
        ficha=ficha,
        banco_id=banco.id,
        fecha=fecha,
        valor=valor,
        referencia=_texto(referencia, "la referencia del pago", 80),
        creado_por=ctx.usuario.id,
    )
    ctx.db.add(pago)
    ctx.db.flush()
    if movimiento:
        movimiento.pago_id = pago.id
    if documento.clase == Clase.POR_COBRAR:
        _apartar_reserva(ctx, documento, pago)
    ctx.auditar(
        "pagar", "documento", documento.id, codigo=documento.codigo, valor=valor, pago=pago.id
    )
    ctx.db.commit()
    contabilizar(ctx)
    return pago


def _apartar_reserva(ctx: Contexto, documento: Documento, pago: Pago) -> None:
    """Aparta la reserva sobre la venta sin IVA, en proporción a lo que entró."""
    tasa = ctx.empresa.reserva_porcentaje
    if documento.contrato and documento.contrato.reserva_porcentaje is not None:
        tasa = documento.contrato.reserva_porcentaje
    if not tasa:
        return
    valor = calcular_retencion(documento.subtotal * pago.valor / documento.neto, tasa)
    if valor:
        ctx.db.add(
            MovimientoReserva(
                empresa_id=ctx.empresa.id,
                contrato_id=documento.contrato_id,
                pago_id=pago.id,
                valor=valor,
                motivo=f"{porcentaje(tasa)} de lo cobrado en {documento.codigo}",
                creado_por=ctx.usuario.id,
            )
        )


def reversar_pago(ctx: Contexto, pago_id: int, motivo: str) -> Pago:
    ctx.exigir("administrar")
    original = ctx.obtener(Pago, pago_id)
    documento = ctx.obtener(Documento, original.documento_id, bloquear=True)
    if original.reversa_de is not None:
        raise ErrorNegocio("Un reverso no se puede reversar. Registra el pago de nuevo")
    if ctx.db.scalar(ctx.listar(Pago, Pago.reversa_de == original.id)):
        raise ErrorNegocio("Este pago ya fue reversado")
    reverso = Pago(
        empresa_id=ctx.empresa.id,
        documento_id=documento.id,
        ficha=uuid.uuid4(),
        banco_id=original.banco_id,
        fecha=hoy(),
        valor=-original.valor,
        referencia=original.referencia,
        reversa_de=original.id,
        motivo=_texto(motivo, "el motivo del reverso", 500),
        creado_por=ctx.usuario.id,
    )
    ctx.db.add(reverso)
    ctx.db.flush()
    apartado = ctx.db.scalar(
        ctx.listar(MovimientoReserva, MovimientoReserva.pago_id == original.id)
    )
    if apartado:
        ctx.db.add(
            MovimientoReserva(
                empresa_id=ctx.empresa.id,
                contrato_id=apartado.contrato_id,
                pago_id=reverso.id,
                valor=-apartado.valor,
                motivo=f"Reverso del pago de {documento.codigo}",
                creado_por=ctx.usuario.id,
            )
        )
    movimiento = ctx.db.scalar(ctx.listar(MovimientoBanco, MovimientoBanco.pago_id == original.id))
    if movimiento:
        movimiento.pago_id = None
    ctx.auditar(
        "reversar_pago",
        "documento",
        documento.id,
        codigo=documento.codigo,
        pago=original.id,
        valor=original.valor,
        motivo=reverso.motivo,
    )
    ctx.db.commit()
    contabilizar(ctx)
    return reverso


# ---------- Soportes ----------

_FIRMAS = (
    (b"%PDF-", "application/pdf", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
)


def ruta_soporte(carpeta: Path, soporte: Soporte) -> Path:
    return carpeta / str(soporte.empresa_id) / str(soporte.id)


def adjuntar_soporte(
    ctx: Contexto, documento_id: int, *, nombre: str, contenido: bytes, carpeta: Path
) -> Soporte:
    ctx.exigir("registrar")
    documento = ctx.obtener(Documento, documento_id)
    # El tipo se decide por el contenido, no por lo que diga el navegador.
    mime, extension = next(
        ((m, e) for firma, m, e in _FIRMAS if contenido.startswith(firma)), (None, None)
    )
    if mime is None:
        raise ErrorNegocio("El soporte debe ser PDF, PNG o JPG")
    base = re.sub(r"[^\w .()-]", "_", Path(nombre or "soporte").stem).strip(" .") or "soporte"
    soporte = Soporte(
        id=uuid.uuid4(),
        empresa_id=ctx.empresa.id,
        documento_id=documento.id,
        nombre=f"{base[:150]}.{extension}",
        tipo_mime=mime,
        tamano=len(contenido),
        sha256=hashlib.sha256(contenido).hexdigest(),
        creado_por=ctx.usuario.id,
    )
    ctx.db.add(soporte)
    ctx.auditar(
        "adjuntar",
        "documento",
        documento.id,
        codigo=documento.codigo,
        archivo=soporte.nombre,
        sha256=soporte.sha256,
    )
    ctx.db.flush()
    ruta = ruta_soporte(carpeta, soporte)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(contenido)
    try:
        ctx.db.commit()
    except Exception:
        ruta.unlink(missing_ok=True)
        raise
    return soporte


# ---------- Consultas ----------

_CARGA = (
    selectinload(Documento.tercero),
    selectinload(Documento.concepto),
    selectinload(Documento.pagos),
    selectinload(Documento.contrato),
    selectinload(Documento.partes).selectinload(ParteDocumento.concepto),
)


def documentos(ctx: Contexto, *filtros) -> list[Documento]:
    return list(
        ctx.db.scalars(
            ctx.listar(Documento, *filtros).options(*_CARGA).order_by(Documento.radicado.desc())
        )
    )


@dataclass
class Resumen:
    por_pagar: Decimal
    por_cobrar: Decimal
    vencido_por_pagar: Decimal
    vencido_por_cobrar: Decimal
    por_aprobar: list[Documento]
    proximos: list[Documento]
    sin_documento_soporte: list[Documento]
    sin_confirmar_recibo: list[Documento]
    pendientes: list[tuple[str, str]]


def resumen(ctx: Contexto) -> Resumen:
    vivos = documentos(ctx, Documento.estado.in_([Estado.RADICADA, Estado.APROBADA]))
    dia = hoy()

    def suma(clase: Clase, *, vencidos: bool = False) -> Decimal:
        return sum(
            (d.saldo for d in vivos if d.clase == clase and (not vencidos or d.vence < dia)),
            Decimal(0),
        )

    return Resumen(
        por_pagar=suma(Clase.POR_PAGAR),
        por_cobrar=suma(Clase.POR_COBRAR),
        vencido_por_pagar=suma(Clase.POR_PAGAR, vencidos=True),
        vencido_por_cobrar=suma(Clase.POR_COBRAR, vencidos=True),
        por_aprobar=[d for d in vivos if d.estado == Estado.RADICADA],
        proximos=sorted((d for d in vivos if d.saldo > 0), key=lambda d: d.vence)[:10],
        sin_documento_soporte=[d for d in vivos if d.falta_documento_soporte],
        sin_confirmar_recibo=[d for d in vivos if d.falta_confirmar_recibo],
        pendientes=_pendientes(ctx, dia),
    )


def _pendientes(ctx: Contexto, dia: date) -> list[tuple[str, str]]:
    """Avisos con el enlace donde se resuelven."""
    avisos = []
    for o in ctx.db.scalars(
        ctx.listar(
            Obligacion, Obligacion.cumplida.is_(None), Obligacion.vence <= dia + timedelta(days=15)
        ).order_by(Obligacion.vence)
    ):
        cuando = "venció" if o.vence < dia else "vence"
        avisos.append((f"{o.nombre}: {cuando} el {o.vence}", "/calendario"))

    def cuantos(modelo, *filtros) -> int:
        return ctx.db.scalar(
            select(func.count()).select_from(ctx.listar(modelo, *filtros).subquery())
        )

    facturas = sum(
        f.situacion == "pendiente"
        for f in ctx.db.scalars(
            ctx.listar(FacturaElectronica).options(selectinload(FacturaElectronica.documento))
        )
    )
    if facturas:
        avisos.append((f"Facturas electrónicas por registrar: {facturas}", "/facturas"))
    movimientos = cuantos(MovimientoBanco, *MovimientoBanco.abiertos())
    if movimientos:
        avisos.append((f"Movimientos del banco sin conciliar: {movimientos}", "/banco"))
    for p in ctx.db.scalars(ctx.listar(Programado, Programado.activo, Programado.error != "")):
        avisos.append((f"No se pudo registrar «{p.descripcion}»: {p.error}", "/programados"))
    for c in ctx.db.scalars(
        ctx.listar(Contrato, Contrato.activo, Contrato.fin <= dia + timedelta(days=30)).order_by(
            Contrato.fin
        )
    ):
        cuando = "terminó" if c.fin < dia else "termina"
        avisos.append((f"El contrato {c.numero} {cuando} el {c.fin}", f"/contratos/{c.id}"))
    return avisos


# ---------- Usuarios y empresa ----------


def crear_empresa(
    db: Session, *, nombre: str, nit: str, correo: str, nombre_usuario: str, clave: str
) -> tuple[Empresa, Usuario]:
    """Alta inicial, solo desde la línea de comandos."""
    empresa = Empresa(
        nombre=_texto(nombre, "el nombre", 200), nit=normalizar_identificacion("NIT", nit)
    )
    correo = normalizar_correo(correo)
    usuario = db.scalar(select(Usuario).where(Usuario.correo == correo))
    if usuario is None:
        usuario = Usuario(
            correo=correo,
            nombre=_texto(nombre_usuario, "el nombre", 200),
            clave_hash=cifrar_clave(clave),
            debe_cambiar_clave=False,
        )
    db.add_all([empresa, usuario])
    db.flush()
    db.add(Membresia(empresa_id=empresa.id, usuario_id=usuario.id, rol=Rol.ADMINISTRADOR))
    db.add(
        Auditoria(
            empresa_id=empresa.id,
            usuario_id=usuario.id,
            accion="crear",
            entidad="empresa",
            entidad_id=str(empresa.id),
            detalle={"nombre": empresa.nombre},
        )
    )
    db.commit()
    return empresa, usuario


def agregar_usuario(ctx: Contexto, *, correo: str, nombre: str, rol: Rol, clave: str) -> Usuario:
    ctx.exigir("administrar")
    try:
        correo = normalizar_correo(correo)
        usuario = ctx.db.scalar(select(Usuario).where(Usuario.correo == correo))
        if usuario is None:
            usuario = Usuario(
                correo=correo,
                nombre=_texto(nombre, "el nombre", 200),
                clave_hash=cifrar_clave(clave),
            )
    except ValueError as e:
        raise ErrorNegocio(str(e)) from e
    ctx.db.add(usuario)
    ctx.db.flush()
    if ctx.db.get(Membresia, (ctx.empresa.id, usuario.id)):
        raise ErrorNegocio("Esa persona ya está en la empresa")
    ctx.db.add(Membresia(empresa_id=ctx.empresa.id, usuario_id=usuario.id, rol=rol))
    ctx.auditar("crear", "usuario", usuario.id, correo=correo, rol=rol.value)
    ctx.db.commit()
    return usuario


def cambiar_membresia(ctx: Contexto, usuario_id: int, *, rol: Rol, activa: bool) -> None:
    ctx.exigir("administrar")
    if usuario_id == ctx.usuario.id:
        raise ErrorNegocio("No puedes cambiar tu propio acceso")
    membresia = ctx.db.get(Membresia, (ctx.empresa.id, usuario_id))
    if membresia is None:
        raise NoExiste
    membresia.rol, membresia.activa = rol, activa
    ctx.auditar("editar", "usuario", usuario_id, rol=rol.value, activa=activa)
    ctx.db.commit()


def cambiar_aprobaciones(ctx: Contexto, cantidad: int) -> None:
    ctx.exigir("administrar")
    aprobadores = ctx.db.scalar(
        select(func.count())
        .select_from(Membresia)
        .where(
            Membresia.empresa_id == ctx.empresa.id,
            Membresia.activa,
            Membresia.rol.in_([Rol.ADMINISTRADOR, Rol.APROBADOR]),
        )
    )
    if not 1 <= cantidad <= 5:
        raise ErrorNegocio("Escoge entre 1 y 5 aprobaciones")
    if cantidad > aprobadores:
        raise ErrorNegocio(f"Solo hay {aprobadores} persona(s) que pueden aprobar")
    ctx.empresa.aprobaciones_requeridas = cantidad
    ctx.auditar("editar", "empresa", ctx.empresa.id, aprobaciones_requeridas=cantidad)
    ctx.db.commit()
