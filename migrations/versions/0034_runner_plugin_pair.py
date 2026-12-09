"""runner_positions: one active row per account/symbol/PLUGIN (was per account/symbol). FWD1 per-plugin positions."""
import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

ACTIVE = sa.text("status IN ('pending','open','closing')")

def upgrade():
    op.drop_index("uq_runner_active_pair", table_name="runner_positions")
    op.create_index("uq_runner_active_plugin_pair", "runner_positions", ["account", "symbol", "strategy"], unique=True,
                    postgresql_where=ACTIVE, sqlite_where=ACTIVE)

def downgrade():
    # ponytail: fails if two plugins hold the same pair; close those positions first.
    op.drop_index("uq_runner_active_plugin_pair", table_name="runner_positions")
    op.create_index("uq_runner_active_pair", "runner_positions", ["account", "symbol"], unique=True,
                    postgresql_where=ACTIVE, sqlite_where=ACTIVE)
