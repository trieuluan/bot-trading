"""FX1 read-only Exness DEMO cost collector (specs, swap, commission, M1 bid/ask spread).

Reads only: ExnessReadOnly.instruments/condition/candles. Never imports order/execution modules,
never calls account()/limits(), never logs credentials. Store: $RESEARCH_DATA_DIR/exness-costs.sqlite.

  PYTHONPATH=. python scripts/fx1_cost_collect.py audit|spec|spreads|a1 [--env-file PATH]
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SYMBOLS = ('AUDUSD', 'EURGBP', 'EURJPY', 'EURUSD', 'GBPJPY', 'GBPUSD', 'NZDUSD', 'USDCAD', 'USDCHF', 'USDJPY', 'XAUUSD')
SPEC_FIELDS = ('instrument', 'contract_size', 'volume_min', 'volume_max', 'volume_step', 'point_digits', 'trade_mode',
               'trade_sessions', 'margin_percent', 'calc_mode', 'margin_currency', 'quote_currency',
               'commission_settings', 'swap_long', 'swap_short', 'swap_multipliers')
SCHEMA = """
CREATE TABLE IF NOT EXISTS symbol_spec_snapshot(symbol TEXT, collected_at_utc INTEGER, source TEXT, environment TEXT,
  fields_json TEXT, sha256 TEXT, PRIMARY KEY(symbol, collected_at_utc));
CREATE TABLE IF NOT EXISTS spread_obs(symbol TEXT, ts_utc INTEGER, bid REAL, ask REAL, spread_points REAL,
  source TEXT, tf TEXT, PRIMARY KEY(symbol, ts_utc, tf));
CREATE TABLE IF NOT EXISTS collector_run(run_id TEXT PRIMARY KEY, started INTEGER, ended INTEGER, rows INTEGER, errors TEXT);
"""
# Owner-declared commission when the API omits it (raw-spread demo). Example file content:
# {"commission": {"*": {"usd_per_lot_per_side": 3.5, "declared_at": "2026-12-09", "note": "owner"}}}
OVERRIDE_NAME = 'exness-cost-overrides.json'


def data_dir():
    return Path(os.environ.get('RESEARCH_DATA_DIR') or '/Users/louis/Development/bot-trading-data/research')


def connect(path=None):
    db = sqlite3.connect(path or data_dir() / 'exness-costs.sqlite')
    db.executescript(SCHEMA)
    return db


def load_env_file(path):
    """Load only EXNESS_* keys; values never printed. Handles quoted single-line and \\n-escaped keys."""
    for line in Path(path).read_text().splitlines():
        if line.startswith('EXNESS_') and '=' in line:
            k, v = line.split('=', 1)
            v = v.strip().strip('"').strip("'").replace('\\n', '\n')
            os.environ.setdefault(k, v)


def guard():
    if os.getenv('EXNESS_ENVIRONMENT') != 'demo':
        raise SystemExit('EXNESS_ENVIRONMENT must be demo')
    if os.getenv('EXNESS_DEMO_ORDERS_ENABLED', '').strip().lower() == 'true':
        raise SystemExit('EXNESS_DEMO_ORDERS_ENABLED must not be true for the cost collector')


def client():
    from backend.app.exness import ExnessReadOnly
    guard()
    api = ExnessReadOnly.from_env()
    api.use_access_point()
    return api


def redact_spec(condition):
    """Whitelist only market-spec fields (no account ids, keys, balances)."""
    return {k: condition.get(k) for k in SPEC_FIELDS if k in condition}


def commission_from(spec, overrides=None, symbol=None):
    """-> (usd_per_lot_per_side|None, source). API first, then owner_declared, never silent 0."""
    cs = spec.get('commission_settings') or {}
    val = cs.get('commission_value') or {}
    if val.get('amount') is not None and val.get('currency') == 'USD' and cs.get('commission_type') in ('per_lot_per_side', 'per_lot_per_trade'):
        amt = float(val['amount'])
        return (amt if cs['commission_type'] == 'per_lot_per_side' else amt / 2), 'api'
    table = ((overrides or {}).get('commission') or {})
    row = table.get(symbol) or table.get('*')
    if row and row.get('usd_per_lot_per_side') is not None:
        return float(row['usd_per_lot_per_side']), 'owner_declared'
    return None, 'missing'


def load_overrides(path=None):
    p = Path(path) if path else data_dir() / OVERRIDE_NAME
    return json.loads(p.read_text()) if p.exists() else {}


def store_spec(db, symbol, spec, now, env='demo'):
    body = json.dumps(spec, sort_keys=True, separators=(',', ':'))
    db.execute('INSERT OR IGNORE INTO symbol_spec_snapshot VALUES(?,?,?,?,?,?)',
               (symbol, now, 'demo_api', env, body, hashlib.sha256(body.encode()).hexdigest()))
    db.commit()


def store_spreads(db, symbol, rows, tf='M1'):
    """rows: Exness candle dicts with bid/ask. Spread at candle close, in price units. Idempotent."""
    n = 0
    for r in rows:
        ts = int(datetime.fromisoformat(r['time'].replace('Z', '+00:00')).timestamp())
        bid, ask = float(r['bid']['close']), float(r['ask']['close'])
        if not 0 < bid <= ask:
            continue
        n += db.execute('INSERT OR IGNORE INTO spread_obs VALUES(?,?,?,?,?,?,?)',
                        (symbol, ts, bid, ask, ask - bid, 'demo_api_candle_close', tf)).rowcount
    db.commit()
    return n


def load_cost_table(db, as_of, overrides=None):
    """Latest snapshot <= as_of per symbol -> {symbol: {field: {value, source, collected_at}}}.
    Fields absent => caller keeps cost_estimated. swap is a constant snapshot (swap_snapshot_constant)."""
    out = {}
    for s in SYMBOLS:
        row = db.execute('SELECT collected_at_utc, fields_json FROM symbol_spec_snapshot WHERE symbol=? AND collected_at_utc<=? '
                         'ORDER BY collected_at_utc DESC LIMIT 1', (s, as_of)).fetchone()
        if not row:
            continue
        at, spec = row[0], json.loads(row[1])
        c, src = commission_from(spec, overrides, s)
        t = {'swap_long': {'value': spec.get('swap_long'), 'source': 'demo_api', 'collected_at': at, 'label': 'swap_snapshot_constant,units_unverified'},
             'swap_short': {'value': spec.get('swap_short'), 'source': 'demo_api', 'collected_at': at, 'label': 'swap_snapshot_constant,units_unverified'},
             'contract_size': {'value': spec.get('contract_size'), 'source': 'demo_api', 'collected_at': at},
             'slippage': {'value': None, 'source': 'assumed', 'collected_at': None}}
        if c is not None:
            t['commission_usd_per_lot_per_side'] = {'value': c, 'source': src, 'collected_at': at}
        out[s] = t
    return out


def cmd_spec(api, db):
    now = int(time.time())
    errors = []
    for s in SYMBOLS:
        try:
            store_spec(db, s, redact_spec(api.condition(s)), now)
        except Exception as e:  # status only, never payload
            errors.append(f'{s}:{type(e).__name__}')
    return len(SYMBOLS) - len(errors), errors


def cmd_spreads(api, db, hours=2):
    end = int(time.time()) // 60 * 60
    start = end - hours * 3600
    rows, errors = 0, []
    for s in SYMBOLS:
        try:
            rows += store_spreads(db, s, api.candles(s, 'M1', start, end))
        except Exception as e:
            errors.append(f'{s}:{type(e).__name__}')
    return rows, errors


def cmd_audit(api, db, out):
    """A0: which fields are readable. Writes field presence + non-secret spec values only."""
    lines = ['# FX1 A0 cost-field audit', f'collected {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} source=demo_api (read-only)', '',
             '| symbol | missing fields | commission | swap_long | swap_short | contract | step |', '|---|---|---|---|---|---|---|']
    ov = load_overrides()
    for s in SYMBOLS:
        try:
            spec = redact_spec(api.condition(s))
        except Exception as e:
            lines.append(f'| {s} | ERROR {type(e).__name__} | | | | | |')
            continue
        store_spec(db, s, spec, int(time.time()))
        c, src = commission_from(spec, ov, s)
        miss = [f for f in SPEC_FIELDS if spec.get(f) in (None, [], {})]
        lines.append(f"| {s} | {','.join(miss) or '-'} | {c} ({src}) | {spec.get('swap_long')} | {spec.get('swap_short')} | {spec.get('contract_size')} | {spec.get('volume_step')} |")
    lines += ['', 'commission_settings raw shape (keys only):']
    try:
        cs = redact_spec(api.condition('EURUSD')).get('commission_settings')
        lines.append(f'`{sorted(cs) if isinstance(cs, dict) else cs}`')
    except Exception as e:
        lines.append(f'ERROR {type(e).__name__}')
    Path(out).write_text('\n'.join(lines) + '\n')


def cmd_a1(out, cutoff=1768694400, db_path=None):
    """A1: spread history from public bid/ask candles (spread at candle close), pre-cutoff only."""
    src = sqlite3.connect(f'file:{db_path or data_dir() / "exness-public.sqlite"}?mode=ro', uri=True)
    lines = ['# FX1 A1 spread distribution (derived_from_candles, ask_close-bid_close, M15, bps of mid)',
             '| symbol | n | median | p75 | p95 | asia(0-7 UTC) med | london(7-12) med | ny(12-21) med | rollover(21-23) med |', '|---|---|---|---|---|---|---|---|---|']
    for s in SYMBOLS:
        q = ("SELECT b.time,(a.close-b.close)/((a.close+b.close)/2)*10000 FROM candles b JOIN candles a "
             "ON a.symbol=b.symbol AND a.tf=b.tf AND a.time=b.time AND a.price_type='ask' "
             "WHERE b.symbol=? AND b.tf='M15' AND b.price_type='bid' AND b.time<?")
        v, by = [], {'a': [], 'l': [], 'n': [], 'r': []}
        for t, sp in src.execute(q, (s, cutoff)):
            if sp is None or sp < 0:
                continue
            v.append(sp)
            h = t // 3600 % 24
            by['a' if h < 7 else 'l' if h < 12 else 'n' if h < 21 else 'r' if h < 23 else 'a'].append(sp)
        if not v:
            lines.append(f'| {s} | 0 | | | | | | | |')
            continue
        pct = lambda x, p: sorted(x)[min(len(x) - 1, int(len(x) * p))] if x else float('nan')  # noqa: E731
        lines.append(f"| {s} | {len(v)} | {pct(v,.5):.2f} | {pct(v,.75):.2f} | {pct(v,.95):.2f} | " +
                     ' | '.join(f"{pct(by[k],.5):.2f}" for k in 'alnr') + ' |')
    Path(out).write_text('\n'.join(lines) + '\n')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=('audit', 'spec', 'spreads', 'a1'))
    ap.add_argument('--env-file')
    ap.add_argument('--hours', type=int, default=2)
    a = ap.parse_args()
    art = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.'))
    if a.cmd == 'a1':
        return cmd_a1(art / 'a1-spread-distribution.md')
    if a.env_file:
        load_env_file(a.env_file)
    db, t0 = connect(), int(time.time())
    api = client()
    if a.cmd == 'audit':
        cmd_audit(api, db, art / 'cost-field-audit.md')
        rows, errors = len(SYMBOLS), []
    else:
        rows, errors = cmd_spec(api, db) if a.cmd == 'spec' else cmd_spreads(api, db, a.hours)
    db.execute('INSERT INTO collector_run VALUES(?,?,?,?,?)', (f'{a.cmd}-{t0}', t0, int(time.time()), rows, ','.join(errors)))
    db.commit()
    print(a.cmd, 'rows', rows, 'errors', errors)


if __name__ == '__main__':
    sys.exit(main())
