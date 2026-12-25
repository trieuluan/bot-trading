from fastapi.testclient import TestClient
import pytest

from backend.app.db import (
    EvaluationTrace,
    ExnessDeal,
    MarketCandle,
    PaperTrade,
    Session,
    WorkspaceCandle,
)
from backend.app.main import app

client = TestClient(app)


def seed():
    with Session.begin() as session:
        session.add_all(
            [
                PaperTrade(
                    id=1,
                    symbol="BTC_USDT",
                    side="long",
                    entry_time=90000,
                    entry=100,
                    quantity=2,
                    contracts=2,
                    stop=90,
                    target=120,
                    entry_fee=1,
                    exit_fee=0,
                    funding_cost=0,
                ),
                PaperTrade(
                    id=2,
                    symbol="ETH_USDT",
                    side="short",
                    entry_time=90000,
                    entry=100,
                    quantity=1,
                    contracts=1,
                    stop=110,
                    target=80,
                    entry_fee=1,
                    exit_fee=2,
                    funding_cost=0,
                    exit_time=91800,
                    exit=90,
                    net_pnl=7,
                ),
                EvaluationTrace(
                    id="shadow-xau-1",
                    as_of=90000,
                    market="exness",
                    mode="shadow",
                    symbol="XAUUSD",
                    strategy="donchian_ts_momentum",
                    snapshot={
                        "state": "ready",
                        "side": "long",
                        "entry": 2000.0,
                        "stop": 1990.0,
                        "target": 2020.0,
                        "planned": {"side": "long", "entry": 2000.0, "stop": 1990.0, "target": 2020.0},
                    },
                ),
            ]
        )
        for i in range(-24, 13):
            session.add(
                MarketCandle(
                    source="mexc_futures",
                    symbol="BTC_USDT",
                    timeframe="15m",
                    time=90000 + i * 900,
                    open=100,
                    high=101,
                    low=99,
                    close=100,
                    volume=1,
                )
            )
            session.add(
                WorkspaceCandle(
                    workspace_id="exness_forex",
                    symbol="XAUUSD",
                    timeframe="15m",
                    price_type="bid",
                    time=90000 + i * 900,
                    open=100,
                    high=101,
                    low=99,
                    close=100,
                )
            )


def test_filter_pagination_provenance_and_candles():
    seed()
    first = client.get("/api/orders/unified", params={"limit": 1}).json()
    second = client.get("/api/orders/unified", params={"limit": 1, "offset": 1}).json()
    assert first["total"] == 3 and first["items"][0]["id"] != second["items"][0]["id"]
    assert client.get("/api/orders/unified", params={"market": "forex", "environment": "shadow"}).json()["total"] == 1
    row = client.get("/api/orders/unified", params={"symbol": "BTC_USDT"}).json()["items"][0]
    assert row["exit"] is None and row["provenance"]["exit"] == "unavailable"
    assert row["provenance"]["entry"] == "futures_paper"
    candles = client.get("/api/orders/unified/" + row["id"] + "/candles").json()
    assert len(candles["candles"]) == 37 and candles["source"] == "mexc_futures"
    shadow = client.get("/api/orders/unified", params={"market": "forex"}).json()["items"][0]
    assert len(client.get("/api/orders/unified/" + shadow["id"] + "/candles").json()["candles"]) == 37
    assert client.get("/api/orders/unified/missing/candles").status_code == 404
    assert client.get("/api/orders/unified", params={"limit": 0}).status_code == 422


def test_replay_long_trade_and_trace_label():
    seed()
    with Session.begin() as session:
        trade = session.get(PaperTrade, 2)
        trade.exit_time = 90000 + 30 * 900
        for i in range(-24, 44):
            session.add(
                MarketCandle(
                    source="mexc_futures",
                    symbol="ETH_USDT",
                    timeframe="15m",
                    time=90000 + i * 900,
                    open=100,
                    high=101,
                    low=99,
                    close=100,
                    volume=1,
                )
            )
        session.add_all(
            [
                EvaluationTrace(
                    id="closed",
                    as_of=90000,
                    market="futures",
                    mode="paper",
                    symbol="ETH_USDT",
                    snapshot={},
                    order_id="futures_paper:2",
                    label={"r_multiple": 1.5, "closed_at": trade.exit_time, "source": "paper"},
                ),
                EvaluationTrace(
                    id="open",
                    as_of=90000,
                    market="futures",
                    mode="paper",
                    symbol="BTC_USDT",
                    snapshot={},
                    order_id="futures_paper:1",
                    label={"r_multiple": 2, "closed_at": 91800, "source": "paper"},
                ),
            ]
        )
    row = client.get("/api/orders/unified", params={"symbol": "ETH_USDT"}).json()["items"][0]
    assert row["r_multiple"] == 1.5 and row["provenance"]["r_multiple"] == "evaluation_trace"
    assert client.get("/api/orders/unified", params={"symbol": "BTC_USDT"}).json()["items"][0]["r_multiple"] is None
    candles = client.get("/api/orders/unified/futures_paper:2/candles").json()["candles"]
    assert len(candles) == 67 and candles[-1]["time"] == 90000 + 42 * 900


def test_auth_and_read_only(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "secret")
    assert client.get("/api/orders/unified").status_code == 401
    assert client.get("/api/orders/unified/futures_paper:1/candles").status_code == 401
    assert client.post("/api/auth/login", json={"password": "secret"}).status_code == 200
    assert client.get("/api/orders/unified").status_code == 200
    assert client.post("/api/orders/unified").status_code == 405
    client.cookies.clear()


def test_live_history_is_read_only(monkeypatch):
    monkeypatch.setenv("EXNESS_ENVIRONMENT", "real")
    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "live-account")
    with Session.begin() as session:
        for number, kind, stamp in [(1, "open", 90000), (2, "close", 90900)]:
            session.add(
                ExnessDeal(
                    account="live-account",
                    deal_id=str(number),
                    position_id="42",
                    event_time=stamp,
                    snapshot={
                        "instrument": "XAUUSD",
                        "type": kind,
                        "event_time": stamp,
                        "direction": "buy",
                        "volume": "1",
                        "price": "2000",
                        "profit": {"amount": "5"},
                    },
                )
            )
    rows = client.get("/api/orders/unified", params={"environment": "live"}).json()["items"]
    assert len(rows) == 1 and rows[0]["ticket"] == "42" and rows[0]["net_pnl"] is None
    assert rows[0]["provenance"]["net_pnl"] == "unavailable"
    assert rows[0]["cost_complete"] is False
    with Session() as session:
        assert len(session.query(ExnessDeal).all()) == 2


def test_mexc_shadow_candles_floating_r_and_status_groups():
    seed()
    with Session.begin() as session:
        session.add(
            EvaluationTrace(
                id="shadow-btc-1",
                as_of=90000,
                market="mexc",
                mode="shadow",
                symbol="BTC_USDT",
                strategy="ema_pullback",
                snapshot={
                    "state": "blocked",
                    "blocked_reason": "room_to_run:0.80R<1.20R",
                    "features": {"cost_to_risk": {"value": 0.12}},
                    "planned": {"side": "short", "entry": 105.0, "stop": 115.0, "target": 85.0},
                },
            )
        )
        btc = session.get(MarketCandle, None) if False else None  # noqa: F841
        latest = session.query(MarketCandle).filter_by(symbol="BTC_USDT", time=90000 + 12 * 900).one()
        latest.close = 100.0

    futures_shadows = client.get(
        "/api/orders/unified",
        params={"market": "futures", "environment": "shadow"},
    ).json()["items"]
    assert len(futures_shadows) == 1
    btc_shadow = futures_shadows[0]
    assert btc_shadow["symbol"] == "BTC_USDT"
    assert btc_shadow["market"] == "futures"
    assert btc_shadow["r_multiple"] is None
    assert btc_shadow["cost_to_risk_r"] == 0.12
    assert btc_shadow["current_price"] == 100.0
    # (105 - 100) / 10 - 0.12 = +0.38R
    assert btc_shadow["floating_r"] == 0.38
    assert btc_shadow["is_shadow_tracking"] is True

    open_shadows = client.get(
        "/api/orders/unified",
        params={"environment": "shadow", "status": "open"},
    ).json()["items"]
    assert {row["symbol"] for row in open_shadows} == {"XAUUSD", "BTC_USDT"}

    candles_res = client.get(f"/api/orders/unified/{btc_shadow['id']}/candles").json()
    assert candles_res["source"] == "mexc_futures"
    assert len(candles_res["candles"]) == 37
    assert candles_res["current_price"] == 100.0


def test_exness_pending_broker_order_id_merges_without_duplicate_manual_row(monkeypatch):
    from backend.app.db import ExnessExecutionState, RunnerPosition, Session
    from backend.app.main import app

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "30000149831")
    open_ts = 1796919319
    with Session.begin() as session:
        session.add(
            ExnessExecutionState(
                account="30000149831",
                enabled=True,
                started_at=open_ts - 60,
                snapshot={
                    "account_mode": "demo",
                    "demo_verified": True,
                    "broker": {
                        "positions": [
                            {
                                "position_id": "26722532",
                                "direction": "sell",
                                "instrument": "AUDUSD",
                                "volume": "0.11",
                                "open_price": "0.65327",
                                "state": "open",
                                "create_time": "2026-12-10T16:15:19.315+00:00",
                            }
                        ]
                    },
                },
            )
        )
        session.add(
            RunnerPosition(
                id="rp-aud-1",
                venue="exness",
                account="30000149831",
                symbol="AUDUSD",
                strategy="donchian_ts_momentum",
                side="short",
                status="open",
                size=11000.0,
                entry=0.65327,
                stop=0.65854,
                risk=60.0,
                notional=7186.0,
                order_id="a6b09371c5903b09671fc76c093aac72",
                broker_order_id="pending:a6b09371c5903b09671fc76c093aac72",
                opened_at=open_ts + 100,
            )
        )

    client = TestClient(app)
    items = client.get("/api/orders/unified", params={"symbol": "AUDUSD", "environment": "demo"}).json()["items"]
    assert len(items) == 1
    assert items[0]["ticket"] == "26722532"
    assert items[0]["strategy"] == "donchian_ts_momentum"


@pytest.mark.parametrize("side,stop,mark", [("long", 90, 110), ("long", 100, 110), ("short", 110, 90), ("short", 100, 90)])
def test_unified_orders_initial_risk_after_stop_move(monkeypatch, side, stop, mark):
    from backend.app import unified_orders
    from backend.app.db import ExnessExecutionState, ForexInstrumentState, RunnerPosition
    from backend.app.forex_costs import account_tag

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setattr(unified_orders, "_latest_open_marks", lambda *args: {("forex", "EURUSD"): (mark, mark, 100)})
    position = {"position_id": "123", "side": side, "open_price": 100, "stop": stop,
                "volume": 0.001, "status": "open", "open_time": 100}
    monkeypatch.setattr(unified_orders, "execution_account_rows", lambda *args: (None, None, None, [position]))
    with Session.begin() as session:
        session.add(ForexInstrumentState(workspace_id="exness_forex", symbol="EURUSD", checked_at=1,
                                         retry_at=1, snapshot={"contract_size": 100000, "account_tag": account_tag("demo")}))
        session.add(ExnessExecutionState(account="demo", enabled=True, started_at=1, snapshot={"broker": {"positions": [{"instrument": "EURUSD", "position_id": "123", "commission": 0, "swap": 0}]}}))
        session.add(RunnerPosition(id="runner", venue="exness", account="demo", symbol="EURUSD", strategy="test",
                                   side=side, status="open", size=100, entry=100, stop=stop, risk=1000,
                                   notional=10000, order_id="order", broker_order_id="123", opened_at=100,
                                   execution_plan={"initial_stop": 90 if side == "long" else 110}))
    row = next(row for row in unified_orders.orders() if row["ticket"] == "123")
    assert row["risk_amount"] == 1000
    assert row["floating_pnl"] == 1000
    assert row["floating_r"] == 1
    assert row["stop"] == stop


def test_unified_orders_paper_initial_risk_after_stop_move(monkeypatch):
    from backend.app import unified_orders

    monkeypatch.setattr(unified_orders, "_latest_open_marks", lambda *args: {("futures", "BTC_USDT"): (110, 110, 100)})
    with Session.begin() as session:
        session.add(PaperTrade(id=1, symbol="BTC_USDT", side="long", entry_time=100, entry=100,
                               quantity=2, contracts=2, stop=100, target=120, entry_fee=0,
                               exit_fee=0, funding_cost=0, monitoring={"risk": 10}))
    row = next(row for row in unified_orders.orders() if row["ticket"] == "1")
    assert row["risk_amount"] == 20
    assert row["floating_r"] == 1


@pytest.mark.parametrize("status,conversion", [("open", False), ("closed", True)])
def test_unified_orders_initial_risk_fallback_and_closed(monkeypatch, status, conversion):
    from backend.app import unified_orders
    from backend.app.db import ExnessExecutionState, RunnerPosition

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setattr(unified_orders, "_latest_open_marks", lambda *args: {("forex", "EURUSD"): (90, 90, 100)})
    monkeypatch.setattr(unified_orders, "_fx_quote_to_usd", lambda *args: 1 if conversion else None)
    position = {"position_id": "123", "side": "short", "open_price": 100, "stop": 100,
                "volume": 0.001, "status": status, "open_time": 100, "pnl": 1000, "close_reason": "take_profit"}
    monkeypatch.setattr(unified_orders, "execution_account_rows", lambda *args: (None, None, None, [position]))
    with Session.begin() as session:
        session.add(ExnessExecutionState(account="demo", enabled=True, started_at=1, snapshot={"broker": {"positions": [{"instrument": "EURUSD", "position_id": "123"}]}}))
        session.add(RunnerPosition(id="runner", venue="exness", account="demo", symbol="EURUSD", strategy="test",
                                   side="short", status=status, size=100, entry=100, stop=100, risk=1000,
                                   notional=10000, order_id="order", broker_order_id="123", opened_at=100,
                                   execution_plan={"initial_stop": 110}))
    row = next(row for row in unified_orders.orders() if row["ticket"] == "123")
    assert row["risk_amount"] == 1000
    assert row["floating_r" if status == "open" else "r_multiple"] == 1
    if status == "closed":
        assert row["reason"] == "take_profit"

def test_runner_fallback_open_keeps_floating_values(monkeypatch):
    from backend.app import unified_orders
    from backend.app.db import RunnerPosition
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setattr(unified_orders, "_latest_open_marks", lambda *args: {("forex", "EURUSD"): (110, 110, 100)})
    with Session.begin() as session:
        session.add(RunnerPosition(id="fallback", venue="exness", account="demo", symbol="EURUSD", strategy="test",
            side="long", status="open", size=100, entry=100, stop=90, risk=1000, notional=10000,
            order_id="fallback-order", opened_at=100))
    row = next(row for row in unified_orders.orders() if row.get("runner_position_id") == "fallback")
    assert row["floating_pnl"] == 1000 and row["floating_r"] == 1
    assert row["commission"] is None and row["swap"] is None
    assert row["mark_updated_at"] == 100


@pytest.mark.parametrize("selected", ["demo", "real"])
def test_account_marks_contracts_conversion_and_order_candles(monkeypatch, selected):
    from backend.app import unified_orders
    from backend.app.db import ExnessExecutionState, ForexInstrumentState, RunnerPosition
    from backend.app.exness_quotes import quotes
    from backend.app.forex_costs import account_tag

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "real")
    monkeypatch.setattr(unified_orders, "active_mode", lambda: selected)
    monkeypatch.setattr(unified_orders, "active_account_id", lambda mode=None: selected)
    monkeypatch.setattr(quotes, "active_account", selected)
    monkeypatch.setattr(quotes, "_active_mode", selected)
    tick_price = 110 if selected == "demo" else 210
    monkeypatch.setattr(quotes, "snapshot", lambda sym: {"quote": {"bid": tick_price, "ask": tick_price + 1, "time": 90123}} if sym == "XAUUSD" else {})

    def broker(account, symbol):
        return None, None, None, [{"position_id": account, "side": "long", "open_price": 100,
                                  "volume": 1, "status": "open", "open_time": 90000}]

    monkeypatch.setattr(unified_orders, "execution_account_rows", broker)
    with Session.begin() as session:
        for account, workspace, price, contract, conversion in (("demo", "exness_forex", 120, 10, 100),
                                                                 ("real", "exness_forex_live", 220, 20, 200)):
            session.add(ExnessExecutionState(account=account, enabled=True, started_at=1, snapshot={"broker": {"positions": [
                {"instrument": "XAUUSD", "position_id": account, "commission": 0, "swap": 0}]}}))
            session.add(ForexInstrumentState(workspace_id=workspace, symbol="XAUUSD", checked_at=1, retry_at=1,
                                            snapshot={"contract_size": contract, "account_tag": account_tag(account)}))
            session.add(RunnerPosition(id=f"runner-{account}", venue="exness", account=account, symbol="EURJPY",
                                       strategy="test", side="long", status="open", size=100, entry=100,
                                       stop=90, risk=1000, notional=10000, order_id=f"order-{account}", opened_at=90000))
            for symbol, value in (("XAUUSD", price), ("EURJPY", price), ("USDJPY", conversion)):
                for side, offset in (("bid", 0), ("ask", 1)):
                    val = value + offset
                    session.add(WorkspaceCandle(workspace_id=workspace, symbol=symbol, timeframe="15m", price_type=side,
                                                time=90000, open=val, high=val, low=val, close=val))
    rows = unified_orders.orders()
    broker_rows = {row["environment"]: row for row in rows if row["source"] == "forex_broker"}
    for environment, tick_mode, candle_price, contract in (("demo", "demo", 120, 10), ("live", "real", 220, 20)):
        row = broker_rows[environment]
        price = tick_price if selected == tick_mode else candle_price
        assert row["current_price"] == price
        assert row["mark_source"] == ("tick" if selected == tick_mode else "candle_15m")
        assert row["mark_updated_at"] == (90123 if selected == tick_mode else 90000)
        assert row["floating_pnl"] == (price - 100) * contract
    runners = {row["environment"]: row for row in rows if row["source"] == "forex_demo_runner"}
    assert runners["demo"]["current_price"] == 120 and runners["live"]["current_price"] == 220
    assert all(row["mark_source"] == "candle_15m" and row["mark_updated_at"] == 90000 for row in runners.values())
    assert runners["demo"]["usd_per_price_unit"] != runners["live"]["usd_per_price_unit"]
    for environment, expected in (("demo", 120), ("live", 220)):
        candles = client.get("/api/orders/unified/" + broker_rows[environment]["id"] + "/candles").json()
        assert candles["candles"][0]["close"] == expected
    quotes.active_account = "demo"

    def changing_snapshot(symbol):
        quotes.active_account = "real"
        quotes._active_mode = "real"
        return {"quote": {"bid": 210, "ask": 211, "time": 90123}} if symbol == "XAUUSD" else {}

    monkeypatch.setattr(quotes, "snapshot", changing_snapshot)
    changed = {row["environment"]: row for row in unified_orders.orders() if row["source"] == "forex_broker"}
    assert changed["demo"]["current_price"] == 120 and changed["demo"]["mark_source"] == "candle_15m"
    with Session.begin() as session:
        session.get(ForexInstrumentState, ("exness_forex_live", "XAUUSD")).snapshot = {"contract_size": 20, "account_tag": account_tag("demo")}
    changed = {row["environment"]: row for row in unified_orders.orders() if row["source"] == "forex_broker"}
    assert changed["live"]["floating_pnl"] is None
    with Session.begin() as session:
        session.query(WorkspaceCandle).filter_by(workspace_id="exness_forex_live").delete()
    quotes.active_account = "demo"
    quotes._active_mode = "demo"
    monkeypatch.setattr(quotes, "snapshot", lambda sym: {})
    live_rows = [row for row in unified_orders.orders() if row["environment"] == "live"]
    assert all(row["current_price"] is None and row["floating_pnl"] is None for row in live_rows)

def test_latest_marks_use_unix_seconds(monkeypatch):
    import time
    from backend.app import unified_orders
    from backend.app.db import PaperWallet
    from backend.app.exness_quotes import quotes
    from backend.app.futures_symbols import SYMBOLS
    now = int(time.time())
    monkeypatch.setattr(quotes, "active_account", "demo")
    monkeypatch.setattr(quotes, "_active_mode", "demo")
    monkeypatch.setattr(quotes, "snapshot", lambda symbol: {"quote": {"bid": 100, "ask": 101, "time": now}})
    with Session.begin() as session:
        wallet = session.get(PaperWallet, SYMBOLS.index("BTC_USDT") + 1)
        wallet.quote = {"bid1": 100, "ask1": 101, "time": now}
    with Session() as session:
        marks = unified_orders._latest_open_marks(session, {"BTC_USDT"}, {"EURUSD"}, "exness_forex", "demo")
    assert marks[("futures", "BTC_USDT")][2] == now
    assert marks[("forex", "EURUSD")][2] == now


def test_mark_discards_tick_if_connection_changes_during_snapshot(monkeypatch):
    from backend.app import unified_orders
    from backend.app.exness_quotes import quotes

    monkeypatch.setattr(quotes, "active_account", "demo")
    monkeypatch.setattr(quotes, "_active_mode", "demo")

    def snapshot(symbol):
        quotes.active_account = "real"
        return {"quote": {"bid": 100, "ask": 101, "time": 123}}

    monkeypatch.setattr(quotes, "snapshot", snapshot)
    with Session() as session:
        marks = unified_orders._latest_open_marks(session, set(), {"EURUSD"}, "exness_forex", "demo")
    assert ("forex", "EURUSD") not in marks


def test_runner_close_data_for_split_and_missing_costs(monkeypatch):
    from backend.app import unified_orders
    from backend.app.db import ExnessExecutionState, RunnerPosition

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setattr(unified_orders, "_latest_open_marks", lambda *args: {("forex", "EURUSD"): (110, 110, 12345)})
    broker_rows = [{"position_id": "101", "side": "long", "open_price": 100, "volume": 0.1, "status": "open", "open_time": 100},
                   {"position_id": "102", "side": "long", "open_price": 100, "volume": 0.2, "status": "open", "open_time": 100}]
    monkeypatch.setattr(unified_orders, "execution_account_rows", lambda *args: (None, None, None, broker_rows))
    with Session.begin() as session:
        session.add(ExnessExecutionState(account="demo", enabled=True, started_at=1,
            snapshot={"broker": {"positions": [{"instrument": "EURUSD", "position_id": "101", "volume": 0.1},
                                                {"instrument": "EURUSD", "position_id": "102", "volume": 0.2}]}}))
        session.add(RunnerPosition(id="split", venue="exness", account="demo", symbol="EURUSD", strategy="test",
            side="long", status="closing", size=30000, entry=100, stop=90, risk=1000, notional=10000,
            order_id="order", broker_order_id="101", opened_at=100, execution_plan={"closing_since": 200,
                "exness_legs": {"main": {"pid": "101"}, "tp1": {"pid": "102"}}}))
    rows = [row for row in unified_orders.orders() if row.get("runner_position_id") == "split"]
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "closing" and row["mark_updated_at"] == 12345
    assert row["size"] == pytest.approx(0.3) and row["size_unit"] == "lot"
    assert len(row["split_parts"]) == 2 and row["manual_close"]["closing_since"] == 200
    assert row["commission"] is None and row["swap"] is None and row["floating_pnl"] is None


@pytest.mark.parametrize("state", ["open", "used"])
@pytest.mark.parametrize("open_ids,expected", [(["1", "2"], ["open", "open", "unknown"]), (["2"], ["closed", "open", "unknown"])])
def test_recheck_split_parts_preserves_unresolved(state, open_ids, expected):
    from types import SimpleNamespace

    from backend.app.unified_orders import _runner_close_fields

    position = SimpleNamespace(id="position", account="demo", execution_plan={
        "exness_legs": {"tp1": {"pid": "1"}, "tp2": {"pid": "2"}, "main": {}},
        "manual_recheck": {"state": state, "open_ids": open_ids, "unresolved": ["main"]},
    })
    assert [part["status"] for part in _runner_close_fields(position, {})["split_parts"]] == expected
    position.execution_plan["exness_legs"]["main"]["pid"] = "3"
    assert _runner_close_fields(position, {})["split_parts"][-1]["status"] == "unknown"

@pytest.mark.parametrize("environment,expected", [("live", "closed"), ("demo", "history_incomplete")])
def test_closed_runner_wins_over_live_open_only_deal(monkeypatch, environment, expected):
    from backend.app import unified_orders
    from backend.app.db import RunnerPosition
    account = "acct"
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID" if environment == "live" else "EXNESS_DEMO_ACCOUNT_ID", account)
    with Session.begin() as session:
        session.add(ExnessDeal(account=account, deal_id="1", position_id="123", event_time=100,
            snapshot={"instrument": "EURUSD", "type": "open", "event_time": 100,
                      "direction": "buy", "volume": "1", "price": "100"}))
        session.add(RunnerPosition(id="closed-runner", venue="exness", account=account, symbol="EURUSD",
            strategy="test", side="long", status="closed", size=100, entry=100, stop=90, risk=1000,
            notional=10000, order_id="order", broker_order_id="123", opened_at=100, net_pnl=25))
    rows = [row for row in unified_orders.orders() if row["ticket"] == "123"]
    assert len(rows) == 1
    assert rows[0]["status"] == expected
    if environment == "live":
        assert rows[0]["net_pnl"] == 25
