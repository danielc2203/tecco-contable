"""contabilidad"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "asientos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("numero", sa.Integer(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum(
                "documento",
                "anulacion",
                "pago",
                "caja",
                "nomina",
                "anulacion_nomina",
                "manual",
                "reverso",
                "cierre",
                name="tipoasiento",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("origen_id", sa.Integer(), nullable=True),
        sa.Column("ficha", sa.Uuid(), nullable=True),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("descripcion", sa.String(length=300), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=True),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("(tipo = 'manual') = (origen_id IS NULL)", name="ck_asientos_origen"),
        sa.ForeignKeyConstraint(
            ["creado_por"],
            ["usuarios.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "ficha"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("empresa_id", "numero"),
        sa.UniqueConstraint("empresa_id", "tipo", "origen_id"),
    )
    op.create_table(
        "cuentas_de_sistema",
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("papel", sa.String(length=40), nullable=False),
        sa.Column("cuenta", sa.String(length=10), nullable=False),
        sa.ForeignKeyConstraint(
            ["empresa_id", "cuenta"],
            ["cuentas.empresa_id", "cuentas.codigo"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id"],
            ["empresas.id"],
        ),
        sa.PrimaryKeyConstraint("empresa_id", "papel"),
    )
    op.create_table(
        "movimientos_caja",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("ficha", sa.Uuid(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum(
                "entrada",
                "salida",
                "traslado",
                name="tipocaja",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("banco_id", sa.Integer(), nullable=False),
        sa.Column("destino_id", sa.Integer(), nullable=True),
        sa.Column("tercero_id", sa.Integer(), nullable=True),
        sa.Column("valor", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("contrapartidas", sa.JSON(), nullable=False),
        sa.Column("descripcion", sa.String(length=300), nullable=False),
        sa.Column("referencia", sa.String(length=80), nullable=False),
        sa.Column("reversa_de", sa.Integer(), nullable=True),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "(tipo = 'traslado') = (destino_id IS NOT NULL)"
            " AND destino_id IS DISTINCT FROM banco_id",
            name="ck_caja_destino",
        ),
        sa.CheckConstraint(
            "(reversa_de IS NULL AND valor > 0) OR (reversa_de IS NOT NULL AND valor < 0)",
            name="ck_caja_signo",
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
            ["empresa_id", "destino_id"],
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
        sa.ForeignKeyConstraint(
            ["reversa_de"],
            ["movimientos_caja.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "ficha"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("reversa_de"),
    )
    op.create_table(
        "partidas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("asiento_id", sa.Integer(), nullable=False),
        sa.Column("cuenta", sa.String(length=10), nullable=False),
        sa.Column("tercero_id", sa.Integer(), nullable=True),
        sa.Column("detalle", sa.String(length=200), nullable=False),
        sa.Column("debito", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("credito", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.CheckConstraint(
            "debito >= 0 AND credito >= 0 AND (debito = 0) <> (credito = 0)",
            name="ck_partidas_valor",
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "asiento_id"],
            ["asientos.empresa_id", "asientos.id"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "cuenta"],
            ["cuentas.empresa_id", "cuentas.codigo"],
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "tercero_id"],
            ["terceros.empresa_id", "terceros.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_partidas_asiento", "partidas", ["asiento_id"], unique=False)
    op.create_index("ix_partidas_cuenta", "partidas", ["empresa_id", "cuenta"], unique=False)
    op.add_column(
        "empresas", sa.Column("ultimo_asiento", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("empresas", sa.Column("cerrado_hasta", sa.Date(), nullable=True))
    op.add_column("movimientos_banco", sa.Column("caja_id", sa.Integer(), nullable=True))
    op.create_unique_constraint("uq_movimientos_caja", "movimientos_banco", ["caja_id", "banco_id"])
    op.create_foreign_key(
        "fk_movimientos_banco_caja",
        "movimientos_banco",
        "movimientos_caja",
        ["empresa_id", "caja_id"],
        ["empresa_id", "id"],
    )
    op.add_column(
        "retenciones",
        sa.Column("cuenta_a_favor", sa.String(length=20), server_default="", nullable=False),
    )
    op.add_column(
        "tarifas_retencion",
        sa.Column("cuenta_a_favor", sa.String(length=20), server_default="", nullable=False),
    )
    op.drop_constraint("ck_movimientos_cierre", "movimientos_banco")
    op.create_check_constraint(
        "ck_movimientos_cierre",
        "movimientos_banco",
        "num_nonnulls(pago_id, caja_id, NULLIF(motivo, '')) <= 1",
    )
    for tabla in ("movimientos_caja", "asientos", "partidas"):
        op.execute(
            f"CREATE TRIGGER {tabla}_inmutable BEFORE UPDATE OR DELETE ON {tabla} "
            "FOR EACH ROW EXECUTE FUNCTION impedir_cambios()"
        )
    # Se revisa al confirmar, cuando ya están todos los renglones.
    op.execute("""
        CREATE FUNCTION exigir_cuadre() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            comprobante integer := CASE TG_TABLE_NAME WHEN 'asientos' THEN NEW.id
                                   ELSE (to_jsonb(NEW) ->> 'asiento_id')::integer END;
            renglones integer;
            diferencia numeric;
        BEGIN
            SELECT count(*), coalesce(sum(debito - credito), 0) INTO renglones, diferencia
            FROM partidas WHERE asiento_id = comprobante;
            IF renglones < 2 OR diferencia <> 0 THEN
                RAISE EXCEPTION 'El comprobante no cuadra';
            END IF;
            RETURN NULL;
        END $$
    """)
    op.execute("""
        CREATE FUNCTION impedir_agregar() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM asientos
                WHERE id = NEW.asiento_id AND xmin = pg_current_xact_id()::xid
            ) THEN
                RAISE EXCEPTION 'No se agregan renglones a un comprobante guardado';
            END IF;
            RETURN NEW;
        END $$
    """)
    for tabla in ("asientos", "partidas"):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER {tabla}_cuadre AFTER INSERT ON {tabla} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION exigir_cuadre()"
        )
    op.execute(
        "CREATE TRIGGER partidas_completas BEFORE INSERT ON partidas "
        "FOR EACH ROW EXECUTE FUNCTION impedir_agregar()"
    )


def downgrade() -> None:
    op.drop_constraint("ck_movimientos_cierre", "movimientos_banco")
    op.drop_column("tarifas_retencion", "cuenta_a_favor")
    op.drop_column("retenciones", "cuenta_a_favor")
    op.drop_constraint("fk_movimientos_banco_caja", "movimientos_banco", type_="foreignkey")
    op.drop_constraint("uq_movimientos_caja", "movimientos_banco", type_="unique")
    op.drop_column("movimientos_banco", "caja_id")
    op.drop_column("empresas", "cerrado_hasta")
    op.drop_column("empresas", "ultimo_asiento")
    op.drop_index("ix_partidas_cuenta", table_name="partidas")
    op.drop_index("ix_partidas_asiento", table_name="partidas")
    op.drop_table("partidas")
    op.drop_table("movimientos_caja")
    op.drop_table("cuentas_de_sistema")
    op.drop_table("asientos")
    op.create_check_constraint(
        "ck_movimientos_cierre", "movimientos_banco", "pago_id IS NULL OR motivo = ''"
    )
    op.execute("DROP FUNCTION exigir_cuadre")
    op.execute("DROP FUNCTION impedir_agregar")
