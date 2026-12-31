"""nomina electronica"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

NOMBRES = ("primer_nombre", "otros_nombres", "primer_apellido", "segundo_apellido")
SOFTWARE = {
    "nomina_ambiente": (1, "2"), "nomina_software_id": (40, ""), "nomina_pin": (300, ""),
    "nomina_set_pruebas": (60, ""),
}  # fmt: skip


def _opciones(nombre: str, *valores: str) -> sa.Enum:
    return sa.Enum(*valores, name=nombre, native_enum=False, create_constraint=True, length=20)


def upgrade() -> None:
    for nombre in NOMBRES:
        op.add_column(
            "terceros", sa.Column(nombre, sa.String(length=60), server_default="", nullable=False)
        )
    for nombre, (largo, inicial) in SOFTWARE.items():
        op.add_column(
            "datos_fiscales",
            sa.Column(nombre, sa.String(length=largo), server_default=inicial, nullable=False),
        )
    op.drop_constraint("ck_fiscales_ambiente", "datos_fiscales", type_="check")
    op.create_check_constraint(
        "ck_fiscales_ambiente", "datos_fiscales",
        "ambiente IN ('1', '2') AND nomina_ambiente IN ('1', '2')",
    )  # fmt: skip
    op.create_table(
        "nominas_electronicas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("empleado_id", sa.Integer(), nullable=False),
        sa.Column("ano", sa.Integer(), nullable=False),
        sa.Column("mes", sa.Integer(), nullable=False),
        sa.Column(
            "tipo",
            _opciones("tiponominaelectronica", "individual", "reemplazar", "eliminar"),
            nullable=False,
        ),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("prefijo", sa.String(length=4), nullable=False),
        sa.Column("consecutivo", sa.Integer(), nullable=False),
        sa.Column("numero", sa.String(length=20), nullable=False),
        sa.Column("predecesor_id", sa.Integer(), nullable=True),
        sa.Column("momento", sa.DateTime(timezone=True), nullable=False),
        sa.Column("contenido", sa.JSON(), nullable=False),
        sa.Column("devengado", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("deducido", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("nota", sa.String(length=300), nullable=False),
        sa.Column("codigo", sa.String(length=96), nullable=False),
        sa.Column("de_prueba", sa.Boolean(), nullable=False),
        sa.Column("xml", sa.LargeBinary(), nullable=False),
        sa.Column(
            "estado",
            _opciones("estadoemitido", "firmado", "enviado", "aceptado", "rechazado"),
            nullable=False,
        ),
        sa.Column("seguimiento", sa.String(length=100), nullable=False),
        sa.Column("respuesta", sa.Text(), nullable=False),
        sa.Column("creado_por", sa.Integer(), nullable=False),
        sa.Column(
            "creado_en", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "(tipo = 'individual') = (predecesor_id IS NULL)", name="ck_nominas_electronicas_nota"
        ),
        sa.CheckConstraint(
            "mes BETWEEN 1 AND 12 AND devengado >= 0 AND deducido >= 0",
            name="ck_nominas_electronicas",
        ),
        sa.ForeignKeyConstraint(["creado_por"], ["usuarios.id"]),
        sa.ForeignKeyConstraint(["empresa_id"], ["empresas.id"]),
        sa.ForeignKeyConstraint(
            ["empresa_id", "empleado_id"], ["empleados.empresa_id", "empleados.id"]
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "predecesor_id"],
            ["nominas_electronicas.empresa_id", "nominas_electronicas.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("empresa_id", "id"),
        sa.UniqueConstraint("empresa_id", "ambiente", "numero"),
        sa.UniqueConstraint("empresa_id", "predecesor_id"),
    )
    op.execute("""
        CREATE FUNCTION proteger_nominas_electronicas() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Un documento de nómina electrónica no se borra';
            END IF;
            IF (NEW.empresa_id, NEW.empleado_id, NEW.ano, NEW.mes, NEW.tipo, NEW.ambiente,
                NEW.numero, NEW.predecesor_id)
                IS DISTINCT FROM
                (OLD.empresa_id, OLD.empleado_id, OLD.ano, OLD.mes, OLD.tipo, OLD.ambiente,
                 OLD.numero, OLD.predecesor_id)
            THEN
                RAISE EXCEPTION 'El número y el mes de una nómina electrónica no cambian';
            END IF;
            IF OLD.estado = 'aceptado' AND (to_jsonb(NEW) <> to_jsonb(OLD)) THEN
                RAISE EXCEPTION 'Un documento aceptado por la DIAN no cambia';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER nominas_electronicas_protegidas BEFORE UPDATE OR DELETE "
        "ON nominas_electronicas FOR EACH ROW EXECUTE FUNCTION proteger_nominas_electronicas()"
    )


def downgrade() -> None:
    op.drop_table("nominas_electronicas")
    op.execute("DROP FUNCTION proteger_nominas_electronicas")
    op.drop_constraint("ck_fiscales_ambiente", "datos_fiscales", type_="check")
    for nombre in SOFTWARE:
        op.drop_column("datos_fiscales", nombre)
    op.create_check_constraint("ck_fiscales_ambiente", "datos_fiscales", "ambiente IN ('1', '2')")
    for nombre in NOMBRES:
        op.drop_column("terceros", nombre)
