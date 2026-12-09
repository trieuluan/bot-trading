"""FX2 runner (exploratory / paper_only). Reuses FX1 helpers (cost table, USD conversion, DSR, PBO, manifest pattern).
  PYTHONPATH=. python scripts/fx2_run.py lock-a   # BEFORE any backtest: record code hashes + prereg hash
  PYTHONPATH=. python scripts/fx2_run.py run      # refuses unless manifest A matches HEAD rule files
Reads only local sqlite (exness-public.sqlite, exness-costs.sqlite). No network, no orders.
"""
import gzip
import hashlib
import json
import math
import os
import resource
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from statistics import mean, stdev

from scripts.fx1_run import SYMBOLS, conv_series, day, dsr_n, git, make_cost, net_at

ART = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.'))
RULE_FILES = ['backend/app/fx2_research.py', 'backend/app/fx1_research.py', 'scripts/fx2-prereg.json', 'scripts/fx2_prereg_lock.py',
              'scripts/fx2_run.py', 'backend/app/research_validation.py']


def _hash(f):
    return hashlib.sha256(git('show', f'HEAD:{f}').encode()).hexdigest()


def lock_a():
    path = ART / 'fx2-manifest-A.json'
    if path.exists():
        raise SystemExit('manifest A exists; never rewrite')
    if git('status', '--porcelain', '--', *RULE_FILES):
        raise SystemExit('rule files not committed')
    prereg = json.loads(Path('scripts/fx2-prereg.json').read_text())
    m = {'label': 'exploratory / paper_only', 'locked_before_any_backtest': True,
         'code': {'commit': git('rev-parse', 'HEAD'), 'files': {f: _hash(f) for f in RULE_FILES}},
         'prereg_trial_log_hash': prereg['trial_log_prelock_hash'], 'trial_set_sha256': prereg['trial_set_sha256'],
         'N': prereg['trial_count']['N'], 'cutoff_epoch': prereg['data']['cutoff_epoch']}
    path.write_text(json.dumps(m, indent=1, sort_keys=True))
    print(m['code']['commit'], path)


def check_manifest():
    m = json.loads((ART / 'fx2-manifest-A.json').read_text())
    if git('status', '--porcelain', '--', *RULE_FILES):
        raise SystemExit('rule files not committed')
    subprocess.run(['git', 'merge-base', '--is-ancestor', m['code']['commit'], 'HEAD'], check=True)
    for f in RULE_FILES:
        if _hash(f) != m['code']['files'][f]:
            raise SystemExit(f'manifest A mismatch: {f} changed since lock')
    return m


def run():
    t0 = time.time()
    manifest = check_manifest()
    from backend.app import fx2_research as fx
    from backend.app.research_validation import Trial, TrialLog, deflated_sharpe, pbo_cscv
    from scripts.fx1_cost_collect import connect, data_dir, load_cost_table, load_overrides
    prereg = json.loads(Path('scripts/fx2-prereg.json').read_text())
    cutoff, N = prereg['data']['cutoff_epoch'], prereg['trial_count']['N']
    pub = data_dir() / 'exness-public.sqlite'
    table = load_cost_table(connect(), int(time.time()), load_overrides())
    assert set(table) == set(SYMBOLS), 'cost table incomplete'
    conv = conv_series(pub, cutoff)
    trials = prereg['trials']
    res, skips = {t['id']: [] for t in trials}, {t['id']: {} for t in trials}
    for sym in SYMBOLS:  # one symbol at a time: memory
        bars = fx.load_bars(pub, sym, 'H4', cutoff)
        cost = make_cost(sym, table, conv)
        for t in trials:
            tr, sk = fx.trades_for(sym, bars, t, cost)
            res[t['id']] += tr
            for k, v in sk.items():
                skips[t['id']][k] = skips[t['id']].get(k, 0) + v
        del bars
    with gzip.open(ART / 'fx2-trades.jsonl.gz', 'wt') as g:
        for tr in res.values():
            for x in tr:
                g.write(json.dumps(x) + '\n')
    out = {'manifest_commit': manifest['code']['commit'], 'head': git('rev-parse', 'HEAD'), 'N': N, 'trials': {}, 'skips': skips,
           'cost_sources': {s: {k: table[s][k]['source'] for k in table[s]} for s in SYMBOLS}}
    all_days = sorted({day(x['t_entry']) for tr in res.values() for x in tr})
    cal = [d for d in (all_days[0] + timedelta(i) for i in range((all_days[-1] - all_days[0]).days + 1)) if d.weekday() < 5]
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
    nan = float('nan')
    m = lambda k, L: mean(x[k] for x in L) if L else nan  # noqa: E731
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
        net2 = mean(net_at(x, 2) for x in tr) if tr else nan
        share = (max(abs(sum(net_at(x, 2) for x in L)) for L in pair.values()) /
                 sum(abs(sum(net_at(x, 2) for x in L)) for L in pair.values())) if pair else nan
        out['trials'][tid] = {
            'kind': t['kind'], 'd1': t['d1'], 'n_trades': len(tr), 'clusters_days': len(gbd), 'underpowered': len(gbd) < 100,
            'gross_R': m('gross_R', tr), 'after_spread_R': m('after_spread_R', tr), 'after_commission_R': m('after_commission_R', tr),
            'net_R_slip0': mean(net_at(x, 0) for x in tr) if tr else nan, 'net_R_slip1': mean(net_at(x, 1) for x in tr) if tr else nan,
            'net_R_slip2': net2, 'gross_t_day_cluster': tstat,
            'gross_by_pair_before_costs': {s: {'n': len(L), 'mean_gross_R': m('gross_R', L), 'sum_gross_R': sum(x['gross_R'] for x in L)}
                                           for s, L in sorted(pair.items())},
            'net_by_pair_slip2': {s: {'n': len(L), 'mean_net_R': mean(net_at(x, 2) for x in L), 'sum_net_R': sum(net_at(x, 2) for x in L)}
                                  for s, L in sorted(pair.items())},
            'years_net_sumR': {str(y): v for y, v in sorted(years.items())},
            'pct_years_positive': (sum(v > 0 for v in years.values()) / len(years)) if years else nan,
            'max_pair_share_of_net': share,
            'tp_kind': {k: sum(1 for x in tr if x['tp_kind'] == k) for k in ('zone', 'fallback_2R')},
            'exit_reasons': {r: sum(1 for x in tr if x['reason'] == r) for r in sorted({x['reason'] for x in tr})}}
    ok = [i for i in series if len(set(series[i])) > 1]
    if ok:
        sel = max(ok, key=lambda i: mean(series[i]) / stdev(series[i]))
        out['selected_trial_for_dsr'] = sel
        out['dsr_N941_gate'] = dsr_n({i: series[i] for i in ok}, sel, N)
        log = TrialLog(Trial(trial_id=i, config_hash=i, oos_returns=tuple(series[i]), periods_per_year=252.0) for i in series)
        log.lock()
        d4 = deflated_sharpe(log, selected_id=sel, periods_per_year=252.0)
        out['dsr_N4_family_library'] = {k: d4.get(k) for k in ('status', 'dsr', 'n_trials', 'sr', 'sr0')}
        try:
            out['pbo'] = pbo_cscv([qblocks[i] for i in series], seed=0)
        except Exception as e:  # noqa: BLE001 - report, do not hide
            out['pbo'] = f'not computed: {e}'
    out['maxdd'] = 'not evaluated: R-multiple series has no position sizing'
    verdict = {}
    for tid, r in out['trials'].items():
        c1 = r['gross_R'] > 0 and r['gross_t_day_cluster'] >= 2 and not r['underpowered'] if r['n_trades'] else False
        c2 = r['net_R_slip2'] > 0 if r['n_trades'] else False
        verdict[tid] = {'1_gross': bool(c1), '2_net_slip2': bool(c2), '4_robust': bool(r['n_trades'] and r['pct_years_positive'] >= 0.6
                                                                                    and r['max_pair_share_of_net'] <= 0.5),
                        'interpretation': ('no trades' if not r['n_trades'] else 'no edge (gross<=0)' if r['gross_R'] <= 0
                                           else 'edge < cost (gross>0, net<=0)' if not c2 else 'net>0 (gate 3 still required)')}
    out['verdict_pre_gate3'] = verdict
    out['runtime_s'] = round(time.time() - t0, 1)
    out['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6, 1)  # macOS bytes
    (ART / 'fx2-results.json').write_text(json.dumps(out, indent=1, sort_keys=True, default=str))
    print('done', out['runtime_s'], 's', out['peak_rss_mb'], 'MB')


if __name__ == '__main__':
    {'lock-a': lock_a, 'run': run}[sys.argv[1]]()
