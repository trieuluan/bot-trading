from sqlalchemy import text

from backend.app.db import engine


def test_0037_epoch_explicit_id_and_followup_insert():
    # Regression for DEP3: 0037 inserted without id -> PG pkey clash with 0035's explicit id=1.
    # sqlite cannot reproduce the clash (rowid autoincrements); real proof was run on PostgreSQL.
    # conftest autouse fixture already ran `alembic upgrade head` on this engine.
    with engine.begin() as c:
        rows = c.execute(text("SELECT id, prev_epoch_id FROM risk_cap_epochs ORDER BY id LIMIT 2")).all()
        assert rows == [(1, None), (2, 1)]
        top = c.execute(text("SELECT max(id) FROM risk_cap_epochs")).scalar_one()
        c.execute(text(
            "INSERT INTO risk_cap_epochs (created_at, created_by, risk_per_trade, risk_per_pair, risk_total, beta_max, "
            "gross_max, daily_loss, daily_loss_mode, above_default, idempotency_key, token_hash, payload_hash) "
            "VALUES (CURRENT_TIMESTAMP,'t',1,1,1,1,1,1,'halt',0,'k-0037','x','x')"))
        assert c.execute(text("SELECT max(id) FROM risk_cap_epochs")).scalar_one() == top + 1
