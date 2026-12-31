"""emision electronica"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "datos_fiscales",
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("direccion", sa.String(length=200), nullable=False),
        sa.Column("municipio", sa.String(length=5), nullable=False),
        sa.Column("codigo_postal", sa.String(length=6), nullable=False),
        sa.Column("telefono", sa.String(length=30), nullable=False),
        sa.Column("correo", sa.String(length=254), nullable=False),
        sa.Column("responsabilidades", sa.String(length=60), nullable=False),
        sa.Column("responsable_iva", sa.Boolean(), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("software_id", sa.String(length=40), nullable=False),
        sa.Column("pin", sa.String(length=300), nullable=False),
        sa.Column("set_pruebas", sa.String(length=60), nullable=False),
        sa.Column("certificado", sa.Text(), nullable=False),
        sa.Column("clave_certificado", sa.String(length=500), nullable=False),
        sa.Column("titular", sa.String(length=300), nullable=False),
        sa.Column("certificado_vence", sa.DateTime(timezone=True), nullable=True),
        sa.Column("certificado_de_prueba", sa.Boolean(), nullable=False),
        sa.CheckConstraint("ambiente IN ('1', '2')", name="ck_fiscales_ambiente"),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("empresa_id"),
    )
    op.create_table(
        "numeraciones",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum(
                "factura",
                "soporte",
                "nota_credito",
                "nota_ajuste",
                name="tipoemitido",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("prefijo", sa.String(length=4), nullable=False),
        sa.Column("autorizacion", sa.String(length=20), nullable=False),
        sa.Column("desde", sa.BigInteger(), nullable=False),
        sa.Column("hasta", sa.BigInteger(), nullable=False),
        sa.Column("inicio", sa.Date(), nullable=False),
        sa.Column("fin", sa.Date(), nullable=False),
        sa.Column("clave_tecnica", sa.String(length=300), nullable=False),
        sa.Column("siguiente", sa.BigInteger(), nullable=False),
        sa.Column("activa", sa.Boolean(), nullable=False),
        sa.CheckConstraint("ambiente IN ('1', '2')", name="ck_numeraciones_ambiente"),
        sa.CheckConstraint("desde > 0 AND hasta >= desde", name="ck_numeraciones_rango"),
        sa.CheckConstraint("fin >= inicio", name="ck_numeraciones_fechas"),
        sa.CheckConstraint(
            "siguiente BETWEEN desde AND hasta + 1", name="ck_numeraciones_siguiente"
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "ambiente", "tipo", "prefijo", "desde"),
        sa.UniqueConstraint("empresa_id", "id"),
    )
    op.create_table(
        "emitidos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("ficha", sa.Uuid(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum(
                "factura",
                "soporte",
                "nota_credito",
                "nota_ajuste",
                name="tipoemitido",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("numeracion_id", sa.Integer(), nullable=False),
        sa.Column("numero", sa.String(length=20), nullable=False),
        sa.Column("tercero_id", sa.Integer(), nullable=False),
        sa.Column("concepto_id", sa.Integer(), nullable=True),
        sa.Column("contrato_id", sa.Integer(), nullable=True),
        sa.Column("tarifas", sa.JSON(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=True),
        sa.Column("referencia_id", sa.Integer(), nullable=True),
        sa.Column("momento", sa.DateTime(timezone=True), nullable=False),
        sa.Column("vence", sa.Date(), nullable=False),
        sa.Column("medio_pago", sa.String(length=3), nullable=False),
        sa.Column("nota", sa.Text(), nullable=False),
        sa.Column("lineas", sa.JSON(), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("iva", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("total", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("codigo", sa.String(length=96), nullable=False),
        sa.Column("de_prueba", sa.Boolean(), nullable=False),
        sa.Column("xml", sa.LargeBinary(), nullable=False),
        sa.Column("pdf", sa.LargeBinary(), nullable=False),
        sa.Column(
            "estado",
            sa.Enum(
                "firmado",
                "enviado",
                "aceptado",
                "rechazado",
                name="estadoemitido",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("seguimiento", sa.String(length=100), nullable=False),
        sa.Column("respuesta", sa.Text(), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("total = subtotal + iva AND subtotal > 0", name="ck_emitidos_valores"),
        sa.ForeignKeyConstraint(
            ["creado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "concepto_id"],
            ["conceptos.empresa_id", "conceptos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "contrato_id"],
            ["contratos.empresa_id", "contratos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "documento_id"],
            ["documentos.empresa_id", "documentos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "numeracion_id"],
            ["numeraciones.empresa_id", "numeraciones.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "referencia_id"],
            ["emitidos.empresa_id", "emitidos.id"],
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
        sa.UniqueConstraint("empresa_id", "ambiente", "tipo", "numero"),
        sa.UniqueConstraint("empresa_id", "ficha"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("empresa_id", "referencia_id"),
    )
    op.add_column(
        "terceros",
        sa.Column("persona_natural", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "terceros", sa.Column("direccion", sa.String(length=200), server_default="", nullable=False)
    )
    op.add_column(
        "terceros", sa.Column("municipio", sa.String(length=5), server_default="", nullable=False)
    )
    op.add_column(
        "terceros",
        sa.Column("codigo_postal", sa.String(length=6), server_default="", nullable=False),
    )
    op.add_column(
        "terceros", sa.Column("telefono", sa.String(length=30), server_default="", nullable=False)
    )
    op.add_column(
        "terceros",
        sa.Column(
            "responsabilidades", sa.String(length=60), server_default="R-99-PN", nullable=False
        ),
    )
    op.add_column(
        "terceros",
        sa.Column("responsable_iva", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index(
        "uq_numeraciones_activa",
        "numeraciones",
        ["empresa_id", "ambiente", "tipo"],
        unique=True,
        postgresql_where=sa.text("activa"),
    )
    # Lo que la DIAN aceptó solo admite enlazarlo con su registro en la cartera.
    op.execute("""
        CREATE FUNCTION proteger_emitidos() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Un documento emitido no se borra';
            END IF;
            IF (NEW.empresa_id, NEW.tipo, NEW.ambiente, NEW.numero, NEW.ficha, NEW.total)
                IS DISTINCT FROM
                (OLD.empresa_id, OLD.tipo, OLD.ambiente, OLD.numero, OLD.ficha, OLD.total)
            THEN
                RAISE EXCEPTION 'El número y el valor de un documento emitido no cambian';
            END IF;
            IF OLD.estado = 'aceptado' AND (NEW.estado, NEW.codigo, NEW.xml, NEW.pdf)
                IS DISTINCT FROM (OLD.estado, OLD.codigo, OLD.xml, OLD.pdf)
            THEN
                RAISE EXCEPTION 'Un documento aceptado por la DIAN no cambia';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER emitidos_protegidos BEFORE UPDATE OR DELETE ON emitidos "
        "FOR EACH ROW EXECUTE FUNCTION proteger_emitidos()"
    )


def downgrade() -> None:
    op.drop_column("terceros", "responsable_iva")
    op.drop_column("terceros", "responsabilidades")
    op.drop_column("terceros", "telefono")
    op.drop_column("terceros", "codigo_postal")
    op.drop_column("terceros", "municipio")
    op.drop_column("terceros", "direccion")
    op.drop_column("terceros", "persona_natural")
    op.drop_table("emitidos")
    op.drop_table("numeraciones")
    op.drop_table("datos_fiscales")
    op.execute("DROP FUNCTION proteger_emitidos")
