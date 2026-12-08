import random
import time

from sqlalchemy import select

from backend.app import feed
from backend.app.db import MarketCandle, Session
from backend.app.futures_symbols import SYMBOLS, market_symbol, symbol_scope
from backend.app.market import Candle
from backend.app.mexc import SOURCE, TIMEFRAME


def old_load_candles(session, limit=None, since=None, until=None):
    query = (
        select(MarketCandle)
        .where(
            MarketCandle.source == SOURCE,
            MarketCandle.symbol == market_symbol(),
            MarketCandle.timeframe == TIMEFRAME,
        )
        .order_by(MarketCandle.time.desc())
    )
    if since is not None:
        query = query.where(MarketCandle.time >= since)
    if until is not None:
        query = query.where(MarketCandle.time < until)
    if limit:
        query = query.limit(limit)
    rows = list(session.scalars(query))
    return [Candle(r.time, r.open, r.high, r.low, r.close, r.volume) for r in reversed(rows)]


def seed(session, symbols, n, timeframes=(TIMEFRAME, "1h")):
    rng = random.Random(7)
    for sym in symbols:
        for tf in timeframes:
            session.add_all(
                MarketCandle(
                    source=SOURCE, symbol=sym.replace("_", "/") + ":USDT", timeframe=tf,
                    time=900 * i, open=rng.random(), high=rng.random(), low=rng.random(),
                    close=rng.random(), volume=rng.random() * 100,
                )
                for i in range(n)
            )


def test_raw_matches_orm():
    with Session.begin() as s:
        seed(s, SYMBOLS[:3], 200)
    with Session() as s:
        for sym in (*SYMBOLS[:3], SYMBOLS[5]):  # last one: empty
            with symbol_scope(sym):
                for kw in (
                    {}, {"limit": 1}, {"limit": 50}, {"limit": 500},
                    {"since": 900 * 40}, {"until": 900 * 120},
                    {"since": 900 * 40, "until": 900 * 120},
                    {"since": 900 * 40, "until": 900 * 120, "limit": 10},
                    {"since": 10**9}, {"until": 0},
                ):
                    new, old = feed.load_candles(s, **kw), old_load_candles(s, **kw)
                    assert new == old, (sym, kw)
                    assert all(type(c) is Candle for c in new)
                    assert [type(v) for c in new for v in c.__dict__.values()] == [
                        type(v) for c in old for v in c.__dict__.values()
                    ]


def test_benchmark(capsys):
    with Session.begin() as s:
        seed(s, SYMBOLS[:1], 6000, timeframes=(TIMEFRAME,))
    with Session() as s, symbol_scope(SYMBOLS[0]):
        out = {}
        for name, fn in (("old", old_load_candles), ("new", feed.load_candles)):
            t = time.perf_counter()
            for _ in range(9):
                s.expire_all()
                fn(s)
            out[name] = time.perf_counter() - t
    with capsys.disabled():
        print(f"\nBENCH 6000 candles x9: old={out['old']:.3f}s new={out['new']:.3f}s")
