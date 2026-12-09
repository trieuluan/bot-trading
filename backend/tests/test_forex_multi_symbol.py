from decimal import Decimal

import pytest

from backend.app.db import Session, WorkspaceCandle
from backend.app.forex_conversion import conversion_to_usd, cost_context
from backend.app.forex_costs import account_tag
from backend.app.forex_symbols import SYMBOLS, checked_symbol, configured_symbols

NOW = 1791900000


def test_eleven_symbols_configured(monkeypatch):
    assert len(SYMBOLS) == 11
    assert "XAUUSD" in SYMBOLS and "EURUSD" in SYMBOLS and "GBPJPY" in SYMBOLS
    monkeypatch.delenv("EXNESS_SYMBOLS", raising=False)
    monkeypatch.setenv("EXNESS_SYMBOL", "EURUSD")
    assert configured_symbols() == ("EURUSD",)
    monkeypatch.setenv("EXNESS_SYMBOLS", "XAUUSD, EURUSD, GBPUSD")
    assert configured_symbols() == ("XAUUSD", "EURUSD", "GBPUSD")


def test_checked_symbol_rejects_unsupported():
    assert checked_symbol("EURUSD") == "EURUSD"
    with pytest.raises(ValueError, match="Unsupported Forex symbol"):
        checked_symbol("BTCUSDT")


def test_conversion_direct_usd():
    conv = conversion_to_usd("USD", now=NOW)
    assert conv["verified"] is True
    assert conv["rate"] == Decimal("1")
    assert conv["direction"] == "direct"


def test_conversion_divide_jpy():
    with Session.begin() as s:
        s.add(
            WorkspaceCandle(
                workspace_id="exness_forex",
                symbol="USDJPY",
                timeframe="15m",
                price_type="bid",
                time=NOW - 900,
                open=150.0,
                high=150.5,
                low=149.8,
                close=150.0,
            )
        )
        s.add(
            WorkspaceCandle(
                workspace_id="exness_forex",
                symbol="USDJPY",
                timeframe="15m",
                price_type="ask",
                time=NOW - 900,
                open=150.02,
                high=150.52,
                low=149.82,
                close=150.02,
            )
        )
    conv = conversion_to_usd("JPY", now=NOW)
    assert conv["verified"] is True
    assert conv["pair"] == "USDJPY"
    assert conv["direction"] == "divide_usdjpy"
    assert conv["rate"] == Decimal("1") / Decimal("150.0")


def test_conversion_stale_candle_fails():
    with Session.begin() as s:
        s.add(
            WorkspaceCandle(
                workspace_id="exness_forex",
                symbol="USDJPY",
                timeframe="15m",
                price_type="bid",
                time=NOW - 5000,
                open=150.0,
                high=150.5,
                low=149.8,
                close=150.0,
            )
        )
        s.add(
            WorkspaceCandle(
                workspace_id="exness_forex",
                symbol="USDJPY",
                timeframe="15m",
                price_type="ask",
                time=NOW - 5000,
                open=150.02,
                high=150.52,
                low=149.82,
                close=150.02,
            )
        )
    conv = conversion_to_usd("JPY", now=NOW)
    assert conv["verified"] is False


@pytest.mark.parametrize(
    "currency,pair,bid,ask,loss,gain",
    [
        ("JPY", "USDJPY", 150, 151, Decimal(1) / 150, Decimal(1) / 151),
        ("CAD", "USDCAD", 1.3, 1.31, Decimal(1) / Decimal("1.3"), Decimal(1) / Decimal("1.31")),
        ("CHF", "USDCHF", 0.9, 0.91, Decimal(1) / Decimal("0.9"), Decimal(1) / Decimal("0.91")),
        ("GBP", "GBPUSD", 1.3, 1.31, Decimal("1.31"), Decimal("1.3")),
    ],
)
def test_bid_ask_conversion_and_future_quotes(currency, pair, bid, ask, loss, gain):
    with Session.begin() as session:
        for stamp, value in ((NOW - 900, bid), (NOW, 999)):
            for side, price in (("bid", value), ("ask", ask if stamp < NOW else 1000)):
                session.add(
                    WorkspaceCandle(
                        workspace_id="exness_forex",
                        symbol=pair,
                        timeframe="15m",
                        price_type=side,
                        time=stamp,
                        open=price,
                        high=price,
                        low=price,
                        close=price,
                    )
                )
    result = conversion_to_usd(currency, now=NOW)
    assert result["rate"] == loss and result["gain_rate"] == gain
    assert result["observed_at"] == NOW


def test_missing_conversion_or_commission_cannot_be_verified():
    with pytest.raises(ValueError, match="conversion"):
        cost_context({"quote_currency": "JPY", "account_currency": "USD", "commission_per_unit": 0}, NOW)
    result = cost_context({"quote_currency": "USD", "account_currency": "USD", "commission_per_unit": None}, NOW)
    assert result["commission_per_unit"] is None


def test_forex_does_not_inherit_gold_daily_break():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from backend.app.exness_sessions import session_closed_ahead

    stamp = int(datetime(2026, 10, 20, 16, 45, tzinfo=ZoneInfo("America/New_York")).timestamp())
    assert session_closed_ahead(stamp, symbol="XAUUSD")
    assert not session_closed_ahead(stamp, symbol="EURUSD")


def test_api_symbol_validation_and_isolated_candles(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app.main import app

    monkeypatch.setenv("EXNESS_SYMBOLS", "XAUUSD,EURUSD")
    with Session.begin() as session:
        for symbol, price in (("XAUUSD", 4000), ("EURUSD", 1.15)):
            session.add(
                WorkspaceCandle(
                    workspace_id="exness_forex",
                    symbol=symbol,
                    timeframe="15m",
                    price_type="bid",
                    time=NOW,
                    open=price,
                    high=price,
                    low=price,
                    close=price,
                )
            )
    client = TestClient(app)
    for symbol, price in (("XAUUSD", 4000), ("EURUSD", 1.15)):
        response = client.get(f"/api/workspaces/exness_forex/candles?symbol={symbol}")
        assert response.status_code == 200
        assert response.json()["workspace"]["symbol"] == symbol
        assert response.json()["candles"][0]["close"] == price
    for endpoint in ("dashboard", "candles", "execution", "quotes/stream"):
        assert client.get(f"/api/workspaces/exness_forex/{endpoint}?symbol=GBPUSD").status_code == 422


def test_database_migration_preserves_populated_xau_and_allows_same_keys(tmp_path):
    import importlib.util
    from pathlib import Path

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    spec = importlib.util.spec_from_file_location("forex_symbols_migration", Path("migrations/versions/0024_forex_symbols.py"))
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    old_keys = {
        "workspace_feed_state": ["workspace_id", "timeframe"],
        "forex_observations": ["workspace_id", "candle_time"],
        "forex_gap_audits": ["workspace_id", "after", "before"],
        "forex_instrument_state": ["workspace_id"],
        "exness_execution_trades": ["account", "signal_time"],
    }
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    with engine.begin() as connection:
        metadata = sa.MetaData()
        for name, keys in old_keys.items():
            table = sa.Table(
                name,
                metadata,
                *[sa.Column(key, sa.String, primary_key=True) for key in keys],
                sa.Column("payload", sa.String),
            )
            table.create(connection)
            connection.execute(table.insert().values(**dict.fromkeys(keys, "same"), payload="original"))
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        migrated = sa.MetaData()
        migrated.reflect(connection)
        for name, keys in old_keys.items():
            table = migrated.tables[name]
            rows = connection.execute(sa.select(table)).mappings().all()
            assert len(rows) == 1 and rows[0]["symbol"] == "XAUUSD" and rows[0]["payload"] == "original"
            connection.execute(table.insert().values(**dict.fromkeys(keys, "same"), symbol="EURUSD", payload="new"))
            assert connection.scalar(sa.select(sa.func.count()).select_from(table)) == 2
    engine.dispose()


def test_live_sync_prioritizes_latest_after_sleep_without_skipping_cursor():
    from types import SimpleNamespace

    from backend.app.db import WorkspaceFeedState
    from backend.app.exness_feed import sync_page

    calls = []
    api = SimpleNamespace(candle_limit=2, candles=lambda *args, **kwargs: calls.append(args) or [])
    with Session.begin() as session:
        state = session.get(WorkspaceFeedState, ("exness_forex", "XAUUSD", "15m"))
        state.started_at = state.checked_until = NOW - 20 * 900
        state.error = state.retry_at = None
    sync_page(api, "15m", now=NOW, live_first=True)
    assert calls[0][3] == NOW
    assert calls[1][2] == NOW - 20 * 900
    with Session() as session:
        assert session.get(WorkspaceFeedState, ("exness_forex", "XAUUSD", "15m")).checked_until == NOW - 18 * 900


def test_cost_identity_and_staleness_fail_closed():
    profile = {
        "instrument": "EURUSD",
        "account_tag": account_tag("acc"),
        "observed_at": NOW,
        "account_currency": "USD",
        "quote_currency": "USD",
        "commission_per_unit": 0,
    }
    assert cost_context(profile, NOW, account="acc", symbol="EURUSD")["quote_to_account_loss"] == "1"
    for account, symbol, now in (
        ("other", "EURUSD", NOW),
        ("acc", "XAUUSD", NOW),
        ("acc", "EURUSD", NOW + 3600),
        ("acc", "EURUSD", NOW - 1),
    ):
        with pytest.raises(ValueError):
            cost_context(profile, now, account=account, symbol=symbol)
    with pytest.raises(ValueError):
        cost_context({**profile, "quote_currency": None}, NOW)


def test_broker_csv_filters_symbol_and_has_price_precision(monkeypatch):
    import csv
    import io

    from fastapi.testclient import TestClient

    from backend.app.db import ExnessDeal
    from backend.app.main import app

    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "acc")
    monkeypatch.setenv("EXNESS_SYMBOLS", "XAUUSD,EURUSD")
    with Session.begin() as session:
        for symbol, pid, price in (("XAUUSD", "1", "4000.001"), ("EURUSD", "2", "1.12345")):
            session.add(
                ExnessDeal(
                    account="acc",
                    deal_id=pid,
                    position_id=pid,
                    event_time=NOW,
                    snapshot={
                        "instrument": symbol,
                        "type": "open",
                        "direction": "buy",
                        "price": price,
                        "volume": "0.01",
                        "event_time": NOW,
                    },
                )
            )
    client = TestClient(app)
    response = client.get("/api/workspaces/exness_forex/execution/trades.csv?symbol=EURUSD")
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 1 and rows[0]["symbol"] == "EURUSD" and rows[0]["open_price"] == "1.12345"
    assert client.get("/api/workspaces/exness_forex/execution/trades.csv?symbol=GBPUSD").status_code == 422
