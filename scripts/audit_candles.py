#!/usr/bin/env python3
"""Audit candle tables without writes.

SQLite snapshot: python scripts/audit_candles.py --sqlite /path/snapshot.db
PostgreSQL: DATABASE_URL=postgresql://... python scripts/audit_candles.py --postgres
PostgreSQL uses a read-only, repeatable-read transaction; use a read-only DB role too.
Gaps are interval discontinuities, not proof of missing trading-session candles.
"""
import argparse
import json
import math
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit


INTERVALS = {"1m": 60, "15m": 900, "1h": 3600, "4h": 14400}
TABLES = {
    "market_candles": ("source", "symbol", "timeframe"),
    "workspace_candles": ("workspace_id", "symbol", "timeframe", "price_type"),
}


def audit_rows(rows, keys, volume):
    """Yield per-series summaries from rows ordered by series and timestamp."""
    current = None
    result = None
    previous = None
    for row in rows:
        identity = tuple(row[:len(keys)])
        timestamp, op, high, low, close, vol = row[len(keys):]
        if identity != current:
            if result is not None:
                yield result
            current, previous = identity, None
            result = dict(zip(keys, identity))
            result.update(rows=0, first_time=timestamp, last_time=timestamp,
                          invalid_ohlc=0, invalid_volume=0, duplicate_times=0,
                          gap_count=0, estimated_missing=0, irregular_intervals=0)
        result["rows"] += 1
        result["last_time"] = timestamp
        prices = (op, high, low, close)
        if (any(not isinstance(x, (int, float)) or not math.isfinite(x) for x in prices)
                or not (op > 0 and low > 0 and low <= op <= high and low <= close <= high)):
            result["invalid_ohlc"] += 1
        if vol is not None and (not isinstance(vol, (int, float)) or not math.isfinite(vol) or vol < 0):
            result["invalid_volume"] += 1
        elif vol is None and volume == "volume":
            result["invalid_volume"] += 1
        interval = INTERVALS.get(identity[keys.index("timeframe")])
        if previous is not None:
            delta = timestamp - previous
            if delta == 0:
                result["duplicate_times"] += 1
            elif interval and delta > interval:
                result["gap_count"] += 1
                result["estimated_missing"] += max(0, (delta - 1) // interval)
            if interval and delta > 0 and delta % interval:
                result["irregular_intervals"] += 1
        previous = timestamp
    if result is not None:
        yield result


def audit(connection, postgres=False):
    report = {}
    for table, keys in TABLES.items():
        volume = "volume" if table == "market_candles" else "tick_volume"
        columns = ", ".join((*keys, "time", "open", "high", "low", "close", volume))
        order = ", ".join((*keys, "time"))
        # Identifiers are constants above, never user input.
        query = f"SELECT {columns} FROM {table} ORDER BY {order}"
        with closing(connection.cursor(name=f"audit_{table}") if postgres else connection.cursor()) as cursor:
            cursor.execute(query)
            report[table] = list(audit_rows(cursor, keys, volume))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sqlite", type=Path, help="existing SQLite snapshot, opened read-only")
    source.add_argument("--postgres", action="store_true", help="use DATABASE_URL explicitly")
    args = parser.parse_args()
    if args.sqlite:
        uri = args.sqlite.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("BEGIN")
            report = audit(connection)
    else:
        url = os.environ.get("DATABASE_URL", "")
        if urlsplit(url).scheme not in ("postgresql", "postgres"):
            parser.error("DATABASE_URL must be a PostgreSQL URL")
        import psycopg
        with closing(psycopg.connect(url)) as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            report = audit(connection, postgres=True)
            connection.rollback()
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
