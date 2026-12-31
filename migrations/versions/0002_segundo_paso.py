"""segundo paso del ingreso"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("usuarios", sa.Column("totp_secreto", sa.String(length=300)))
    op.add_column(
        "usuarios",
        sa.Column("totp_activo", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("usuarios", sa.Column("totp_ultimo", sa.Integer()))
    op.add_column(
        "usuarios",
        sa.Column("codigos_recuperacion", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    for columna in ("codigos_recuperacion", "totp_ultimo", "totp_activo", "totp_secreto"):
        op.drop_column("usuarios", columna)
