"""Per-environment risk cap epochs (futures_paper, forex_demo, forex_live)."""

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "risk_cap_epochs",
        sa.Column(
            "environment",
            sa.String(20),
            nullable=False,
            server_default="futures_paper",
        ),
    )
    op.create_index(
        "ix_risk_cap_epochs_env_id",
        "risk_cap_epochs",
        ["environment", "id"],
    )

    bind = op.get_bind()
    max_id = bind.execute(sa.text("SELECT COALESCE(MAX(id), 0) FROM risk_cap_epochs")).scalar() or 0
    now = datetime.now(timezone.utc)

    seeds = [
        {
            "id": int(max_id) + 1,
            "environment": "forex_demo",
            "created_at": now,
            "created_by": "migration",
            "reason": "default forex_demo epoch (cluster=currency, gross_max=6.0x)",
            "risk_per_trade": 0.005,
            "risk_per_pair": 0.02,
            "risk_total": 0.04,
            "beta_max": 3,
            "gross_max": 6.0,
            "daily_loss": 0.05,
            "daily_loss_mode": "would_halt",
            "above_default": False,
            "prev_epoch_id": None,
            "spec_hash_at_create": None,
            "idempotency_key": "migration-epoch-forex-demo-1",
            "token_hash": "migration",
            "payload_hash": "migration",
        },
        {
            "id": int(max_id) + 2,
            "environment": "forex_live",
            "created_at": now,
            "created_by": "migration",
            "reason": "default forex_live epoch (strict halt 3% daily, gross_max=4.0x)",
            "risk_per_trade": 0.005,
            "risk_per_pair": 0.015,
            "risk_total": 0.03,
            "beta_max": 2,
            "gross_max": 4.0,
            "daily_loss": 0.03,
            "daily_loss_mode": "halt",
            "above_default": False,
            "prev_epoch_id": None,
            "spec_hash_at_create": None,
            "idempotency_key": "migration-epoch-forex-live-1",
            "token_hash": "migration",
            "payload_hash": "migration",
        },
    ]

    for row in seeds:
        exists = bind.execute(
            sa.text("SELECT 1 FROM risk_cap_epochs WHERE idempotency_key = :k"),
            {"k": row["idempotency_key"]},
        ).first()
        if exists is None:
            bind.execute(
                sa.text(
                    "INSERT INTO risk_cap_epochs ("
                    "id, environment, created_at, created_by, reason, risk_per_trade, risk_per_pair, risk_total, "
                    "beta_max, gross_max, daily_loss, daily_loss_mode, above_default, prev_epoch_id, "
                    "spec_hash_at_create, idempotency_key, token_hash, payload_hash"
                    ") VALUES ("
                    ":id, :environment, :created_at, :created_by, :reason, :risk_per_trade, :risk_per_pair, :risk_total, "
                    ":beta_max, :gross_max, :daily_loss, :daily_loss_mode, :above_default, :prev_epoch_id, "
                    ":spec_hash_at_create, :idempotency_key, :token_hash, :payload_hash"
                    ")"
                ),
                row,
            )

    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "SELECT setval(pg_get_serial_sequence('risk_cap_epochs', 'id'), "
                "(SELECT COALESCE(MAX(id), 1) FROM risk_cap_epochs))"
            )
        )


def downgrade():
    op.drop_index("ix_risk_cap_epochs_env_id", table_name="risk_cap_epochs")
    op.drop_column("risk_cap_epochs", "environment")
