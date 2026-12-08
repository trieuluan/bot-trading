"""Persistent risk HALT and confirmation challenges."""
import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "risk_halt_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("halted", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(500)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name="risk_halt_singleton"),
    )
    op.create_table(
        "risk_halt_challenges",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed", sa.Boolean(), nullable=False),
        sa.Column("state_version", sa.Integer(), nullable=False),
    )
    # Deployment starts halted until a human reconciles existing positions and orders.
    op.execute(sa.text("INSERT INTO risk_halt_state (id, halted, reason, updated_at, version) "
                       "VALUES (1, true, 'initial reconciliation required', CURRENT_TIMESTAMP, 0)"))


def downgrade():
    op.drop_table("risk_halt_challenges")
    op.drop_table("risk_halt_state")
