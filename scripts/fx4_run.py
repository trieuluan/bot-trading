"""FX4 runner (exploratory / paper_only). Reuses FX1 helpers (cost table, USD conversion, DSR, manifest pattern).
  PYTHONPATH=. python scripts/fx4_run.py lock-a   # BEFORE any backtest: record rule-file hashes + prereg hash
  PYTHONPATH=. python scripts/fx4_run.py run      # refuses unless manifest A matches the rule files
Reads only local sqlite (exness-public.sqlite, exness-costs.sqlite). No network, no orders.
Manifest hashes the WORKING-TREE rule files (nothing is committed/pushed by this script); HEAD + dirty flag are recorded.
"""
import gzip
import hashlib
import json
import math
import os
import resource
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, stdev

from scripts.fx1_run import SYMBOLS, conv_series, day, dsr_n, git, make_cost, net_at

ART = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.'))
RULE_FILES = ['backend/app/fx4_research.py', 'backend/app/fx2_research.py', 'backend/app/fx1_research.py', 'scripts/fx4-prereg.json',
              'scripts/fx4_prereg_lock.py', 'scripts/fx4_run.py', 'scripts/fx1_run.py', 'backend/app/research_validation.py']
WINDOW = (2022, 5, 2025, 12)  # M15 availability .. last full month before the 2026-01-18 cutoff

def _hash(f):
    return hashlib.sha256(Path(f).read_bytes()).hexdigest()

def lock_a():
    path = ART / 'fx4-manifest-A.json'
    if path.exists():
        raise SystemExit('manifest A exists; never rewrite')
    prereg = json.loads(Path('scripts/fx4-prereg.json').read_text())
    m = {'label': 'exploratory / paper_only', 'locked_before_any_backtest': True,
         'code': {'head': git('rev-parse', 'HEAD'), 'dirty_rule_files': git('status', '--porcelain', '--', *RULE_FILES).splitlines(),
                  'files': {f: _hash(f) for f in RULE_FILES}},
         'prereg_trial_log_hash': prereg['trial_log_prelock_hash'], 'trial_set_sha256': prereg['trial_set_sha256'],
         'N': prereg['trial_count']['N'], 'cutoff_epoch': prereg['data']['cutoff_epoch'], 'locked_at_utc': datetime.now(UTC).isoformat()}
    path.write_text(json.dumps(m, indent=1, sort_keys=True))
    print(m['code']['head'], path)

def check_manifest():
    m = json.loads((ART / 'fx4-manifest-A.json').read_text())
    for f in RULE_FILES:
        if _hash(f) != m['code']['files'][f]:
            raise SystemExit(f'manifest A mismatch: {f} changed since lock')
    return m

def months():
    y, mo, y1, m1 = WINDOW
    out = []
    while (y, mo) <= (y1, m1):
        out.append((y, mo))
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return out

def monthly(tr, bps=2.0):
    s = {k: 0.0 for k in months()}
    for x in tr:
        d = day(x['t_entry'])
        if (d.year, d.month) in s:
            s[(d.year, d.month)] += net_at(x, bps)
    return s

def run():
    t0 = time.time()
    manifest = check_manifest()
    from backend.app import fx4_research as fx
    from backend.app.research_validation import Trial, TrialLog, deflated_sharpe
    from scripts.fx1_cost_collect import connect, data_dir, load_cost_table, load_overrides
    prereg = json.loads(Path('scripts/fx4-prereg.json').read_text())
    cutoff, N = prereg['data']['cutoff_epoch'], prereg['trial_count']['N']
    crit = prereg['criteria']['3_monthly']
    pub = data_dir() / 'exness-public.sqlite'
    table = load_cost_table(connect(), int(time.time()), load_overrides())
    assert set(table) == set(SYMBOLS), 'cost table incomplete'
    conv = conv_series(pub, cutoff)
    trials = prereg['trials']
    res, skips = {t['id']: [] for t in trials}, {t['id']: {} for t in trials}
    for sym in SYMBOLS:  # one symbol at a time: memory
        c = fx.build_ctx(fx.load_bars(pub, sym, 'M15', cutoff), fx.load_bars(pub, sym, 'H4', cutoff))
        cost = make_cost(sym, table, conv)
        for t in trials:
            tr, sk = fx.trades_for(sym, c, t, cost)
            res[t['id']] += tr
            for k, v in sk.items():
                skips[t['id']][k] = skips[t['id']].get(k, 0) + v
        del c
    with gzip.open(ART / 'fx4-trades.jsonl.gz', 'wt') as g:
        for tr in res.values():
            for x in tr:
                g.write(json.dumps(x) + '\n')
    out = {'manifest_head': manifest['code']['head'], 'head': git('rev-parse', 'HEAD'), 'N': N, 'trials': {}, 'skips': skips,
           'cost_sources': {s: {k: table[s][k]['source'] for k in table[s]} for s in SYMBOLS}}
    nan = float('nan')
    mm = lambda k, L: mean(x[k] for x in L) if L else nan  # noqa: E731
    series = {}
    for t in trials:
        tid, tr = t['id'], res[t['id']]
        gbd = {}
        for x in tr:
            gbd.setdefault(day(x['t_entry']), []).append(x['gross_R'])
        gd = [mean(v) for v in gbd.values()]
        tstat = (mean(gd) / (stdev(gd) / math.sqrt(len(gd)))) if len(gd) > 2 and stdev(gd) > 0 else nan
        years, pair = {}, {}
        for x in tr:
            years[day(x['t_entry']).year] = years.get(day(x['t_entry']).year, 0.0) + net_at(x, 2.0)
            pair.setdefault(x['symbol'], []).append(x)
        ms = monthly(tr)
        mv = list(ms.values())
        share = (max(abs(sum(net_at(x, 2) for x in L)) for L in pair.values()) /
                 sum(abs(sum(net_at(x, 2) for x in L)) for L in pair.values())) if pair else nan
        out['trials'][tid] = {
            'kind': t['kind'], 'n_trades': len(tr), 'clusters_days': len(gbd), 'underpowered': len(gbd) < 100,
            'gross_R': mm('gross_R', tr), 'after_spread_R': mm('after_spread_R', tr), 'after_commission_R': mm('after_commission_R', tr),
            'net_R_slip0': mean(net_at(x, 0) for x in tr) if tr else nan, 'net_R_slip1': mean(net_at(x, 1) for x in tr) if tr else nan,
            'net_R_slip2': mean(net_at(x, 2) for x in tr) if tr else nan, 'gross_t_day_cluster': tstat,
            'gross_by_pair_before_costs': {s: {'n': len(L), 'mean_gross_R': mm('gross_R', L), 'sum_gross_R': sum(x['gross_R'] for x in L)}
                                           for s, L in sorted(pair.items())},
            'net_by_pair_slip2': {s: {'n': len(L), 'sum_net_R': sum(net_at(x, 2) for x in L)} for s, L in sorted(pair.items())},
            'monthly_net_R_slip2': {f'{y}-{m:02d}': v for (y, m), v in ms.items()},
            'pct_months_positive': sum(v > 0 for v in mv) / len(mv), 'worst_month_net_R': min(mv), 'mean_monthly_net_R': mean(mv),
            'years_net_sumR': {str(y): v for y, v in sorted(years.items())},
            'pct_years_positive': (sum(v > 0 for v in years.values()) / len(years)) if years else nan,
            'max_pair_share_of_net': share,
            'tp_kind': {k: sum(1 for x in tr if x['tp_kind'] == k) for k in ('level', 'fallback', 'partial')},
            'exit_reasons': {r: sum(1 for x in tr if x['reason'] == r) for r in sorted({x['reason'] for x in tr})}}
        series[tid] = [v for v in mv]
    ok = [i for i in series if len(set(series[i])) > 1]
    if ok:  # monthly net-R series (44 points) -> Sharpe-like selection for DSR; recorded, not a gate
        sel = max(ok, key=lambda i: mean(series[i]) / stdev(series[i]))
        out['selected_trial_for_dsr'] = sel
        out['dsr_N953_recorded'] = dsr_n({i: series[i] for i in ok}, sel, N)
        log = TrialLog(Trial(trial_id=i, config_hash=i, oos_returns=tuple(series[i]), periods_per_year=12.0) for i in series)
        log.lock()
        d4 = deflated_sharpe(log, selected_id=sel, periods_per_year=12.0)
        out['dsr_N4_family_recorded'] = {k: d4.get(k) for k in ('status', 'dsr', 'n_trials', 'sr', 'sr0')}
    out['pbo'] = 'not computed (4 trials, 44 monthly points): recorded as not evaluated'
    out['maxdd'] = 'not evaluated: R-multiple series has no position sizing; worst calendar month net R is the gate'
    verdict = {}
    for tid, r in out['trials'].items():
        n = r['n_trades']
        c1 = bool(n and r['gross_R'] > 0 and r['gross_t_day_cluster'] >= 2 and not r['underpowered'])
        c2 = bool(n and r['net_R_slip2'] > 0)
        c3 = bool(n and r['pct_months_positive'] >= crit['pct_months_positive_min'] and r['worst_month_net_R'] >= crit['worst_month_net_R_min']
                  and r['mean_monthly_net_R'] > crit['mean_monthly_net_R_min_exclusive'])
        verdict[tid] = {'1_gross': c1, '2_net_slip2': c2, '3_monthly': c3, 'PASS': c1 and c2 and c3,
                        'interpretation': ('no trades' if not n else 'no edge (gross<=0)' if r['gross_R'] <= 0
                                           else 'underpowered (<100 day clusters)' if r['underpowered']
                                           else 'edge < cost (gross>0, net<=0)' if not c2 else 'net>0')}
    out['verdict'] = verdict
    out['runtime_s'] = round(time.time() - t0, 1)
    out['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6, 1)  # macOS bytes
    (ART / 'fx4-results.json').write_text(json.dumps(out, indent=1, sort_keys=True, default=str))
    print('done', out['runtime_s'], 's', out['peak_rss_mb'], 'MB')

if __name__ == '__main__':
    {'lock-a': lock_a, 'run': run}[sys.argv[1]]()
