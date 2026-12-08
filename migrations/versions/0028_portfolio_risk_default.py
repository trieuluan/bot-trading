"""Default portfolio risk to 4%, auditing NULL backfills."""
import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("portfolio_risk_backfill_audit"):
        op.create_table(
            "portfolio_risk_backfill_audit",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("state_id", sa.Integer, nullable=False),
            sa.Column("old_value", sa.Float, nullable=True),
            sa.Column("new_value", sa.Float, nullable=False),
            sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        )
    op.execute("INSERT INTO portfolio_risk_backfill_audit (state_id, old_value, new_value) "
               "SELECT id, max_portfolio_risk_percent, 4.0 FROM auto_paper_state "
               "WHERE max_portfolio_risk_percent IS NULL")
    op.execute("UPDATE auto_paper_state SET max_portfolio_risk_percent = 4.0 "
               "WHERE max_portfolio_risk_percent IS NULL")
    with op.batch_alter_table("auto_paper_state") as batch:
        batch.alter_column("max_portfolio_risk_percent", existing_type=sa.Float(), server_default="4.0")


def downgrade():
    # Keep the audit and backfilled values: later edits must not be overwritten.
    with op.batch_alter_table("auto_paper_state") as batch:
        batch.alter_column("max_portfolio_risk_percent", existing_type=sa.Float(), server_default=None)
