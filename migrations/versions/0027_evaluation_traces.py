"""Persist strategy evaluations without altering source orders."""
import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "evaluation_traces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("as_of", sa.BigInteger(), nullable=False),
        sa.Column("market", sa.String(30), nullable=False),
        sa.Column("mode", sa.String(30), nullable=False),
        sa.Column("symbol", sa.String(30), nullable=False),
        sa.Column("strategy", sa.String(100)),
        sa.Column("strategy_version", sa.String(50)),
        sa.Column("config_hash", sa.String(64)),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("order_id", sa.String(200)),
        sa.Column("label", sa.JSON()),
    )
    op.create_index("ix_evaluation_traces_as_of", "evaluation_traces", ["as_of"])
    op.create_index("ix_evaluation_traces_order_id", "evaluation_traces", ["order_id"])


def downgrade():
    op.drop_table("evaluation_traces")
