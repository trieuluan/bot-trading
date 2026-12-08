from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app import daily_loss
from backend.app.db import RiskHaltState


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    RiskHaltState.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE daily_loss_baselines (utc_day VARCHAR(10) PRIMARY KEY, opening_equity VARCHAR(100) NOT NULL)"))
        connection.execute(text("INSERT INTO risk_halt_state VALUES (1, false, NULL, CURRENT_TIMESTAMP, 0)"))
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(daily_loss, "Session", factory)
    return factory


def evaluate(equity, **kwargs):
    now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    args = dict(opening_equity="1000", opening_at=now.replace(hour=0), equity=equity, equity_at=now, now=now)
    args.update(kwargs)
    return daily_loss.evaluate_daily_loss(**args)


def test_threshold_latch_and_manual_rearm(db):
    assert evaluate("950.01")
    assert not evaluate("950")
    assert not evaluate("1000")
    with db.begin() as session:
        state = session.get(RiskHaltState, 1)
        assert state.halted and state.reason == "daily loss limit reached"
        state.halted = False
    assert evaluate("1000")
    assert not evaluate("949")


@pytest.mark.parametrize("kwargs", [
    {"equity": None}, {"equity": "NaN"}, {"opening_equity": "0"},
    {"opening_at": None}, {"equity_at": None},
    {"equity_at": datetime(2026, 1, 1, 11, tzinfo=timezone.utc)},
    {"opening_at": datetime(2026, 1, 1, tzinfo=None)},
])
def test_invalid_data_latches(db, kwargs):
    assert not evaluate(**({"equity": "1000"} | kwargs))
    with db() as session:
        assert session.get(RiskHaltState, 1).halted


def test_baseline_persists_and_mismatch_latches(db):
    assert evaluate("1000")
    assert not evaluate("1000", opening_equity="1001")
    with db() as session:
        assert session.get(RiskHaltState, 1).reason == "daily loss opening equity mismatch"


def test_missing_latch_fails_closed(db):
    with db.begin() as session:
        session.delete(session.get(RiskHaltState, 1))
    with pytest.raises(RuntimeError):
        evaluate("1000")
