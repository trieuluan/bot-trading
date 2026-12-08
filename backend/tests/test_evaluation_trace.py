import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import EvaluationTrace
from app.evaluation_trace import label_closed_order, persist_evaluation


def test_trace_persistence_and_closed_order_label():
    engine = create_engine("sqlite://")
    EvaluationTrace.__table__.create(engine)
    with Session(engine) as session:
        trace = persist_evaluation(session, as_of=100, market="futures", mode="paper", symbol="BTCUSDT",
                                   evaluation={"state": "no_signal", "checklist": []},
                                   features={"atr": {"value": 2.5, "as_of": 99, "source": "candles"}})
        trace_id = trace.id
        session.commit()
    with Session(engine) as session:
        trace = session.get(EvaluationTrace, trace_id)
        assert trace.label is None and trace.order_id is None
        assert trace.snapshot["features"]["atr"]["value"] == 2.5
        assert trace.snapshot["features"]["funding"]["missing"] is True
        trace.order_id = "paper:1"
        assert label_closed_order(trace, order_id="paper:1", status="closed", closed_at=120, net_pnl=9, initial_risk=10,
                                  source="paper ledger")["r_multiple"] == 0.9
        session.commit()
    with Session(engine) as session:
        assert session.get(EvaluationTrace, trace_id).label["outcome"] == "win"


def test_future_features_and_invalid_labels_rejected():
    engine = create_engine("sqlite://")
    EvaluationTrace.__table__.create(engine)
    with Session(engine) as session:
        args = dict(as_of=100, market="forex", mode="demo", symbol="EURUSD", evaluation={"state": "blocked"})
        with pytest.raises(ValueError):
            persist_evaluation(session, **args, features={"funding": {"value": 1, "as_of": 101, "source": "feed"}})
        trace = persist_evaluation(session, **args, order_id="demo:1", blocked_reason="risk")
        with pytest.raises(ValueError):
            label_closed_order(trace, order_id="demo:1", status="closed", closed_at=110, net_pnl=1, initial_risk=0, source="ledger")
        assert trace.label is None
