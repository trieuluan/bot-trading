"""PLG1 rsi2_mean_reversion D1 research backtest. Local, exploratory, holdout NEVER read.

Usage: plg1_rsi2_backtest.py prelock|run  (artifacts -> $HIVEKANBAN_ARTIFACTS_DIR)
prelock writes hypothesis + every trial config + hash BEFORE any result exists.
run refuses to start without it and uses exactly those trials.
"""
import json, os, sqlite3, sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app import research_validation as rv
from app.market import Candle
from app.strategies import config_hash, rsi2_mean_reversion as plugin

DAY = 86400
ART = Path(os.environ['HIVEKANBAN_ARTIFACTS_DIR'])
DATA = Path(os.environ.get('RESEARCH_DATA_DIR', '/Users/louis/Development/bot-trading-data/research'))
HOLDOUT_START = 1780272000  # 2026-06-01 UTC; every candle >= this is never loaded.
RISK = 0.005  # fraction of equity per trade (portfolio sim)
MEXC = ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'AVAX', 'LINK', 'NEAR', 'SUI']
FX = ['EURUSD', 'GBPUSD', 'USDJPY', 'USDCHF', 'USDCAD', 'AUDUSD', 'NZDUSD']
BASE = {k: v for k, v in plugin.config_schema.items() if k not in ('version', 'strategy')}
TRIALS = {'rsi2_low10_primary': {'rsi_low': 10}, 'rsi2_low5': {'rsi_low': 5}, 'rsi2_low15': {'rsi_low': 15}}
HYPOTHESIS = ("After an excessive short-term drop inside a long-term uptrend (RSI(2)<rsi_low, close>SMA200; mirror short) "
              "price reverts within days. Exit: close crosses SMA5 or 5 bars; SL 2xATR14. D1. Futures + FX majors. "
              "Different family from the 3 trend-following plugins.")

def cfg(over):
    return {'version': 1, 'strategy': plugin.id, **BASE, **over}

def prelock():
    p = ART / 'plg1-trial-prelock.json'
    if p.exists():
        sys.exit('prelock already exists; refusing to overwrite')
    body = {'hypothesis': HYPOTHESIS, 'primary': 'rsi2_low10_primary', 'holdout_start': HOLDOUT_START,
            'trials': {k: cfg(v) for k, v in TRIALS.items()}}
    body['config_hashes'] = {k: config_hash(v) for k, v in body['trials'].items()}
    body['locked_hash'] = rv._sha(body)
    p.write_text(json.dumps(body, indent=2, sort_keys=True) + '\n')
    print('locked', body['locked_hash'])

# ---------------------------------------------------------------- data
def load_mexc():
    db = sqlite3.connect(f'file:{DATA}/mexc-public.sqlite?mode=ro', uri=True)
    out, fund = {}, {}
    for s in MEXC:
        rows = db.execute("select time,open,high,low,close,volume from candles where symbol=? and interval='Day1' and time<? order by time", (f'{s}_USDT', HOLDOUT_START)).fetchall()
        out[s] = [Candle(*r) for r in rows]
        fund[s] = db.execute('select settle_time_ms/1000,funding_rate from funding where symbol=? and settle_time_ms<? order by 1', (f'{s}_USDT', HOLDOUT_START * 1000)).fetchall()
    return out, fund

def load_fx():
    db = sqlite3.connect(f'file:{DATA}/exness-public.sqlite?mode=ro', uri=True)
    out, spread = {}, {}
    for s in FX:
        q = lambda pt: {r[0]: r[1:] for r in db.execute("select time,open,high,low,close from candles where symbol=? and tf='H4' and price_type=? and time<? order by time", (s, pt, HOLDOUT_START))}
        bid, ask = q('bid'), q('ask')
        days = defaultdict(list)
        for t in sorted(bid):
            days[t - t % DAY].append(t)
        cs, sp = [], {}
        for d, ts in sorted(days.items()):
            if len(ts) < 4:  # Sunday stub / partial day
                continue
            o, c = bid[ts[0]][0], bid[ts[-1]][3]
            cs.append(Candle(d, o, max(bid[t][1] for t in ts), min(bid[t][2] for t in ts), c, 1))
            sp[d] = max(ask[ts[-1]][3] - c, 0.0) if ts[-1] in ask else None
        out[s], spread[s] = cs, sp
    return out, spread

# ---------------------------------------------------------------- simulator
def ctx(c, t, **kw):
    return {'as_of': t + DAY, 'interval': DAY, 'config': c, 'size': 1, **kw}

def simulate(candles, c, market, aux):
    """Signal on closed bar i -> fill next open. Exit signal on closed bar -> next open. SL intrabar (gap-aware).
    Costs in price units per 1 unit. Returns trades with daily mark-to-market R path (costs at exit)."""
    trades, i, n, W = [], 0, len(candles), 260
    while i < n - 1:
        win = candles[max(0, i + 1 - W):i + 1]
        d = plugin.evaluate(win, ctx(c, candles[i].time, position='flat'))
        if d['state'] != 'ready':
            i += 1
            continue
        side = 1 if d['side'] == 'long' else -1
        sl, dist = d['SL'], abs(d['entry'] - d['SL'])
        e = i + 1
        entry = candles[e].open
        if (entry - sl) * side <= 0:  # gapped through stop at open
            i += 1
            continue
        path, j, exit_px, why = [], e, None, None
        while j < n:
            b = candles[j]
            if (b.low <= sl and side == 1) or (b.high >= sl and side == -1):
                exit_px, why = (min(b.open, sl) if side == 1 else max(b.open, sl)), 'sl'
                path.append(((exit_px - entry) * side) / dist)
                break
            path.append(((b.close - entry) * side) / dist)
            if j + 1 < n:
                x = plugin.evaluate(candles[max(0, j + 1 - W):j + 1], ctx(c, b.time, position='long' if side == 1 else 'short', bars_held=j - e + 1))
                if x.get('exit_signal'):
                    exit_px, why = candles[j + 1].open, 'signal'
                    path[-1] = ((exit_px - entry) * side) / dist  # exit at next open; mark replaces this close
                    j += 1  # exit executes on bar j+1 open; no extra day of exposure
                    path.append(0.0)
                    break
            j += 1
        if exit_px is None:  # data ended: censored, drop
            break
        cost = market(entry, exit_px, side, candles[i].time, candles[min(j, n - 1)].time, aux)
        trades.append({'side': side, 'signal': candles[i].time + DAY, 'entry_t': candles[e].time, 'exit_t': candles[min(j, n - 1)].time + (DAY if why == 'sl' else 0),
                       'entry': entry, 'exit': exit_px, 'dist': dist, 'path': path, 'why': why, **cost})
        i = max(j, i + 1)
    return trades

def mexc_cost(entry, exit_, side, t_in, t_out, aux):
    fee, slip = 0.0004 * (entry + exit_), 0.0003 * (entry + exit_)  # ASSUMED taker + slippage per side
    rows = [r for t, r in aux['fund'] if t_in + DAY < t <= t_out + DAY]
    est = t_in < aux['fund0']
    return {'fee': fee, 'spread': 0.0, 'slip': slip, 'funding': side * sum(rows) * entry, 'funding_estimated': est}

def fx_cost(entry, exit_, side, t_in, t_out, aux):
    sp = aux['spread'].get(t_in)
    sp = aux['median'] if sp is None else sp
    return {'fee': 0.0, 'spread': sp, 'slip': 0.5 * sp * 2, 'funding': 0.0, 'funding_estimated': True}  # swap unknown; slip ASSUMED 0.5 spread/side

def run_trial(c, mx, fund, fxd, fsp):
    out = []
    for s, cs in mx.items():
        f = fund[s]
        aux = {'fund': f, 'fund0': f[0][0] if f else 1 << 62}
        out += [{**t, 'symbol': s, 'mkt': 'mexc'} for t in simulate(cs, c, mexc_cost, aux)]
    for s, cs in fxd.items():
        vals = sorted(v for v in fsp[s].values() if v)
        aux = {'spread': fsp[s], 'median': vals[len(vals) // 2]}
        out += [{**t, 'symbol': s, 'mkt': 'exness'} for t in simulate(cs, c, fx_cost, aux)]
    for t in out:
        t['cost'] = t['fee'] + t['spread'] + t['slip'] + t['funding']
        t['r'] = ((t['exit'] - t['entry']) * t['side'] - t['cost']) / t['dist']
    return sorted(out, key=lambda t: t['signal'])

def daily_R(trades, lo, hi):
    """Portfolio daily dR from MTM paths; costs booked on exit day."""
    d = defaultdict(float)
    for t in trades:
        prev = 0.0
        for k, m in enumerate(t['path']):
            day = t['entry_t'] + k * DAY
            if k == len(t['path']) - 1:
                m = t['r'] if t['why'] == 'sl' else t['r']
            d[day] += m - prev
            prev = m
    return [d.get(x, 0.0) for x in range(lo, hi, DAY)]

def run():
    pre = json.loads((ART / 'plg1-trial-prelock.json').read_text())
    body = {k: v for k, v in pre.items() if k != 'locked_hash'}
    assert rv._sha(body) == pre['locked_hash'], 'prelock tampered'
    mx, fund = load_mexc()
    fxd, fsp = load_fx()
    dev_end = max(c[-1].time for c in list(mx.values()) + list(fxd.values())) + DAY
    origin = min(c[0].time for c in list(mx.values()) + list(fxd.values()))
    train, test = 365 * DAY, 90 * DAY
    res, log, series = {}, rv.TrialLog(), {}
    for name, c in pre['trials'].items():
        tr = run_trial(c, mx, fund, fxd, fsp)
        ev = [rv.Event(t['signal'], max(t['exit_t'], t['signal'])) for t in tr]
        folds = rv.expanding_purged_folds(ev, train_span=train, test_span=test, embargo=6 * DAY, origin=origin)
        assert not rv.fold_leakage(folds, ev, embargo=6 * DAY)
        oos_idx = sorted({i for f in folds for i in f.test})
        oos = [tr[i] for i in oos_idx]
        lo = origin + train
        rets = [RISK * x for x in daily_R(oos, lo - lo % DAY, dev_end)]
        series[name] = rets
        log.add(rv.Trial(name, pre['config_hashes'][name], oos_returns=tuple(rets), periods_per_year=365, notes=f'oos_trades={len(oos)}'))
        res[name] = {'all': tr, 'oos': oos, 'folds': len(folds)}
    locked = log.lock()
    prim = pre['primary']
    dsr = rv.deflated_sharpe(log, selected_id=prim)
    blocks = 8
    n = len(series[prim])
    mat = [[sum(s[b * n // blocks:(b + 1) * n // blocks]) for b in range(blocks)] for s in series.values()]
    pbo = rv.pbo_cscv(mat)
    o = res[prim]['oos']
    decs = [rv.Decision(plugin.id, plugin.version, t['symbol'], t['side'], t['signal'], t['signal'], max(t['exit_t'], t['signal']),
                        is_btc_beta=(True if t['mkt'] == 'mexc' else False), costs_complete=True, r_multiple=t['r']) for t in o]
    clusters = rv.cluster_decisions(decs)
    mr = rv.mean_r(clusters)
    eq, v = [1.0], 1.0
    for x in series[prim]:
        v *= 1 + x
        eq.append(v)
    mdd = rv.max_drawdown_pct(eq)
    ct = [rv.CostedTrade(t['mkt'], (t['exit'] - t['entry']) * t['side'], t['dist'], fee=t['fee'], spread=t['spread'], slippage=t['slip'],
                         funding_swap=t['funding'], provenance=True) for t in o]
    stress = rv.stress_slippage(ct)
    by = defaultdict(list)
    for t in o:
        by[t['mkt']].append(t['r'])
    out = {'prelock_hash': pre['locked_hash'], 'trial_log_hash': locked, 'n_trials': len(log), 'dsr': dsr, 'pbo': pbo,
           'independent_events': {'count': mr['n']}, 'mean_r_cluster': mr, 'max_dd_pct_walk_forward': mdd,
           'stress': stress, 'folds': res[prim]['folds'], 'oos_trades': len(o), 'all_trades': len(res[prim]['all']),
           'oos_mean_r_by_market': {k: {'n': len(v), 'mean_r': mean(v)} for k, v in by.items()},
           'win_rate': sum(t['r'] > 0 for t in o) / max(len(o), 1),
           'cost_estimated': True, 'funding_estimated': any(t['funding_estimated'] for t in o),
           'funding_estimated_share': sum(t['funding_estimated'] for t in o) / max(len(o), 1),
           'trials_mean_r_oos': {k: mean([t['r'] for t in v['oos']]) if v['oos'] else None for k, v in res.items()},
           'oos_start': origin + train, 'dev_end': dev_end}
    (ART / 'plg1-results.json').write_text(json.dumps(out, indent=2, sort_keys=True, default=str) + '\n')
    log.save(ART / 'plg1-trial-log.json')
    print(json.dumps(out, indent=2, sort_keys=True, default=str))

if __name__ == '__main__':
    {'prelock': prelock, 'run': run}[sys.argv[1]]()
