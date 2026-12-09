from fastapi.testclient import TestClient

from backend.app.db import EvaluationTrace, Session
from backend.app.main import app
from backend.app.portfolio_analytics import metrics

client = TestClient(app)


def test_auth_and_environment_validation(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "secret")
    assert client.get("/api/portfolio/overview").status_code == 401
    monkeypatch.delenv("APP_PASSWORD")
    assert client.get("/api/analytics/summary?environment=invalid").status_code == 422
    assert client.get("/api/analytics/summary?environment=live").json()["accounts"] == []


def test_shadow_segregated_costs_and_traces():
    with Session.begin() as session:
        session.add_all(
            [
                EvaluationTrace(
                    id="sh-1",
                    as_of=100,
                    market="exness",
                    mode="demo",
                    symbol="XAUUSD",
                    strategy="donchian_ts_momentum",
                    snapshot={"state": "blocked", "planned": {"side": "long", "entry": 2000, "stop": 1990}},
                    label={"closed_at": 200, "r_multiple": 1.0, "source": "shadow_counterfactual"},
                ),
                EvaluationTrace(
                    id="sh-2",
                    as_of=100,
                    market="exness",
                    mode="demo",
                    symbol="EURUSD",
                    strategy="ema_pullback",
                    snapshot={"state": "no_signal"},
                ),
            ]
        )
    account = client.get("/api/analytics/summary?environment=shadow").json()["accounts"][0]
    assert account["currency"] == "USD"
    assert account["closed_trades"] == 1 and account["low_sample"]
    assert account["expectancy_r"] == 1.0 and account["fee_drag"] is None
    assert account["equity"] is None and account["equity_curve"] is None
    assert all(
        row["environment"] == "paper"
        for row in client.get("/api/portfolio/overview?environment=paper").json()["accounts"]
    )


def test_sample_threshold_and_missing_values():
    trades = [{"time": i, "pnl": 1, "r": 1, "fee": 0.5} for i in range(100)]
    assert metrics(trades, baseline=100)["low_sample"]
    assert metrics(trades)["independent_sample_count"] is None
    trades[0]["pnl"] = None
    assert metrics(trades, baseline=100)["equity_curve"] is None
    assert metrics(trades)["realized_pnl"] is None
