import importlib

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


def test_default_backfill_audit_and_existing_limits(monkeypatch):
    migration = importlib.import_module("migrations.versions.0028_portfolio_risk_default")
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE auto_paper_state (id INTEGER PRIMARY KEY, max_portfolio_risk_percent FLOAT)"))
        connection.execute(text("INSERT INTO auto_paper_state VALUES (1, NULL), (2, 2.0), (3, 6.0)"))
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        assert connection.execute(text("SELECT max_portfolio_risk_percent FROM auto_paper_state ORDER BY id")).scalars().all() == [4, 2, 6]
        assert connection.execute(text("SELECT state_id, old_value, new_value FROM portfolio_risk_backfill_audit")).all() == [(1, None, 4)]
        connection.execute(text("INSERT INTO auto_paper_state (id) VALUES (4)"))
        assert connection.execute(text("SELECT max_portfolio_risk_percent FROM auto_paper_state WHERE id=4")).scalar_one() == 4
        migration.downgrade()
        migration.upgrade()
        assert connection.execute(text("SELECT count(*) FROM portfolio_risk_backfill_audit")).scalar_one() == 1
