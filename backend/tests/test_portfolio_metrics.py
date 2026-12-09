from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.portfolio_metrics import (portfolio_metrics, paired_comparison, selection_statistics,
                                   slippage_replays, evaluate_harness_gates, evaluate_research_gates)
from app.research_validation import Decision, Trial, TrialLog
from app.portfolio_simulator import Bar


def result(values=(100, 80, 110)):
    return {'curve': [{'timestamp': i * 900, 'equity': value} for i, value in enumerate(values)],
            'coverage': {'missing_marks': 0}, 'weekly': [], 'monthly': []}


def test_mtm_cluster_and_missing_evidence():
    decisions = [Decision('a', '1', 'BTC_USDT', 1, 1, 1, 10, r_multiple=1),
                 Decision('b', '1', 'ETH_USDT', 1, 2, 2, 9, outcome='censored', r_multiple=None)]
    metrics = portfolio_metrics(result(), result((100, 90, 101)), result((100, 90, 99)), decisions=decisions)
    assert metrics['max_drawdown_pct']['value'] == pytest.approx(20)
    assert metrics['clusters']['total'] == 1
    assert metrics['clusters']['censored'] == 1
    assert metrics['clusters']['countable'] == 0
    assert metrics['net_return']['2x'] == pytest.approx(.01)
    assert portfolio_metrics(result(), decisions=None)['clusters']['status'] == 'insufficient'
    missing = result((100, None, 110))
    assert portfolio_metrics(missing)['max_drawdown_pct']['status'] == 'unavailable'


def test_paired_bootstrap_and_week_alignment():
    start = int(datetime(2025, 1, 6, tzinfo=timezone.utc).timestamp())
    def rows(value):
        return [{'start': start + i * 604800, 'end': start + (i + 1) * 604800,
                 'status': 'ok', 'return': value} for i in range(16)]
    a, b = {'weekly': rows(.02)}, {'weekly': rows(.01)}
    x = paired_comparison(a, b)
    assert x == paired_comparison(a, b)
    assert x['4']['ci_low'] == pytest.approx(.01)
    assert x['8']['status'] == 'ok'
    b['weekly'][1]['status'] = 'unavailable'
    assert paired_comparison(a, b)['4']['status'] == 'insufficient'


def test_trial_statistics_success_and_missing():
    start = datetime(2025, 1, 6, tzinfo=timezone.utc)
    bounds = [(int((start + timedelta(weeks=i)).timestamp()), int((start + timedelta(weeks=i+1)).timestamp())) for i in range(16)]
    log = TrialLog()
    results = []
    for i in range(102):
        tid = f'trial:{i}'
        vals = tuple(((j % 5) - 2) * .001 + i * j * .000001 for j in range(16))
        log.add(Trial(tid, str(i), oos_returns=vals, periods_per_year=52))
        results.append({'id': tid, 'status': 'ok', 'result': {'weekly': [
            {'start': a, 'end': b, 'status': 'ok', 'return': v} for (a, b), v in zip(bounds, vals)]}})
    log.lock()
    stats = selection_statistics(log, results, 'trial:0')
    assert stats['status'] == 'ok'
    assert stats['n_trials'] == 102
    results[1]['result']['weekly'][0]['return'] += .5
    assert selection_statistics(log, results, 'trial:0')['status'] == 'insufficient'
    results[1]['result']['weekly'][0]['status'] = 'unavailable'
    assert selection_statistics(log, results, 'trial:0')['status'] == 'insufficient'


def test_gates_fail_closed():
    names = ['blocks', 'donchian_ts_momentum', 'ema_pullback', 'bb_squeeze_breakout', 'rsi2_mean_reversion']
    assert evaluate_harness_gates(plugin_ids=names)['status'] == 'insufficient'
    assert evaluate_harness_gates(reproducible=False, plugin_ids=names)['status'] == 'fail'
    metrics = {'clusters': {'status': 'ok', 'countable': 100}, 'full_weeks': 52,
               'net_return': {'base': .1, '2x': .05}, 'max_drawdown_pct': {'status': 'ok', 'value': 20}}
    ci = {'4': {'status': 'ok', 'ci_low': .001}}
    assert evaluate_research_gates(metrics, ci, {'status': 'ok', 'dsr': .95, 'pbo': .1}, integrity=True)['status'] == 'pass'
    assert evaluate_research_gates(metrics, ci, {}, integrity=True)['status'] == 'insufficient'
    metrics['net_return']['base'] = -.1
    assert evaluate_research_gates(metrics, ci, {}, integrity=True)['status'] == 'fail'


def test_stress_replays_recalculate_slippage():
    bar = Bar(0, 'A', (100,101,99,100), (100,101,99,100), 1,1,1,1,100,0,.001,.1)
    with patch('app.portfolio_metrics.run_portfolio', side_effect=lambda bars, *args: bars[0].slippage):
        assert slippage_replays([bar]) == {'1': .001, '2': .002, '3': .003}
