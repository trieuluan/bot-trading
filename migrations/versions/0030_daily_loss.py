"""Persist UTC daily loss equity baselines."""
import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "daily_loss_baselines",
        sa.Column("utc_day", sa.String(10), primary_key=True),
        sa.Column("opening_equity", sa.String(100), nullable=False),
    )


def downgrade():
    op.drop_table("daily_loss_baselines")
