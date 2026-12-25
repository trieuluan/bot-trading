import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from backend.app.db import BotState, MarketCandle, PaperWallet, Session, WorkspaceCandle
from backend.app.main import app


def test_workspaces_seeded_without_changing_mexc_wallet():
    with TestClient(app) as client:
        rows = client.get("/api/workspaces").json()["workspaces"]
        assert {row["id"] for row in rows} == {"mexc_futures", "exness_forex"}
        assert all(not row["execution_enabled"] for row in rows)
        forex = client.get("/api/workspaces/exness_forex/dashboard").json()
        assert forex["workspace"]["symbol"] == "XAUUSD"
        assert forex["mode"] == "demo_read_only"
        assert "paper" not in forex
        assert "signals" not in forex
        assert client.get("/api/workspaces/mexc_futures/dashboard").json()["bot"]["enabled"] is False
    with Session() as session:
        assert session.query(PaperWallet).count() == 10
        assert session.get(PaperWallet, 1).balance == 10000


def test_workspace_candles_isolate_venue_symbol_and_price_side():
    with Session.begin() as session:
        session.add(MarketCandle(source="mexc_futures", symbol="BTC/USDT:USDT", timeframe="15m",
                                 time=900, open=100, high=102, low=99, close=101, volume=10))
        for symbol, price_type, price in (("XAUUSD", "bid", 2000), ("XAUUSD", "ask", 2001),
                                          ("EURUSD", "bid", 1)):
            session.add(WorkspaceCandle(workspace_id="exness_forex", symbol=symbol,
                                         timeframe="15m", price_type=price_type, time=900,
                                         open=price, high=price, low=price, close=price))
    with TestClient(app) as client:
        mexc = client.get("/api/workspaces/mexc_futures/candles").json()
        assert mexc["price_type"] == "last"
        assert [row["close"] for row in mexc["candles"]] == [101]
        for price_type, price in (("bid", 2000), ("ask", 2001)):
            response = client.get(f"/api/workspaces/exness_forex/candles?price_type={price_type}")
            assert response.status_code == 200
            assert [row["close"] for row in response.json()["candles"]] == [price]
            assert "volume" not in response.json()["candles"][0]
        assert client.get("/api/workspaces/exness_forex/candles?timeframe=1h").json()["candles"] == []
        for timestamp in range(1800, 1800 + 3 * 900, 900):
            with Session.begin() as session:
                session.add(WorkspaceCandle(workspace_id="exness_forex", symbol="XAUUSD",
                                     timeframe="15m", price_type="bid", time=timestamp,
                                     open=2000, high=2000, low=2000, close=2000))
        first = client.get("/api/workspaces/exness_forex/candles?price_type=bid&limit=2").json()
        assert [bar["time"] for bar in first["candles"]] == [2700, 3600]
        assert first["has_more"] is True
        assert first["next_before"] == 2700
        second = client.get(f"/api/workspaces/exness_forex/candles?price_type=bid&limit=2&before={first['next_before']}").json()
        assert [bar["time"] for bar in second["candles"]] == [900, 1800]
        assert second["has_more"] is False
        assert second["next_before"] is None
        assert client.get("/api/workspaces/exness_forex/candles?before=900").json()["candles"] == []


def test_forex_views_follow_mode_without_cross_source_cache(monkeypatch):
    from backend.app import brain_api, main
    from backend.app.db import ForexInstrumentState

    mode = ["demo"]
    monkeypatch.setattr(main, "active_mode", lambda: mode[0])
    monkeypatch.setattr(main, "active_account_id", lambda value: value)
    monkeypatch.setattr(brain_api, "active_account_id", lambda value: value)
    monkeypatch.setattr(main.quotes, "active_account", "demo")
    monkeypatch.setattr(main.quotes, "snapshot", lambda symbol: {"quote": {"bid": 999, "ask": 1000, "time": 1800}})
    main._dashboard_cache.clear()
    now = int(main.time.time())
    with Session.begin() as session:
        for workspace, price, contract in (("exness_forex", 100, "100"), ("exness_forex_live", 200, "200")):
            session.add(WorkspaceCandle(workspace_id=workspace, symbol="XAUUSD", timeframe="15m",
                                        price_type="bid", time=900, open=price, high=price, low=price, close=price))
            session.add(ForexInstrumentState(workspace_id=workspace, symbol="XAUUSD", checked_at=now + price, retry_at=now + 60,
                                            snapshot={"observed_at": now, "contract_size": contract}))
    with TestClient(app) as client:
        for selected, expected in (("demo", 100), ("real", 200), ("demo", 100)):
            mode[0] = selected
            candle_response = client.get("/api/workspaces/exness_forex/candles").json()
            assert candle_response["account_mode"] == selected
            bars = candle_response["candles"]
            assert [bar["close"] for bar in bars] == [expected]
            dash = client.get("/api/workspaces/exness_forex/dashboard").json()
            assert dash["account_mode"] == selected
            assert dash["instrument"]["checked_at"] == now + expected
            market = client.get("/api/workspaces/exness_forex/markets").json()["markets"][0]
            assert market["price"] == (999 if selected == "demo" else expected)
            with Session() as session:
                info = brain_api._exness_market_info(session, "XAUUSD", now, mode=selected, account=selected)
                assert info["price"] == (999 if selected == "demo" else expected)
                assert info["contract_size"] == expected
        assert client.get("/api/workspaces/exness_forex_live/candles").status_code == 404
        assert client.get("/api/workspaces/exness_forex_live/dashboard").status_code == 404
        with Session.begin() as session:
            session.query(WorkspaceCandle).filter_by(workspace_id="exness_forex_live").delete()
            session.query(ForexInstrumentState).filter_by(workspace_id="exness_forex_live").delete()
        mode[0] = "real"
        main._dashboard_cache.clear()
        assert client.get("/api/workspaces/exness_forex/candles").json()["candles"] == []
        assert client.get("/api/workspaces/exness_forex/dashboard").json()["instrument"]["profile"] is None
        assert client.get("/api/workspaces/exness_forex/markets").json()["markets"][0]["price"] is None
        with Session() as session:
            info = brain_api._exness_market_info(session, "XAUUSD", now, mode="real", account="real")
            assert info["price"] is None and info["contract_size"] is None


def test_cost_conversion_uses_selected_workspace():
    from backend.app.forex_conversion import cost_context

    now = 3600
    with Session.begin() as session:
        for workspace, bid, ask in (("exness_forex", 100, 101), ("exness_forex_live", 200, 201)):
            for side, price in (("bid", bid), ("ask", ask)):
                session.add(WorkspaceCandle(workspace_id=workspace, symbol="USDJPY", timeframe="15m",
                                            price_type=side, time=1800, open=price, high=price, low=price, close=price))
    profile = {"quote_currency": "JPY", "account_currency": "USD", "commission_per_unit": 0}
    with Session() as session:
        assert cost_context(profile, now, session, workspace_id="exness_forex")["quote_to_account_loss"] == "0.01"
        assert cost_context(profile, now, session, workspace_id="exness_forex_live")["quote_to_account_loss"] == "0.005"
    with Session.begin() as session:
        session.query(WorkspaceCandle).filter_by(workspace_id="exness_forex_live").delete()
    with Session() as session, pytest.raises(ValueError, match="unavailable or stale"):
        cost_context(profile, now, session, workspace_id="exness_forex_live")


@pytest.mark.parametrize("initial,switched", [("demo", "real"), ("real", "demo")])
def test_exness_backfill_discards_page_after_mode_switch(monkeypatch, initial, switched):
    from types import SimpleNamespace

    from backend.app import exness_feed, main

    mode = [initial]
    workspace = exness_feed.workspace_for_mode(initial)
    monkeypatch.setattr(main, "active_mode", lambda: mode[0])
    monkeypatch.setattr(main, "data_enabled", lambda: True)
    with Session.begin() as session:
        session.add(WorkspaceCandle(workspace_id=workspace, symbol="XAUUSD", timeframe="15m",
                                    price_type="bid", time=9000, open=100, high=100, low=100, close=100))

    class FakeApi:
        _mode = initial
        candle_limit = 500
        client = SimpleNamespace(close=lambda: None)

        def candles(self, symbol, timeframe, start, end):
            mode[0] = switched
            return [{"untrusted": "must not be written"}]

    monkeypatch.setattr(exness_feed, "connect_exness", lambda selected: FakeApi())
    main.backfill_older_exness_candles("XAUUSD", "15m", 9000, 10, mode=initial)
    with Session() as session:
        rows = session.query(WorkspaceCandle).all()
        assert [(row.workspace_id, row.time) for row in rows] == [(workspace, 9000)]


@pytest.mark.parametrize("path", [
    "/api/workspaces/missing/dashboard", "/api/workspaces/missing/candles",
])
def test_unknown_workspace_is_not_mexc_fallback(path):
    with TestClient(app) as client:
        assert client.get(path).status_code == 404


@pytest.mark.parametrize("path", [
    "/api/workspaces/exness_forex/candles?price_type=last",
    "/api/workspaces/mexc_futures/candles?price_type=ask",
    "/api/workspaces/exness_forex/candles?limit=0",
    "/api/workspaces/exness_forex/candles?timeframe=5m",
    "/api/workspaces/exness_forex/candles?before=0",
])
def test_invalid_workspace_candle_request_rejected(path):
    with TestClient(app) as client:
        assert client.get(path).status_code == 422


@pytest.mark.parametrize("scope", [
    {"params": {"workspace_id": "exness_forex"}},
    {"headers": {"X-Workspace-ID": "exness_forex"}},
])
def test_exness_cannot_control_legacy_mexc_bot(scope):
    with TestClient(app) as client:
        assert client.post("/api/bot/control", json={"enabled": True}, **scope).status_code == 409
        for path in ("/api/dashboard", "/api/paper"):
            assert client.get(path, **scope).status_code == 409
    with Session() as session:
        assert session.get(BotState, 1).enabled is False


def test_workspace_candle_rejects_invalid_price_type():
    with pytest.raises(IntegrityError), Session.begin() as session:
        session.add(WorkspaceCandle(workspace_id="exness_forex", symbol="XAUUSD",
                                     timeframe="15m", price_type="last", time=900,
                                     open=2000, high=2000, low=2000, close=2000))

def test_futures_pairs_have_isolated_wallets_and_reject_unknown_symbol():
    with TestClient(app) as client:
        assert len(client.get("/api/workspaces/mexc_futures/symbols").json()["symbols"]) == 10
        assert client.get("/api/paper/wallet", headers={"X-Futures-Symbol": "XAU_USDT"}).status_code == 422
        assert client.get("/api/paper/wallet", headers={"X-Futures-Symbol": "ETH_USDT"}).json()["symbol"] == "ETH_USDT"


def test_mexc_4h_candles_aggregate_from_m15(monkeypatch):
    import backend.app.main as main
    from backend.app.mexc import SOURCE

    monkeypatch.setattr(main, "backfill_older_candles", lambda before, limit: None)
    base = 1_791_763_200 // 14400 * 14400
    with Session.begin() as session:
        session.query(MarketCandle).delete()
        for i in range(16):
            session.add(
                MarketCandle(
                    source=SOURCE,
                    symbol="BTC/USDT:USDT",
                    timeframe="15m",
                    time=base + i * 900,
                    open=100 + i,
                    high=102 + i,
                    low=99 + i,
                    close=101 + i,
                    volume=10,
                )
            )
    with TestClient(app) as client:
        res = client.get(f"/api/workspaces/mexc_futures/candles?timeframe=4h&before={base + 16 * 900}")
        assert res.status_code == 200
        candles = res.json()["candles"]
        assert len(candles) == 1
        assert candles[0]["time"] == base
        assert candles[0]["open"] == 100
        assert candles[0]["close"] == 116
        assert candles[0]["high"] == 117
        assert candles[0]["low"] == 99
        assert candles[0]["volume"] == 160

def test_mexc_candles_backfill_older_page_into_db(monkeypatch):
    import backend.app.main as main
    from backend.app.market import Candle
    from backend.app.mexc import SOURCE

    now, calls = 1_800_000_000, []

    class Fake:
        def server_time(self): return now
        def close(self): pass
        def history(self, start, end, server_time, *, chart_suffix=False):
            assert chart_suffix
            calls.append((start, end))
            return [Candle(t, 1, 2, 0.5, 1.5, 1) for t in range(start, end, 900)]

    monkeypatch.setattr(main, "MexcFuturesAdapter", Fake)
    oldest = now // 900 * 900 - 10 * 900
    with Session.begin() as session:
        session.query(MarketCandle).delete()
        session.add(MarketCandle(source=SOURCE, symbol=main.market_symbol(), timeframe="15m",
                                 time=oldest, open=1, high=2, low=0.5, close=1.5, volume=1))
    with TestClient(app) as client:
        page = client.get(f"/api/workspaces/mexc_futures/candles?limit=50&before={oldest + 900}").json()
        assert calls == [(oldest - main.BACKFILL_BARS * 900, oldest)]
        assert len(page["candles"]) == 50 and page["has_more"] is True
        assert all(bar["time"] >= oldest - 49 * 900 for bar in page["candles"])
        client.get(f"/api/workspaces/mexc_futures/candles?limit=50&before={oldest + 900}")
        assert len(calls) == 1  # enough stored history: no second MEXC call


def test_mexc_chart_backfills_contiguous_suffix_without_claiming_end_of_history(monkeypatch):
    import httpx
    import backend.app.main as main
    from backend.app.mexc import MexcFuturesAdapter, SOURCE
    from backend.tests.test_mexc import response_data
    from backend.app.market import Candle

    start, end, step = 1763162100, 1768347000, 900
    first = start + 2964 * step
    bars = [Candle(t, 1, 2, 0.5, 1.5, 1) for t in range(first, end, step)]
    counts = []

    def handler(request):
        response = response_data(request, bars)
        counts.append(len(response.json()["data"]["time"]))
        return response

    class Fake(MexcFuturesAdapter):
        def __init__(self):
            super().__init__(httpx.Client(base_url="https://api.mexc.com", transport=httpx.MockTransport(handler)), sleep=lambda _: None)

        def server_time(self):
            return end

    monkeypatch.setattr(main, "MexcFuturesAdapter", Fake)
    monkeypatch.setattr(main, "BACKFILL_BARS", (end - start) // step)
    with Session.begin() as session:
        session.query(MarketCandle).delete()
        session.add(MarketCandle(source=SOURCE, symbol=main.market_symbol(), timeframe="15m",
                                 time=end, open=1, high=2, low=0.5, close=1.5, volume=1))
    with TestClient(app) as client:
        page = client.get(f"/api/workspaces/mexc_futures/candles?limit=5000&before={end}")
        assert page.status_code == 200
        data = page.json()
        assert counts == [0, 1036, 1761]
        assert [bar["time"] for bar in data["candles"]] == list(range(first, end, step))
        assert data["has_more"] and data["backfill_available"]
        assert data["next_before"] == first


def test_mexc_candles_has_more_and_4h_backfills_m15(monkeypatch):
    import backend.app.main as main
    from backend.app.market import Candle
    from backend.app.mexc import SOURCE

    now, calls = 1_800_000_000, []

    class Fake:
        def server_time(self): return now
        def close(self): pass
        def history(self, start, end, server_time, *, chart_suffix=False):
            assert chart_suffix
            calls.append((start, end))
            return [Candle(t, 1, 2, 0.5, 1.5, 1) for t in range(start, end, 900)]

    monkeypatch.setattr(main, "MexcFuturesAdapter", Fake)
    oldest = now // 14400 * 14400 - 4 * 900
    with Session.begin() as session:
        session.query(MarketCandle).delete()
        session.add(MarketCandle(source=SOURCE, symbol=main.market_symbol(), timeframe="15m",
                                 time=oldest, open=1, high=2, low=0.5, close=1.5, volume=1))
    with TestClient(app) as client:
        page = client.get(f"/api/workspaces/mexc_futures/candles?timeframe=4h&limit=2&before={oldest + 900}").json()
        assert len(calls) == 1
        assert page["has_more"] is True
        assert page["backfill_available"] is True
        assert len(page["candles"]) == 2
        assert page["next_before"] == page["candles"][0]["time"]

        # Even if DB has 0 rows older than `before` (e.g., 409 lock skipped backfill), MEXC keeps has_more=True
        monkeypatch.setattr(main, "backfill_older_candles", lambda before, limit: None)
        empty_page = client.get(f"/api/workspaces/mexc_futures/candles?timeframe=15m&limit=50&before=900").json()
        assert empty_page["candles"] == []
        assert empty_page["has_more"] is True
        assert empty_page["backfill_available"] is True
        assert empty_page["next_before"] == 900


def test_exness_candles_backfill_older_page_on_scroll_when_data_enabled(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    import backend.app.exness_feed as exness_feed

    monkeypatch.setenv("EXNESS_DATA_ENABLED", "true")
    monkeypatch.setenv("EXNESS_SYMBOLS", "XAUUSD,GBPUSD")
    step = 14400
    oldest = 1_796_803_200 // step * step
    with Session.begin() as session:
        session.query(WorkspaceCandle).delete()
        for pt, price in (("bid", 1.2500), ("ask", 1.2502)):
            session.add(
                WorkspaceCandle(
                    workspace_id="exness_forex",
                    symbol="GBPUSD",
                    timeframe="4h",
                    price_type=pt,
                    time=oldest,
                    open=price,
                    high=price + 0.001,
                    low=price - 0.001,
                    close=price,
                    tick_volume=10,
                )
            )

    calls = []

    class FakeExnessApi:
        candle_limit = 500
        client = SimpleNamespace(close=lambda: None)

        def candles(self, symbol, timeframe, start, end):
            calls.append((symbol, timeframe, start, end))
            rows = []
            for t in range(max(start, end - 10 * step), end, step):
                rows.append(
                    {
                        "time": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "volume": 12,
                        "bid": {"open": "1.24", "high": "1.245", "low": "1.235", "close": "1.242"},
                        "ask": {"open": "1.2402", "high": "1.2452", "low": "1.2352", "close": "1.2422"},
                    }
                )
            return rows

    monkeypatch.setattr(exness_feed, "connect_exness", lambda mode=None: FakeExnessApi())
    with TestClient(app) as client:
        res = client.get(
            f"/api/workspaces/exness_forex/candles?timeframe=4h&price_type=bid&limit=3&symbol=GBPUSD&before={oldest + step}"
        )
        assert res.status_code == 200
        page = res.json()
        assert len(calls) == 1 and calls[0][0] == "GBPUSD" and calls[0][1] == "H4"
        assert len(page["candles"]) == 3
        assert page["has_more"] is True
        assert page["backfill_available"] is True
        assert page["next_before"] == page["candles"][0]["time"]
        # Second scroll within already-persisted history needs no broker REST call
        older_page = client.get(
            f"/api/workspaces/exness_forex/candles?timeframe=4h&price_type=bid&limit=2&symbol=GBPUSD&before={page['next_before']}"
        ).json()
        assert len(calls) == 1
        assert len(older_page["candles"]) == 2
        assert older_page["has_more"] is True
        assert older_page["backfill_available"] is True

        # Even if broker returns empty for an older window, Exness keeps has_more=True when data_enabled()
        monkeypatch.setattr(
            exness_feed,
            "connect_exness",
            lambda mode=None: SimpleNamespace(
                candle_limit=500, client=SimpleNamespace(close=lambda: None), candles=lambda *a, **k: []
            ),
        )
        empty_page = client.get(
            f"/api/workspaces/exness_forex/candles?timeframe=4h&price_type=bid&limit=2&symbol=GBPUSD&before={oldest - 20 * step}"
        ).json()
        assert empty_page["candles"] == []
        assert empty_page["has_more"] is True
        assert empty_page["backfill_available"] is True
        assert empty_page["next_before"] == oldest - 20 * step

        def unavailable(*args, **kwargs):
            raise RuntimeError("temporary failure")

        monkeypatch.setattr(exness_feed, "connect_exness", unavailable)
        retry_page = client.get(
            f"/api/workspaces/exness_forex/candles?timeframe=4h&price_type=bid&limit=2&symbol=GBPUSD&before={oldest - 20 * step}"
        )
        assert retry_page.status_code == 200
        assert retry_page.json()["candles"] == []
        assert retry_page.json()["has_more"] is True
        assert retry_page.json()["next_before"] == oldest - 20 * step


def test_mexc_quotes_stream_emits_live_quote_and_forming_candles():
    import json as py_json
    import time

    from backend.app.db import PaperWallet

    now = time.time()
    bucket_15m = int(now) // 900 * 900
    day_start = int(now) // 86400 * 86400
    prev_bar_time = day_start if day_start < bucket_15m else bucket_15m - 900
    with Session.begin() as session:
        session.add(
            MarketCandle(
                source="mexc_futures",
                symbol="BTC_USDT",
                timeframe="15m",
                time=prev_bar_time,
                open=35000.0,
                high=35200.0,
                low=34900.0,
                close=35100.0,
                volume=10.0,
            )
        )
        wallet = session.get(PaperWallet, 1)
        wallet.quote = {
            "lastPrice": 35300.0,
            "bid1": 35299.0,
            "ask1": 35301.0,
            "fairPrice": 35300.0,
            "fundingRate": 0.0001,
            "time": now,
            "received_at": now,
            "source": "websocket",
            "bar": {
                "time": bucket_15m,
                "open": 35100.0,
                "high": 35350.0,
                "low": 35080.0,
                "close": 35300.0,
                "volume": 0,
            },
        }

    with TestClient(app) as client:
        assert client.get("/api/workspaces/mexc_futures/quotes/stream?symbol=INVALID").status_code == 422
        res = client.get("/api/workspaces/mexc_futures/quotes/stream?symbol=BTC_USDT&once=true")
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("text/event-stream")
        data_line = next(line for line in res.text.splitlines() if line.startswith("data: "))
        payload = py_json.loads(data_line[6:])
        assert payload["status"] == "live"
        assert payload["symbol"] == "BTC_USDT"
        assert payload["quote"]["price"] == 35300.0
        assert payload["quote"]["bid"] == 35299.0
        assert payload["quote"]["ask"] == 35301.0
        assert payload["quote"]["funding_rate"] == 0.0001
        assert payload["candles"]["15m"]["time"] == bucket_15m
        assert payload["candles"]["15m"]["high"] == 35350.0
        assert payload["candles"]["1d"]["time"] == day_start
        assert payload["candles"]["1d"]["close"] == 35300.0
