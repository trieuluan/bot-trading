#!/usr/bin/env python3
"""PORT1 runner: lock-a -> snapshot (reads SQL) -> run (reads snapshot only) -> report.

Exploratory / paper_only. Development window only (time < CUTOFF). No orders, no Live, no LLM.
"""
import argparse
import gzip
import hashlib
import json
import os
import resource
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
try:
    import sqlalchemy  # noqa: F401
except ImportError:  # ponytail: admission imports `text` only for its DB lock; unused offline
    _stub = type(sys)('sqlalchemy')
    _stub.text = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('DB unavailable offline'))
    sys.modules['sqlalchemy'] = _stub
from app import research_candles  # noqa: E402
from app.market import Candle
from app.exness_sessions import _closed_bucket  # noqa: E402
from app.portfolio_metrics import (  # noqa: E402
    evaluate_harness_gates,
    evaluate_research_gates,
    paired_comparison,
    portfolio_metrics,
    selection_statistics,
)
from app.portfolio_research import (  # noqa: E402
    RISK,
    TRADERS,
    TRIAL_CONFIGS,
    BetaView,
    decisions,
    plugin_pnl,
    run_portfolio,
    trial_spec,
)
from app.portfolio_simulator import Bar, Carry, _validate_bar  # noqa: E402
from app.research_validation import Trial, TrialLog  # noqa: E402
from app.strategies import discover  # noqa: E402

CUTOFF = 1768694400  # 2026-01-18T00:00:00Z; consumed holdout (>= CUTOFF) never read
H4, D1 = 14400, 86400
ART = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.'))
CODE_FILES = ['scripts/portfolio_run.py'] + [f'backend/app/{n}.py' for n in (
    'portfolio_simulator', 'portfolio_research', 'portfolio_metrics', 'portfolio_research_metrics',
    'risk_admission', 'research_validation', 'research_candles', 'market', 'strategy')] + [
    f'backend/app/strategies/{n}.py' for n in ('__init__', 'blocks', 'donchian_ts_momentum', 'ema_pullback',
                                               'bb_squeeze_breakout', 'rsi2_mean_reversion')]
MEXC_SYMBOLS = ('AVAX', 'BNB', 'BTC', 'DOGE', 'ETH', 'LINK', 'NEAR', 'SOL', 'SUI', 'XRP')
EXNESS_SYMBOLS = ('AUDUSD', 'EURGBP', 'EURJPY', 'EURUSD', 'GBPJPY', 'GBPUSD', 'NZDUSD', 'USDCAD', 'USDCHF', 'USDJPY', 'XAUUSD')
MEXC_STEP = {'BTC': .0001, 'ETH': .001, 'BNB': .01, 'SOL': .01, 'AVAX': .1, 'LINK': .1, 'NEAR': 1, 'XRP': 1, 'DOGE': 10, 'SUI': 1}
FX_QUOTE = {'AUDUSD': None, 'EURUSD': None, 'GBPUSD': None, 'NZDUSD': None, 'XAUUSD': None,
            'USDJPY': ('USDJPY', 1), 'EURJPY': ('USDJPY', 1), 'GBPJPY': ('USDJPY', 1),
            'USDCAD': ('USDCAD', 1), 'USDCHF': ('USDCHF', 1), 'EURGBP': ('GBPUSD', 0)}  # (rate pair, invert)
# All numbers are ESTIMATES (verified=False). fee_rate is ONE-WAY, charged at entry and again at exit.
COSTS = {
    'mexc': {'fee_one_way': .0008, 'fee_round_trip': .0016, 'fee_source': 'repo migration 0021 (MEXC API taker 8 bps one-way); not verified against a live account',
             'spread_total': .0001, 'spread_source': 'estimate, store has no bid/ask (mid +-0.5 bp)',
             'slippage_one_way': .0002, 'slippage_source': 'estimate 2 bps one-way (README convention)',
             'funding': 'store funding table from 2025-06-16 (signed, long pays positive rate, applied at settle on close price); none before => cost_estimated',
             'funding_stress_uncovered': 'stress only: 1 bp per 8h charged to every position before funding coverage',
             'margin_rate': .1, 'contract_size': 1, 'steps': MEXC_STEP, 'specs_source': 'estimate (coin units, 10x leverage), not exchange specs',
             'cost_estimated': True},
    'exness': {'fee_one_way': 0.0, 'fee_round_trip': 0.0, 'fee_source': 'commission unverified, set 0 (README); blocker for full-cost result',
               'spread': 'real H4 bid/ask from store (H4 open/high/low/close each side)',
               'slippage_one_way': .0002, 'slippage_source': 'estimate 2 bps one-way (README convention)',
               'swap': 'UNAVAILABLE (no source) => 0 in base; stress adds 1 bp/day on notional to all positions at 00:00 UTC (assumption)',
               'margin_rate': {'fx': 1 / 30, 'XAUUSD': 1 / 20}, 'contract_size': {'fx': 100000, 'XAUUSD': 100},
               'step': .01, 'min_size': .01, 'max_size': 100, 'conversion': 'quote->USD from H4 mid open of USDJPY/USDCAD/USDCHF/GBPUSD (known at bar open)',
               'specs_source': 'estimate, not broker specs', 'cost_estimated': True}}
GATES = {'clusters_cost_complete': 100, 'weeks': 52, 'net_base_and_2x': '>0', 'maxdd_pct': 20, 'ci_low_regime_minus_equal': '>0 (4w blocks, 10000 samples, seed 2026; 8w sensitivity)',
         'dsr': .90, 'pbo': .20, 'live_eligible': False}
CLUSTER = {'mexc': 'btc_beta', 'exness': 'currency'}  # PORT2: forex cap per currency (rule change vs PORT1)
SESSION_TOLERANCE = 4 * D1  # forex closures up to 4 days are not bridged with prices (history re-timed)
FX_MAX_AGE = H4


def sha(b):
    return hashlib.sha256(b).hexdigest()


def git(*a):
    return subprocess.run(['git', *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def code_state():
    if git('status', '--porcelain', '--', *CODE_FILES):
        raise SystemExit('code files not committed')
    return {'commit': git('rev-parse', 'HEAD'), 'files': {f: sha(git('show', f'HEAD:{f}').encode()) for f in CODE_FILES}}


def lock_a():
    path = ART / 'portfolio2-manifest-A.json'
    manifest = {'label': 'exploratory / paper_only', 'locked_before_data_read': True, 'code': code_state(),
                'trials': [trial_spec(s, d, 'currency') for s, d in TRIAL_CONFIGS], 'n_trials': len(TRIAL_CONFIGS), 'trial_family': 'PORT2-exness-currency-cluster (new 102; PORT1 had its own 102; selection bias NOT corrected)',
                'cluster_rule': "exness: cluster='currency' fixed before any rerun; long EURUSD = long EUR + short USD; max 3 same-direction positions per currency incl. candidate; unknown symbol rejected. mexc: btc_beta unchanged (not rerun here). Risk-rule change vs PORT1.",
                'selectors': ['equal', 'random', 'regime'], 'random_seeds': '0..99',
                'prng': "random.Random(int(sha256('PORT1:{seed}:{week}')), weekly Monday UTC, choice(TRADERS))",
                'regime': 'BTC_USDT D1 (MEXC store, both venues): last closed close > SMA200 of 200 contiguous closed days => donchian+ema else bb+rsi2; missing => no entries',
                'traders': list(TRADERS), 'reported_separately': ['blocks'], 'risk_per_signal': RISK,
                'risk_caps': {'per_trade': .005, 'total': .04, 'beta_limit': 3, 'daily_loss_halt': .05, 'gross_notional': 2.0, 'initial_equity': 10000},
                'universe': {'mexc': [f'{s}_USDT' for s in MEXC_SYMBOLS], 'exness': list(EXNESS_SYMBOLS),
                             'rule': 'every symbol with candles, enters at its first candle (point-in-time)'},
                'timeframe': 'H4 native both venues (MEXC has no M15); D1 from H4 (forex: UTC days with >=3 H4 bars)',
                'accounts': 'one independent account per venue', 'cutoff_utc': '2026-01-18T00:00:00Z', 'cutoff': CUTOFF,
                'costs': COSTS, 'gates': GATES, 'stress': 'equal and regime re-run at slippage 2x and 3x (+ funding/swap stress assumptions)',
                'sim_options': {'cluster': CLUSTER['exness'], 'venues_run': ['exness'], 'halt_on_missing_mark': False, 'forex_session_tolerance_s': SESSION_TOLERANCE, 'forex_max_age_s': FX_MAX_AGE},
                'bootstrap': {'blocks': [4, 8], 'samples': 10000, 'seed': 2026}}
    path.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    print(path, sha(path.read_bytes()))


def snapshot():
    a = ART / 'portfolio2-manifest-A.json'
    if not a.exists() or json.loads(a.read_text())['code'] != code_state():
        raise SystemExit('manifest A missing or code changed since lock')
    base = research_candles.data_dir()
    digest, counts = hashlib.sha256(), {}
    out = ART / 'portfolio2-snapshot.jsonl.gz'
    with gzip.GzipFile(out, 'wb', mtime=0) as gz:
        def emit(row):
            line = (json.dumps(row, separators=(',', ':')) + '\n').encode()
            digest.update(line)
            gz.write(line)
            counts[row[0]] = counts.get(row[0], 0) + 1
        with sqlite3.connect(f'file:{base / "mexc-public.sqlite"}?mode=ro', uri=True) as db:
            for r in db.execute('SELECT symbol,interval,time,open,high,low,close FROM candles WHERE time<? ORDER BY symbol,interval,time', (CUTOFF,)):
                emit(['mc', *r])
            for r in db.execute('SELECT symbol,settle_time_ms,funding_rate FROM funding WHERE settle_time_ms<? ORDER BY symbol,settle_time_ms', (CUTOFF * 1000,)):
                emit(['mf', *r])
        with sqlite3.connect(f'file:{base / "exness-public.sqlite"}?mode=ro', uri=True) as db:
            for r in db.execute("SELECT symbol,price_type,time,open,high,low,close FROM candles WHERE tf='H4' AND time<? ORDER BY symbol,price_type,time", (CUTOFF,)):
                emit(['ec', *r])
    b = {'manifest_A_sha256': sha(a.read_bytes()), 'snapshot_file': out.name, 'snapshot_stream_sha256': digest.hexdigest(),
         'rows': counts, 'cutoff': CUTOFF, 'sources': ['mexc-public.sqlite', 'exness-public.sqlite'],
         'selection': 'MEXC candles Hour4/Day1 + funding, Exness H4 bid/ask, all time < cutoff, read-only SQL'}
    (ART / 'portfolio2-manifest-B.json').write_text(json.dumps(b, indent=1, sort_keys=True))
    print(b)


def load_snapshot(verify=True):
    b = json.loads((ART / 'portfolio2-manifest-B.json').read_text())
    rows, digest = [], hashlib.sha256()
    with gzip.open(ART / b['snapshot_file'], 'rb') as f:
        for line in f:
            digest.update(line)
            rows.append(json.loads(line))
    if verify and digest.hexdigest() != b['snapshot_stream_sha256']:
        raise SystemExit('snapshot hash mismatch')
    return rows, b


def build_mexc(rows):
    spec = COSTS['mexc']
    raw, d1, funding = {}, [], {}
    for r in rows:
        if r[0] == 'mc' and r[2] == 'Hour4':
            raw.setdefault(r[1], []).append(r[3:])
        elif r[0] == 'mc' and r[1] == 'BTC_USDT' and r[2] == 'Day1':
            d1.append(Candle(r[3], *r[4:], 0.0))
        elif r[0] == 'mf':
            funding.setdefault(r[1], []).append((r[2] // 1000, r[3]))
    bars, dropped, carry, close_px, listing = [], 0, [], {}, {}
    half = spec['spread_total'] / 2
    for sym, items in raw.items():
        listing[sym] = items[0][0]
        for t, o, h, low, c in items:
            ohlc = (o, h, low, c)
            try:
                bar = Bar(t, sym, tuple(v * (1 - half) for v in ohlc), tuple(v * (1 + half) for v in ohlc), 1, spec['contract_size'],
                          spec['steps'][sym.split('_')[0]], spec['steps'][sym.split('_')[0]], 1e12, spec['fee_one_way'],
                          spec['slippage_one_way'], spec['margin_rate'], 'futures')
                _validate_bar(bar)
            except (ValueError, TypeError):
                dropped += 1
                continue
            bars.append(bar)
            close_px[(sym, t + H4)] = c
    first_funding = {}
    for sym, items in funding.items():
        first_funding[sym] = items[0][0]
        for t, rate in items:
            px = close_px.get((sym, t))
            if px is not None:
                carry.append(Carry(t, sym, -rate * px, per_side=True))
    stress = []  # assumed funding before coverage (stress only)
    for sym, start in listing.items():
        end = first_funding.get(sym, CUTOFF)
        for t in range((start // 28800 + 1) * 28800, end, 28800):
            px = close_px.get((sym, t))
            if px is not None:
                stress.append(Carry(t, sym, -.0001 * px))
    bars.sort(key=lambda b: (b.timestamp, b.symbol))
    carry.sort(key=lambda c: (c.timestamp, c.symbol))
    stress.sort(key=lambda c: (c.timestamp, c.symbol))
    return {'bars': bars, 'carry': carry, 'stress_carry': carry + stress, 'dropped': dropped, 'listing': listing,
            'complete_from': first_funding, 'regime': d1, 'beta': {s: [(t + H4, p) for (ss, t), p in sorted(close_px.items()) if ss == s] for s in listing}}


def build_exness(rows):
    spec = COSTS['exness']
    side = {'bid': {}, 'ask': {}}
    for r in rows:
        if r[0] == 'ec':
            side[r[2]].setdefault(r[1], {})[r[3]] = tuple(r[4:])
    mid = {s: {t: (v[0] + side['ask'][s][t][0]) / 2 for t, v in side['bid'][s].items() if t in side['ask'].get(s, {})} for s in side['bid']}
    bars, dropped, listing = [], 0, {}
    missing_quote_ts, missing_both_ts, missing_one_side_ts, missing_conv_ts = {}, {}, {}, {}
    for sym in sorted(side['bid'].keys() | side['ask'].keys()):
        times = side['bid'].get(sym, {}).keys() | side['ask'].get(sym, {}).keys()
        missing_quote_ts[sym], missing_both_ts[sym], missing_one_side_ts[sym], missing_conv_ts[sym] = set(), set(), set(), set()
        if any(t % H4 for t in times):
            raise ValueError(f'unaligned H4 quote: {sym}')
        for t in range(min(times), max(times) + H4, H4):
            if _closed_bucket(t, H4, sym):
                continue
            bid = side['bid'].get(sym, {}).get(t)
            ask = side['ask'].get(sym, {}).get(t)
            if bid is None or ask is None:
                missing_quote_ts[sym].add(t)
                (missing_both_ts if bid is None and ask is None else missing_one_side_ts)[sym].add(t)
                dropped += 1
                continue
            conv = 1.0
            pair = FX_QUOTE[sym]
            if pair:
                rate = mid.get(pair[0], {}).get(t)
                if rate is None or not 0 < rate < float('inf'):
                    missing_conv_ts[sym].add(t)
                    dropped += 1
                    continue
                conv = 1 / rate if pair[1] else rate
            gold = sym == 'XAUUSD'
            try:
                bar = Bar(t, sym, side['bid'][sym][t], ask, conv, spec['contract_size']['XAUUSD' if gold else 'fx'], spec['step'], spec['min_size'],
                          spec['max_size'], spec['fee_one_way'], spec['slippage_one_way'], spec['margin_rate']['XAUUSD' if gold else 'fx'], 'forex')
                _validate_bar(bar)
            except (ValueError, TypeError):
                missing_quote_ts[sym].add(t)
                dropped += 1
                continue
            bars.append(bar)
            listing.setdefault(sym, t)
    bars.sort(key=lambda b: (b.timestamp, b.symbol))
    swap = []  # stress only: 1 bp/day of notional (per unit price) at 00:00 UTC
    last = {}
    for b in bars:
        last[b.symbol] = b
        if b.timestamp % D1 == 0:
            swap.append(Carry(b.timestamp, b.symbol, -.0001 * (b.bid[0] + b.ask[0]) / 2 * b.contract_size * b.conversion / b.contract_size))
    return {'bars': bars, 'carry': [], 'stress_carry': swap, 'dropped': dropped,
            'missing_quote_ts': missing_quote_ts, 'missing_both_ts': missing_both_ts,
            'missing_one_side_ts': missing_one_side_ts, 'missing_conv_ts': missing_conv_ts,
            'listing': listing, 'complete_from': {}, 'regime': None, 'beta': None}


def rss_mb():
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / 1e6 if sys.platform == 'darwin' else r / 1e3


def slim(res):
    keys = ('weekly', 'monthly', 'coverage', 'max_risk_over_equity', 'ledger_residual', 'fees', 'halted')
    out = {k: res[k] for k in keys}
    out.update(n_trades=len(res['trades']), n_rejected=len(res['rejected']), open_positions=len(res['positions']),
               final_equity=res['equity'], rejections_by_plugin=res['rejections_by_plugin'])
    m = portfolio_metrics(res)
    out.update(net_return=m['net_return']['base'], max_drawdown_pct=m['max_drawdown_pct'])
    return out


def digest_result(res):
    return sha(json.dumps([res['curve'], res['trades']], sort_keys=True, default=str).encode())


def run_venue(name, data, regime):
    fx = name == 'exness'
    kw = dict(bar_seconds=H4, listing_start=data['listing'], grid='events' if fx else 'full', halt_on_missing_mark=False,
              session_tolerance=SESSION_TOLERANCE if fx else 0, regime_daily=regime, max_age=FX_MAX_AGE if fx else 0, cluster=CLUSTER[name], scheduled_forex=fx)
    bars, carry, cache = data['bars'], data['carry'], {}
    path = ART / f'portfolio2-results-{name}.json'
    prior = json.loads(path.read_text()) if path.exists() else {}
    # ponytail: Exness cache is disabled until cached trials preserve quote coverage evidence.
    done = prior.get('trials', {}) if not fx and prior.get('b') == sha((ART / 'portfolio2-manifest-B.json').read_bytes()) else {}
    t0, special, results = time.time(), {}, dict(done)

    def go(selector, seed, bs=bars, cr=carry, cc=cache, **extra):
        view = BetaView(data['beta']) if data['beta'] else None
        return run_portfolio(bs, cr, selector, seed, view, plugin_cache=cc, **{**kw, **extra})
    for selector, seed in TRIAL_CONFIGS:
        tid, _ = trial_spec(selector, seed, CLUSTER[name])
        if tid in results:
            continue
        try:
            res = go(selector, seed)
            results[tid] = {'status': 'ok', **slim(res)}
            if fx:
                quote = data['missing_quote_ts']
                conv = data['missing_conv_ts']
                rejected = [(t, symbol) for t, symbol, reason in res['rejected'] if reason == 'missing_next_bar']
                coverage = {
                    'bar_missing_quote': sum(map(len, quote.values())),
                    'bar_missing_both': sum(map(len, data['missing_both_ts'].values())),
                    'bar_missing_conversion': sum(map(len, conv.values())),
                    'candidate_missing_entry_quote': sum(t in quote.get(symbol, ()) for t, symbol in rejected),
                    'candidate_missing_conversion': sum(t in conv.get(symbol, ()) for t, symbol in rejected),
                }
                results[tid]['quote_coverage'] = coverage
                if data['dropped']:
                    results[tid]['status'] = 'failed'
                    results[tid]['error'] = 'unverified quote coverage'
            if selector != 'random' and results[tid]['status'] == 'ok':
                m = {'result': res}
                special[tid] = m
                special[tid]['decisions'] = decisions(res, H4, data['complete_from'])
                special[tid]['stress'] = {str(k): go(selector, seed, bs=[Bar(**{**b.__dict__, 'slippage': b.slippage * k}) for b in bars],
                                                    cr=data['stress_carry']) for k in (2, 3)}
        except Exception as exc:  # recorded as failed trial, never dropped
            results[tid] = {'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'}
        if len(results) % 10 == 0:
            path.write_text(json.dumps({'b': sha((ART / 'portfolio2-manifest-B.json').read_bytes()), 'trials': results}))
        print(name, len(results), f'{time.time() - t0:.0f}s rss={rss_mb():.0f}MB', flush=True)
    path.write_text(json.dumps({'b': sha((ART / 'portfolio2-manifest-B.json').read_bytes()), 'trials': results}))
    return results, special, go, kw


def run_all():
    a = json.loads((ART / 'portfolio2-manifest-A.json').read_text())
    if a['code'] != code_state():
        raise SystemExit('code changed since manifest A: re-lock A and B')
    rows, b = load_snapshot()
    if b['manifest_A_sha256'] != sha((ART / 'portfolio2-manifest-A.json').read_bytes()):
        raise SystemExit('manifest B does not reference current A')
    t0 = time.time()
    regime = build_mexc(rows)['regime']
    out = {'ledger': {}, 'venues': {}}
    for name, build in (('exness', build_exness),):  # PORT2: MEXC not rerun (regime D1 still from MEXC store)
        data = build(rows)
        results, special, go, kw = run_venue(name, data, regime)
        repro = {k: digest_result(go(*k)) == digest_result(go(*k, cc={})) for k in (('equal', 0), ('random', 7))}
        cut = data['bars'][len(data['bars']) * 7 // 10].timestamp
        part = [x for x in data['bars'] if x.timestamp < cut]
        full = go('equal', 0)
        early = go('equal', 0, bs=part, cr=[c for c in data['carry'] if c.timestamp < cut], cc={},
                   regime_daily=[c for c in regime if c.time + D1 <= cut])
        a_full = {r['timestamp']: r['equity'] for r in full['curve']}
        nolook = all(a_full.get(r['timestamp']) == r['equity'] for r in early['curve'][:-1])
        log = TrialLog()
        for selector, seed in TRIAL_CONFIGS:
            tid, digest = trial_spec(selector, seed, CLUSTER[name])
            r = results[tid]
            if r['status'] != 'ok':
                log.add(Trial(tid, digest, status='failed', notes=r['error']))
                continue
            wk = r['weekly']
            log.add(Trial(tid, digest, oos_returns=tuple(w['return'] for w in wk) if wk and all(w['status'] == 'ok' for w in wk) else (),
                          periods_per_year=52, notes='development only; not independent OOS'))
        log.lock()
        ok = [r for r in results.values() if r['status'] == 'ok']
        eq, rg = special.get('equal:0'), special.get('regime:0')
        stats = selection_statistics(log, [{'id': k, 'status': v['status'], 'result': {'weekly': v.get('weekly', [])}} for k, v in results.items()], 'regime:0')
        entry = {'trial_log_hash': log.locked_hash, 'dropped_invalid_bars': data['dropped'], 'repro': {f'{k[0]}:{k[1]}': v for k, v in repro.items()},
                 'no_lookahead_prefix_check': nolook, 'stats': stats, 'n_ok': len(ok)}
        if eq and rg:
            met = {}
            for tid, s in (('equal:0', eq), ('regime:0', rg)):
                met[tid] = portfolio_metrics(s['result'], s['stress']['2'], s['stress']['3'], decisions=s['decisions'])
                met[tid]['plugin_audit'] = s['result']['plugin_audit']
                met[tid]['rejections_by_plugin'] = s['result']['rejections_by_plugin']
                met[tid]['trades'] = len(s['result']['trades'])
                met[tid]['cluster_total'] = met[tid]['clusters']['total']
            cmp = paired_comparison(rg['result'], eq['result'])
            harness = evaluate_harness_gates(
                reproducible=all(repro.values()), no_lookahead=nolook,
                ledger_balanced=all(abs(r['ledger_residual']) < 1e-6 for r in ok) if len(ok) == len(results) else None,
                admission_within_caps=all(r['max_risk_over_equity'] <= .04 + 1e-9 for r in ok) if len(ok) == len(results) else None,
                output_complete=len(ok) == 102 and all(r['weekly'] for r in ok), plugin_ids=list(discover()))
            research = evaluate_research_gates(met['regime:0'], cmp, stats, integrity=harness['status'] == 'pass')
            entry.update(metrics=met, comparison=cmp, harness_gates=harness, research_gates=research)
        out['venues'][name] = entry
        del data, special
    out['peak_rss_mb'] = rss_mb()
    out['seconds'] = time.time() - t0
    (ART / 'portfolio2-summary.json').write_text(json.dumps(out, indent=1, default=str))
    print('peak RSS MB', out['peak_rss_mb'], 'seconds', out['seconds'])


def pnl_mexc():
    """PORT2 step 1: rerun ONLY equal on MEXC from the PORT1 snapshot (hash-verified); per-plugin PnL."""
    src = Path(os.environ['PORT1_DIR'])
    b = json.loads((src / 'portfolio-manifest-B.json').read_text())
    rows, digest = [], hashlib.sha256()
    with gzip.open(src / b['snapshot_file'], 'rb') as f:
        for line in f:
            digest.update(line)
            rows.append(json.loads(line))
    if digest.hexdigest() != b['snapshot_stream_sha256']:
        raise SystemExit('snapshot hash mismatch')
    data = build_mexc(rows)
    res = run_portfolio(data['bars'], data['carry'], 'equal', 0, BetaView(data['beta']), bar_seconds=H4, listing_start=data['listing'],
                        grid='full', halt_on_missing_mark=False, regime_daily=data['regime'], max_age=0)
    m = portfolio_metrics(res)
    out = {'label': 'exploratory / paper_only', 'snapshot_stream_sha256': b['snapshot_stream_sha256'], 'selector': 'equal',
           'net_return': m['net_return']['base'], 'max_drawdown_pct': m['max_drawdown_pct'], 'trades': len(res['trades']),
           'port1_expected': {'net_return': .2380, 'max_drawdown_pct': 10.72, 'trades': 3088}, **plugin_pnl(res)}
    (ART / 'portfolio2-pnl-mexc.json').write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps({k: out[k] for k in ('net_return', 'max_drawdown_pct', 'trades', 'total_net')}, default=str))
    for n, v in out['plugins'].items():
        print(n, v['trades'], f"net={v['net']:.1f} ({v['net_pct']*100:.2f}%) win={v['win_rate']} dd={v['max_dd_pct']*100:.2f}% ddwin={v['dd_window_pnl']:.1f}")

def pct(values, q):
    v = sorted(values)
    return v[min(len(v) - 1, int(q * (len(v) - 1) + .5))] if v else None


def fmt(x, p=2):
    return 'n/a' if x is None else f'{x * 100:.{p}f}%' if abs(x) < 50 else f'{x:.2f}'


def report():
    a, b = (ART / 'portfolio2-manifest-A.json'), (ART / 'portfolio2-manifest-B.json')
    s = json.loads((ART / 'portfolio2-summary.json').read_text())
    L = ['# PORT1 portfolio report (exploratory / paper_only)', '',
         f'- Manifest A sha256: `{sha(a.read_bytes())}` (code commit `{json.loads(a.read_text())["code"]["commit"]}`)',
         f'- Manifest B sha256: `{sha(b.read_bytes())}`; snapshot stream sha256 `{json.loads(b.read_text())["snapshot_stream_sha256"]}`',
         f'- Peak RSS: {s["peak_rss_mb"]:.0f} MB; wall time: {s["seconds"]:.0f} s; window: time < 2026-01-18T00:00:00Z (old holdout not read)', '',
         'Not a Live decision. No paper registration. No LLM. Net returns are fractions of 10,000 initial equity.', '']
    for name, v in s['venues'].items():
        res = json.loads((ART / f'portfolio2-results-{name}.json').read_text())['trials']
        L += [f'## Venue: {name}', '']
        m = v.get('metrics')
        if not m:
            L += ['Equal/regime trial failed; no metrics.', '']
            continue
        L += ['| series | net return | MaxDD | net 2x slip | net 3x slip | weeks ok | clusters total/countable (cost-complete) | trades |', '|---|---|---|---|---|---|---|---|']
        for tid in ('equal:0', 'regime:0'):
            x = m[tid]
            L.append(f'| {tid} | {fmt(x["net_return"]["base"])} | {x["max_drawdown_pct"].get("value")} | {fmt(x["net_return"]["2x"])} | {fmt(x["net_return"]["3x"])} | {x["full_weeks"]} | {x["clusters"]["total"]}/{x["clusters"]["countable"]} | {x["trades"]} |')
        rnd = [r for k, r in res.items() if k.startswith('random') and r['status'] == 'ok']
        for label, key in (('net return', 'net_return'),):
            vals = [r[key] for r in rnd if r[key] is not None]
            L.append(f'| random (100 seeds) {label} median / p5 / p95 | {fmt(pct(vals, .5))} / {fmt(pct(vals, .05))} / {fmt(pct(vals, .95))} | | | | | | |')
        dd = [r['max_drawdown_pct']['value'] for r in rnd if r['max_drawdown_pct'].get('value') is not None]
        L += [f'| random MaxDD % median / p5 / p95 | {pct(dd, .5)} / {pct(dd, .05)} / {pct(dd, .95)} | | | | | | |', '']
        L += ['Regime minus equal, paired weekly return difference:', '']
        for k, c in v['comparison'].items():
            L.append(f'- {k}-week blocks: status {c["status"]}, mean {c["mean_difference"]}, 95% CI [{c["ci_low"]}, {c["ci_high"]}], {c["samples"]} samples, seed {c["seed"]}')
        st = v['stats']
        L += ['', f'DSR/PBO: status {st["status"]}, N trials {st["n_trials"]} (failed {st["n_failed"]}), Sharpe variance {st.get("sharpe_variance")}, DSR {st["dsr"]}, PBO {st["pbo"]}, PBO blocks {st.get("pbo_blocks")}. {st["assumption"]}', '']
        L += [f'Harness gates: **{v["harness_gates"]["status"]}** {v["harness_gates"]["checks"]}', f'Research gates: **{v["research_gates"]["status"]}** {v["research_gates"]["checks"]}', '',
              f'Repro (rerun equal, random:7 byte-equal): {v["repro"]}; prefix no-look-ahead check: {v["no_lookahead_prefix_check"]}; dropped invalid bars: {v["dropped_invalid_bars"]}; trial log hash `{v["trial_log_hash"]}`', '']
        L += ['Coverage (equal): ' + json.dumps(res['equal:0']['coverage']), 'Rejections regime: ' + json.dumps(m['regime:0']['rejections_by_plugin']), '', 'Weekly / monthly returns (equal | regime):', '', '```']
        for fq in ('weekly', 'monthly'):
            e, r = res['equal:0'][fq], res['regime:0'][fq]
            for x, y in zip(e, r):
                L.append(f'{fq[0]} {x["start"]} {x["status"][:2]} {fmt(x["return"], 3)} | {fmt(y["return"], 3)}')
        L += ['```', '']
    L += ['## Cost table and limitations', '', '```', json.dumps(json.loads(a.read_text())['costs'], indent=1), '```', '',
          '- MEXC fee 8 bps is ONE-WAY (round trip 16 bps, charged at entry and exit); source is a repo migration, not a live account check.',
          '- Funding/swap/spread/slippage/contract specs are estimates; MEXC funding only from 2025-06-16 (trades before it are not cost-complete and not countable); Exness swap and commission unavailable => no cost-complete trades, "full-cost" result is BLOCKED.',
          '- No bid/ask for MEXC (estimated spread). Exness uses real H4 bid/ask; execution inside the bar is not modelled.',
          '- Forex closures up to 4 days are treated as scheduled; stale marks up to one bar (4h) used for equity; BTC beta unknown for forex (counted as beta).',
          '- All data was exposed during earlier research: everything is exploratory; 102 trials do not fix earlier selection bias; random seeds are correlated.',
          '- Weeks before indicators warm up (flat account) count as weeks; they inflate week count. PBO uses 16 blocks over the latest weeks.',
          '- Exness regime uses MEXC BTC D1 (no BTC in Exness store).']
    (ART / 'portfolio2-report.md').write_text('\n'.join(L) + '\n')
    print(ART / 'portfolio2-report.md')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('cmd', choices=['lock-a', 'snapshot', 'run', 'report', 'pnl-mexc'])
    {'lock-a': lock_a, 'snapshot': snapshot, 'run': run_all, 'report': report, 'pnl-mexc': pnl_mexc}[p.parse_args().cmd]()
