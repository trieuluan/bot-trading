"""Paper-futures risk cap epochs (append-only), run intervals, epoch_id on positions/traces/events."""
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

def _immutable(table, on_delete_only=False):
    events = ("DELETE",) if on_delete_only else ("UPDATE", "DELETE")
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"CREATE FUNCTION {table}_immutable() RETURNS trigger AS $$ "
                   f"BEGIN RAISE EXCEPTION '{table} is append-only'; END; $$ LANGUAGE plpgsql")
        op.execute(f"CREATE TRIGGER {table}_immutable BEFORE {' OR '.join(events)} ON {table} "
                   f"FOR EACH ROW EXECUTE FUNCTION {table}_immutable()")
    else:
        for e in events:
            op.execute(f"CREATE TRIGGER {table}_no_{e.lower()} BEFORE {e} ON {table} "
                       f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")

def upgrade():
    epochs = op.create_table(
        "risk_cap_epochs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("reason", sa.String(200)),
        sa.Column("risk_per_trade", sa.Float(), nullable=False),
        sa.Column("risk_per_pair", sa.Float(), nullable=False),
        sa.Column("risk_total", sa.Float(), nullable=False),
        sa.Column("beta_max", sa.Integer(), nullable=False),
        sa.Column("gross_max", sa.Float(), nullable=False),
        sa.Column("daily_loss", sa.Float(), nullable=False),
        sa.Column("daily_loss_mode", sa.String(12), nullable=False),
        sa.Column("above_default", sa.Boolean(), nullable=False),
        sa.Column("prev_epoch_id", sa.Integer()),
        sa.Column("spec_hash_at_create", sa.String(64)),
        sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.CheckConstraint("daily_loss_mode IN ('would_halt','halt')", name="ck_risk_cap_epochs_mode"),
    )
    op.create_table(
        "risk_cap_epoch_runtime",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("epoch_id", sa.Integer(), nullable=False, index=True),
        sa.Column("started_at", sa.BigInteger(), nullable=False),
        sa.Column("effective_from", sa.BigInteger(), nullable=False),
        sa.Column("ended_at", sa.BigInteger(), nullable=False),
    )
    op.bulk_insert(epochs, [{
        "id": 1, "created_at": datetime.now(timezone.utc), "created_by": "migration", "reason": "defaults (epoch 1)",
        "risk_per_trade": 0.005, "risk_per_pair": 0.02, "risk_total": 0.04, "beta_max": 3, "gross_max": 2.0,
        "daily_loss": 0.05, "daily_loss_mode": "would_halt", "above_default": False, "prev_epoch_id": None,
        "idempotency_key": "migration-epoch-1", "token_hash": "migration", "payload_hash": "migration"}])
    _immutable("risk_cap_epochs")
    _immutable("risk_cap_epoch_runtime", on_delete_only=True)  # ended_at heartbeat is the only mutable column
    with op.batch_alter_table("runner_positions") as b:
        b.add_column(sa.Column("epoch_id", sa.Integer(), nullable=True))
    op.execute("UPDATE runner_positions SET epoch_id = 1")
    with op.batch_alter_table("evaluation_traces") as b:
        b.add_column(sa.Column("epoch_id", sa.Integer(), nullable=True))
    with op.batch_alter_table("events") as b:
        b.add_column(sa.Column("epoch_id", sa.Integer(), nullable=True))
    with op.batch_alter_table("runtime_control_challenges") as b:
        b.add_column(sa.Column("payload_hash", sa.String(64), nullable=True))
        b.alter_column("action", existing_type=sa.String(5), type_=sa.String(12))

def downgrade():
    with op.batch_alter_table("runtime_control_challenges") as b:
        b.drop_column("payload_hash")
    for t in ("events", "evaluation_traces", "runner_positions"):
        with op.batch_alter_table(t) as b:
            b.drop_column("epoch_id")
    if op.get_bind().dialect.name == "postgresql":
        for t in ("risk_cap_epoch_runtime", "risk_cap_epochs"):
            op.execute(f"DROP TRIGGER {t}_immutable ON {t}")
            op.execute(f"DROP FUNCTION {t}_immutable()")
    op.drop_table("risk_cap_epoch_runtime")
    op.drop_table("risk_cap_epochs")
