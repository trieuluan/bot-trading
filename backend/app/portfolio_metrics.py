"""PORT1 exploratory portfolio metrics; inputs are offline replay results."""
from dataclasses import replace
from datetime import datetime, timezone
import math

from .portfolio_research import run_portfolio
from .portfolio_research_metrics import paired_block_bootstrap, trial_statistics, research_gate
from .research_validation import cluster_decisions, max_drawdown_pct


def _weekly(rows):
    return [{**r, 'start': datetime.fromtimestamp(r['start'], timezone.utc),
             'end': datetime.fromtimestamp(r['end'], timezone.utc)} for r in rows]


def paired_comparison(regime, equal):
    """Paired moving-block percentile intervals; weeks must be synchronized."""
    left, right = _weekly(regime.get('weekly', [])), _weekly(equal.get('weekly', []))
    return {str(size): paired_block_bootstrap(left, right, block_size=size, samples=10000, seed=2026)
            for size in (4, 8)}


def portfolio_metrics(base, stress2=None, stress3=None, *, decisions=None):
    """Compute MTM metrics; absent decision provenance is not an empty sample."""
    curve = base.get('curve', [])
    coverage = base.get('coverage', {})
    marks = [row.get('equity') for row in curve]
    dd = max_drawdown_pct(marks) if coverage.get('missing_marks') == 0 else {
        'status': 'unavailable', 'value': None, 'reason': 'missing marks or coverage'}
    if decisions is None:
        clusters = {'status': 'insufficient', 'total': None, 'censored': None, 'countable': None}
    else:
        grouped = cluster_decisions(decisions, merge_strategies=True)
        clusters = {'status': 'ok', 'total': len(grouped),
                    'censored': sum(c.outcome == 'censored' for c in grouped),
                    'countable': sum(c.counts for c in grouped)}
    def net(result):
        if not result or result.get('coverage', {}).get('missing_marks') != 0:
            return None
        points = result.get('curve', [])
        if not points or any(row.get('equity') is None for row in points):
            return None
        initial, final = points[0]['equity'], points[-1]['equity']
        if not isinstance(initial, (int, float)) or isinstance(initial, bool) or not math.isfinite(initial) or initial <= 0 or not isinstance(final, (int, float)) or isinstance(final, bool) or not math.isfinite(final):
            return None
        return final / initial - 1
    return {'label': 'exploratory / paper_only', 'weekly': base.get('weekly', []),
            'monthly': base.get('monthly', []), 'full_weeks': sum(r.get('status') == 'ok' for r in base.get('weekly', [])),
            'max_drawdown_pct': dd, 'clusters': clusters,
            'net_return': {'base': net(base), '2x': net(stress2), '3x': net(stress3)}}


def slippage_replays(bars, carry=(), *, selector='equal', seed=0, beta_candles=None):
    """Re-run sizing, admission and fills for each stress, never rescale PnL."""
    bars, carry = tuple(bars), tuple(carry)
    return {str(mult): run_portfolio([replace(b, slippage=b.slippage * mult) for b in bars],
                                    carry, selector, seed, beta_candles)
            for mult in (1, 2, 3)}


def selection_statistics(log, results, selected_id='regime:0'):
    """Use only complete synchronized weeks; preserve all failures in N."""
    ids = {r.get('id') for r in results}
    if len(log) != 102 or len(results) != 102 or ids != {t.trial_id for t in log}:
        return {'status': 'insufficient', 'n_trials': len(log), 'dsr': None, 'pbo': None}
    bounds = {}
    registered = {t.trial_id: t for t in log}
    for trial in results:
        if trial.get('status') != 'ok':
            continue
        rows = trial.get('result', {}).get('weekly', [])
        if (any(r.get('status') != 'ok' for r in rows) or
                tuple(r.get('return') for r in rows) != registered[trial['id']].oos_returns):
            continue
        bounds[trial['id']] = [(datetime.fromtimestamp(r['start'], timezone.utc),
                                datetime.fromtimestamp(r['end'], timezone.utc)) for r in rows]
    return trial_statistics(log, selected_id=selected_id, weekly_boundaries=bounds)


def evaluate_harness_gates(*, reproducible=None, no_lookahead=None, ledger_balanced=None,
                           admission_within_caps=None, output_complete=None, plugin_ids=None):
    required = {'blocks', 'donchian_ts_momentum', 'ema_pullback', 'bb_squeeze_breakout', 'rsi2_mean_reversion'}
    evidence = {'reproducible': reproducible, 'no_lookahead': no_lookahead,
                'ledger_balanced': ledger_balanced, 'admission_within_caps': admission_within_caps,
                'output_complete': output_complete,
                'plugins': None if plugin_ids is None else set(plugin_ids) == required}
    checks = {k: 'pass' if v is True else 'fail' if v is False else 'insufficient' for k, v in evidence.items()}
    status = 'fail' if 'fail' in checks.values() else 'insufficient' if 'insufficient' in checks.values() else 'pass'
    return {'status': status, 'checks': checks, 'label': 'exploratory / paper_only', 'live_eligible': False}


def evaluate_research_gates(metrics, comparison, statistics, *, integrity=None):
    """Gate checks require supplied evidence; only owner can approve paper."""
    clusters = metrics.get('clusters', {})
    dd = metrics.get('max_drawdown_pct', {})
    net = metrics.get('net_return', {})
    ci = comparison.get('4', {})
    return research_gate(clusters=clusters.get('countable') if clusters.get('status') == 'ok' else None,
                         weeks=metrics.get('full_weeks'), base_return=net.get('base'), stress_return=net.get('2x'),
                         maxdd=dd.get('value') / 100 if dd.get('status') == 'ok' else None,
                         paired_ci=ci.get('ci_low') if ci.get('status') == 'ok' else None,
                         dsr=statistics.get('dsr') if statistics.get('status') == 'ok' else None,
                         pbo=statistics.get('pbo') if statistics.get('status') == 'ok' else None,
                         integrity=integrity)
