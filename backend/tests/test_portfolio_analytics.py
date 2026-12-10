import pytest
from fastapi.testclient import TestClient

from backend.app.db import EvaluationTrace, ExnessExecutionState, PaperTrade, PaperWallet, Session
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


def test_real_paper_demo_live_capitals_segregated(monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "30000149831")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "28000110257")

    with Session.begin() as session:
        wallet = session.get(PaperWallet, 1)
        wallet.initial_balance = 10000.0
        wallet.balance = 5550.08
        wallet.quote = {"fairPrice": 2000.0, "time": 1700000100}
        session.add(
            PaperTrade(
                id=991,
                symbol="BTC_USDT",
                side="long",
                quantity=0.5,
                contracts=50.0,
                entry=1900.0,
                stop=1800.0,
                target=2200.0,
                leverage=2,
                entry_time=1700000000,
                entry_fee=0.5,
            )
        )
        session.add(
            ExnessExecutionState(
                account="31000117657",
                enabled=False,
                started_at=1,
                snapshot={
                    "demo_cutover_flat_at": 1700000000,
                    "broker": {
                        "positions": [],
                        "orders": [],
                        "account_state": {
                            "currency": "USD",
                            "balance": "10043.71",
                            "equity": "10043.71",
                            "used_margin": "0",
                        },
                    },
                },
            )
        )
        session.add(
            ExnessExecutionState(
                account="30000149831",
                enabled=True,
                started_at=1,
                snapshot={
                    "demo_verified": True,
                    "account_mode": "demo",
                    "verified_at": 1700000200,
                    "broker": {
                        "positions": [],
                        "orders": [],
                        "account_state": {
                            "currency": "USD",
                            "balance": "12768.49",
                            "equity": "12768.49",
                            "used_margin": "0",
                        },
                    },
                },
            )
        )
        session.add(
            ExnessExecutionState(
                account="28000110257",
                enabled=False,
                started_at=1,
                snapshot={
                    "account_mode": "real",
                    "verified_at": 1700000300,
                    "broker": {
                        "positions": [],
                        "orders": [],
                        "account_state": {
                            "currency": "USD",
                            "balance": "251.06",
                            "equity": "251.06",
                            "used_margin": "0",
                        },
                    },
                },
            )
        )

    overview = client.get("/api/portfolio/overview").json()["accounts"]
    demo_rows = [row for row in overview if row["environment"] == "demo"]
    assert demo_rows[0]["account_id"] == "30000149831"
    assert demo_rows[0]["is_active_account"] is True
    assert demo_rows[1]["account_id"] == "31000117657"
    assert demo_rows[1]["is_active_account"] is False
    by_env = {row["environment"]: row for row in reversed(overview)}

    assert by_env["paper"]["currency"] == "USDT"
    assert by_env["paper"]["balance"] == 5550.08
    # Open 0.5 BTC long @ 1900 marked @ 2000 => +50 unrealized => 5600.08 equity
    assert by_env["paper"]["unrealized_pnl"] == 50.0
    assert by_env["paper"]["equity"] == 5600.08
    assert by_env["paper"]["used_margin"] == 475.0
    assert by_env["paper"]["open_positions"] == 1

    assert by_env["demo"]["account_id"] == "30000149831"
    assert by_env["demo"]["currency"] == "USD"
    assert by_env["demo"]["balance"] == 12768.49
    assert by_env["demo"]["equity"] == 12768.49
    assert by_env["demo"]["free_margin"] == 12768.49

    assert by_env["live"]["account_id"] == "28000110257"
    assert by_env["live"]["currency"] == "USD"
    assert by_env["live"]["balance"] == 251.06
    assert by_env["live"]["equity"] == 251.06

    summary = client.get("/api/analytics/summary").json()["accounts"]
    assert {row["environment"] for row in summary} >= {"paper", "demo", "live"}

    controls = client.get("/api/controls").json()
    caps = controls["account_capitals"]
    assert caps["futures_paper"]["equity"] == 5600.08
    assert caps["futures_paper"]["currency"] == "USDT"
    assert caps["futures_paper"]["risk_per_trade_amount"] == pytest.approx(
        round(5600.08 * caps["futures_paper"]["risk_per_trade_pct"] / 100.0, 2)
    )
    assert caps["forex_demo"]["equity"] == 12768.49
    assert caps["forex_demo"]["risk_per_trade_amount"] == pytest.approx(
        round(12768.49 * caps["forex_demo"]["risk_per_trade_pct"] / 100.0, 2)
    )
    assert caps["forex_live"]["equity"] == 251.06
    assert caps["forex_live"]["risk_per_trade_amount"] == pytest.approx(
        round(251.06 * caps["forex_live"]["risk_per_trade_pct"] / 100.0, 2)
    )

    monkeypatch.setattr("backend.app.portfolio_analytics._runtime_risk_percentages", lambda _s: (0.5, 4.0, 0.5, 4.0))
    default_caps = client.get("/api/controls").json()["account_capitals"]
    assert default_caps["futures_paper"]["risk_per_trade_amount"] == 28.0
    assert default_caps["forex_demo"]["risk_per_trade_amount"] == 63.84
    assert default_caps["forex_live"]["risk_per_trade_amount"] == 1.26
