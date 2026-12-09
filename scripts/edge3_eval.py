"""Offline EDGE3 development evaluation; no market data access.

Inputs are six fixed trial event lists and their unfiltered baselines.  The caller
must supply the observed historical calendar, not infer it from sparse signals.
"""
import math
from dataclasses import replace
from statistics import mean

from app.research_validation import (Decision, Event, Trial, TrialLog, cluster_decisions,
    deflated_sharpe, expanding_purged_folds, fold_leakage, max_drawdown_pct, pbo_cscv)
from scripts.edge3_sim import WEEK, MONDAY, simulate

DAY = 86400


def folds_for(rows, *, origin, end):
    """Return full 90-day folds, purging test events crossing a fold boundary."""
    if type(origin) is not int or type(end) is not int or end <= origin:
        raise ValueError('invalid observed calendar')
    ev = [Event(e['signal'], e['end']) for e in rows]
    folds = expanding_purged_folds(ev, origin=origin, train_span=365*DAY,
                                   test_span=90*DAY, embargo=DAY)
    # Include empty calendar folds too; sparse signals must not shrink the grid.
    by_start = {f.test_start: f for f in folds}
    from app.research_validation import Fold
    folds = [replace(by_start.get(t, Fold((t-origin-365*DAY)//(90*DAY), t, t+90*DAY, (), ())),
                     test=tuple(i for i in by_start[t].test if ev[i].end < t+90*DAY) if t in by_start else ())
             for t in range(origin+365*DAY, end-90*DAY+1, 90*DAY)]
    if fold_leakage(folds, ev, embargo=DAY):
        raise ValueError('fold leakage')
    return folds


def clusters(trades):
    # All long symbols deliberately share the conservative BTC-beta class.
    decisions = [Decision('edge3', '1', t['symbol'], 1, t['signal'], t['start'],
                          t['end'], is_btc_beta=True, r_multiple=t['r']) for t in trades]
    return cluster_decisions(decisions)


def evaluate_gates(metrics):
    bounds = {'clusters': (100, None), 'event_weeks': (30, None), 'dsr': (.90, None),
              'pbo': (None, .20), 'max_drawdown_pct': (None, 20)}
    positive = ('mean_r_1', 'mean_r_2', 'mean_r_3', 'baseline_difference')
    result = {}
    for key in (*bounds, *positive):
        x = metrics.get(key)
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
            result[key] = 'insufficient'
        elif key in bounds:
            lo, hi = bounds[key]
            result[key] = 'pass' if (lo is None or x >= lo) and (hi is None or x <= hi) else 'fail'
        else:
            result[key] = 'pass' if x > 0 else 'fail'
    status = 'insufficient' if 'insufficient' in result.values() else 'fail' if 'fail' in result.values() else 'pass'
    return {'status': status, 'gates': result}


def evaluate(trials, baselines, *, origin, end, config_hashes):
    """Evaluate six pre-registered IDs 1..6; never select or open a holdout.

    A failed simulation makes that trial insufficient, not a synthetic zero row.
    A zero-return week is valid only inside a full observed test window.
    """
    ids = tuple(str(i) for i in range(1, 7))
    if set(trials) != set(ids) or set(baselines) != set(ids) or set(config_hashes) != set(ids):
        raise ValueError('exactly six registered trial IDs required')
    all_rows = [e for key in ids for e in trials[key] + baselines[key]]
    folds = folds_for(all_rows, origin=origin, end=end)
    # Keep full UTC weeks strictly within a full fold; no partial-week fabrication.
    # A common continuous Monday grid retains weeks straddling adjacent folds.
    week_starts = list(range(((folds[0].test_start + MONDAY + WEEK - 1)//WEEK)*WEEK-MONDAY,
                             folds[-1].test_end-WEEK+1, WEEK)) if folds else []
    def eligible(e):
        return any(f.test_start <= e['signal'] and e['end'] < f.test_end for f in folds)
    results, series = {}, {}
    for key in ids:
        try:
            rows = [e for e in trials[key] if eligible(e)]
            baseline = [e for e in baselines[key] if eligible(e)]
            runs = [simulate(rows, slippage_bps=x) for x in (1, 2, 3)]
            base = simulate(baseline)
            weekly = dict(runs[0]['weekly_returns'])
            # A week not present in simulator output is flat only outside its span.
            series[key] = [weekly.get(t, 0.0) for t in week_starts]
            trade_sets = [r['trades'] for r in runs]
            grouped = clusters(trade_sets[0])
            counts = sum(c.counts for c in grouped)
            weeks = len({(t['start'] + MONDAY)//WEEK for t in trade_sets[0]})
            means = [mean(t['r'] for t in ts) if ts else None for ts in trade_sets]
            base_r = mean(t['r'] for t in base['trades']) if base['trades'] else None
            dd = max_drawdown_pct(runs[0]['equity'])
            results[key] = {'clusters': counts, 'event_weeks': weeks,
                'mean_r_1': means[0], 'mean_r_2': means[1], 'mean_r_3': means[2],
                'baseline_difference': means[0]-base_r if means[0] is not None and base_r is not None else None,
                'max_drawdown_pct': dd.get('value') if dd['status'] == 'ok' else None,
                'status': 'ok' if trade_sets[0] else 'insufficient'}
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            results[key] = {'status': 'insufficient', 'reason': str(exc)}
            series[key] = []
    log = TrialLog(Trial(key, config_hashes[key], status='ok' if results[key]['status'] == 'ok' else 'failed',
                         oos_returns=tuple(series[key]), periods_per_year=52) for key in ids)
    log_hash = log.lock()
    pbo = {'status': 'insufficient', 'pbo': None}
    if len(week_starts) >= 8 and all(results[k]['status'] == 'ok' for k in ids):
        n = len(week_starts)
        matrix = [[sum(series[k][j*n//8:(j+1)*n//8]) for j in range(8)] for k in ids]
        from itertools import combinations
        if all(len({row[i] for i in subset}) > 1 for row in matrix for subset in combinations(range(8), 4)):
            pbo = pbo_cscv(matrix)
    for key in ids:
        dsr = deflated_sharpe(log, selected_id=key)
        results[key]['dsr'] = dsr.get('dsr') if dsr['status'] == 'ok' else None
        results[key]['pbo'] = pbo.get('pbo') if pbo['status'] == 'ok' else None
        results[key]['gate'] = evaluate_gates(results[key])
    return {'trials': results, 'weekly_grid': week_starts, 'weekly_returns': series,
            'folds': folds, 'trial_log_hash': log_hash, 'pbo': pbo}
