"""Runner dynamic execution_plan column, staging active index, and clean forward epoch."""

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

ACTIVE_OLD = sa.text("status IN ('pending','open','closing')")
ACTIVE_NEW = sa.text("status IN ('staging','pending','open','closing')")


def upgrade():
    with op.batch_alter_table("runner_positions") as b:
        b.add_column(sa.Column("execution_plan", sa.JSON(), nullable=True))

    op.drop_index("uq_runner_active_plugin_pair", table_name="runner_positions")
    op.create_index(
        "uq_runner_active_plugin_pair",
        "runner_positions",
        ["account", "symbol", "strategy"],
        unique=True,
        postgresql_where=ACTIVE_NEW,
        sqlite_where=ACTIVE_NEW,
    )

    bind = op.get_bind()
    latest = bind.execute(
        sa.text(
            "SELECT id, risk_per_trade, risk_per_pair, risk_total, beta_max, gross_max, "
            "daily_loss, daily_loss_mode, above_default, spec_hash_at_create "
            "FROM risk_cap_epochs ORDER BY id DESC LIMIT 1"
        )
    ).mappings().first()
    if latest is not None:
        exists = bind.execute(
            sa.text("SELECT 1 FROM risk_cap_epochs WHERE idempotency_key = :k"),
            {"k": "migration-epoch-dynamic-exec-v3"},
        ).first()
        if exists is None:
            bind.execute(
                sa.text(
                    "INSERT INTO risk_cap_epochs ("
                    "id, created_at, created_by, reason, risk_per_trade, risk_per_pair, risk_total, "
                    "beta_max, gross_max, daily_loss, daily_loss_mode, above_default, prev_epoch_id, "
                    "spec_hash_at_create, idempotency_key, token_hash, payload_hash"
                    ") VALUES ("
                    ":id, :created_at, :created_by, :reason, :risk_per_trade, :risk_per_pair, :risk_total, "
                    ":beta_max, :gross_max, :daily_loss, :daily_loss_mode, :above_default, :prev_epoch_id, "
                    ":spec_hash_at_create, :idempotency_key, :token_hash, :payload_hash"
                    ")"
                ),
                {
                    # explicit id: 0035 seeded id=1 explicitly, so the PG sequence is still unadvanced
                    "id": int(latest["id"]) + 1,
                    "created_at": datetime.now(timezone.utc),
                    "created_by": "migration",
                    "reason": "dynamic execution v3 clean epoch",
                    "risk_per_trade": float(latest["risk_per_trade"]),
                    "risk_per_pair": float(latest["risk_per_pair"]),
                    "risk_total": float(latest["risk_total"]),
                    "beta_max": int(latest["beta_max"]),
                    "gross_max": float(latest["gross_max"]),
                    "daily_loss": float(latest["daily_loss"]),
                    "daily_loss_mode": str(latest["daily_loss_mode"]),
                    "above_default": bool(latest["above_default"]),
                    "prev_epoch_id": int(latest["id"]),
                    "spec_hash_at_create": latest["spec_hash_at_create"],
                    "idempotency_key": "migration-epoch-dynamic-exec-v3",
                    "token_hash": "migration",
                    "payload_hash": "migration",
                },
            )
            if bind.dialect.name == "postgresql":
                bind.execute(sa.text(
                    "SELECT setval(pg_get_serial_sequence('risk_cap_epochs','id'), "
                    "(SELECT MAX(id) FROM risk_cap_epochs))"
                ))


def downgrade():
    op.execute("UPDATE runner_positions SET status = 'cancelled' WHERE status = 'staging'")
    op.drop_index("uq_runner_active_plugin_pair", table_name="runner_positions")
    op.create_index(
        "uq_runner_active_plugin_pair",
        "runner_positions",
        ["account", "symbol", "strategy"],
        unique=True,
        postgresql_where=ACTIVE_OLD,
        sqlite_where=ACTIVE_OLD,
    )
    with op.batch_alter_table("runner_positions") as b:
        b.drop_column("execution_plan")
