import httpx
import pytest

from backend.app.db import BotState, MarketCandle, MarketState, Session
from backend.app.feed import sync_market
from backend.app.market import Candle
from backend.app.mexc import SOURCE, MarketDataError, MexcFuturesAdapter

BASE = 1_791_763_200


def candle(index, opening=95, high=100, low=90, close=96):
    return Candle(BASE + index * 900, opening, high, low, close, 10)


def adapter(handler):
    client = httpx.Client(base_url="https://api.mexc.com", transport=httpx.MockTransport(handler))
    return MexcFuturesAdapter(client, sleep=lambda _: None)


def response_data(request, bars):
    start = int(request.url.params["start"])
    end = int(request.url.params["end"])
    selected = [c for c in bars if start <= c.time <= end]
    keys = {
        "time": "time",
        "open": "open",
        "high": "high",
        "low": "low",
        "close": "close",
        "vol": "volume",
    }
    return httpx.Response(
        200,
        json={
            "success": True,
            "data": {key: [getattr(c, field) for c in selected] for key, field in keys.items()},
        },
    )


def test_futures_pagination_closed_bars_and_seconds():
    bars = [candle(i) for i in range(2002)]
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET" and "ApiKey" not in request.headers
        assert request.url.path == "/api/v1/contract/kline/BTC_USDT"
        return response_data(request, bars)

    client = adapter(handler)
    now = BASE + 2001 * 900 + 300
    result = client.history(BASE, now, now)
    assert len(result) == 2001 and result[-1].time == BASE + 2000 * 900
    assert len(requests) == 2
    assert requests[0].url.params["end"] == str(BASE + 2000 * 900 - 1)


@pytest.mark.parametrize("failure", [None, "empty", "gap", "missing_end"])
def test_chart_suffix_pagination_keeps_trading_history_strict(failure):
    start, end, step = 1763162100, 1768347000, 900
    first = start + (2000 + 964) * step
    bars = [Candle(t, 1, 2, 0.5, 1.5, 1) for t in range(first, end, step)]
    if failure == "empty":
        bars = []
    elif failure == "gap":
        del bars[1100]
    elif failure == "missing_end":
        bars.pop()
    counts = []

    def handler(request):
        response = response_data(request, bars)
        counts.append(len(response.json()["data"]["time"]))
        return response

    client = adapter(handler)
    if failure:
        with pytest.raises(MarketDataError):
            client.history(start, end, end, chart_suffix=True)
    else:
        result = client.history(start, end, end, chart_suffix=True)
        assert counts == [0, 1036, 1761]
        assert [bar.time for bar in result] == list(range(first, end, step))
        with pytest.raises(MarketDataError):
            client.history(start, end, end)


def test_gap_invalid_ohlc_and_conflicting_duplicates_are_rejected():
    for bars in (
        [candle(0), candle(2)],
        [candle(0, low=110), candle(1), candle(2)],
        [candle(0), candle(0, close=97), candle(1), candle(2)],
    ):
        client = adapter(lambda request: response_data(request, bars))
        with pytest.raises(MarketDataError):
            client.history(BASE, BASE + 2700, BASE + 2700)


def test_transient_retry_and_rate_limit_cooldown():
    calls = []

    def handler(request):
        calls.append(request)
        return (
            httpx.Response(503)
            if len(calls) < 3
            else httpx.Response(200, json={"success": True, "data": BASE * 1000})
        )

    assert adapter(handler).server_time() == BASE
    assert len(calls) == 3
    calls.clear()

    def limited(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})

    with pytest.raises(MarketDataError) as exc:
        adapter(limited).server_time()
    assert exc.value.retry_after == 120 and len(calls) == 1
    calls.clear()

    def throttled(request):
        calls.append(request)
        if len(calls) < 3:
            return httpx.Response(200, json={"success": False, "code": 510, "message": "Requests are too frequent"})
        return httpx.Response(200, json={"success": True, "data": BASE * 1000})

    assert adapter(throttled).server_time() == BASE and len(calls) == 3
    calls.clear()
    with pytest.raises(MarketDataError) as exc:
        adapter(
            lambda request: calls.append(request)
            or httpx.Response(200, json={"success": False, "code": 510})
        ).server_time()
    assert "rate limit" in str(exc.value) and exc.value.retry_after == 5 and len(calls) == 3


def test_funding_pagination_and_incomplete_history():
    records = [
        {"settleTime": (BASE + i * 28800) * 1000, "fundingRate": 0.0001, "collectCycle": 8}
        for i in range(4)
    ]
    pages = {1: records[2:][::-1], 2: records[:2][::-1]}
    client = adapter(
        lambda request: httpx.Response(
            200,
            json={
                "success": True,
                "data": {"resultList": pages[int(request.url.params["page_num"])]},
            },
        )
    )
    assert len(client.funding_history(BASE + 900, BASE + 4 * 28800)) == 3
    incomplete = adapter(
        lambda request: httpx.Response(200, json={"success": True, "data": {"resultList": []}})
    )
    with pytest.raises(MarketDataError, match="does not cover"):
        incomplete.funding_history(BASE, BASE + 86400)


def test_real_worker_syncs_and_deduplicates_candles():
    bars = [candle(i) for i in range(22)]
    with Session.begin() as session:
        state = session.get(MarketState, 1)
        state.source = SOURCE
        state.last_processed = bars[19].time
        session.get(BotState, 1).enabled = True

    class Feed:
        def server_time(self):
            return bars[-1].time + 900

        def history(self, *_):
            return bars

    sync_market(Feed())
    sync_market(Feed())
    with Session() as session:
        assert session.query(MarketCandle).filter(MarketCandle.source == SOURCE).count() == 22
        assert session.get(MarketState, 1).last_processed == bars[-1].time


def test_market_failure_persists_cursor_and_records_retry():
    with Session.begin() as session:
        state = session.get(MarketState, 1)
        state.source = SOURCE
        state.last_processed = BASE

    class Offline:
        def server_time(self):
            raise MarketDataError("offline", retry_after=120)

    with pytest.raises(MarketDataError):
        sync_market(Offline())
    with Session() as session:
        state = session.get(MarketState, 1)
        assert state.last_processed == BASE and state.error == "offline" and state.retry_at


def test_ticker_funding_rate_and_next_settlement():
    import time

    now = int(time.time() * 1000)

    def handler(request):
        if request.url.path.endswith("/ticker"):
            data = {
                "symbol": "BTC_USDT",
                "lastPrice": 100,
                "bid1": 99.9,
                "ask1": 100.1,
                "fairPrice": 100,
                "fundingRate": 0.000095,
                "timestamp": now,
            }
        else:
            data = {"symbol": "BTC_USDT", "nextSettleTime": now + 3_600_000}
        return httpx.Response(200, json={"success": True, "data": data})

    client = adapter(handler)
    assert client.ticker()["fundingRate"] == 0.000095
    assert client.funding_next() == (now + 3_600_000) // 1000

def test_backfill_older_is_bounded_idempotent_and_swallows_errors():
    from backend.app import feed
    now = BASE + 100 * 86400
    target = (now - feed.BACKFILL_DAYS * 86400) // 86400 * 86400
    with Session.begin() as session:
        session.query(MarketCandle).delete()
        feed.save_candles(session, [candle(i) for i in range(2)])
    oldest = candle(0).time
    calls = []

    class Feed:
        def history(self, start, end, _now):
            calls.append((start, end))
            return [candle(0)]  # overlap with cached bar: merge must not duplicate

    feed.backfill_older(Feed(), now)
    feed.backfill_older(Feed(), now)
    assert calls[0] == (max(target, oldest - feed.BACKFILL_CHUNK * 900), oldest)
    with Session() as session:
        assert session.query(MarketCandle).filter(MarketCandle.source == SOURCE).count() == 2

    class Down:
        def history(self, *_):
            raise MarketDataError("offline")

    feed.backfill_older(Down(), now)  # must not raise
