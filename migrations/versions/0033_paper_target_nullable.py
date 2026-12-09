"""paper_trades.target nullable: stop-only paper entries (Donchian has no TP)."""
import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

def upgrade():
    with op.batch_alter_table("paper_trades") as batch:
        batch.alter_column("target", existing_type=sa.Float(), nullable=True)

def downgrade():
    # ponytail: fails if stop-only rows exist; backfill target first if a downgrade is ever needed.
    with op.batch_alter_table("paper_trades") as batch:
        batch.alter_column("target", existing_type=sa.Float(), nullable=False)
