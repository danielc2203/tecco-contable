"""facturas electrónicas, banco, contratos, reserva, programados y calendario"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_pagos_empresa_id", "pagos", ["empresa_id", "id"])
    op.create_table(
        "obligaciones",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=160), nullable=False),
        sa.Column("vence", sa.Date(), nullable=False),
        sa.Column("cumplida", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "contratos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("tercero_id", sa.Integer(), nullable=False),
        sa.Column("numero", sa.String(length=60), nullable=False),
        sa.Column("objeto", sa.Text(), nullable=False),
        sa.Column("valor", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("inicio", sa.Date(), nullable=False),
        sa.Column("fin", sa.Date(), nullable=False),
        sa.Column("reserva_porcentaje", sa.Numeric(precision=7, scale=4), nullable=True),
        sa.Column("activo", sa.Boolean(), nullable=False),
        sa.CheckConstraint("fin >= inicio", name="ck_contratos_fechas"),
        sa.CheckConstraint("reserva_porcentaje BETWEEN 0 AND 100", name="ck_contratos_reserva"),
        sa.CheckConstraint("valor > 0", name="ck_contratos_valor"),
        sa.ForeignKeyConstraint(
            ["empresa_id", "tercero_id"],
            ["terceros.empresa_id", "terceros.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("empresa_id", "tercero_id", "numero"),
    )
    op.create_table(
        "extractos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("banco_id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=200), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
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
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "id"),
    )
    op.create_table(
        "programados",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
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
        sa.Column("tercero_id", sa.Integer(), nullable=False),
        sa.Column("concepto_id", sa.Integer(), nullable=False),
        sa.Column("descripcion", sa.String(length=300), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("iva", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("dia", sa.Integer(), nullable=False),
        sa.Column("plazo", sa.Integer(), nullable=False),
        sa.Column("desde", sa.Date(), nullable=False),
        sa.Column("hasta", sa.Date(), nullable=True),
        sa.Column("activo", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.CheckConstraint("dia BETWEEN 1 AND 28", name="ck_programados_dia"),
        sa.CheckConstraint("plazo BETWEEN 0 AND 180", name="ck_programados_plazo"),
        sa.CheckConstraint("subtotal > 0 AND iva >= 0", name="ck_programados_valores"),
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
    )
    op.create_table(
        "facturas_electronicas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("cufe", sa.String(length=96), nullable=False),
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
        sa.Column("numero", sa.String(length=40), nullable=False),
        sa.Column("tipo_identificacion", sa.String(length=10), nullable=False),
        sa.Column("identificacion", sa.String(length=20), nullable=False),
        sa.Column("nombre", sa.String(length=200), nullable=False),
        sa.Column("correo", sa.String(length=254), nullable=False),
        sa.Column("descripcion", sa.Text(), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("vence", sa.Date(), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("iva", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("otros", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("nota", sa.Text(), nullable=False),
        sa.Column("descartada", sa.Boolean(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=True),
        sa.Column("xml", sa.LargeBinary(), nullable=False),
        sa.Column("pdf", sa.LargeBinary(), nullable=True),
        sa.Column("tiene_pdf", sa.Boolean(), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("documento_id"),
        sa.UniqueConstraint("empresa_id", "cufe"),
    )
    op.create_table(
        "movimientos_banco",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("extracto_id", sa.Integer(), nullable=False),
        sa.Column("banco_id", sa.Integer(), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("descripcion", sa.String(length=300), nullable=False),
        sa.Column("referencia", sa.String(length=80), nullable=False),
        sa.Column("valor", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("huella", sa.String(length=64), nullable=False),
        sa.Column("pago_id", sa.Integer(), nullable=True),
        sa.Column("motivo", sa.String(length=300), nullable=False),
        sa.CheckConstraint("pago_id IS NULL OR motivo = ''", name="ck_movimientos_cierre"),
        sa.CheckConstraint("valor <> 0", name="ck_movimientos_valor"),
        sa.ForeignKeyConstraint(
            ["empresa_id", "banco_id"],
            ["conceptos.empresa_id", "conceptos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "extracto_id"],
            ["extractos.empresa_id", "extractos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "pago_id"],
            ["pagos.empresa_id", "pagos.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "banco_id", "huella"),
        sa.UniqueConstraint("pago_id"),
    )
    op.create_table(
        "movimientos_reserva",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("contrato_id", sa.Integer(), nullable=True),
        sa.Column("pago_id", sa.Integer(), nullable=True),
        sa.Column("valor", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("motivo", sa.String(length=300), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("valor <> 0", name="ck_reserva_valor"),
        sa.ForeignKeyConstraint(
            ["creado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "contrato_id"],
            ["contratos.empresa_id", "contratos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "pago_id"],
            ["pagos.empresa_id", "pagos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pago_id"),
    )
    op.add_column(
        "conceptos",
        sa.Column(
            "saldo_inicial", sa.Numeric(precision=18, scale=2), server_default="0", nullable=False
        ),
    )
    op.add_column("documentos", sa.Column("contrato_id", sa.Integer(), nullable=True))
    op.add_column("documentos", sa.Column("recibo_confirmado", sa.Date(), nullable=True))
    op.add_column(
        "documentos",
        sa.Column("automatico", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_foreign_key(
        "fk_documentos_contrato",
        "documentos",
        "contratos",
        ["empresa_id", "contrato_id"],
        ["empresa_id", "id"],
    )
    op.add_column(
        "empresas", sa.Column("reserva_porcentaje", sa.Numeric(precision=7, scale=4), nullable=True)
    )
    op.create_check_constraint(
        "ck_empresas_reserva", "empresas", "reserva_porcentaje BETWEEN 0 AND 100"
    )
    op.execute(
        "CREATE TRIGGER movimientos_reserva_inmutable BEFORE UPDATE OR DELETE "
        "ON movimientos_reserva FOR EACH ROW EXECUTE FUNCTION impedir_cambios()"
    )


def downgrade() -> None:
    op.drop_column("empresas", "reserva_porcentaje")
    op.drop_column("documentos", "automatico")
    op.drop_column("documentos", "recibo_confirmado")
    op.drop_constraint("fk_documentos_contrato", "documentos", type_="foreignkey")
    op.drop_column("documentos", "contrato_id")
    op.drop_column("conceptos", "saldo_inicial")
    op.drop_table("movimientos_reserva")
    op.drop_table("movimientos_banco")
    op.drop_table("facturas_electronicas")
    op.drop_table("programados")
    op.drop_table("extractos")
    op.drop_constraint("uq_pagos_empresa_id", "pagos", type_="unique")
    op.drop_table("contratos")
    op.drop_table("obligaciones")
