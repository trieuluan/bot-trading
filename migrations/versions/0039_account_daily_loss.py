"""Scope daily equity baselines to a broker account; preserve unscoped history."""

import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None

TABLES = ("equity_snapshots", "daily_loss_baselines")
LEGACY = "__legacy__"


def upgrade():
    sqlite = op.get_bind().dialect.name == "sqlite"
    for table in TABLES:
        with op.batch_alter_table(table, recreate="always", naming_convention={"pk": "pk_%(table_name)s"}) as batch:
            batch.add_column(sa.Column("venue", sa.String(30), nullable=False, server_default=LEGACY))
            batch.add_column(sa.Column("account", sa.String(64), nullable=False, server_default=LEGACY))
            batch.drop_constraint(f"pk_{table}" if sqlite else f"{table}_pkey", type_="primary")
            batch.create_primary_key(f"pk_{table}", ["venue", "account", "utc_day"])


def downgrade():
    for table in TABLES:
        if op.get_bind().execute(sa.text(f"SELECT 1 FROM {table} WHERE venue != :legacy OR account != :legacy LIMIT 1"), {"legacy": LEGACY}).first():
            raise RuntimeError("Scoped baselines exist; restore a backup rather than merge accounts")
    for table in TABLES:
        with op.batch_alter_table(table, recreate="always") as batch:
            batch.drop_constraint(f"pk_{table}", type_="primary")
            batch.drop_column("venue")
            batch.drop_column("account")
            batch.create_primary_key(f"{table}_pkey", ["utc_day"])
