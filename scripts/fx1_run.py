"""FX1 runner. lock-a: record code git hash + file hashes + prereg hash in manifest A (before any run).
Step 4 (run) is added in a later commit and must refuse unless manifest A matches HEAD code.
  PYTHONPATH=. python scripts/fx1_run.py lock-a
"""
import gzip
import hashlib
import json
import math
import os
import resource
import sqlite3
import subprocess
import sys
import time
from bisect import bisect_right
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, stdev

ART = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.'))
CODE_FILES = ['backend/app/fx1_research.py', 'scripts/fx1_run.py', 'scripts/fx1_cost_collect.py', 'scripts/fx1_prereg_lock.py',
              'scripts/fx1-prereg.json', 'backend/app/research_validation.py']


def git(*a):
    return subprocess.run(['git', *a], capture_output=True, text=True, check=True).stdout.strip()


def code_state():
    if git('status', '--porcelain', '--', *CODE_FILES):
        raise SystemExit('code files not committed')
    return {'commit': git('rev-parse', 'HEAD'),
            'files': {f: hashlib.sha256(git('show', f'HEAD:{f}').encode()).hexdigest() for f in CODE_FILES}}


def lock_a():
    path = ART / 'fx1-manifest-A.json'
    if path.exists():
        raise SystemExit('manifest A exists; never rewrite')
    prereg = json.loads(Path('scripts/fx1-prereg.json').read_text())
    m = {'label': 'exploratory / paper_only', 'locked_before_any_backtest': True, 'code': code_state(),
         'prereg_trial_log_hash': prereg['trial_log_prelock_hash'], 'trial_set_sha256': prereg['trial_set_sha256'],
         'N': prereg['trial_count']['N'], 'cutoff_epoch': prereg['data']['cutoff_epoch']}
    path.write_text(json.dumps(m, indent=1, sort_keys=True))
    print(m['code']['commit'], path)


# Files whose bytes define the pre-registered rules. fx1_run.py / fx1_cost_collect.py are runner/loader only
# (changed after lock to add the run command and wire load_cost_table); disclosed in the report.
RULE_FILES = ['backend/app/fx1_research.py', 'scripts/fx1-prereg.json', 'scripts/fx1_prereg_lock.py', 'backend/app/research_validation.py']
SYMBOLS = ('AUDUSD', 'EURGBP', 'EURJPY', 'EURUSD', 'GBPJPY', 'GBPUSD', 'NZDUSD', 'USDCAD', 'USDCHF', 'USDJPY', 'XAUUSD')
CONV = {'USDJPY': ('USDJPY', 1), 'EURJPY': ('USDJPY', 1), 'GBPJPY': ('USDJPY', 1), 'USDCAD': ('USDCAD', 1),
        'USDCHF': ('USDCHF', 1), 'EURGBP': ('GBPUSD', 0)}  # (rate pair, invert) as portfolio_run.FX_QUOTE


def check_manifest():
    m = json.loads((ART / 'fx1-manifest-A.json').read_text())
    if git('status', '--porcelain', '--', *RULE_FILES + ['scripts/fx1_run.py', 'scripts/fx1_cost_collect.py']):
        raise SystemExit('code not committed')
    subprocess.run(['git', 'merge-base', '--is-ancestor', m['code']['commit'], 'HEAD'], check=True)
    for f in RULE_FILES:
        if hashlib.sha256(git('show', f'HEAD:{f}').encode()).hexdigest() != m['code']['files'][f]:
            raise SystemExit(f'manifest A mismatch: {f} changed since lock')
    return m


def conv_series(path, cutoff):
    out = {}
    with sqlite3.connect(f'file:{path}?mode=ro', uri=True) as db:
        for sym in ('USDJPY', 'USDCAD', 'USDCHF', 'GBPUSD'):
            r = []
            for tf in ('H4', 'M15'):  # H4 covers 2021+, M15 (finer) overrides from 2022-05
                r += db.execute("SELECT b.time,(b.close+a.close)/2 FROM candles b JOIN candles a ON a.symbol=b.symbol AND a.tf=b.tf AND "
                                "a.time=b.time AND a.price_type='ask' WHERE b.symbol=? AND b.tf=? AND b.price_type='bid' AND b.time<? "
                                "ORDER BY b.time", (sym, tf, cutoff)).fetchall()
            r = sorted(dict(r).items())
            out[sym] = ([x[0] for x in r], [x[1] for x in r])
    return out


def make_cost(sym, table, conv):
    c = table[sym]['commission_usd_per_lot_per_side']
    assert c['source'] in ('api', 'owner_declared'), 'commission not cost-complete'
    cs = float(table[sym]['contract_size']['value'])
    def f(s, t):
        pair = CONV.get(s)
        if not pair:
            return 1.0
        ts, px = conv[pair[0]]
        i = bisect_right(ts, t) - 1
        if i < 0:
            raise ValueError('no conversion rate')
        return 1 / px[i] if pair[1] == 1 else px[i]
    return {'commission': c['value'], 'contract_size': cs, 'conv': f, 'slip_bps': 2.0, 'commission_source': c['source']}


def day(t):
    return datetime.fromtimestamp(t, UTC).date()


def net_at(t, bps):  # slippage_R is linear in bps (assumed 2 bps in the stored value)
    return t['after_commission_R'] + t['swap_R'] + t['slippage_R'] * bps / 2.0


def dsr_n(series, sel, n_total):
    """DSR with the prereg N: same formula as research_validation.deflated_sharpe, V[SR] from the measured trials."""
    from backend.app.research_validation import _EULER, _NORMAL, _moments
    r = series[sel]
    sr = mean(r) / stdev(r)
    v = stdev([mean(x) / stdev(x) for x in series.values() if stdev(x) > 0]) ** 2
    sr0 = math.sqrt(v) * ((1 - _EULER) * _NORMAL.inv_cdf(1 - 1 / n_total) + _EULER * _NORMAL.inv_cdf(1 - 1 / (n_total * math.e)))
    _, m2, m3, m4 = _moments(r)
    skew, kurt = m3 / m2 ** 1.5, m4 / m2 ** 2
    den = 1 - skew * sr + (kurt - 1) / 4 * sr ** 2
    z = (sr - sr0) * math.sqrt(len(r) - 1) / math.sqrt(den) if den > 0 else float('nan')
    return {'dsr': _NORMAL.cdf(z), 'sr_daily': sr, 'sr0': sr0, 'n_returns': len(r), 'N': n_total}


def run():
    t0 = time.time()
    manifest = check_manifest()
    from backend.app import fx1_research as fx
    from backend.app.research_validation import Trial, TrialLog, deflated_sharpe, pbo_cscv
    from scripts.fx1_cost_collect import SYMBOLS as _S, connect, data_dir, load_cost_table, load_overrides
    prereg = json.loads(Path('scripts/fx1-prereg.json').read_text())
    cutoff = prereg['data']['cutoff_epoch']
    pub = data_dir() / 'exness-public.sqlite'
    db = connect()
    table = load_cost_table(db, int(time.time()), load_overrides())
    assert set(table) == set(SYMBOLS), 'cost table incomplete'
    conv = conv_series(pub, cutoff)
    trials, res, skips = prereg['trials'], {}, {}
    for t in trials:
        res[t['id']], skips[t['id']] = [], {}
    for sym in SYMBOLS:  # one symbol at a time: memory
        bars = fx.load_bars(pub, sym, 'M15', cutoff)
        cost, med = make_cost(sym, table, conv), fx.hour_spread_median(bars)
        for t in trials:
            if t['family'].startswith('H3'):
                continue
            if t['family'].startswith('H1'):
                tr, sk = fx.h1_trades(sym, bars, t['params'], med, cost, t['id'])
            else:
                tr, sk = fx.h2_trades(sym, bars, t['params'], cost, t['id'])
            res[t['id']] += tr
            for k, v in sk.items():
                skips[t['id']][k] = skips[t['id']].get(k, 0) + v
        del bars
    h4 = {s: fx.load_bars(pub, s, 'H4', cutoff) for s in SYMBOLS}
    swaps = {s: (float(table[s]['swap_long']['value']), float(table[s]['swap_short']['value'])) for s in SYMBOLS}
    for t in trials:
        if t['family'].startswith('H3'):
            costs = {x: make_cost(x, table, conv) for x in SYMBOLS}
            # fx1_research.h3_trades takes one cost dict: generate with zero commission, then charge per-pair commission here
            tr, st = fx.h3_trades(h4, swaps, t['params'], {'commission': 0.0, 'contract_size': 1.0, 'conv': lambda s_, t_: 1.0, 'slip_bps': 2.0}, t['id'])
            for x in tr:
                c = costs[x['symbol']]
                x['commission_R'] = -2 * c['commission'] / (c['contract_size'] * c['conv'](x['symbol'], x['t_entry'])) / x['r_dist']
                x['after_commission_R'] = x['after_spread_R'] + x['commission_R']
                x['net_R'] = x['after_commission_R'] + x['swap_R'] + x['slippage_R']
            res[t['id']] = tr
            skips[t['id']] = {'usd_delta_mean': mean(st['usd_delta']), 'usd_delta_abs_mean': mean(abs(x) for x in st['usd_delta']),
                              'rebalances': len(st['usd_delta'])}
    with gzip.open(ART / 'fx1-trades.jsonl.gz', 'wt') as g:
        for tid, tr in res.items():
            for x in tr:
                g.write(json.dumps({k: v for k, v in x.items() if k != 'conv'}) + '\n')
    out = {'manifest_commit': manifest['code']['commit'], 'head': git('rev-parse', 'HEAD'), 'trials': {}, 'skips': skips,
           'cost_sources': {s: {k: table[s][k]['source'] for k in table[s]} for s in SYMBOLS},
           'runtime_s': round(time.time() - t0, 1), 'peak_rss_mb': round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6, 1)}
    # synchronized daily net-R series (sum of net R at 2 bps per entry day) on one weekday calendar
    all_days = sorted({day(x['t_entry']) for tr in res.values() for x in tr})
    cal = [d for d in (all_days[0] + __import__('datetime').timedelta(i) for i in range((all_days[-1] - all_days[0]).days + 1)) if d.weekday() < 5]
    series, qblocks = {}, {}
    for tid, tr in res.items():
        d = {}
        for x in tr:
            d[day(x['t_entry'])] = d.get(day(x['t_entry']), 0.0) + net_at(x, 2.0)
        series[tid] = [d.get(c, 0.0) for c in cal]
        q = {}
        for c, v in zip(cal, series[tid]):
            q[(c.year, (c.month - 1) // 3)] = q.get((c.year, (c.month - 1) // 3), 0.0) + v
        qblocks[tid] = [q[k] for k in sorted(q)]
    for t in trials:
        tid, tr = t['id'], res[t['id']]
        n = len(tr)
        gross_by_day, net_by_day = {}, {}
        for x in tr:
            gross_by_day.setdefault(day(x['t_entry']), []).append(x['gross_R'])
            net_by_day.setdefault(day(x['t_entry']), []).append(net_at(x, 2.0))
        gd = [mean(v) for v in gross_by_day.values()]
        tstat = (mean(gd) / (stdev(gd) / math.sqrt(len(gd)))) if len(gd) > 2 and stdev(gd) > 0 else float('nan')
        years, pair = {}, {}
        for x in tr:
            years[day(x['t_entry']).year] = years.get(day(x['t_entry']).year, 0.0) + net_at(x, 2.0)
            pair.setdefault(x['symbol'], []).append(x)
        m = lambda k, L: mean(x[k] for x in L) if L else float('nan')  # noqa: E731
        out['trials'][tid] = {
            'family': t['family'], 'n_trades': n, 'clusters_days': len(gross_by_day),
            'gross_R': m('gross_R', tr), 'after_spread_R': m('after_spread_R', tr), 'after_commission_R': m('after_commission_R', tr),
            'net_R_slip0': mean(net_at(x, 0) for x in tr) if tr else float('nan'), 'net_R_slip1': mean(net_at(x, 1) for x in tr) if tr else float('nan'),
            'net_R_slip2': mean(net_at(x, 2) for x in tr) if tr else float('nan'),
            'gross_t_day_cluster': tstat,
            'by_pair': {s: {'n': len(L), 'gross_R': m('gross_R', L), 'sum_gross_R': sum(x['gross_R'] for x in L),
                            'net_R_slip2': mean(net_at(x, 2) for x in L), 'sum_net_R_slip2': sum(net_at(x, 2) for x in L)} for s, L in sorted(pair.items())},
            'years_net_sumR': {str(y): v for y, v in sorted(years.items())},
            'pct_years_positive': (sum(v > 0 for v in years.values()) / len(years)) if years else float('nan'),
            'max_pair_share_of_net': (max(abs(sum(net_at(x, 2) for x in L)) for L in pair.values()) / sum(abs(sum(net_at(x, 2) for x in L)) for L in pair.values())) if pair else float('nan'),
            'exit_reasons': {r: sum(1 for x in tr if x['reason'] == r) for r in sorted({x['reason'] for x in tr})}}
    net_ids = [t['id'] for t in trials if not t['family'].startswith('H3')]
    ok = [i for i in net_ids if len(set(series[i])) > 1]
    sel = max(ok, key=lambda i: mean(series[i]) / stdev(series[i]))
    out['selected_trial_for_dsr'] = sel
    out['dsr_N937'] = dsr_n({i: series[i] for i in series if len(set(series[i])) > 1}, sel, prereg['trial_count']['N'])
    log = TrialLog(Trial(trial_id=i, config_hash=i, oos_returns=tuple(series[i]), periods_per_year=252.0) for i in series)
    log.lock()
    d9 = deflated_sharpe(log, selected_id=sel, periods_per_year=252.0)
    out['dsr_N9_library'] = {k: d9.get(k) for k in ('status', 'dsr', 'n_trials', 'sr', 'sr0')}
    out['pbo'] = pbo_cscv([qblocks[i] for i in net_ids], seed=0)
    out['maxdd'] = 'not evaluated: R-multiple series has no position sizing (lot-min/margin/risk fraction not modelled)'
    (ART / 'fx1-results.json').write_text(json.dumps(out, indent=1, sort_keys=True, default=str))
    print('done', out['runtime_s'], 's', out['peak_rss_mb'], 'MB')


if __name__ == '__main__':
    {'lock-a': lock_a, 'run': run}[sys.argv[1]]()
