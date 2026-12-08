"""Runner outbox, reservations/positions, equity snapshots, heartbeats."""
import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

ACTIVE = sa.text("status IN ('pending','open','closing')")

def upgrade():
    op.create_table(
        "runner_evaluations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("venue", sa.String(30), nullable=False),
        sa.Column("account", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(30), nullable=False),
        sa.Column("strategy", sa.String(100), nullable=False),
        sa.Column("strategy_version", sa.String(50), nullable=False),
        sa.Column("timeframe", sa.Integer(), nullable=False),
        sa.Column("candle_close", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("phase", sa.String(12), nullable=False),
        sa.Column("lease_until", sa.BigInteger(), nullable=False),
        sa.Column("position_id", sa.String(36)),
        sa.Column("outcome", sa.String(300)),
        sa.UniqueConstraint("venue", "account", "symbol", "strategy_version", "timeframe", "candle_close",
                            name="uq_runner_evaluation"),
    )
    op.create_table(
        "runner_positions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("venue", sa.String(30), nullable=False),
        sa.Column("account", sa.String(64), nullable=False),
        sa.Column("symbol", sa.String(30), nullable=False),
        sa.Column("strategy", sa.String(100), nullable=False),
        sa.Column("side", sa.String(5), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("size", sa.Float(), nullable=False),
        sa.Column("entry", sa.Float(), nullable=False),
        sa.Column("stop", sa.Float(), nullable=False),
        sa.Column("target", sa.Float()),
        sa.Column("risk", sa.Float(), nullable=False),
        sa.Column("notional", sa.Float(), nullable=False),
        sa.Column("stop_on_broker", sa.Boolean(), nullable=False),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("broker_order_id", sa.String(200)),
        sa.Column("trace_id", sa.String(36)),
        sa.Column("opened_at", sa.BigInteger()),
        sa.Column("closed_at", sa.BigInteger()),
        sa.Column("net_pnl", sa.Float()),
    )
    op.create_index("ix_runner_positions_account", "runner_positions", ["account"])
    op.create_index("uq_runner_active_pair", "runner_positions", ["account", "symbol"], unique=True,
                    postgresql_where=ACTIVE, sqlite_where=ACTIVE)
    op.create_table(
        "equity_snapshots",
        sa.Column("utc_day", sa.String(10), primary_key=True),
        sa.Column("equity", sa.String(100), nullable=False),
        sa.Column("as_of", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.String(100), nullable=False),
    )
    op.create_table(
        "runner_heartbeats",
        sa.Column("worker", sa.String(64), primary_key=True),
        sa.Column("beat_at", sa.BigInteger(), nullable=False),
        sa.Column("last_candle_close", sa.BigInteger()),
        sa.Column("lag_seconds", sa.Integer()),
        sa.Column("stop_capable", sa.Boolean(), nullable=False),
        sa.Column("issues", sa.JSON(), nullable=False),
    )

def downgrade():
    for table in ("runner_heartbeats", "equity_snapshots", "runner_positions", "runner_evaluations"):
        op.drop_table(table)
