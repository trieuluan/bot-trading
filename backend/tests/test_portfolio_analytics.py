from fastapi.testclient import TestClient

from backend.app.db import ForexPaperAccount, ForexPaperTrade, Session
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
        session.add(ForexPaperAccount(workspace_id="exness_forex", channel="live", started_at=1, last_candle=1, balance=10010, blocked=False))
        session.add_all([
            ForexPaperTrade(workspace_id="exness_forex", channel="live", confirm_time=1, snapshot={"status": "resolved", "exit_time": 2, "pnl": 10, "net_r": 1, "commission_verified": False}),
            ForexPaperTrade(workspace_id="exness_forex", channel="live", confirm_time=2, snapshot={"status": "skipped"}),
        ])
    account = client.get("/api/analytics/summary?environment=shadow").json()["accounts"][0]
    assert account["currency"] == "USD"
    assert account["closed_trades"] == 1 and account["low_sample"]
    assert account["expectancy_r"] == 1 and account["fee_drag"] is None
    assert account["equity"] is None and account["equity_curve"][-1]["equity"] == 10010
    assert all(row["environment"] == "paper" for row in client.get("/api/portfolio/overview?environment=paper").json()["accounts"])


def test_sample_threshold_and_missing_values():
    trades = [{"time": i, "pnl": 1, "r": 1, "fee": 0.5} for i in range(100)]
    assert metrics(trades, baseline=100)["low_sample"]
    assert metrics(trades)["independent_sample_count"] is None
    trades[0]["pnl"] = None
    assert metrics(trades, baseline=100)["equity_curve"] is None
    assert metrics(trades)["realized_pnl"] is None
