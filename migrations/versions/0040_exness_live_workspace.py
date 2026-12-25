"""Reserve a separate workspace for broker-verified Live data."""

from alembic import op
import sqlalchemy as sa

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade():
    workspace = sa.table(
        "workspaces", sa.column("id", sa.String), sa.column("name", sa.String),
        sa.column("venue", sa.String), sa.column("symbol", sa.String),
    )
    op.bulk_insert(workspace, [{"id": "exness_forex_live", "name": "Exness Live data",
                                "venue": "exness_forex_live", "symbol": "XAUUSD"}])


def downgrade():
    raise RuntimeError("Preserve Live history; restore a reviewed backup instead")
