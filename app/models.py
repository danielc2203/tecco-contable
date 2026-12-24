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
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

Dinero = Numeric(18, 2)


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

    __table_args__ = (
        CheckConstraint("aprobaciones_requeridas BETWEEN 1 AND 5", name="ck_empresas_aprobaciones"),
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

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "tipo_identificacion", "identificacion"),
    )


class Concepto(Base):
    """Clasificación contable de un movimiento. La cuenta la define el contador."""

    __tablename__ = "conceptos"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"))
    tipo: Mapped[TipoConcepto] = mapped_column(enum_texto(TipoConcepto))
    nombre: Mapped[str] = mapped_column(String(120))
    cuenta: Mapped[str] = mapped_column(String(20), default="")
    activo: Mapped[bool] = mapped_column(default=True)

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        UniqueConstraint("empresa_id", "tipo", "nombre"),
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
    desde: Mapped[date]
    hasta: Mapped[date | None]

    __table_args__ = (
        UniqueConstraint("empresa_id", "id"),
        CheckConstraint("porcentaje > 0 AND porcentaje <= 100", name="ck_tarifas_porcentaje"),
        CheckConstraint("hasta IS NULL OR hasta >= desde", name="ck_tarifas_vigencia"),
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
    numero: Mapped[str] = mapped_column(String(40))
    descripcion: Mapped[str] = mapped_column(Text)
    fecha: Mapped[date]
    vence: Mapped[date]
    subtotal: Mapped[Decimal] = mapped_column(Dinero)
    iva: Mapped[Decimal] = mapped_column(Dinero)
    total_retenciones: Mapped[Decimal] = mapped_column(Dinero)
    neto: Mapped[Decimal] = mapped_column(Dinero)
    documento_soporte: Mapped[str] = mapped_column(String(40), default="")
    motivo: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    tercero: Mapped[Tercero] = relationship(viewonly=True)
    concepto: Mapped[Concepto] = relationship(viewonly=True)
    retenciones: Mapped[list["Retencion"]] = relationship(
        cascade="all, delete-orphan", order_by="Retencion.id"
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


class Retencion(Base):
    """Copia de la tarifa aplicada, para que un cambio futuro no altere lo registrado."""

    __tablename__ = "retenciones"

    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int]
    documento_id: Mapped[int]
    tarifa_id: Mapped[int]
    nombre: Mapped[str] = mapped_column(String(120))
    cuenta: Mapped[str] = mapped_column(String(20))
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
