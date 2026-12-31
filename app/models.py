"""Tablas. Todo dato de negocio lleva empresa_id.

Las llaves foráneas compuestas (empresa_id, x_id) hacen que PostgreSQL rechace
cualquier cruce de datos entre empresas, aunque el código se equivoque.
"""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

Dinero = Numeric(18, 2)
# Número de un documento programado mientras llega el del proveedor.
PROVISIONAL = "PROV-"


class Base(DeclarativeBase):
    pass


def enum_texto(clase: type[enum.Enum]) -> Enum:
    return Enum(
        clase,
        native_enum=False,
        length=20,
        create_constraint=True,
        name=clase.__name__.lower(),
        values_callable=lambda c: [m.value for m in c],
    )


class Rol(enum.StrEnum):
    ADMINISTRADOR = "administrador"
    OPERADOR = "operador"
    APROBADOR = "aprobador"
    CONTADOR = "contador"


class Clase(enum.StrEnum):
    POR_PAGAR = "por_pagar"
    POR_COBRAR = "por_cobrar"


class TipoDocumento(enum.StrEnum):
    CUENTA_COBRO = "cuenta_cobro"
    FACTURA_RECIBIDA = "factura_recibida"
    FACTURA_EMITIDA = "factura_emitida"


class Estado(enum.StrEnum):
    RADICADA = "radicada"
    APROBADA = "aprobada"
    RECHAZADA = "rechazada"
    ANULADA = "anulada"


class TipoConcepto(enum.StrEnum):
    GASTO = "gasto"
    INGRESO = "ingreso"
    BANCO = "banco"


class BaseRetencion(enum.StrEnum):
    SUBTOTAL = "subtotal"
    IVA = "iva"


class Empresa(Base):
    __tablename__ = "empresas"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(200))
    nit: Mapped[str] = mapped_column(String(20), unique=True)
    aprobaciones_requeridas: Mapped[int] = mapped_column(default=1)
    ultimo_radicado: Mapped[int] = mapped_column(default=0)
    ultimo_asiento: Mapped[int] = mapped_column(default=0, server_default="0")
    # Lo contabilizado hasta este día ya no cambia. Lo que llegue tarde entra en el siguiente.
    cerrado_hasta: Mapped[date | None]
    # Exonerada de salud, SENA e ICBF por el artículo 114-1 del Estatuto Tributario.
    exonerada_aportes: Mapped[bool] = mapped_column(default=True, server_default=true())
    # Parte de cada venta cobrada que se aparta. Sin definir, no se aparta nada.
    reserva_porcentaje: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))

    __table_args__ = (
        CheckConstraint("aprobaciones_requeridas BETWEEN 1 AND 5", name="ck_empresas_aprobaciones"),
        CheckConstraint("reserva_porcentaje BETWEEN 0 AND 100", name="ck_empresas_reserva"),
    )


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(primary_key=True)
    correo: Mapped[str] = mapped_column(String(254), unique=True)
    nombre: Mapped[str] = mapped_column(String(200))
    clave_hash: Mapped[str] = mapped_column(String(300))
    debe_cambiar_clave: Mapped[bool] = mapped_column(default=True)
    # Al cambiar la clave sube y deja sin efecto las sesiones abiertas.
    version_sesion: Mapped[int] = mapped_column(default=1)
    intentos_fallidos: Mapped[int] = mapped_column(default=0)
    bloqueado_hasta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Segundo paso. El secreto va cifrado y los códigos de recuperación, resumidos.
    totp_secreto: Mapped[str | None] = mapped_column(String(300))
    totp_activo: Mapped[bool] = mapped_column(default=False, server_default=false())
    totp_ultimo: Mapped[int | None]
    codigos_recuperacion: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")


class Membresia(Base):
    __tablename__ = "membresias"

    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), primary_key=True)
    rol: Mapped[Rol] = mapped_column(enum_texto(Rol))
    activa: Mapped[bool] = mapped_column(default=True)

    empresa: Mapped[Empresa] = relationship()
    usuario: Mapped[Usuario] = relationship()


class Tercero(Base):
    __tablename__ = "terceros"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tipo_identificacion: Mapped[str] = mapped_column(String(10))
    identificacion: Mapped[str] = mapped_column(String(20))
    nombre: Mapped[str] = mapped_column(String(200))
    correo: Mapped[str] = mapped_column(String(254), default="")
    obligado_a_facturar: Mapped[bool]
    datos_pago: Mapped[str] = mapped_column(String(300), default="")
    # Lo que la DIAN exige del cliente o vendedor en un documento electrónico.
    persona_natural: Mapped[bool] = mapped_column(default=False, server_default=false())
    direccion: Mapped[str] = mapped_column(String(200), default="", server_default="")
    municipio: Mapped[str] = mapped_column(String(5), default="", server_default="")
    codigo_postal: Mapped[str] = mapped_column(String(6), default="", server_default="")
    telefono: Mapped[str] = mapped_column(String(30), default="", server_default="")
    responsabilidades: Mapped[str] = mapped_column(
        String(60), default="R-99-PN", server_default="R-99-PN"
    )
    responsable_iva: Mapped[bool] = mapped_column(default=False, server_default=false())
    # La DIAN pide separados los nombres de las personas en la nómina y en la exógena.
    primer_nombre: Mapped[str] = mapped_column(String(60), default="", server_default="")
    otros_nombres: Mapped[str] = mapped_column(String(60), default="", server_default="")
    primer_apellido: Mapped[str] = mapped_column(String(60), default="", server_default="")
    segundo_apellido: Mapped[str] = mapped_column(String(60), default="", server_default="")

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "tipo_identificacion", "identificacion"),
    )


class Concepto(Base):
    """Producto o servicio, o cuenta de banco, atado a la cuenta contable que mueve.

    La cuenta la define el contador. Un ingreso es lo que se vende y un gasto, lo que se compra.
    """

    __tablename__ = "conceptos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tipo: Mapped[TipoConcepto] = mapped_column(enum_texto(TipoConcepto))
    nombre: Mapped[str] = mapped_column(String(120))
    cuenta: Mapped[str] = mapped_column(String(20), default="")
    activo: Mapped[bool] = mapped_column(default=True)
    # Solo para bancos y caja: lo que había antes del primer movimiento registrado.
    saldo_inicial: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0), server_default="0")
    # Solo para lo que se vende: lo que la factura propone. Sin precio, se escribe en cada una.
    codigo: Mapped[str] = mapped_column(String(30), default="", server_default="")
    unidad: Mapped[str] = mapped_column(String(3), default="94", server_default="94")
    precio: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0), server_default="0")
    # Recibe lo que se anula con nota crédito. Sin ella, se resta del ingreso.
    cuenta_devoluciones: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Como en ubl.TARIFAS_IVA: vacío es excluido.
    tarifa_iva: Mapped[str] = mapped_column(String(2), default="19", server_default="19")

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "tipo", "nombre"),
        CheckConstraint("precio >= 0", name="ck_conceptos_precio"),
        Index(
            "uq_conceptos_codigo",
            "empresa_id",
            "codigo",
            unique=True,
            postgresql_where="codigo <> ''",
        ),
    )


class Cuenta(Base):
    """Cuenta del plan contable. El código dice de quién depende: 110505 es parte de 1105."""

    __tablename__ = "cuentas"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    codigo: Mapped[str] = mapped_column(String(10))
    nombre: Mapped[str] = mapped_column(String(160))
    activa: Mapped[bool] = mapped_column(default=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "codigo"),
        CheckConstraint(
            "codigo ~ '^[1-9]([0-9]|[0-9]{3}|[0-9]{5}|[0-9]{7}|[0-9]{9})?$'",
            name="ck_cuentas_codigo",
        ),
    )


class TarifaRetencion(Base):
    """Tarifa con vigencia. Un cambio legal se registra como una tarifa nueva."""

    __tablename__ = "tarifas_retencion"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    nombre: Mapped[str] = mapped_column(String(120))
    base: Mapped[BaseRetencion] = mapped_column(enum_texto(BaseRetencion))
    porcentaje: Mapped[Decimal] = mapped_column(Numeric(7, 4))
    base_minima: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0))
    cuenta: Mapped[str] = mapped_column(String(20), default="")
    # Cuando el cliente nos la practica es un anticipo a favor, no una deuda.
    cuenta_a_favor: Mapped[str] = mapped_column(String(20), default="", server_default="")
    desde: Mapped[date]
    hasta: Mapped[date | None]

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        CheckConstraint("porcentaje > 0 AND porcentaje <= 100", name="ck_tarifas_porcentaje"),
        CheckConstraint("hasta IS NULL OR hasta >= desde", name="ck_tarifas_vigencia"),
    )


class Contrato(Base):
    """Contrato con un cliente. Agrupa lo que se factura, lo que cuesta y lo que se reserva."""

    __tablename__ = "contratos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tercero_id: Mapped[int]
    numero: Mapped[str] = mapped_column(String(60))
    objeto: Mapped[str] = mapped_column(Text)
    valor: Mapped[Decimal] = mapped_column(Dinero)
    inicio: Mapped[date]
    fin: Mapped[date]
    # Vacío: usa el porcentaje general de la empresa.
    reserva_porcentaje: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    activo: Mapped[bool] = mapped_column(default=True)

    tercero: Mapped[Tercero] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "tercero_id", "numero"),
        ForeignKeyConstraint(["empresa_id", "tercero_id"], ["terceros.empresa_id", "terceros.id"]),
        CheckConstraint("valor > 0", name="ck_contratos_valor"),
        CheckConstraint("fin >= inicio", name="ck_contratos_fechas"),
        CheckConstraint("reserva_porcentaje BETWEEN 0 AND 100", name="ck_contratos_reserva"),
    )


class Documento(Base):
    __tablename__ = "documentos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    radicado: Mapped[int]
    # Viene del formulario: evita registrar dos veces el mismo envío.
    ficha: Mapped[uuid.UUID]
    clase: Mapped[Clase] = mapped_column(enum_texto(Clase))
    tipo: Mapped[TipoDocumento] = mapped_column(enum_texto(TipoDocumento))
    estado: Mapped[Estado] = mapped_column(enum_texto(Estado))
    tercero_id: Mapped[int]
    concepto_id: Mapped[int]
    contrato_id: Mapped[int | None]
    numero: Mapped[str] = mapped_column(String(40))
    descripcion: Mapped[str] = mapped_column(Text)
    fecha: Mapped[date]
    vence: Mapped[date]
    subtotal: Mapped[Decimal] = mapped_column(Dinero)
    iva: Mapped[Decimal] = mapped_column(Dinero)
    total_retenciones: Mapped[Decimal] = mapped_column(Dinero)
    neto: Mapped[Decimal] = mapped_column(Dinero)
    documento_soporte: Mapped[str] = mapped_column(String(40), default="")
    # Día en que se confirmó en la DIAN el recibo de una factura a crédito y de lo comprado.
    recibo_confirmado: Mapped[date | None]
    # Lo registró una tarea, no una persona.
    automatico: Mapped[bool] = mapped_column(default=False, server_default=false())
    motivo: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tercero: Mapped[Tercero] = relationship(viewonly=True)
    concepto: Mapped[Concepto] = relationship(viewonly=True)
    contrato: Mapped[Contrato | None] = relationship(viewonly=True)
    factura: Mapped["FacturaElectronica | None"] = relationship(viewonly=True)
    retenciones: Mapped[list["Retencion"]] = relationship(
        cascade="all, delete-orphan", order_by="Retencion.id"
    )
    partes: Mapped[list["ParteDocumento"]] = relationship(
        cascade="all, delete-orphan", order_by="ParteDocumento.id"
    )
    aprobaciones: Mapped[list["Aprobacion"]] = relationship(
        cascade="all, delete-orphan", order_by="Aprobacion.id"
    )
    pagos: Mapped[list["Pago"]] = relationship(order_by="Pago.id", viewonly=True)
    soportes: Mapped[list["Soporte"]] = relationship(order_by="Soporte.creado_en", viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "radicado"),
        UniqueConstraint("empresa_id", "ficha"),
        ForeignKeyConstraint(["empresa_id", "tercero_id"], ["terceros.empresa_id", "terceros.id"]),
        ForeignKeyConstraint(
            ["empresa_id", "concepto_id"], ["conceptos.empresa_id", "conceptos.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "contrato_id"], ["contratos.empresa_id", "contratos.id"]
        ),
        CheckConstraint("subtotal > 0 AND iva >= 0 AND neto > 0", name="ck_documentos_valores"),
        CheckConstraint("neto = subtotal + iva - total_retenciones", name="ck_documentos_neto"),
        CheckConstraint("vence >= fecha", name="ck_documentos_vence"),
        # El mismo número del mismo tercero no puede estar vivo dos veces.
        Index(
            "uq_documentos_numero_vivo",
            "empresa_id",
            "tercero_id",
            "tipo",
            "numero",
            unique=True,
            postgresql_where="estado IN ('radicada', 'aprobada')",
        ),
    )

    @property
    def codigo(self) -> str:
        return f"{'CXP' if self.clase == Clase.POR_PAGAR else 'CXC'}-{self.radicado:05d}"

    @property
    def reparto(self) -> list[tuple[Concepto, Decimal]]:
        """Cuánto del subtotal es de cada producto."""
        if not self.partes:
            return [(self.concepto, self.subtotal)]
        return [(x.concepto, x.valor) for x in self.partes]

    @property
    def pagado(self) -> Decimal:
        return sum((p.valor for p in self.pagos), Decimal(0))

    @property
    def saldo(self) -> Decimal:
        return self.neto - self.pagado if self.estado == Estado.APROBADA else Decimal(0)

    @property
    def situacion(self) -> str:
        """Estado que ve el usuario: combina la aprobación con los pagos."""
        if self.estado != Estado.APROBADA:
            return self.estado.value
        if self.saldo == 0:
            return "pagada"
        return "abonada" if self.pagado else "pendiente"

    @property
    def falta_documento_soporte(self) -> bool:
        return (
            self.tipo == TipoDocumento.CUENTA_COBRO
            and self.estado in (Estado.RADICADA, Estado.APROBADA)
            and not self.documento_soporte
        )

    @property
    def falta_confirmar_recibo(self) -> bool:
        return (
            self.tipo == TipoDocumento.FACTURA_RECIBIDA
            and self.estado in (Estado.RADICADA, Estado.APROBADA)
            and self.vence > self.fecha
            and self.recibo_confirmado is None
        )

    @property
    def provisional(self) -> bool:
        return self.numero.startswith(PROVISIONAL)


class ParteDocumento(Base):
    """Reparto del subtotal cuando una factura lleva varios productos."""

    __tablename__ = "partes_documento"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    documento_id: Mapped[int]
    concepto_id: Mapped[int]
    valor: Mapped[Decimal] = mapped_column(Dinero)

    concepto: Mapped[Concepto] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("documento_id", "concepto_id"),
        ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "concepto_id"], ["conceptos.empresa_id", "conceptos.id"]
        ),
        CheckConstraint("valor > 0", name="ck_partes_documento_valor"),
    )


class Retencion(Base):
    """Copia de la tarifa aplicada, para que un cambio futuro no altere lo registrado."""

    __tablename__ = "retenciones"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    documento_id: Mapped[int]
    tarifa_id: Mapped[int]
    nombre: Mapped[str] = mapped_column(String(120))
    cuenta: Mapped[str] = mapped_column(String(20))
    cuenta_a_favor: Mapped[str] = mapped_column(String(20), default="", server_default="")
    base: Mapped[Decimal] = mapped_column(Dinero)
    porcentaje: Mapped[Decimal] = mapped_column(Numeric(7, 4))
    valor: Mapped[Decimal] = mapped_column(Dinero)

    __table_args__ = (
        UniqueConstraint("documento_id", "tarifa_id"),
        ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "tarifa_id"], ["tarifas_retencion.empresa_id", "tarifas_retencion.id"]
        ),
    )


class Aprobacion(Base):
    __tablename__ = "aprobaciones"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    documento_id: Mapped[int]
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    usuario: Mapped[Usuario] = relationship()

    __table_args__ = (
        UniqueConstraint("documento_id", "usuario_id"),
        ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
    )


class Pago(Base):
    """Pago hecho o recibido. No se edita ni se borra: se reversa con un valor negativo."""

    __tablename__ = "pagos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    documento_id: Mapped[int]
    ficha: Mapped[uuid.UUID]
    banco_id: Mapped[int]
    fecha: Mapped[date]
    valor: Mapped[Decimal] = mapped_column(Dinero)
    referencia: Mapped[str] = mapped_column(String(80))
    reversa_de: Mapped[int | None] = mapped_column(ForeignKey("pagos.id"), unique=True)
    motivo: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    documento: Mapped[Documento] = relationship(viewonly=True)
    banco: Mapped[Concepto] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "ficha"),
        ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
        ForeignKeyConstraint(["empresa_id", "banco_id"], ["conceptos.empresa_id", "conceptos.id"]),
        CheckConstraint(
            "(reversa_de IS NULL AND valor > 0) OR (reversa_de IS NOT NULL AND valor < 0)",
            name="ck_pagos_signo",
        ),
    )


class Soporte(Base):
    __tablename__ = "soportes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    documento_id: Mapped[int]
    nombre: Mapped[str] = mapped_column(String(200))
    tipo_mime: Mapped[str] = mapped_column(String(60))
    tamano: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
    )


class Auditoria(Base):
    """Quién hizo qué y cuándo. Un disparador de la base impide editarla o borrarla."""

    __tablename__ = "auditoria"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), index=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    accion: Mapped[str] = mapped_column(String(60))
    entidad: Mapped[str] = mapped_column(String(40))
    entidad_id: Mapped[str] = mapped_column(String(40))
    detalle: Mapped[dict] = mapped_column(JSON)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    usuario: Mapped[Usuario | None] = relationship()


class FacturaElectronica(Base):
    """XML recibido de la DIAN. Queda en la bandeja hasta que se registra como documento."""

    __tablename__ = "facturas_electronicas"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    cufe: Mapped[str] = mapped_column(String(96))
    tipo: Mapped[TipoDocumento] = mapped_column(enum_texto(TipoDocumento))
    numero: Mapped[str] = mapped_column(String(40))
    tipo_identificacion: Mapped[str] = mapped_column(String(10))
    identificacion: Mapped[str] = mapped_column(String(20))
    nombre: Mapped[str] = mapped_column(String(200))
    correo: Mapped[str] = mapped_column(String(254), default="")
    descripcion: Mapped[str] = mapped_column(Text)
    fecha: Mapped[date]
    vence: Mapped[date]
    subtotal: Mapped[Decimal] = mapped_column(Dinero)
    iva: Mapped[Decimal] = mapped_column(Dinero)
    # Parte del subtotal que no es la suma de las líneas: impoconsumo, cargos o descuentos.
    otros: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0))
    nota: Mapped[str] = mapped_column(Text, default="")
    descartada: Mapped[bool] = mapped_column(default=False)
    documento_id: Mapped[int | None] = mapped_column(unique=True)
    xml: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    pdf: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    tiene_pdf: Mapped[bool] = mapped_column(default=False)
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    documento: Mapped[Documento | None] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "cufe"),
        ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
    )

    @property
    def situacion(self) -> str:
        if self.documento and self.documento.estado in (Estado.RADICADA, Estado.APROBADA):
            return "registrada"
        return "descartada" if self.descartada else "pendiente"


class Extracto(Base):
    __tablename__ = "extractos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    banco_id: Mapped[int]
    nombre: Mapped[str] = mapped_column(String(200))
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    banco: Mapped[Concepto] = relationship(viewonly=True)
    movimientos: Mapped[list["MovimientoBanco"]] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        ForeignKeyConstraint(["empresa_id", "banco_id"], ["conceptos.empresa_id", "conceptos.id"]),
    )


class MovimientoBanco(Base):
    """Una línea del extracto. Se concilia con un pago o se explica con un motivo."""

    __tablename__ = "movimientos_banco"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    extracto_id: Mapped[int]
    banco_id: Mapped[int]
    fecha: Mapped[date]
    descripcion: Mapped[str] = mapped_column(String(300))
    referencia: Mapped[str] = mapped_column(String(80), default="")
    # Positivo si entró dinero, negativo si salió.
    valor: Mapped[Decimal] = mapped_column(Dinero)
    huella: Mapped[str] = mapped_column(String(64))
    pago_id: Mapped[int | None] = mapped_column(unique=True)
    caja_id: Mapped[int | None]
    motivo: Mapped[str] = mapped_column(String(300), default="")

    banco: Mapped[Concepto] = relationship(viewonly=True)
    pago: Mapped[Pago | None] = relationship(viewonly=True)
    caja: Mapped["MovimientoCaja | None"] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "banco_id", "huella"),
        ForeignKeyConstraint(
            ["empresa_id", "extracto_id"], ["extractos.empresa_id", "extractos.id"]
        ),
        ForeignKeyConstraint(["empresa_id", "banco_id"], ["conceptos.empresa_id", "conceptos.id"]),
        ForeignKeyConstraint(["empresa_id", "pago_id"], ["pagos.empresa_id", "pagos.id"]),
        CheckConstraint("valor <> 0", name="ck_movimientos_valor"),
        ForeignKeyConstraint(
            ["empresa_id", "caja_id"], ["movimientos_caja.empresa_id", "movimientos_caja.id"]
        ),
        # Un traslado respalda dos líneas: la del banco de donde sale y la del que recibe.
        UniqueConstraint("caja_id", "banco_id", name="uq_movimientos_caja"),
        CheckConstraint(
            "num_nonnulls(pago_id, caja_id, NULLIF(motivo, '')) <= 1", name="ck_movimientos_cierre"
        ),
    )

    @classmethod
    def abiertos(cls) -> tuple:
        """Filtros de lo que falta por conciliar."""
        return cls.pago_id.is_(None), cls.caja_id.is_(None), cls.motivo == ""

    @property
    def conciliado(self) -> bool:
        return bool(self.pago_id or self.caja_id or self.motivo)


class MovimientoReserva(Base):
    """Libro de la reserva. Igual que los pagos, no se edita ni se borra."""

    __tablename__ = "movimientos_reserva"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    contrato_id: Mapped[int | None]
    pago_id: Mapped[int | None] = mapped_column(unique=True)
    valor: Mapped[Decimal] = mapped_column(Dinero)
    motivo: Mapped[str] = mapped_column(String(300))
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    contrato: Mapped[Contrato | None] = relationship(viewonly=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["empresa_id", "contrato_id"], ["contratos.empresa_id", "contratos.id"]
        ),
        ForeignKeyConstraint(["empresa_id", "pago_id"], ["pagos.empresa_id", "pagos.id"]),
        CheckConstraint("valor <> 0", name="ck_reserva_valor"),
    )


class Programado(Base):
    """Cuenta por pagar que se repite cada mes. La tarea diaria la registra sin aprobarla."""

    __tablename__ = "programados"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tipo: Mapped[TipoDocumento] = mapped_column(enum_texto(TipoDocumento))
    tercero_id: Mapped[int]
    concepto_id: Mapped[int]
    descripcion: Mapped[str] = mapped_column(String(300))
    subtotal: Mapped[Decimal] = mapped_column(Dinero)
    iva: Mapped[Decimal] = mapped_column(Dinero)
    dia: Mapped[int]
    plazo: Mapped[int] = mapped_column(default=0)
    desde: Mapped[date]
    hasta: Mapped[date | None]
    activo: Mapped[bool] = mapped_column(default=True)
    error: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))

    tercero: Mapped[Tercero] = relationship(viewonly=True)
    concepto: Mapped[Concepto] = relationship(viewonly=True)

    __table_args__ = (
        ForeignKeyConstraint(["empresa_id", "tercero_id"], ["terceros.empresa_id", "terceros.id"]),
        ForeignKeyConstraint(
            ["empresa_id", "concepto_id"], ["conceptos.empresa_id", "conceptos.id"]
        ),
        # Hasta el 28 para que exista en todos los meses.
        CheckConstraint("dia BETWEEN 1 AND 28", name="ck_programados_dia"),
        CheckConstraint("plazo BETWEEN 0 AND 180", name="ck_programados_plazo"),
        CheckConstraint("subtotal > 0 AND iva >= 0", name="ck_programados_valores"),
    )


class Obligacion(Base):
    """Fecha del calendario tributario o legal. La escribe el contador."""

    __tablename__ = "obligaciones"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    nombre: Mapped[str] = mapped_column(String(160))
    vence: Mapped[date]
    cumplida: Mapped[date | None]


# ---------- Documentos electrónicos que emite la empresa ----------


class TipoEmitido(enum.StrEnum):
    FACTURA = "factura"
    SOPORTE = "soporte"
    NOTA_CREDITO = "nota_credito"
    NOTA_AJUSTE = "nota_ajuste"

    @property
    def es_nota(self) -> bool:
        return self in (TipoEmitido.NOTA_CREDITO, TipoEmitido.NOTA_AJUSTE)

    @property
    def es_compra(self) -> bool:
        """En el documento soporte, quien lo emite es el comprador."""
        return self in (TipoEmitido.SOPORTE, TipoEmitido.NOTA_AJUSTE)


class EstadoEmitido(enum.StrEnum):
    FIRMADO = "firmado"
    ENVIADO = "enviado"
    ACEPTADO = "aceptado"
    RECHAZADO = "rechazado"


class DatosFiscales(Base):
    """Lo que necesita la empresa para emitir. PIN, claves y certificado van cifrados."""

    __tablename__ = "datos_fiscales"

    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), primary_key=True)
    direccion: Mapped[str] = mapped_column(String(200), default="")
    municipio: Mapped[str] = mapped_column(String(5), default="")
    codigo_postal: Mapped[str] = mapped_column(String(6), default="")
    telefono: Mapped[str] = mapped_column(String(30), default="")
    correo: Mapped[str] = mapped_column(String(254), default="")
    responsabilidades: Mapped[str] = mapped_column(String(60), default="R-99-PN")
    responsable_iva: Mapped[bool] = mapped_column(default=True)
    # 2 es el ambiente de pruebas de la DIAN y 1 el de producción.
    ambiente: Mapped[str] = mapped_column(String(1), default="2")
    software_id: Mapped[str] = mapped_column(String(40), default="")
    pin: Mapped[str] = mapped_column(String(300), default="")
    set_pruebas: Mapped[str] = mapped_column(String(60), default="")
    certificado: Mapped[str] = mapped_column(Text, default="", deferred=True)
    clave_certificado: Mapped[str] = mapped_column(String(500), default="", deferred=True)
    titular: Mapped[str] = mapped_column(String(300), default="")
    certificado_vence: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    certificado_de_prueba: Mapped[bool] = mapped_column(default=False)
    # La nómina electrónica se registra y se habilita aparte de la factura.
    nomina_ambiente: Mapped[str] = mapped_column(String(1), default="2", server_default="2")
    nomina_software_id: Mapped[str] = mapped_column(String(40), default="", server_default="")
    nomina_pin: Mapped[str] = mapped_column(String(300), default="", server_default="")
    nomina_set_pruebas: Mapped[str] = mapped_column(String(60), default="", server_default="")

    __table_args__ = (
        CheckConstraint(
            "ambiente IN ('1', '2') AND nomina_ambiente IN ('1', '2')", name="ck_fiscales_ambiente"
        ),
    )


class Numeracion(Base):
    """Rango de números autorizado por la DIAN. Las notas llevan uno propio, sin autorización."""

    __tablename__ = "numeraciones"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tipo: Mapped[TipoEmitido] = mapped_column(enum_texto(TipoEmitido))
    ambiente: Mapped[str] = mapped_column(String(1))
    prefijo: Mapped[str] = mapped_column(String(4))
    autorizacion: Mapped[str] = mapped_column(String(20), default="")
    desde: Mapped[int] = mapped_column(BigInteger)
    hasta: Mapped[int] = mapped_column(BigInteger)
    inicio: Mapped[date]
    fin: Mapped[date]
    clave_tecnica: Mapped[str] = mapped_column(String(300), default="")
    siguiente: Mapped[int] = mapped_column(BigInteger)
    activa: Mapped[bool] = mapped_column(default=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "ambiente", "tipo", "prefijo", "desde"),
        Index(
            "uq_numeraciones_activa",
            "empresa_id",
            "ambiente",
            "tipo",
            unique=True,
            postgresql_where="activa",
        ),
        CheckConstraint("desde > 0 AND hasta >= desde", name="ck_numeraciones_rango"),
        CheckConstraint("siguiente BETWEEN desde AND hasta + 1", name="ck_numeraciones_siguiente"),
        CheckConstraint("fin >= inicio", name="ck_numeraciones_fechas"),
        CheckConstraint("ambiente IN ('1', '2')", name="ck_numeraciones_ambiente"),
    )


class Emitido(Base):
    """Factura, documento soporte o nota que la empresa firmó. Aceptado por la DIAN, no cambia."""

    __tablename__ = "emitidos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    ficha: Mapped[uuid.UUID]
    tipo: Mapped[TipoEmitido] = mapped_column(enum_texto(TipoEmitido))
    ambiente: Mapped[str] = mapped_column(String(1))
    numeracion_id: Mapped[int]
    numero: Mapped[str] = mapped_column(String(20))
    tercero_id: Mapped[int]
    concepto_id: Mapped[int | None]
    contrato_id: Mapped[int | None]
    # Retenciones que practica el cliente. No van en la factura: sirven para la cartera.
    tarifas: Mapped[list[int]] = mapped_column(JSON, default=list)
    documento_id: Mapped[int | None]
    referencia_id: Mapped[int | None]
    momento: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    vence: Mapped[date]
    medio_pago: Mapped[str] = mapped_column(String(3))
    nota: Mapped[str] = mapped_column(Text, default="")
    lineas: Mapped[list[dict]] = mapped_column(JSON)
    subtotal: Mapped[Decimal] = mapped_column(Dinero)
    iva: Mapped[Decimal] = mapped_column(Dinero)
    total: Mapped[Decimal] = mapped_column(Dinero)
    codigo: Mapped[str] = mapped_column(String(96))
    # Firmado con un certificado que no respalda ninguna entidad.
    de_prueba: Mapped[bool]
    xml: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    pdf: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    estado: Mapped[EstadoEmitido] = mapped_column(enum_texto(EstadoEmitido))
    seguimiento: Mapped[str] = mapped_column(String(100), default="")
    respuesta: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tercero: Mapped[Tercero] = relationship(viewonly=True)
    documento: Mapped[Documento | None] = relationship(viewonly=True)
    referencia: Mapped["Emitido | None"] = relationship(
        viewonly=True,
        primaryjoin="foreign(Emitido.referencia_id) == remote(Emitido.id)",
    )
    nota_que_anula: Mapped["Emitido | None"] = relationship(
        viewonly=True,
        uselist=False,
        primaryjoin="Emitido.id == foreign(remote(Emitido.referencia_id))",
    )

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "ficha"),
        UniqueConstraint("empresa_id", "ambiente", "tipo", "numero"),
        # Una sola nota por documento, porque la nota lo anula completo.
        UniqueConstraint("empresa_id", "referencia_id"),
        ForeignKeyConstraint(
            ["empresa_id", "numeracion_id"], ["numeraciones.empresa_id", "numeraciones.id"]
        ),
        ForeignKeyConstraint(["empresa_id", "tercero_id"], ["terceros.empresa_id", "terceros.id"]),
        ForeignKeyConstraint(
            ["empresa_id", "concepto_id"], ["conceptos.empresa_id", "conceptos.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "contrato_id"], ["contratos.empresa_id", "contratos.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "referencia_id"], ["emitidos.empresa_id", "emitidos.id"]
        ),
        CheckConstraint("total = subtotal + iva AND subtotal > 0", name="ck_emitidos_valores"),
    )


# ---------- Contabilidad ----------


class TipoCaja(enum.StrEnum):
    ENTRADA = "entrada"
    SALIDA = "salida"
    TRASLADO = "traslado"


class MovimientoCaja(Base):
    """Dinero que entra, sale o pasa de una cuenta a otra sin factura ni cuenta de cobro.

    Igual que un pago, no se edita ni se borra: se reversa.
    """

    __tablename__ = "movimientos_caja"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    ficha: Mapped[uuid.UUID]
    tipo: Mapped[TipoCaja] = mapped_column(enum_texto(TipoCaja))
    fecha: Mapped[date]
    banco_id: Mapped[int]
    destino_id: Mapped[int | None]
    tercero_id: Mapped[int | None]
    valor: Mapped[Decimal] = mapped_column(Dinero)
    # Cuentas que explican el dinero: [{"cuenta": "530505", "valor": "4000.00", "tercero_id": 1}].
    contrapartidas: Mapped[list[dict]] = mapped_column(JSON, default=list)
    descripcion: Mapped[str] = mapped_column(String(300))
    referencia: Mapped[str] = mapped_column(String(80), default="")
    reversa_de: Mapped[int | None] = mapped_column(ForeignKey("movimientos_caja.id"), unique=True)
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    banco: Mapped[Concepto] = relationship(
        viewonly=True, primaryjoin="foreign(MovimientoCaja.banco_id) == Concepto.id"
    )
    destino: Mapped[Concepto | None] = relationship(
        viewonly=True, primaryjoin="foreign(MovimientoCaja.destino_id) == Concepto.id"
    )
    tercero: Mapped[Tercero | None] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "ficha"),
        ForeignKeyConstraint(["empresa_id", "banco_id"], ["conceptos.empresa_id", "conceptos.id"]),
        ForeignKeyConstraint(
            ["empresa_id", "destino_id"], ["conceptos.empresa_id", "conceptos.id"]
        ),
        ForeignKeyConstraint(["empresa_id", "tercero_id"], ["terceros.empresa_id", "terceros.id"]),
        CheckConstraint(
            "(reversa_de IS NULL AND valor > 0) OR (reversa_de IS NOT NULL AND valor < 0)",
            name="ck_caja_signo",
        ),
        CheckConstraint(
            "(tipo = 'traslado') = (destino_id IS NOT NULL)"
            " AND destino_id IS DISTINCT FROM banco_id",
            name="ck_caja_destino",
        ),
    )


class CuentaDeSistema(Base):
    """Cuenta que usa el sistema para algo fijo, por ejemplo los clientes o el IVA."""

    __tablename__ = "cuentas_de_sistema"

    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), primary_key=True)
    papel: Mapped[str] = mapped_column(String(40), primary_key=True)
    cuenta: Mapped[str] = mapped_column(String(10))

    __table_args__ = (
        ForeignKeyConstraint(["empresa_id", "cuenta"], ["cuentas.empresa_id", "cuentas.codigo"]),
    )


class TipoAsiento(enum.StrEnum):
    DOCUMENTO = "documento"
    ANULACION = "anulacion"
    PAGO = "pago"
    CAJA = "caja"
    NOMINA = "nomina"
    ANULACION_NOMINA = "anulacion_nomina"
    MANUAL = "manual"
    REVERSO = "reverso"
    CIERRE = "cierre"


class Asiento(Base):
    """Comprobante de contabilidad. Un disparador exige que cuadre e impide cambiarlo."""

    __tablename__ = "asientos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    numero: Mapped[int]
    tipo: Mapped[TipoAsiento] = mapped_column(enum_texto(TipoAsiento))
    # Registro que lo produjo. En un reverso, el asiento que deshace; en un cierre, el año.
    origen_id: Mapped[int | None]
    ficha: Mapped[uuid.UUID | None]
    fecha: Mapped[date]
    descripcion: Mapped[str] = mapped_column(String(300))
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    partidas: Mapped[list["Partida"]] = relationship(order_by="Partida.id")
    usuario: Mapped[Usuario | None] = relationship()

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "numero"),
        UniqueConstraint("empresa_id", "tipo", "origen_id"),
        UniqueConstraint("empresa_id", "ficha"),
        CheckConstraint("(tipo = 'manual') = (origen_id IS NULL)", name="ck_asientos_origen"),
    )


class Partida(Base):
    __tablename__ = "partidas"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    asiento_id: Mapped[int]
    cuenta: Mapped[str] = mapped_column(String(10))
    tercero_id: Mapped[int | None]
    detalle: Mapped[str] = mapped_column(String(200), default="")
    debito: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0))
    credito: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0))

    asiento: Mapped[Asiento] = relationship(viewonly=True)
    tercero: Mapped[Tercero | None] = relationship(viewonly=True)

    __table_args__ = (
        ForeignKeyConstraint(["empresa_id", "asiento_id"], ["asientos.empresa_id", "asientos.id"]),
        ForeignKeyConstraint(["empresa_id", "cuenta"], ["cuentas.empresa_id", "cuentas.codigo"]),
        ForeignKeyConstraint(["empresa_id", "tercero_id"], ["terceros.empresa_id", "terceros.id"]),
        Index("ix_partidas_cuenta", "empresa_id", "cuenta"),
        Index("ix_partidas_asiento", "asiento_id"),
        CheckConstraint(
            "debito >= 0 AND credito >= 0 AND (debito = 0) <> (credito = 0)",
            name="ck_partidas_valor",
        ),
    )


# ---------- Nómina ----------


class Empleado(Base):
    """Un contrato de trabajo. Si la persona vuelve a entrar, es otro."""

    __tablename__ = "empleados"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tercero_id: Mapped[int]
    cargo: Mapped[str] = mapped_column(String(120))
    tipo_contrato: Mapped[str] = mapped_column(String(20))
    inicio: Mapped[date]
    fin: Mapped[date | None]
    salario: Mapped[Decimal] = mapped_column(Dinero)
    integral: Mapped[bool]
    riesgo: Mapped[int]
    auxilio: Mapped[bool]
    pensionado: Mapped[bool]
    dependientes: Mapped[bool]
    # Deducciones mensuales de la retención en la fuente que el empleado certificó.
    vivienda: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0))
    prepagada: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0))
    eps: Mapped[str] = mapped_column(String(80), default="")
    fondo_pension: Mapped[str] = mapped_column(String(80), default="")
    fondo_cesantias: Mapped[str] = mapped_column(String(80), default="")

    tercero: Mapped[Tercero] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        ForeignKeyConstraint(["empresa_id", "tercero_id"], ["terceros.empresa_id", "terceros.id"]),
        CheckConstraint("salario > 0 AND (fin IS NULL OR fin >= inicio)", name="ck_empleados"),
        CheckConstraint("riesgo BETWEEN 1 AND 5", name="ck_empleados_riesgo"),
    )


class TipoNomina(enum.StrEnum):
    MENSUAL = "mensual"
    PRIMA = "prima"
    CESANTIAS = "cesantias"
    FINAL = "final"


class EstadoNomina(enum.StrEnum):
    BORRADOR = "borrador"
    APROBADA = "aprobada"
    ANULADA = "anulada"


class Nomina(Base):
    __tablename__ = "nominas"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tipo: Mapped[TipoNomina] = mapped_column(enum_texto(TipoNomina))
    desde: Mapped[date]
    hasta: Mapped[date]
    estado: Mapped[EstadoNomina] = mapped_column(
        enum_texto(EstadoNomina), default=EstadoNomina.BORRADOR
    )
    motivo: Mapped[str] = mapped_column(String(300), default="")
    # Pago de la seguridad social o consignación de las cesantías.
    planilla_caja_id: Mapped[int | None]
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    aprobado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    aprobado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    volantes: Mapped[list["Volante"]] = relationship(
        order_by="Volante.id", cascade="all, delete-orphan"
    )
    creador: Mapped[Usuario] = relationship(foreign_keys=[creado_por])
    aprobador: Mapped[Usuario | None] = relationship(foreign_keys=[aprobado_por])

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        ForeignKeyConstraint(
            ["empresa_id", "planilla_caja_id"],
            ["movimientos_caja.empresa_id", "movimientos_caja.id"],
        ),
        Index(
            "uq_nominas_periodo", "empresa_id", "tipo", "hasta", unique=True,
            postgresql_where=text("estado <> 'anulada' AND tipo <> 'final'"),
        ),
        CheckConstraint("hasta >= desde", name="ck_nominas_periodo"),
    )  # fmt: skip


class Volante(Base):
    """Lo de un empleado en una nómina. Guarda los cálculos como quedaron ese día."""

    __tablename__ = "volantes"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    nomina_id: Mapped[int]
    empleado_id: Mapped[int]
    novedades: Mapped[dict] = mapped_column(JSON, default=dict)
    calculo: Mapped[dict] = mapped_column(JSON, default=dict)
    neto: Mapped[Decimal] = mapped_column(Dinero, default=Decimal(0))
    caja_id: Mapped[int | None]

    nomina: Mapped[Nomina] = relationship(viewonly=True)
    empleado: Mapped[Empleado] = relationship(viewonly=True)

    __table_args__ = (
        UniqueConstraint("nomina_id", "empleado_id"),
        ForeignKeyConstraint(["empresa_id", "nomina_id"], ["nominas.empresa_id", "nominas.id"]),
        ForeignKeyConstraint(
            ["empresa_id", "empleado_id"], ["empleados.empresa_id", "empleados.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "caja_id"], ["movimientos_caja.empresa_id", "movimientos_caja.id"]
        ),
        CheckConstraint("neto >= 0", name="ck_volantes_neto"),
    )


class TipoNominaElectronica(enum.StrEnum):
    INDIVIDUAL = "individual"
    REEMPLAZAR = "reemplazar"
    ELIMINAR = "eliminar"


class NominaElectronica(Base):
    """Soporte de pago que se informa a la DIAN: uno por contrato y mes, y sus notas de ajuste."""

    __tablename__ = "nominas_electronicas"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    empleado_id: Mapped[int]
    ano: Mapped[int]
    mes: Mapped[int]
    tipo: Mapped[TipoNominaElectronica] = mapped_column(enum_texto(TipoNominaElectronica))
    ambiente: Mapped[str] = mapped_column(String(1))
    prefijo: Mapped[str] = mapped_column(String(4))
    consecutivo: Mapped[int]
    numero: Mapped[str] = mapped_column(String(20))
    predecesor_id: Mapped[int | None]
    momento: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Lo que se informó, para saber si la nómina cambió después.
    contenido: Mapped[dict] = mapped_column(JSON)
    devengado: Mapped[Decimal] = mapped_column(Dinero)
    deducido: Mapped[Decimal] = mapped_column(Dinero)
    nota: Mapped[str] = mapped_column(String(300), default="")
    codigo: Mapped[str] = mapped_column(String(96))
    de_prueba: Mapped[bool]
    xml: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    estado: Mapped[EstadoEmitido] = mapped_column(enum_texto(EstadoEmitido))
    seguimiento: Mapped[str] = mapped_column(String(100), default="")
    respuesta: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    empleado: Mapped[Empleado] = relationship(viewonly=True)
    predecesor: Mapped["NominaElectronica | None"] = relationship(
        viewonly=True,
        primaryjoin="foreign(NominaElectronica.predecesor_id) == remote(NominaElectronica.id)",
    )

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "ambiente", "numero"),
        # Cada documento tiene una sola nota encima.
        UniqueConstraint("empresa_id", "predecesor_id"),
        ForeignKeyConstraint(
            ["empresa_id", "empleado_id"], ["empleados.empresa_id", "empleados.id"]
        ),
        ForeignKeyConstraint(
            ["empresa_id", "predecesor_id"],
            ["nominas_electronicas.empresa_id", "nominas_electronicas.id"],
        ),
        CheckConstraint(
            "(tipo = 'individual') = (predecesor_id IS NULL)", name="ck_nominas_electronicas_nota"
        ),
        CheckConstraint(
            "mes BETWEEN 1 AND 12 AND devengado >= 0 AND deducido >= 0",
            name="ck_nominas_electronicas",
        ),
    )
