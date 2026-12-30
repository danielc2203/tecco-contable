"""nomina"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "empleados",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("tercero_id", sa.Integer(), nullable=False),
        sa.Column("cargo", sa.String(length=120), nullable=False),
        sa.Column("tipo_contrato", sa.String(length=20), nullable=False),
        sa.Column("inicio", sa.Date(), nullable=False),
        sa.Column("fin", sa.Date(), nullable=True),
        sa.Column("salario", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("integral", sa.Boolean(), nullable=False),
        sa.Column("riesgo", sa.Integer(), nullable=False),
        sa.Column("auxilio", sa.Boolean(), nullable=False),
        sa.Column("pensionado", sa.Boolean(), nullable=False),
        sa.Column("dependientes", sa.Boolean(), nullable=False),
        sa.Column("vivienda", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("prepagada", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("eps", sa.String(length=80), nullable=False),
        sa.Column("fondo_pension", sa.String(length=80), nullable=False),
        sa.Column("fondo_cesantias", sa.String(length=80), nullable=False),
        sa.CheckConstraint("riesgo BETWEEN 1 AND 5", name="ck_empleados_riesgo"),
        sa.CheckConstraint("salario > 0 AND (fin IS NULL OR fin >= inicio)", name="ck_empleados"),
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
    )
    op.create_table(
        "nominas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum(
                "mensual",
                "prima",
                "cesantias",
                "final",
                name="tiponomina",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("desde", sa.Date(), nullable=False),
        sa.Column("hasta", sa.Date(), nullable=False),
        sa.Column(
            "estado",
            sa.Enum(
                "borrador",
                "aprobada",
                "anulada",
                name="estadonomina",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("motivo", sa.String(length=300), nullable=False),
        sa.Column("planilla_caja_id", sa.Integer(), nullable=True),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("aprobado_por", sa.Integer(), nullable=True),
        sa.Column("aprobado_en", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("hasta >= desde", name="ck_nominas_periodo"),
        sa.ForeignKeyConstraint(
            ["aprobado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["creado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "planilla_caja_id"],
            ["movimientos_caja.empresa_id", "movimientos_caja.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "id"),
    )
    op.create_index(
        "uq_nominas_periodo",
        "nominas",
        ["empresa_id", "tipo", "hasta"],
        unique=True,
        postgresql_where=sa.text("estado <> 'anulada' AND tipo <> 'final'"),
    )
    op.create_table(
        "volantes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("nomina_id", sa.Integer(), nullable=False),
        sa.Column("empleado_id", sa.Integer(), nullable=False),
        sa.Column("novedades", sa.JSON(), nullable=False),
        sa.Column("calculo", sa.JSON(), nullable=False),
        sa.Column("neto", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("caja_id", sa.Integer(), nullable=True),
        sa.CheckConstraint("neto >= 0", name="ck_volantes_neto"),
        sa.ForeignKeyConstraint(
            ["empresa_id", "caja_id"],
            ["movimientos_caja.empresa_id", "movimientos_caja.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "empleado_id"],
            ["empleados.empresa_id", "empleados.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "nomina_id"],
            ["nominas.empresa_id", "nominas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("nomina_id", "empleado_id"),
    )
    op.add_column(
        "empresas",
        sa.Column(
            "exonerada_aportes", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
    )
    # Lo aprobado no cambia: solo se anula o se le anota el pago.
    op.execute("""
        CREATE FUNCTION proteger_nominas() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.estado = 'borrador' THEN
                RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
            END IF;
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Una nómina aprobada no se borra';
            END IF;
            IF (NEW.empresa_id, NEW.tipo, NEW.desde, NEW.hasta, NEW.aprobado_por, NEW.aprobado_en)
                IS DISTINCT FROM
                (OLD.empresa_id, OLD.tipo, OLD.desde, OLD.hasta, OLD.aprobado_por, OLD.aprobado_en)
                OR NOT (NEW.estado = OLD.estado
                        OR (OLD.estado = 'aprobada' AND NEW.estado = 'anulada'))
            THEN
                RAISE EXCEPTION 'Una nómina aprobada no cambia';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE FUNCTION proteger_volantes() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            fila volantes := CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM nominas WHERE id = fila.nomina_id AND estado <> 'borrador'
            ) THEN
                RETURN fila;
            END IF;
            IF TG_OP <> 'UPDATE' OR (to_jsonb(NEW) - 'caja_id') <> (to_jsonb(OLD) - 'caja_id') THEN
                RAISE EXCEPTION 'Lo liquidado en una nómina aprobada no cambia';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER nominas_protegidas BEFORE UPDATE OR DELETE ON nominas "
        "FOR EACH ROW EXECUTE FUNCTION proteger_nominas()"
    )
    op.execute(
        "CREATE TRIGGER volantes_protegidos BEFORE INSERT OR UPDATE OR DELETE ON volantes "
        "FOR EACH ROW EXECUTE FUNCTION proteger_volantes()"
    )


def downgrade() -> None:
    op.drop_column("empresas", "exonerada_aportes")
    op.drop_table("volantes")
    op.drop_index(
        "uq_nominas_periodo",
        table_name="nominas",
        postgresql_where=sa.text("estado <> 'anulada' AND tipo <> 'final'"),
    )
    op.drop_table("nominas")
    op.drop_table("empleados")
    op.execute("DROP FUNCTION proteger_nominas")
    op.execute("DROP FUNCTION proteger_volantes")
