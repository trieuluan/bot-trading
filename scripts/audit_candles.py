#!/usr/bin/env python3
"""Audit candle tables without writes.

SQLite snapshot: python scripts/audit_candles.py --sqlite /path/snapshot.db
PostgreSQL: DATABASE_URL=postgresql://... python scripts/audit_candles.py --postgres
PostgreSQL uses a read-only, repeatable-read transaction; use a read-only DB role too.
Gaps are interval discontinuities, not proof of missing trading-session candles.
Optional --expected JSON: {"start": UTC_epoch, "end": UTC_epoch, "series":
[{"table": "workspace_candles", "workspace_id": "...", "symbol": "XAUUSD",
  "timeframe": "1m", "price_type": "bid", "calendar": "exness"}]}.
Bounds are aligned candle starts in [start, end). Declare bid and ask separately.
Exness uses the existing regular schedule, not a verified holiday calendar.
"""
import argparse
import json
import math
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

INTERVALS = {"1m": 60, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400,
             "M15": 900, "H4": 14400, "Hour4": 14400, "Day1": 86400}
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


def audit(connection, postgres=False, expected=None, research=None):
    report = {}
    tables = ({"candles": ("symbol", "timeframe", "price_type") if research == "exness" else ("symbol", "timeframe")}
              if research else TABLES)
    with closing(connection.cursor()) as cursor:
        cursor.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
                       if postgres else "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")
        stores = {row[0] for row in cursor}
    for table, keys in tables.items():
        if table not in stores:
            report[table] = []
            continue
        volume = "tick_volume" if table == "workspace_candles" else "volume"
        db_keys = tuple(("tf" if research == "exness" else "interval") if k == "timeframe" and research else k for k in keys)
        columns = ", ".join((*db_keys, "time", "open", "high", "low", "close", volume))
        order = ", ".join((*db_keys, "time"))
        # Identifiers are constants above, never user input.
        query = f"SELECT {columns} FROM {table} ORDER BY {order}"
        with closing(connection.cursor(name=f"audit_{table}") if postgres else connection.cursor()) as cursor:
            cursor.execute(query)
            report[table] = list(audit_rows(cursor, keys, volume))
    report["missing_stores"] = sorted(set(tables) - stores)
    report["coverage_status"] = "not_audited"
    if expected is not None:
        report["expected"] = audit_expected(connection, stores, expected, postgres, tables, research)
        statuses = {item["status"] for item in report["expected"]}
        report["coverage_status"] = "incomplete" if "incomplete" in statuses else "unknown" if "unknown" in statuses else "complete"
    return report


def audit_expected(connection, stores, expected, postgres=False, tables=None, research=None):
    tables = TABLES if tables is None else tables
    if not isinstance(expected, dict) or set(expected) != {"start", "end", "series"}:
        raise ValueError("expected must contain start, end and series")
    start, end, series = expected["start"], expected["end"], expected["series"]
    if type(start) is not int or type(end) is not int or start >= end or not isinstance(series, list) or not series:
        raise ValueError("expected requires integer start < end and a nonempty series list")
    results, seen = [], set()
    for item in series:
        if not isinstance(item, dict) or item.get("table") not in tables:
            raise ValueError("unknown expected table")
        table = item["table"]
        keys = tables[table]
        if set(item) != {"table", "calendar", *keys} or any(not isinstance(item[k], str) or not item[k] for k in keys):
            raise ValueError("expected series must specify exactly its table, calendar and identity")
        step = INTERVALS.get(item["timeframe"])
        if not step or start % step or end % step:
            raise ValueError("unsupported timeframe or unaligned bounds")
        if item["calendar"] not in ("24x7", "exness"):
            raise ValueError("unknown calendar")
        if item["calendar"] == "exness" and not (table == "workspace_candles" or research == "exness"):
            raise ValueError("exness calendar requires an Exness series")
        if research == "exness" and item["calendar"] != "exness" or research == "mexc" and item["calendar"] != "24x7":
            raise ValueError("calendar does not match research store")
        if "price_type" in keys:
            if item["price_type"] not in ("bid", "ask"):
                raise ValueError("expected price_type must be bid or ask")
            other = dict(item, price_type="ask" if item["price_type"] == "bid" else "bid")
            if other not in series:
                raise ValueError("expected series must include both bid and ask")
        identity = (table, *(item[k] for k in keys))
        if identity in seen:
            raise ValueError("duplicate expected series")
        seen.add(identity)
        closed = lambda stamp: False
        if item["calendar"] == "exness":
            # Reuse the production regular-session schedule; holidays remain unverified.
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from backend.app.exness_sessions import _closed_bucket
            closed = lambda stamp: _closed_bucket(stamp, step, item["symbol"])
        expected_times = {stamp for stamp in range(start, end, step) if not closed(stamp)}
        result = dict(item, store_missing=table not in stores, expected_count=len(expected_times),
                      present_count=0, missing_count=None, missing_times=None,
                      warning="Holiday and exceptional hours are not verified" if item["calendar"] == "exness" else None)
        if table in stores:
            placeholder = "%s" if postgres else "?"
            where = " AND ".join(f"{('tf' if research == 'exness' else 'interval') if key == 'timeframe' and research else key} = {placeholder}" for key in keys)
            with closing(connection.cursor()) as cursor:
                cursor.execute(f"SELECT time FROM {table} WHERE {where} AND time >= {placeholder} AND time < {placeholder}",
                               (*(item[k] for k in keys), start, end))
                present = {row[0] for row in cursor} & expected_times
            missing = sorted(expected_times - present)
            result.update(present_count=len(present), missing_count=len(missing), missing_times=missing)
        result["status"] = ("unknown" if result["store_missing"] or not expected_times else
                            "incomplete" if result["missing_count"] else
                            "unknown" if item["calendar"] == "exness" else "complete")
        results.append(result)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sqlite", type=Path, help="existing SQLite snapshot, opened read-only")
    source.add_argument("--postgres", action="store_true", help="use DATABASE_URL explicitly")
    parser.add_argument("--expected", type=Path, help="JSON expected series and UTC bounds")
    parser.add_argument("--research", choices=("exness", "mexc"), help="audit isolated research SQLite store")
    args = parser.parse_args()
    if args.research and args.postgres:
        parser.error("--research requires --sqlite")
    if args.expected:
        try:
            expected = json.loads(args.expected.read_text())
        except (OSError, ValueError) as exc:
            parser.error(f"invalid expected file: {exc}")
    else:
        expected = None
    if args.sqlite:
        uri = args.sqlite.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("BEGIN")
            report = audit(connection, expected=expected, research=args.research)
    else:
        url = os.environ.get("DATABASE_URL", "")
        if urlsplit(url).scheme not in ("postgresql", "postgres"):
            parser.error("DATABASE_URL must be a PostgreSQL URL")
        import psycopg
        with closing(psycopg.connect(url)) as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            report = audit(connection, postgres=True, expected=expected)
            connection.rollback()
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
