"""auxiliares de 8 digitos y productos

Solo los auxiliares reciben movimientos. Lo que estaba en una subcuenta pasa a su auxiliar 01, que
se crea con el mismo nombre. Cambia el código y no el valor: cada subcuenta conserva su saldo.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

USOS = (
    ("conceptos", "cuenta"),
    ("cuentas_de_sistema", "cuenta"),
    ("tarifas_retencion", "cuenta"),
    ("tarifas_retencion", "cuenta_a_favor"),
    ("retenciones", "cuenta"),
    ("retenciones", "cuenta_a_favor"),
    ("partidas", "cuenta"),
)
PROTEGIDAS = ("partidas", "movimientos_caja")


def _pasar_a_auxiliares(empresa: int) -> None:
    db = op.get_bind()
    datos = {"e": empresa}
    cuentas = {
        c: (nombre, activa)
        for c, nombre, activa in db.execute(
            sa.text("SELECT codigo, nombre, activa FROM cuentas WHERE empresa_id = :e"), datos
        )
    }
    usadas = set()
    for tabla, campo in USOS:
        usadas |= set(
            db.scalars(sa.text(f"SELECT {campo} FROM {tabla} WHERE empresa_id = :e"), datos)
        )
    cambios = {}
    for codigo, (nombre, activa) in cuentas.items():
        if any(c != codigo and c.startswith(codigo) for c in cuentas):
            continue
        # Una de 4 números solo se completa si algo la usa.
        if len(codigo) == 6 or (len(codigo) == 4 and codigo in usadas):
            nuevas = [f"{codigo}01"] if len(codigo) == 6 else [f"{codigo}05", f"{codigo}0501"]
            for nueva in nuevas:
                db.execute(
                    sa.text(
                        "INSERT INTO cuentas (empresa_id, codigo, nombre, activa) "
                        "VALUES (:e, :c, :n, :a)"
                    ),
                    {**datos, "c": nueva, "n": nombre, "a": activa},
                )
            cambios[codigo] = nuevas[-1]
    if not cambios:
        return
    for tabla, campo in USOS:
        for de in sorted(cambios.keys() & usadas):
            db.execute(
                sa.text(f"UPDATE {tabla} SET {campo} = :a WHERE empresa_id = :e AND {campo} = :de"),
                {**datos, "a": cambios[de], "de": de},
            )
    for id_, partes in db.execute(
        sa.text("SELECT id, contrapartidas FROM movimientos_caja WHERE empresa_id = :e"), datos
    ).all():
        nuevas = [{**x, "cuenta": cambios.get(x["cuenta"], x["cuenta"])} for x in partes]
        if nuevas != partes:
            db.execute(
                sa.text("UPDATE movimientos_caja SET contrapartidas = :p WHERE id = :i"),
                {"p": json.dumps(nuevas), "i": id_},
            )
    db.execute(
        sa.text(
            "INSERT INTO auditoria (empresa_id, accion, entidad, entidad_id, detalle) "
            "VALUES (:e, 'pasar_a_auxiliares', 'cuenta', '', :d)"
        ),
        {**datos, "d": json.dumps({"cuentas": len(cambios)})},
    )


def upgrade() -> None:
    op.add_column(
        "conceptos", sa.Column("codigo", sa.String(30), server_default="", nullable=False)
    )
    op.add_column(
        "conceptos", sa.Column("unidad", sa.String(3), server_default="94", nullable=False)
    )
    op.add_column(
        "conceptos", sa.Column("precio", sa.Numeric(18, 2), server_default="0", nullable=False)
    )
    op.add_column(
        "conceptos", sa.Column("tarifa_iva", sa.String(2), server_default="19", nullable=False)
    )
    op.add_column(
        "conceptos",
        sa.Column("cuenta_devoluciones", sa.String(20), server_default="", nullable=False),
    )
    op.create_check_constraint("ck_conceptos_precio", "conceptos", "precio >= 0")
    op.create_index(
        "uq_conceptos_codigo", "conceptos", ["empresa_id", "codigo"], unique=True,
        postgresql_where="codigo <> ''",
    )  # fmt: skip
    op.create_table(
        "partes_documento",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=False),
        sa.Column("concepto_id", sa.Integer(), nullable=False),
        sa.Column("valor", sa.Numeric(18, 2), nullable=False),
        sa.CheckConstraint("valor > 0", name="ck_partes_documento_valor"),
        sa.ForeignKeyConstraint(
            ["empresa_id", "documento_id"], ["documentos.empresa_id", "documentos.id"]
        ),
        sa.ForeignKeyConstraint(
            ["empresa_id", "concepto_id"], ["conceptos.empresa_id", "conceptos.id"]
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("documento_id", "concepto_id"),
    )
    # Los libros no admiten cambios. Se abre solo aquí, dentro de esta transacción.
    for tabla in PROTEGIDAS:
        op.execute(f"ALTER TABLE {tabla} DISABLE TRIGGER {tabla}_inmutable")
    for empresa in op.get_bind().scalars(sa.text("SELECT id FROM empresas ORDER BY id")).all():
        _pasar_a_auxiliares(empresa)
    for tabla in PROTEGIDAS:
        op.execute(f"ALTER TABLE {tabla} ENABLE TRIGGER {tabla}_inmutable")


def downgrade() -> None:
    # Los auxiliares se quedan: son cuentas válidas también en la versión anterior.
    op.drop_table("partes_documento")
    op.drop_index("uq_conceptos_codigo", table_name="conceptos", postgresql_where="codigo <> ''")
    op.drop_constraint("ck_conceptos_precio", "conceptos")
    for campo in ("cuenta_devoluciones", "tarifa_iva", "precio", "unidad", "codigo"):
        op.drop_column("conceptos", campo)
