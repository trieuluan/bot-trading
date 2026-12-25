#!/usr/bin/env python3
"""Resumable read-only Exness bid/ask history backfill into an isolated SQLite file.

Fetch runs in a throwaway `docker run --rm` container (GET only, script piped via stdin,
nothing written on the host or to any database); results come back as JSONL on stdout.
Each request is recorded for provenance. Reruns skip only windows with every
bid/ask candle present; closed-session windows are retried conservatively.

    python3 scripts/exness_public_backfill.py --db OUT.sqlite --tf H4 --start 2021-01-01
"""
import argparse
import hashlib
import json
import math
import sqlite3
import subprocess
import time
from datetime import datetime, timezone

SYMBOLS = ('AUDUSD', 'EURGBP', 'EURJPY', 'EURUSD', 'GBPJPY', 'GBPUSD', 'NZDUSD', 'USDCAD', 'USDCHF', 'USDJPY', 'XAUUSD')
STEP = {'H4': 14400, 'M15': 900}
CAP = 1000  # max_candles_per_request measured on the account; the remote side re-checks it
INTERVAL = 1.2  # seconds between requests; quota is shared with the running feed

REMOTE = r'''
import json, sys, time
from backend.app.exness import ExnessError, ExnessReadOnly
symbol, tf, *spans = sys.argv[1:]
api = ExnessReadOnly.from_env(mode="demo")
for attempt in range(5):
    try:
        api.use_access_point()
        break
    except ExnessError as exc:
        if exc.account_blocked or attempt == 4:
            print(json.dumps({"error": str(exc), "from": 0, "to": 0}), flush=True)
            raise SystemExit(2)
        time.sleep(exc.retry_after if exc.rate_limited else 2 ** attempt)
api.request_interval = max(api.request_interval, %(interval)s)
now = int(time.time())
for a, b in zip(spans[::2], spans[1::2]):
    for attempt in range(5):
        try:
            rows = api.candles(symbol, tf, int(a), int(b), now=now)
            break
        except ExnessError as exc:
            if exc.account_blocked or attempt == 4:
                print(json.dumps({"error": str(exc), "from": int(a), "to": int(b)}), flush=True)
                raise SystemExit(2)
            time.sleep(exc.retry_after if exc.rate_limited else 2 ** attempt)
    print(json.dumps({"from": int(a), "to": int(b), "queried_at": int(time.time()), "rows": rows}), flush=True)
'''


def parse_rows(rows, start, end, step):
    """Validate raw Exness candles; return [(time, side, o, h, l, c, volume)]. Raise on bad data."""
    if len(rows) > CAP:
        raise ValueError('more candles than the request cap')
    out = {}
    for row in rows:
        stamp = datetime.fromisoformat(row['time'].replace('Z', '+00:00'))
        t = stamp.timestamp()
        if stamp.tzinfo is None or t % step or not start <= t < end or t + step > end:
            raise ValueError('candle outside window or unaligned')
        volume = row.get('volume')
        if volume is not None and (isinstance(volume, bool) or not isinstance(volume, int) or volume < 0):
            raise ValueError('bad volume')
        sides = {}
        for side in ('bid', 'ask'):
            v = tuple(row[side][k] for k in ('open', 'high', 'low', 'close'))
            if any(isinstance(x, bool) for x in v):
                raise ValueError('bad price')
            v = tuple(float(x) for x in v)
            o, h, low, c = v
            if not all(math.isfinite(x) and x > 0 for x in v) or low > min(o, c) or h < max(o, c):
                raise ValueError('invalid OHLC')
            sides[side] = v
        if any(a < b for a, b in zip(sides['ask'], sides['bid'])):
            raise ValueError('ask below bid')
        if int(t) in out and out[int(t)] != (sides, volume):
            raise ValueError('conflicting duplicate candle')
        out[int(t)] = (sides, volume)
    return [(t, side, *sides[side], volume) for t, (sides, volume) in sorted(out.items()) for side in ('bid', 'ask')]


def init(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS candles(symbol TEXT, tf TEXT, price_type TEXT, time INTEGER,
      open REAL, high REAL, low REAL, close REAL, volume INTEGER, PRIMARY KEY(symbol,tf,price_type,time));
    CREATE TABLE IF NOT EXISTS requests(account TEXT, symbol TEXT, tf TEXT, window_from INTEGER, window_to INTEGER,
      queried_at INTEGER, rows INTEGER, sha256 TEXT, UNIQUE(symbol,tf,window_from,window_to,queried_at));
    ''')


def windows(start, end, step, done):
    size = CAP * step
    cursor = start // step * step
    while cursor < end:
        stop = min(end, cursor + size)
        if (cursor, stop) not in done:
            yield cursor, stop
        cursor = stop


def completed_windows(db, symbol, tf):
    step = STEP[tf]
    done = set()
    for window_from, window_to in db.execute('SELECT DISTINCT window_from,window_to FROM requests WHERE symbol=? AND tf=?', (symbol, tf)):
        count = db.execute('SELECT count(*) FROM candles WHERE symbol=? AND tf=? AND price_type IN (\'bid\',\'ask\') AND time>=? AND time<? AND time % ? = 0',
                           (symbol, tf, window_from, window_to, step)).fetchone()[0]
        if window_from % step == 0 and window_to % step == 0 and count == 2 * ((window_to - window_from) // step):
            done.add((window_from, window_to))
    return done


def ingest(db, symbol, tf, record, account='exness-demo'):
    """Store one fetched window atomically; raises before any write if data is invalid."""
    start, end = record['from'], record['to']
    parsed = parse_rows(record['rows'], start, end, STEP[tf])
    digest = hashlib.sha256(json.dumps(record['rows'], sort_keys=True).encode()).hexdigest()
    with db:
        db.executemany('INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol,tf,price_type,time) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, volume=excluded.volume',
                       ((symbol, tf, side, t, o, h, low, c, v) for t, side, o, h, low, c, v in parsed))
        db.execute('INSERT OR IGNORE INTO requests VALUES (?,?,?,?,?,?,?,?)',
                   (account, symbol, tf, start, end, record['queried_at'], len(parsed) // 2, digest))
    return len(parsed) // 2


def fetch(symbol, tf, spans, host='bot-trading'):
    args = ' '.join(str(x) for span in spans for x in span)
    cmd = f"cd /opt/bot-trading && docker run --rm -i --env-file .env --entrypoint python3 bot-trading-api - {symbol} {tf} {args}"
    proc = subprocess.Popen(['ssh', '-o', 'BatchMode=yes', host, cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    proc.stdin.write(REMOTE % {'interval': INTERVAL})
    proc.stdin.close()
    for line in proc.stdout:
        yield json.loads(line)
    if proc.wait():
        raise RuntimeError(f'remote fetch failed for {symbol} {tf} (exit {proc.returncode})')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', required=True)
    p.add_argument('--tf', choices=STEP, required=True)
    p.add_argument('--start', required=True, help='UTC date, e.g. 2021-01-01')
    p.add_argument('--symbols', nargs='*', default=SYMBOLS)
    a = p.parse_args()
    start = int(datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc).timestamp())
    end = int(time.time()) // STEP[a.tf] * STEP[a.tf]
    with sqlite3.connect(a.db) as db:
        init(db)
        for symbol in a.symbols:
            step = STEP[a.tf]
            todo = list(windows(start, end, step, completed_windows(db, symbol, a.tf)))
            total = 0
            if not todo:  # nothing missing: make no API call at all (quota is shared with the feed)
                print(symbol, a.tf, 'up to date', flush=True)
                continue
            for record in fetch(symbol, a.tf, todo):
                if 'error' in record:
                    raise RuntimeError(record['error'])
                total += ingest(db, symbol, a.tf, record)
            print(symbol, a.tf, 'windows', len(todo), 'new_bars', total, flush=True)


if __name__ == '__main__':
    main()
