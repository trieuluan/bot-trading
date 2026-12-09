"""Strict UTC M15 resampling into a local, versioned research-only SQLite store."""
import math
import os
import sqlite3
from pathlib import Path

from .market import Candle


def aggregate(candles: list[Candle], seconds: int, *, until: int | None = None) -> list[Candle]:
    """Closed higher-timeframe bars from contiguous 15m bars; partial buckets are dropped."""
    if seconds not in (3600, 14400, 86400):
        raise ValueError("Higher timeframe must be 1h, 4h, or 1d")
    groups: dict[int, list[Candle]] = {}
    for c in candles:
        if until is not None and c.time > until:
            continue
        groups.setdefault(c.time // seconds, []).append(c)
    return [
        Candle(
            g[0].time,
            g[0].open,
            max(c.high for c in g),
            min(c.low for c in g),
            g[-1].close,
            sum(c.volume for c in g),
        )
        for _, g in sorted(groups.items())
        if len(g) == seconds // 900
        and g[0].time % seconds == 0
        and all(current.time - previous.time == 900 for previous, current in zip(g, g[1:]))
    ]


def data_dir() -> Path:
    return Path(os.environ.get('RESEARCH_DATA_DIR') or Path(__file__).resolve().parents[2] / 'research_data')


def resample(candles: list[Candle], seconds: int, *, as_of: int) -> list[Candle]:
    if seconds not in (14400, 86400) or type(as_of) is not int:
        raise ValueError('expected H4/D1 and an integer UTC as_of')
    ordered = sorted(candles, key=lambda c: c.time)
    seen = set()
    for c in ordered:
        if type(c.time) is not int or c.time % 900 or c.time in seen:
            raise ValueError('duplicate or unaligned M15 timestamp')
        seen.add(c.time)
        values = (c.open, c.high, c.low, c.close, c.volume)
        if not all(math.isfinite(v) for v in values) or min(values[:4]) <= 0 or c.volume < 0 or c.low > min(c.open, c.close) or c.high < max(c.open, c.close) or c.low > c.high:
            raise ValueError('invalid OHLCV')
    # aggregate's until is an inclusive open timestamp, not a close timestamp.
    return aggregate([c for c in ordered if c.time + 900 <= as_of], seconds, until=as_of - 900)


def store(path: Path, *, source: str, symbol: str, price_type: str, version: str, seconds: int, candles: list[Candle], as_of: int) -> int:
    if not all((source, symbol, price_type, version)):
        raise ValueError('source, symbol, price_type and version required')
    bars = resample(candles, seconds, as_of=as_of)
    # ponytail: local SQLite only; add a separately provisioned research DB when needed.
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE IF NOT EXISTS candles (source TEXT NOT NULL, symbol TEXT NOT NULL, price_type TEXT NOT NULL, version TEXT NOT NULL, seconds INTEGER NOT NULL, time INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL, PRIMARY KEY(source,symbol,price_type,version,seconds,time))')
        for c in bars:
            key = (source, symbol, price_type, version, seconds, c.time)
            values = (c.open, c.high, c.low, c.close, c.volume)
            old = db.execute('SELECT open,high,low,close,volume FROM candles WHERE source=? AND symbol=? AND price_type=? AND version=? AND seconds=? AND time=?', key).fetchone()
            if old is not None and old != values:
                raise ValueError('conflicting candle: use a new dataset version')
            db.execute('INSERT OR IGNORE INTO candles VALUES (?,?,?,?,?,?,?,?,?,?,?)', key + values)
    return len(bars)
