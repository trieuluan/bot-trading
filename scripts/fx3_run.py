"""FX3 step-1 runner (exploratory / paper_only). FX2 rules, M15 execution replay. Local sqlite only.
  PYTHONPATH=. python scripts/fx3_run.py lock-a   # BEFORE any backtest
  PYTHONPATH=. python scripts/fx3_run.py run      # refuses unless manifest A matches current files
"""
import gzip, hashlib, json, math, resource, sys, time
from datetime import timedelta
from pathlib import Path
from statistics import mean, stdev

from scripts.fx1_run import SYMBOLS, conv_series, day, dsr_n, make_cost, net_at

ART = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.')) if (os := __import__('os')) else Path('.')
RULE_FILES = ['backend/app/fx3_research.py', 'backend/app/fx2_research.py', 'backend/app/fx1_research.py',
              'scripts/fx3-prereg.json', 'scripts/fx3_prereg_lock.py', 'scripts/fx3_run.py', 'backend/app/research_validation.py']
M15_START = 1651438800  # Exness M15 history starts 2022-05; FX2-vs-FX3 comparison on this shared window

def _hash(f):
    return hashlib.sha256(Path(f).read_bytes()).hexdigest()

def lock_a():
    path = ART / 'fx3-manifest-A.json'
    if path.exists():
        raise SystemExit('manifest A exists; never rewrite')
    m = {'label': 'exploratory / paper_only', 'locked_before_any_backtest': True,
         'files': {f: _hash(f) for f in RULE_FILES},
         'prereg': json.loads(Path('scripts/fx3-prereg.json').read_text())['trial_log_prelock_hash'],
         'N': 949, 'cutoff_epoch': 1768694400,
         'disclosure': 'step-0 demo results seen before this lock; rules = FX2 verbatim (not derived from them)'}
    path.write_text(json.dumps(m, indent=1, sort_keys=True))
    print('locked', path)

def lock_b():
    """Manifest B: post-run fix of a display/label bug in this runner (res[tid] used the previous loop tid).
    Trade generation logic unchanged; regenerated trades must match manifest A's trades byte-for-byte.
    Manifest A is kept unchanged."""
    path = ART / 'fx3-manifest-B.json'
    if path.exists():
        raise SystemExit('manifest B exists; never rewrite')
    m = {'label': 'exploratory / paper_only', 'fix': 'runner label bug (results labels rotated); trades unchanged',
         'files': {f: _hash(f) for f in RULE_FILES}, 'N': 949,
         'disclosure': 'run 1 results were already viewed; run 2 must produce byte-identical fx3-trades.jsonl.gz'}
    path.write_text(json.dumps(m, indent=1, sort_keys=True))
    print('locked', path)

def check_manifest():
    name = 'fx3-manifest-B.json' if (ART / 'fx3-manifest-B.json').exists() else 'fx3-manifest-A.json'
    m = json.loads((ART / name).read_text())
    for f in RULE_FILES:
        if _hash(f) != m['files'][f]:
            raise SystemExit(f'{name} mismatch: {f} changed since lock')
    return m

def run():
    t0 = time.time()
    manifest = check_manifest()
    from backend.app import fx3_research as fx3
    from scripts.fx1_cost_collect import connect, data_dir, load_cost_table, load_overrides
    prereg = json.loads(Path('scripts/fx3-prereg.json').read_text())
    cutoff, N = prereg['data']['cutoff_epoch'], prereg['trial_count']['N']
    assert N == 949
    pub = data_dir() / 'exness-public.sqlite'
    table = load_cost_table(connect(), int(time.time()), load_overrides())
    assert set(table) == set(SYMBOLS), 'cost table incomplete'
    conv = conv_series(pub, cutoff)
    trials = prereg['trials']
    res, opt, skips = {t['id']: [] for t in trials}, {t['id']: [] for t in trials}, {t['id']: {} for t in trials}
    for sym in SYMBOLS:
        h4 = fx3.f2.load_bars(pub, sym, 'H4', cutoff)
        m15 = [b for b in fx3.f2.load_bars(pub, sym, 'M15', cutoff) if b.t >= M15_START]
        cost = make_cost(sym, table, conv)
        for t in trials:
            tr, op, sk = fx3.trades_for(sym, h4, m15, t, cost)
            res[t['id']] += tr; opt[t['id']] += op
            for k, v in sk.items():
                skips[t['id']][k] = skips[t['id']].get(k, 0) + v
        del h4, m15
    with gzip.open(ART / 'fx3-trades.jsonl.gz', 'wt') as g:
        for tr in res.values():
            for x in tr:
                g.write(json.dumps(x) + '\n')
    out = {'label': 'exploratory / paper_only', 'N': N, 'manifest_locked_before_any_backtest': True, 'trials': {}, 'skips': skips,
           'window': f'time<{cutoff}, M15 starts {M15_START}'}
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
        ob = opt[tid]
        out['trials'][tid] = {
            'n_trades': len(tr), 'clusters_days': len(gbd), 'underpowered': len(gbd) < 100,
            'gross_R': m('gross_R', tr), 'after_spread_R': m('after_spread_R', tr), 'after_commission_R': m('after_commission_R', tr),
            'net_R_slip0': mean(net_at(x, 0) for x in tr) if tr else nan, 'net_R_slip1': mean(net_at(x, 1) for x in tr) if tr else nan,
            'net_R_slip2': mean(net_at(x, 2) for x in tr) if tr else nan,
            'gross_R_optimistic_bound': m('gross_R', ob), 'net_R_slip2_optimistic_bound': mean(net_at(x, 2) for x in ob) if ob else nan,
            'ambiguous_same_bar': sum(x['ambiguous_bar'] for x in tr), 'same_bar_exit': sum(x['same_bar_exit'] for x in tr),
            'gross_t_day_cluster': tstat,
            'gross_by_pair_before_costs': {s: {'n': len(L), 'mean_gross_R': m('gross_R', L)} for s, L in sorted(pair.items())},
            'years_net_sumR': {str(y): v for y, v in sorted(years.items())},
            'pct_years_positive': (sum(v > 0 for v in years.values()) / len(years)) if years else nan,
            'max_pair_share_of_net': (max(abs(sum(net_at(x, 2) for x in L)) for L in pair.values()) /
                                      sum(abs(sum(net_at(x, 2) for x in L)) for L in pair.values())) if pair else nan,
            'exit_reasons': {r: sum(1 for x in tr if x['reason'] == r) for r in sorted({x['reason'] for x in tr})}}
    ok = [i for i in series if len(set(series[i])) > 1]
    if ok:
        sel = max(ok, key=lambda i: mean(series[i]) / stdev(series[i]))
        out['selected_trial_for_dsr'] = sel
        out['dsr_N949_gate'] = dsr_n(series, sel, N)
        out['dsr_N949_family'] = dsr_n(series, sel, 949)
        try:
            out['pbo'] = __import__('backend.app.research_validation', fromlist=['pbo_cscv']).pbo_cscv([qblocks[i] for i in series], seed=0)
        except Exception as e:  # noqa: BLE001
            out['pbo'] = f'not computed: {e}'
    out['maxdd'] = 'not evaluated: R-multiple series has no position sizing'
    verdict = {}
    for tid, r in out['trials'].items():
        c1 = r['gross_R'] > 0 and r['gross_t_day_cluster'] >= 2 and not r['underpowered'] if r['n_trades'] else False
        c2 = r['net_R_slip2'] > 0 if r['n_trades'] else False
        verdict[tid] = {'1_gross': bool(c1), '2_net_slip2': bool(c2),
                        '4_robust': bool(r['n_trades'] and r['pct_years_positive'] >= 0.6 and r['max_pair_share_of_net'] <= 0.5),
                        'interpretation': ('no trades' if not r['n_trades'] else 'no edge (gross<=0)' if r['gross_R'] <= 0
                                           else 'edge < cost (gross>0, net<=0)' if not c2 else 'net>0 (gate 3 still required)')}
    out['verdict_pre_gate3'] = verdict
    out['runtime_s'] = round(time.time() - t0, 1)
    out['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6, 1)
    (ART / 'fx3-results.json').write_text(json.dumps(out, indent=1, sort_keys=True, default=str))
    print('done', out['runtime_s'], 's', out['peak_rss_mb'], 'MB')

if __name__ == '__main__':
    {'lock-a': lock_a, 'lock-b': lock_b, 'run': run}[sys.argv[1]]()
