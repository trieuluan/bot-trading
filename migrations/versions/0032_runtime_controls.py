"""Runtime entry switches (futures_paper, forex_demo, forex_live), all OFF; immutable audit."""
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

ENVS = ("futures_paper", "forex_demo", "forex_live")


def upgrade():
    controls = op.create_table(
        "runtime_controls",
        sa.Column("environment", sa.String(20), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("changed_by", sa.String(64), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(200)),
        sa.CheckConstraint("mode IN ('open','manage_only')", name="ck_runtime_controls_mode"),
    )
    op.create_table(
        "runtime_control_audit",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("environment", sa.String(20), nullable=False),
        sa.Column("action", sa.String(5), nullable=False),
        sa.Column("principal", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("was_enabled", sa.Boolean(), nullable=False),
        sa.Column("now_enabled", sa.Boolean(), nullable=False),
        sa.Column("halted", sa.Boolean()),
        sa.Column("reason", sa.String(200)),
    )
    op.create_table(
        "runtime_control_challenges",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("environment", sa.String(20), nullable=False),
        sa.Column("action", sa.String(5), nullable=False),
        sa.Column("principal", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed", sa.Boolean(), nullable=False),
    )
    # Every environment starts OFF: a deploy never arms anything, Live included.
    op.bulk_insert(controls, [
        {"environment": env, "enabled": False, "mode": "manage_only", "changed_by": "migration",
         "changed_at": datetime.now(timezone.utc), "reason": "default off"} for env in ENVS])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("CREATE FUNCTION runtime_control_audit_immutable() RETURNS trigger AS $$ "
                   "BEGIN RAISE EXCEPTION 'runtime_control_audit is append-only'; END; $$ LANGUAGE plpgsql")
        op.execute("CREATE TRIGGER runtime_control_audit_immutable BEFORE UPDATE OR DELETE ON runtime_control_audit "
                   "FOR EACH ROW EXECUTE FUNCTION runtime_control_audit_immutable()")
    else:
        for event in ("UPDATE", "DELETE"):
            op.execute(f"CREATE TRIGGER runtime_control_audit_no_{event.lower()} BEFORE {event} ON runtime_control_audit "
                       "BEGIN SELECT RAISE(ABORT, 'runtime_control_audit is append-only'); END")


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER runtime_control_audit_immutable ON runtime_control_audit")
        op.execute("DROP FUNCTION runtime_control_audit_immutable()")
    for table in ("runtime_control_challenges", "runtime_control_audit", "runtime_controls"):
        op.drop_table(table)
