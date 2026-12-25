import asyncio
import json
import time
from datetime import datetime, timezone

import pytest

from backend.app import exness_quotes
from backend.app.exness import ExnessError, load_private_key
from backend.app.exness_quotes import TICKS_PATH, QuoteStream, parse_quote, stream_config

NOW = datetime(2026, 10, 14, tzinfo=timezone.utc).timestamp()


def tick(**values):
    return {
        "instrument": "XAUUSD",
        "timestamp": "2026-10-14T00:00:00Z",
        "bid": "4000.5",
        "ask": "4001.0",
        **values,
    }


def limits():
    rate = {"limit": 1, "window_seconds": 10}
    return {
        "limits": {
            "websocket": {
                "global_account_limits": {
                    "max_active_connections": 1,
                    "max_inbound_message_bytes": 8192,
                    "connection_rate": rate,
                    "inbound_message_rate": rate,
                },
                "endpoints": [
                    {
                        "path": TICKS_PATH,
                        "connection_rate": rate,
                        "inbound_message_rate": rate,
                        "subscription_operation_rate": {"ticks": rate},
                    }
                ],
            }
        }
    }


def test_valid_bid_ask_and_timestamp():
    assert parse_quote(tick(), NOW) == {
        "bid": 4000.5,
        "ask": 4001.0,
        "time": NOW,
        "received_at": NOW,
    }


def quote_at(seconds, bid=4000, ask=4001):
    return {"time": NOW + seconds, "bid": bid, "ask": ask, "received_at": NOW + seconds}


@pytest.mark.parametrize("old,new", [("demo", "real"), ("real", "demo")])
def test_quote_cache_cleared_when_connection_account_changes(monkeypatch, old, new):
    from types import SimpleNamespace

    stream = QuoteStream()
    stream.active_account = old
    stream.accept_quote(quote_at(100), "XAUUSD")
    stream.accept_quote(quote_at(100), "EURUSD")
    api = SimpleNamespace(account_id=new, client=SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(exness_quotes.ExnessReadOnly, "from_env", lambda: api)
    monkeypatch.setattr(exness_quotes, "stream_config", lambda api: (_ for _ in ()).throw(ValueError()))
    asyncio.run(stream.run_once())
    assert stream.active_account == new
    assert stream.snapshot()["quote"] is None
    assert stream.snapshot("EURUSD")["quote"] is None
    assert all(not rows for rows in stream.snapshot()["candles"].values())


@pytest.mark.parametrize("old,new", [("demo", "real"), ("real", "demo")])
def test_chart_stream_hides_old_account_before_reconnect(monkeypatch, old, new):
    stream = QuoteStream()
    stream.status = "connected"
    stream.active_account = old
    stream.accept_quote(quote_at(100))
    monkeypatch.setattr(exness_quotes, "quotes", stream)
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: new)

    async def read():
        response = await exness_quotes.quote_events()
        event = json.loads((await anext(response.body_iterator)).removeprefix("data: "))
        await response.body_iterator.aclose()
        return event

    event = asyncio.run(read())
    assert event["quote"] is None and not event["candles"]


def test_chart_stream_rejects_same_account_id_from_other_mode(monkeypatch):
    stream = QuoteStream()
    stream.status = "connected"
    stream.active_account = "shared"
    stream._active_mode = "demo"
    stream.accept_quote(quote_at(100))
    monkeypatch.setattr(exness_quotes, "quotes", stream)
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: "shared")
    monkeypatch.setattr(exness_quotes, "active_mode", lambda: "real")

    async def read():
        response = await exness_quotes.quote_events()
        event = json.loads((await anext(response.body_iterator)).removeprefix("data: "))
        await response.body_iterator.aclose()
        return event

    event = asyncio.run(read())
    assert event["quote"] is None and not event["candles"]


@pytest.mark.parametrize("old,new", [("demo", "real"), ("real", "demo")])
def test_entry_stream_discards_queued_events_on_switch(monkeypatch, old, new):
    stream = QuoteStream()
    stream.status = "connected"
    stream.active_account = old
    stream._active_mode = old
    selected = [old]
    monkeypatch.setattr(exness_quotes, "quotes", stream)
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: selected[0])
    monkeypatch.setattr(exness_quotes, "active_mode", lambda: selected[0])
    monkeypatch.setattr(exness_quotes, "data_enabled", lambda: True)
    monkeypatch.setattr(exness_quotes, "entry_subscribers", {})

    async def run():
        response = await exness_quotes.quote_events("XAUUSD", purpose="entry")
        events = response.body_iterator
        await anext(events)
        exness_quotes.publish_entry({"status": "live", "symbol": "XAUUSD", "quote": quote_at(100), "account": old})
        selected[0] = new
        stream.notify_mode_changed()
        selected[0] = old
        stream.active_account = old
        event = json.loads((await anext(events)).removeprefix("data: "))
        await events.aclose()
        return event

    event = asyncio.run(run())
    assert event["status"] == "disconnected" and "quote" not in event


def test_live_candles_include_extrema_between_sse_updates():
    stream = QuoteStream()
    stream.accept_quote(quote_at(10))
    stream.accept_quote(quote_at(10.1, 4005, 4008))
    stream.accept_quote(quote_at(10.2, 3998, 3999))
    stream.accept_quote(quote_at(10.3, 4002, 4004))
    for frame in ("15m", "1h", "4h"):
        bar = stream.snapshot()["candles"][frame][-1]
        assert bar["time"] == NOW and bar["partial"]
        assert bar["bid"] == {"open": 4000, "high": 4005, "low": 3998, "close": 4002}
        assert bar["ask"] == {"open": 4001, "high": 4008, "low": 3999, "close": 4004}


def test_candle_rollover_and_unknown_tick_gap():
    stream = QuoteStream()
    stream.accept_quote(quote_at(899))
    stream.accept_quote(quote_at(900, 4002, 4003))
    assert len(stream.candles["15m"]) == 2
    assert stream.candles["15m"][-1]["time"] == NOW + 900
    assert not stream.candles["15m"][-1]["partial"]
    assert len(stream.candles["1h"]) == 1
    stream.accept_quote(quote_at(920))
    assert stream.candles["15m"][-1]["partial"]


def test_out_of_order_tick_does_not_rewrite_live_bar():
    stream = QuoteStream()
    stream.accept_quote(quote_at(10))
    before = json.dumps(stream.snapshot()["candles"])
    stream.accept_quote(quote_at(9, 4500, 4501))
    assert json.dumps(stream.snapshot()["candles"]) == before
    assert stream.quote["time"] == NOW + 10


def test_live_buffer_is_bounded_and_does_not_fill_missing_bars():
    stream = QuoteStream()
    for index in range(40):
        stream.accept_quote(quote_at(index * 14400))
    for rows in stream.candles.values():
        assert len(rows) == 32
        assert all(bar["partial"] for bar in rows)
        assert rows[-1]["time"] == NOW + 39 * 14400


@pytest.mark.parametrize(
    "values",
    [
        {"instrument": "BTC_USDT"},
        {"bid": True},
        {"ask": "nan"},
        {"ask": "inf"},
        {"bid": 0},
        {"ask": 3999},
        {"timestamp": "2026-10-14T00:01:00Z"},
        {"timestamp": "2026-10-14T00:00:00"},
        {"timestamp": None},
    ],
)
def test_reject_invalid_quotes(values):
    assert parse_quote(tick(**values), NOW) is None


def test_ignore_ack_and_non_object():
    assert parse_quote({"id": "chart-xauusd", "success": True}, NOW) is None
    assert parse_quote([], NOW) is None


def test_limits_and_ticks_only_subscription():
    class API:
        def use_access_point(self):
            self.discovered = True

        def limits(self):
            assert self.discovered
            return limits()

    delay, message = stream_config(API())
    assert delay == 10
    assert json.loads(message) == {
        "id": "chart-xauusd",
        "subscribe": {"event": "ticks", "instruments": ["XAUUSD"]},
    }


def test_stream_config_verifies_connection_mode_not_changed_selection(monkeypatch):
    verified = []

    class API:
        _mode = "real"

        def use_access_point(self):
            monkeypatch.setattr(exness_quotes, "active_mode", lambda: "demo")

        def limits(self):
            return limits()

    monkeypatch.setattr(exness_quotes, "verify_live_account", lambda api: verified.append(api._mode))
    stream_config(API())
    assert verified == ["real"]


def test_invalid_limits_fail_closed():
    class API:
        def use_access_point(self):
            pass

        def limits(self):
            data = limits()
            data["limits"]["websocket"]["global_account_limits"]["connection_rate"]["limit"] = 0
            return data

    with pytest.raises(ValueError):
        stream_config(API())


def test_freshness_uses_source_time_not_reconnect_time(monkeypatch):
    monkeypatch.setattr(exness_quotes.time, "time", lambda: NOW + 20)
    stream = QuoteStream()
    stream.status = "connected"
    assert stream.snapshot()["status"] == "waiting"
    stream.quote = parse_quote(tick(), NOW + 20)
    assert stream.snapshot()["status"] == "stale"
    monkeypatch.setattr(exness_quotes.time, "time", lambda: NOW + 1)
    assert stream.snapshot()["status"] == "live"
    stream.status = "reconnecting"
    assert stream.snapshot()["status"] == "reconnecting"


def test_signed_read_only_stream_ignores_older_tick_and_stops_on_error(monkeypatch):
    sent = []
    client_closed = []

    class Client:
        def close(self):
            client_closed.append(True)

    class API:
        api_key = "test-key"
        key = load_private_key("00" * 32)
        account_id = "123"
        base_url = "https://test.exness.com"
        client = Client()

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, message):
            sent.append(json.loads(message))

        async def __aiter__(self):
            yield json.dumps(tick())
            yield json.dumps(tick(timestamp="2026-10-13T23:59:00Z", bid=3990))
            yield json.dumps({"error": {"code": "FORBIDDEN"}})

    def connect(url, **kwargs):
        import base64

        assert url == "wss://test.exness.com/v1/server-events/accounts/123/ws/ticks"
        assert kwargs["subprotocols"] == ["exness-ws-protocol"]
        assert kwargs["compression"] is None
        encoded = kwargs["additional_headers"]["EXN-DATA"]
        signed = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        assert signed["method"] == "GET"
        assert signed["path"] == "/v1/server-events/accounts/123/ws/ticks"
        return Socket()

    monkeypatch.setattr(exness_quotes.ExnessReadOnly, "from_env", lambda: API())
    monkeypatch.setattr(
        exness_quotes, "stream_config", lambda api: (5, '{"subscribe":{"event":"ticks"}}')
    )
    monkeypatch.setattr(exness_quotes, "connect", connect)
    monkeypatch.setattr(exness_quotes.time, "time", lambda: NOW)
    stream = QuoteStream()
    asyncio.run(stream.run())
    assert stream.quote["bid"] == 4000.5
    assert stream.status == "rejected"
    assert len(sent) == 1
    assert client_closed == [True]


def test_start_disabled_and_stop_cleanly(monkeypatch):
    monkeypatch.setenv("EXNESS_DATA_ENABLED", "false")
    stream = QuoteStream()
    stream.start()
    assert stream.task is None and stream.snapshot()["status"] == "disabled"
    asyncio.run(stream.stop())


def test_rate_limit_backs_off_and_reconnects(monkeypatch):
    attempts = []
    waits = []

    class API:
        account_id = "123"
        api_key = "test-key"
        key = load_private_key("00" * 32)
        base_url = "https://test.exness.com"
        client = type("Client", (), {"close": lambda self: None})()

    class Socket:
        async def __aenter__(self):
            attempts.append(True)
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, message):
            pass

        async def __aiter__(self):
            yield json.dumps({"error": {"code": "REQUEST_RATE_LIMIT"}})

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(exness_quotes.ExnessReadOnly, "from_env", lambda: API())
    monkeypatch.setattr(exness_quotes, "stream_config", lambda api: (10, "{}"))
    monkeypatch.setattr(exness_quotes, "connect", lambda *args, **kwargs: Socket())
    monkeypatch.setattr(exness_quotes.asyncio, "sleep", sleep)
    stream = QuoteStream()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(stream.run())
    assert len(attempts) == 2
    assert waits == [60, 120]

@pytest.mark.parametrize("phase", ["setup", "handshake"])
def test_rate_limit_recovers_to_ticks_after_retry_after(monkeypatch, phase):
    from types import SimpleNamespace

    from websockets.exceptions import InvalidStatus

    attempts, waits = [], []
    stream = QuoteStream()

    class API:
        account_id = "123"
        api_key = "test-key"
        key = load_private_key("00" * 32)
        base_url = "https://test.exness.com"
        client = type("Client", (), {"close": lambda self: None})()

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, message):
            pass

        async def __aiter__(self):
            yield json.dumps(tick())
            yield json.dumps({"error": {"code": "FORBIDDEN"}})

    def configure(api):
        if phase == "setup":
            attempts.append(True)
            if len(attempts) == 1:
                raise ExnessError("Exness rate limit; waiting before retry", 120, rate_limited=True)
        return 5, "{}"

    def connect(*args, **kwargs):
        if phase == "handshake":
            attempts.append(True)
            if len(attempts) == 1:
                raise InvalidStatus(SimpleNamespace(status_code=429, headers={"Retry-After": "120"}))
        return Socket()

    async def sleep(seconds):
        assert stream.status == "rate_limited"
        waits.append(seconds)

    monkeypatch.setattr(exness_quotes.ExnessReadOnly, "from_env", lambda: API())
    monkeypatch.setattr(exness_quotes, "stream_config", configure)
    monkeypatch.setattr(exness_quotes, "connect", connect)
    monkeypatch.setattr(exness_quotes.asyncio, "sleep", sleep)
    monkeypatch.setattr(exness_quotes.time, "time", lambda: NOW)
    asyncio.run(stream.run())
    assert len(attempts) == 2
    assert waits == [120]
    assert stream.quote["bid"] == 4000.5
    assert stream.status == "rejected"


def test_network_drop_backs_off_and_can_be_cancelled(monkeypatch):
    class Client:
        closed = False

        def close(self):
            self.closed = True

    class API:
        account_id = "123"
        api_key = "test-key"
        key = load_private_key("00" * 32)
        base_url = "https://test.exness.com"
        client = Client()

    waits = []
    api = API()

    def disconnected(*args, **kwargs):
        raise OSError("offline")

    async def sleep(delay):
        waits.append(delay)
        if len(waits) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(exness_quotes.ExnessReadOnly, "from_env", lambda: api)
    monkeypatch.setattr(exness_quotes, "stream_config", lambda api: (10, "{}"))
    monkeypatch.setattr(exness_quotes, "connect", disconnected)
    monkeypatch.setattr(exness_quotes.asyncio, "sleep", sleep)
    stream = QuoteStream()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(stream.run())
    assert waits == [10, 20, 40]
    assert stream.status == "reconnecting"
    assert api.client.closed


def test_sse_uses_shared_state_without_upstream_per_tab(monkeypatch):
    stream = QuoteStream()
    monkeypatch.setattr(exness_quotes, "quotes", stream)

    async def read_once():
        response = await exness_quotes.quote_events()
        assert response.headers["x-accel-buffering"] == "no"
        chunk = await anext(response.body_iterator)
        await response.body_iterator.aclose()
        return json.loads(chunk.removeprefix("data: "))

    assert asyncio.run(read_once())["status"] == "disabled"
    assert stream.task is None


def test_chart_sse_pushes_on_tick_without_waiting_full_second(monkeypatch):
    stream = QuoteStream()
    stream.status = "connected"
    stream.active_account = "demo"
    stream._active_mode = "demo"
    monkeypatch.setattr(exness_quotes, "quotes", stream)
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: "demo")
    monkeypatch.setattr(exness_quotes, "chart_subscribers", {})

    async def run():
        response = await exness_quotes.quote_events("XAUUSD")
        events = response.body_iterator
        try:
            first = json.loads((await anext(events)).removeprefix("data: "))
            assert first["status"] == "waiting"
            now = time.time()
            quote = {"bid": 2400.1, "ask": 2400.3, "time": now, "received_at": now}
            stream.accept_quote(quote, "XAUUSD")
            exness_quotes.publish_entry({"status": "live", "symbol": "XAUUSD", "quote": quote})
            second = json.loads((await asyncio.wait_for(anext(events), timeout=0.3)).removeprefix("data: "))
            assert second["status"] == "live"
            assert second["quote"]["bid"] == 2400.1
        finally:
            await events.aclose()
        assert not exness_quotes.chart_subscribers["XAUUSD"]

    asyncio.run(run())


def test_candles_opt_in_open_candle_for_recovery():
    import httpx
    good = "00" * 32
    sample = {
        "candles": [
            {
                "time": "2026-10-12T10:00:00Z",
                "bid": {"open": 1, "high": 2, "low": 0.5, "close": 1.5},
                "ask": {"open": 1.1, "high": 2.1, "low": 0.6, "close": 1.6},
            }
        ]
    }
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=sample)))
    api = exness_quotes.ExnessReadOnly("k", good, "123", "https://api.exness.com", client=client)
    assert api.candles("XAUUSD", "H1", 1791799200, 1791799200 + 3600, now=1791799500) == []
    open_bar = api.candles("XAUUSD", "H1", 1791799200, 1791799200 + 3600,
                           now=1791799500, include_open=True)
    assert len(open_bar) == 1
    assert open_bar[0]["bid"]["open"] == 1


def test_quote_stream_recovers_partial_bar(monkeypatch):
    stream = QuoteStream()
    stream.status = "connected"
    now = 1791799500
    monkeypatch.setattr(exness_quotes.time, "time", lambda: now)
    stream.accept_quote({"time": now, "received_at": now, "bid": 2000.0, "ask": 2001.0}, "NZDUSD")
    bar = stream.snapshot("NZDUSD")["candles"]["15m"][-1]
    assert bar["partial"] is True
    assert bar["bid"]["open"] == 2000.0

    recovered_entry = [
        {"workspace_id": "exness_forex", "symbol": "NZDUSD", "timeframe": "15m", "price_type": "bid",
         "time": 1791799200, "open": 1990.0, "high": 2005.0, "low": 1985.0, "close": 1995.0, "tick_volume": 10},
        {"workspace_id": "exness_forex", "symbol": "NZDUSD", "timeframe": "15m", "price_type": "ask",
         "time": 1791799200, "open": 1991.0, "high": 2006.0, "low": 1986.0, "close": 1996.0, "tick_volume": 10},
    ]
    monkeypatch.setattr(stream, "fetch_recovery", lambda symbol, frame, stamp: recovered_entry)
    async def run():
        stream.schedule_recovery("NZDUSD", "15m")
        assert stream.recovery_task is not None
        await stream.recovery_task
    asyncio.run(run())
    updated = stream.snapshot("NZDUSD")["candles"]["15m"][-1]
    assert updated["partial"] is False
    assert updated["bid"]["open"] == 1990.0
    assert updated["bid"]["high"] == 2005.0
    assert updated["bid"]["low"] == 1985.0
    assert updated["bid"]["close"] == 2000.0


def recovery_rows(stamp):
    return [{"price_type": side, "time": stamp, "open": 3990 + offset,
             "high": 4005 + offset, "low": 3985 + offset, "close": 3995 + offset}
            for side, offset in (("bid", 0), ("ask", 1))]


@pytest.mark.parametrize("change", ["new_tick", "gap", "reconnect", "rollover"])
def test_recovery_does_not_overwrite_newer_ticks_or_new_stream(monkeypatch, change):
    stream = QuoteStream()
    stream.status = "connected"
    stream.accept_quote(quote_at(300), "NZDUSD")
    market = stream.markets["NZDUSD"]
    bar = market.candles["15m"][-1]
    clock = [NOW + 300]
    monkeypatch.setattr(exness_quotes.time, "time", lambda: clock[0])

    async def fetch(function, *args):
        if change == "reconnect":
            stream.markets.clear()
        clock[0] = NOW + (301 if change in ("new_tick", "reconnect") else 330 if change == "gap" else 901)
        stream.accept_quote({"time": clock[0], "received_at": clock[0], "bid": 4010, "ask": 4011}, "NZDUSD")
        return recovery_rows(NOW)

    monkeypatch.setattr(exness_quotes.asyncio, "to_thread", fetch)
    asyncio.run(stream.recover_candle("NZDUSD", "15m", market, bar, market.gap_sequence))
    assert stream.markets["NZDUSD"].candles["15m"][-1]["bid"]["close"] == 4010
    assert bar["partial"] is (change != "new_tick")
    if change == "new_tick":
        assert bar["bid"] == {"open": 3990, "high": 4010, "low": 3985, "close": 4010}
    else:
        assert bar["bid"]["open"] == 4000


def test_recovery_rate_limit_preserves_partial_and_waits(monkeypatch, caplog):
    stream = QuoteStream()
    stream.status = "connected"
    monkeypatch.setattr(exness_quotes.time, "time", lambda: NOW + 300)
    monkeypatch.setattr(exness_quotes.time, "monotonic", lambda: 100)
    stream.accept_quote(quote_at(300), "NZDUSD")
    market = stream.markets["NZDUSD"]
    bar = market.candles["15m"][-1]

    def fetch(*args):
        raise ExnessError("secret-not-to-log", retry_after=180, rate_limited=True)

    monkeypatch.setattr(stream, "fetch_recovery", fetch)
    asyncio.run(stream.recover_candle("NZDUSD", "15m", market, bar, market.gap_sequence))
    assert bar["partial"]
    assert stream.recovery_after == 280
    assert "secret-not-to-log" not in caplog.text
    assert "cause=ExnessError" in caplog.text


def test_recovery_shares_inflight_and_bounds_retries(monkeypatch):
    stream = QuoteStream()
    stream.status = "connected"
    monkeypatch.setattr(exness_quotes.time, "time", lambda: NOW + 300)
    clock, calls = [100], []
    monkeypatch.setattr(exness_quotes.time, "monotonic", lambda: clock[0])
    stream.accept_quote(quote_at(300), "NZDUSD")
    stream.accept_quote(quote_at(300), "EURUSD")

    def fetch(symbol, frame, stamp):
        calls.append((symbol, frame, stamp))
        raise ExnessError("unavailable")

    monkeypatch.setattr(stream, "fetch_recovery", fetch)

    async def run():
        for _ in range(3):
            stream.schedule_recovery("NZDUSD", "15m")
            task = stream.recovery_task
            stream.schedule_recovery("NZDUSD", "15m")
            stream.schedule_recovery("EURUSD", "15m")
            assert stream.recovery_task is task
            await task
            stream.schedule_recovery("NZDUSD", "15m")
            assert stream.recovery_task is task
            clock[0] += 61
        task = stream.recovery_task
        stream.schedule_recovery("NZDUSD", "15m")
        assert stream.recovery_task is task
        assert len(calls) == 3
        stream.schedule_recovery("EURUSD", "15m")
        await stream.recovery_task
        assert len(calls) == 4

    asyncio.run(run())


@pytest.mark.parametrize("broken", ["empty", "invalid", "duplicate", "future"])
def test_recovery_validates_rest_before_changing_chart(monkeypatch, broken):
    from types import SimpleNamespace

    stream = QuoteStream()
    stream.status = "connected"
    stream.accept_quote(quote_at(300), "NZDUSD")
    market = stream.markets["NZDUSD"]
    bar = market.candles["15m"][-1]
    before = json.dumps(bar)
    raw = {"time": datetime.fromtimestamp(NOW, timezone.utc).isoformat(),
           "bid": {"open": 3990, "high": 4010, "low": 3980, "close": 4000},
           "ask": {"open": 3991, "high": 4011, "low": 3981, "close": 4001}}
    if broken == "invalid":
        raw["bid"]["open"] = float("nan")
    if broken == "future":
        raw["time"] = datetime.fromtimestamp(NOW + 900, timezone.utc).isoformat()
    rows = [] if broken == "empty" else [raw, raw] if broken == "duplicate" else [raw]
    stream.recovery_api = SimpleNamespace(candles=lambda *args, **kwargs: rows)
    monkeypatch.setattr(exness_quotes.time, "time", lambda: NOW + 300)
    asyncio.run(stream.recover_candle("NZDUSD", "15m", market, bar, market.gap_sequence))
    assert json.dumps(bar) == before


def test_fetch_recovery_reuses_normalizer_and_chart_only_opt_in(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def candles(symbol, code, start, end, **kwargs):
        calls.append((symbol, code, start, end, kwargs))
        return [{"time": datetime.fromtimestamp(start, timezone.utc).isoformat(),
                 **{row["price_type"]: {key: row[key] for key in ("open", "high", "low", "close")}
                    for row in recovery_rows(start)}}]

    stream = QuoteStream()
    stream.active_account = "demo"
    stream._active_mode = "demo"
    stream.recovery_api = SimpleNamespace(account_id="demo", _mode="demo", candles=candles)
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: "demo")
    rows = stream.fetch_recovery("NZDUSD", "15m", NOW)
    assert len(rows) == 2
    assert rows[0]["open"] == 3990
    assert calls == [("NZDUSD", "M15", NOW, NOW + 900, {"include_open": True})]


def test_fetch_recovery_rejects_mode_change_during_request(monkeypatch):
    from types import SimpleNamespace

    selected = ["demo"]
    stream = QuoteStream()
    stream.active_account = "demo"
    stream._active_mode = "demo"
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: selected[0])

    def candles(*args, **kwargs):
        selected[0] = "real"
        return [{}]

    stream.recovery_api = SimpleNamespace(account_id="demo", _mode="demo", candles=candles)
    with pytest.raises(ExnessError, match="account changed"):
        stream.fetch_recovery("XAUUSD", "15m", NOW)


def test_recovery_without_chart_viewers_does_not_start(monkeypatch):
    stream = QuoteStream()
    stream.status = "connected"
    stream.accept_quote(quote_at(300), "NZDUSD")
    assert stream.recovery_task is None
    assert stream.recovery_api is None

def test_entry_events_do_not_query_database_per_tick(monkeypatch):
    stream = QuoteStream()
    stream.status, stream.active_account, stream._active_mode = "connected", "demo", "demo"
    monkeypatch.setattr(exness_quotes, "quotes", stream)
    monkeypatch.setattr(exness_quotes, "entry_subscribers", {})
    calls = []
    monkeypatch.setattr(exness_quotes, "active_mode", lambda: calls.append(1) or "demo")
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: "demo")
    async def run():
        response = await exness_quotes.quote_events("XAUUSD", purpose="entry")
        events = response.body_iterator
        await anext(events)
        before = len(calls)
        for _ in range(5):
            exness_quotes.publish_entry({"status": "live", "symbol": "XAUUSD", "account": "demo"})
            await anext(events)
        assert len(calls) == before
        await events.aclose()
    asyncio.run(run())

def test_selection_monitor_does_not_block_ticks_and_detects_external_switch(monkeypatch):
    import threading
    stream = QuoteStream()
    stream.status, stream.active_account, stream._active_mode = "connected", "demo", "demo"
    monkeypatch.setattr(exness_quotes, "quotes", stream)
    monkeypatch.setattr(exness_quotes, "entry_subscribers", {})
    monkeypatch.setattr(exness_quotes, "data_enabled", lambda: True)
    selected = ["demo"]
    gate = threading.Event()
    entered = threading.Event()
    def mode():
        entered.set()
        gate.wait(3)
        return selected[0]
    monkeypatch.setattr(exness_quotes, "active_mode", mode)
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *args: selected[0])
    async def run():
        response_task = asyncio.create_task(exness_quotes.quote_events("XAUUSD", purpose="entry"))
        assert await asyncio.to_thread(entered.wait, 1)
        await asyncio.wait_for(asyncio.sleep(0.01), 0.2)
        gate.set()
        response = await response_task
        events = response.body_iterator
        await anext(events)
        gate.clear()
        entered.clear()
        stream._selection_at = 0
        monitor = asyncio.create_task(stream.monitor_selection())
        assert await asyncio.to_thread(entered.wait, 1)
        selected[0] = "real"
        for _ in range(3):
            exness_quotes.publish_entry({"status": "live", "symbol": "XAUUSD", "account": "demo"})
            tick = json.loads((await asyncio.wait_for(anext(events), 0.2)).removeprefix("data: "))
            assert tick["status"] == "live"
            await asyncio.sleep(0.8)
        await asyncio.sleep(0.7)
        event = json.loads((await asyncio.wait_for(anext(events), 0.2)).removeprefix("data: "))
        assert event["status"] == "disconnected"
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        await events.aclose()
    asyncio.run(run())

def test_switch_during_connection_setup_discards_old_client(monkeypatch):
    import threading
    from types import SimpleNamespace
    entered, release, closed = threading.Event(), threading.Event(), []
    stream = QuoteStream()
    monkeypatch.setattr(exness_quotes, "active_mode", lambda: "real")
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *_: "new")
    monkeypatch.setattr(exness_quotes, "data_enabled", lambda: True)
    def old_connection():
        entered.set()
        release.wait(2)
        return SimpleNamespace(account_id="old", _mode="demo", client=SimpleNamespace(close=lambda: closed.append(True)))
    monkeypatch.setattr(exness_quotes.ExnessReadOnly, "from_env", old_connection)
    async def run():
        task = asyncio.create_task(stream.run_once())
        assert await asyncio.to_thread(entered.wait, 1)
        stream.notify_mode_changed()
        release.set()
        await task
        assert stream.active_account is None
        assert closed == [True]
    asyncio.run(run())

def test_subscribers_share_selection_refresh(monkeypatch):
    stream = QuoteStream()
    monkeypatch.setattr(exness_quotes, "quotes", stream)
    calls = []
    monkeypatch.setattr(exness_quotes, "active_mode", lambda: calls.append(1) or "demo")
    monkeypatch.setattr(exness_quotes, "active_account_id", lambda *_: "demo")
    async def run():
        responses = await asyncio.gather(*(exness_quotes.quote_events("XAUUSD") for _ in range(8)))
        assert len(calls) == 1
        for response in responses:
            await response.body_iterator.aclose()
    asyncio.run(run())
