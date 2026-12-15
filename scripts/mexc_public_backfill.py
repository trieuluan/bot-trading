#!/usr/bin/env python3
"""Backfill public MEXC perpetual data into the isolated artifact database.

Time bounds are UTC epoch seconds, start inclusive and end exclusive. Funding
history is paginated newest-first; the API does not support historical bounds.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = 'https://contract.mexc.com'
SYMBOLS = ('AVAX', 'BNB', 'BTC', 'DOGE', 'ETH', 'LINK', 'NEAR', 'SOL', 'SUI', 'XRP')
INTERVALS = {'Hour4': 14400, 'Day1': 86400}


def fetch(path, params, retries=5, delay=0.2):
    url = BASE + path + '?' + urlencode(params)
    for attempt in range(retries):
        time.sleep(delay if attempt == 0 else min(2 ** (attempt - 1), 16))
        try:
            with urlopen(Request(url, headers={'User-Agent': 'research-backfill/1.0'}), timeout=30) as response:
                raw = response.read()
            data = json.loads(raw)
            if data.get('success') is not True or data.get('code') != 0:
                raise ValueError(f'MEXC API error: {data}')
            return data['data'], url, hashlib.sha256(raw).hexdigest()
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise
        except (URLError, TimeoutError):
            if attempt == retries - 1:
                raise
    raise RuntimeError('retry loop exhausted')


def init(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS requests (id INTEGER PRIMARY KEY, url TEXT NOT NULL, fetched_at INTEGER NOT NULL, sha256 TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS candles (symbol TEXT NOT NULL, interval TEXT NOT NULL, time INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL, amount REAL NOT NULL, request_id INTEGER NOT NULL REFERENCES requests(id), PRIMARY KEY(symbol, interval, time));
    CREATE TABLE IF NOT EXISTS funding (symbol TEXT NOT NULL, settle_time_ms INTEGER NOT NULL, funding_rate REAL NOT NULL, collect_cycle INTEGER, funding_type INTEGER, request_id INTEGER NOT NULL REFERENCES requests(id), PRIMARY KEY(symbol, settle_time_ms));
    ''')


def save(db, url, digest, table, rows):
    with db:
        request_id = db.execute('INSERT INTO requests(url,fetched_at,sha256) VALUES(?,?,?)', (url, int(time.time()), digest)).lastrowid
        if table == 'candles':
            sql = 'INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(symbol,interval,time) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, volume=excluded.volume, amount=excluded.amount, request_id=excluded.request_id'
        else:
            sql = 'INSERT INTO funding VALUES (?,?,?,?,?,?) ON CONFLICT(symbol,settle_time_ms) DO UPDATE SET funding_rate=excluded.funding_rate, collect_cycle=excluded.collect_cycle, funding_type=excluded.funding_type, request_id=excluded.request_id'
        db.executemany(sql, (tuple(row) + (request_id,) for row in rows))


def backfill(db, start, end, symbols=SYMBOLS, getter=fetch):
    for base in symbols:
        symbol = base + '_USDT'
        for interval, step in INTERVALS.items():
            cursor = start
            while cursor < end:
                # MEXC returns both endpoints; cap each request below 2000 bars.
                stop = min(end, cursor + 1999 * step)
                data, url, digest = getter('/api/v1/contract/kline/' + symbol, {'interval': interval, 'start': cursor, 'end': stop})
                keys = ('time', 'open', 'high', 'low', 'close', 'vol', 'amount')
                columns = [data[k] for k in keys]
                if len({len(column) for column in columns}) != 1:
                    raise ValueError('MEXC kline column length mismatch')
                rows = [(symbol, interval, *row) for row in zip(*columns) if start <= row[0] < end and row[0] + step <= end]
                save(db, url, digest, 'candles', rows)
                expected = range(((cursor + step - 1) // step) * step, min(stop, end - step + 1), step)
                if {row[2] for row in rows if cursor <= row[2] < stop} != set(expected):
                    raise ValueError(f'incomplete candle coverage: {symbol} {interval} [{cursor}, {stop})')
                cursor = stop
        page = 1
        while True:
            data, url, digest = getter('/api/v1/contract/funding_rate/history', {'symbol': symbol, 'page_num': page, 'page_size': 100})
            if data['currentPage'] != page or data['pageSize'] != 100:
                raise ValueError('MEXC funding pagination mismatch')
            records = data['resultList']
            if any(r['symbol'] != symbol for r in records):
                raise ValueError('MEXC funding symbol mismatch')
            rows = [(symbol, r['settleTime'], r['fundingRate'], r.get('collectCycle'), r.get('fundingType')) for r in records if start * 1000 <= r['settleTime'] < end * 1000]
            save(db, url, digest, 'funding', rows)
            if not records and page < data['totalPage']:
                raise ValueError('MEXC funding page unexpectedly empty')
            if page >= data['totalPage'] or (records and min(r['settleTime'] for r in records) < start * 1000):
                break
            page += 1
        print(symbol, 'complete', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=int, default=1609459200, help='inclusive UTC epoch seconds (default 2021-01-01)')
    parser.add_argument('--end', type=int, default=int(time.time()), help='exclusive UTC epoch seconds (default now)')
    args = parser.parse_args()
    if args.start < 0 or args.start >= args.end or args.end > int(time.time()):
        parser.error('require 0 <= start < end <= now')
    root = Path(os.environ.get('RESEARCH_DATA_DIR') or Path(__file__).resolve().parents[1] / 'research_data')
    root.mkdir(parents=True, exist_ok=True)
    path = root.resolve() / 'mexc-public.sqlite'
    if path.is_symlink():
        parser.error('database must not be a symlink')
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA foreign_keys=ON')
        init(db)
        backfill(db, args.start, args.end)
    print('database:', path)


if __name__ == '__main__':
    main()
