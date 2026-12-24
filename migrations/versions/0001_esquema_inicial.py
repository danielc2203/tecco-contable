"""esquema inicial"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


INMUTABLES = ("auditoria", "pagos")


def upgrade() -> None:
    op.create_table(
        "empresas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=200), nullable=False),
        sa.Column("nit", sa.String(length=20), nullable=False),
        sa.Column("aprobaciones_requeridas", sa.Integer(), nullable=False),
        sa.Column("ultimo_radicado", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "aprobaciones_requeridas BETWEEN 1 AND 5", name="ck_empresas_aprobaciones"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("nit"),
    )
    op.create_table(
        "usuarios",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("correo", sa.String(length=254), nullable=False),
        sa.Column("nombre", sa.String(length=200), nullable=False),
        sa.Column("clave_hash", sa.String(length=300), nullable=False),
        sa.Column("debe_cambiar_clave", sa.Boolean(), nullable=False),
        sa.Column("version_sesion", sa.Integer(), nullable=False),
        sa.Column("intentos_fallidos", sa.Integer(), nullable=False),
        sa.Column("bloqueado_hasta", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("correo"),
    )
    op.create_table(
        "auditoria",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=True),
        sa.Column("accion", sa.String(length=60), nullable=False),
        sa.Column("entidad", sa.String(length=40), nullable=False),
        sa.Column("entidad_id", sa.String(length=40), nullable=False),
        sa.Column("detalle", sa.JSON(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.ForeignKeyConstraint(
            ["usuario_id"],
            ["usuarios.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_auditoria_empresa_id"), "auditoria", ["empresa_id"], unique=False)
    op.create_table(
        "conceptos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum(
                "gasto",
                "ingreso",
                "banco",
                name="tipoconcepto",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("nombre", sa.String(length=120), nullable=False),
        sa.Column("cuenta", sa.String(length=20), nullable=False),
        sa.Column("activo", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("empresa_id", "tipo", "nombre"),
    )
    op.create_table(
        "membresias",
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=False),
        sa.Column(
            "rol",
            sa.Enum(
                "administrador",
                "operador",
                "aprobador",
                "contador",
                name="rol",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("activa", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.ForeignKeyConstraint(
            ["usuario_id"],
            ["usuarios.id"],
        ),
        sa.PrimaryKeyConstraint("empresa_id", "usuario_id"),
    )
    op.create_table(
        "tarifas_retencion",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=120), nullable=False),
        sa.Column(
            "base",
            sa.Enum(
                "subtotal",
                "iva",
                name="baseretencion",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("porcentaje", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("base_minima", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("cuenta", sa.String(length=20), nullable=False),
        sa.Column("desde", sa.Date(), nullable=False),
        sa.Column("hasta", sa.Date(), nullable=True),
        sa.CheckConstraint("hasta IS NULL OR hasta >= desde", name="ck_tarifas_vigencia"),
        sa.CheckConstraint("porcentaje > 0 AND porcentaje <= 100", name="ck_tarifas_porcentaje"),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "id"),
    )
    op.create_table(
        "terceros",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("tipo_identificacion", sa.String(length=10), nullable=False),
        sa.Column("identificacion", sa.String(length=20), nullable=False),
        sa.Column("nombre", sa.String(length=200), nullable=False),
        sa.Column("correo", sa.String(length=254), nullable=False),
        sa.Column("obligado_a_facturar", sa.Boolean(), nullable=False),
        sa.Column("datos_pago", sa.String(length=300), nullable=False),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("empresa_id", "tipo_identificacion", "identificacion"),
    )
    op.create_table(
        "documentos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("radicado", sa.Integer(), nullable=False),
        sa.Column("ficha", sa.Uuid(), nullable=False),
        sa.Column(
            "clase",
            sa.Enum(
                "por_pagar",
                "por_cobrar",
                name="clase",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column(
            "tipo",
            sa.Enum(
                "cuenta_cobro",
                "factura_recibida",
                "factura_emitida",
                name="tipodocumento",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column(
            "estado",
            sa.Enum(
                "radicada",
                "aprobada",
                "rechazada",
                "anulada",
                name="estado",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("tercero_id", sa.Integer(), nullable=False),
        sa.Column("concepto_id", sa.Integer(), nullable=False),
        sa.Column("numero", sa.String(length=40), nullable=False),
        sa.Column("descripcion", sa.Text(), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("vence", sa.Date(), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("iva", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("total_retenciones", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("neto", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("documento_soporte", sa.String(length=40), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("neto = subtotal + iva - total_retenciones", name="ck_documentos_neto"),
        sa.CheckConstraint("subtotal > 0 AND iva >= 0 AND neto > 0", name="ck_documentos_valores"),
        sa.CheckConstraint("vence >= fecha", name="ck_documentos_vence"),
        sa.ForeignKeyConstraint(
            ["creado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "concepto_id"],
            ["conceptos.empresa_id", "conceptos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "tercero_id"],
            ["terceros.empresa_id", "terceros.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "ficha"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("empresa_id", "radicado"),
    )
    op.create_index(
        "uq_documentos_numero_vivo",
        "documentos",
        ["empresa_id", "tercero_id", "tipo", "numero"],
        unique=True,
        postgresql_where="estado IN ('radicada', 'aprobada')",
    )
    op.create_table(
        "aprobaciones",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "documento_id"],
            ["documentos.empresa_id", "documentos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["usuario_id"],
            ["usuarios.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("documento_id", "usuario_id"),
    )
    op.create_table(
        "pagos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=False),
        sa.Column("ficha", sa.Uuid(), nullable=False),
        sa.Column("banco_id", sa.Integer(), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("valor", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("referencia", sa.String(length=80), nullable=False),
        sa.Column("reversa_de", sa.Integer(), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "(reversa_de IS NULL AND valor > 0) OR (reversa_de IS NOT NULL AND valor < 0)",
            name="ck_pagos_signo",
        ),
        sa.ForeignKeyConstraint(
            ["creado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "banco_id"],
            ["conceptos.empresa_id", "conceptos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "documento_id"],
            ["documentos.empresa_id", "documentos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["reversa_de"],
            ["pagos.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "ficha"),
        sa.UniqueConstraint("reversa_de"),
    )
    op.create_table(
        "retenciones",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=False),
        sa.Column("tarifa_id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=120), nullable=False),
        sa.Column("cuenta", sa.String(length=20), nullable=False),
        sa.Column("base", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("porcentaje", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("valor", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.ForeignKeyConstraint(
            ["empresa_id", "documento_id"],
            ["documentos.empresa_id", "documentos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "tarifa_id"],
            ["tarifas_retencion.empresa_id", "tarifas_retencion.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("documento_id", "tarifa_id"),
    )
    op.create_table(
        "soportes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=200), nullable=False),
        sa.Column("tipo_mime", sa.String(length=60), nullable=False),
        sa.Column("tamano", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["creado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "documento_id"],
            ["documentos.empresa_id", "documentos.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    # Ni el historial ni los pagos se editan o borran, tampoco desde la consola.
    op.execute("""
        CREATE FUNCTION impedir_cambios() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'La tabla % no admite cambios ni borrados', TG_TABLE_NAME;
        END $$
    """)
    for tabla in INMUTABLES:
        op.execute(
            f"CREATE TRIGGER {tabla}_inmutable BEFORE UPDATE OR DELETE ON {tabla} "
            "FOR EACH ROW EXECUTE FUNCTION impedir_cambios()"
        )


def downgrade() -> None:
    op.drop_table("soportes")
    op.drop_table("retenciones")
    op.drop_table("pagos")
    op.drop_table("aprobaciones")
    op.drop_index(
        "uq_documentos_numero_vivo",
        table_name="documentos",
        postgresql_where="estado IN ('radicada', 'aprobada')",
    )
    op.drop_table("documentos")
    op.drop_table("terceros")
    op.drop_table("tarifas_retencion")
    op.drop_table("membresias")
    op.drop_table("conceptos")
    op.drop_index(op.f("ix_auditoria_empresa_id"), table_name="auditoria")
    op.drop_table("auditoria")
    op.drop_table("usuarios")
    op.drop_table("empresas")
    op.execute("DROP FUNCTION impedir_cambios")
