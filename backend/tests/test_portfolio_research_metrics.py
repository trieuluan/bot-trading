from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.app.portfolio_research_metrics import (
    max_drawdown,
    paired_block_bootstrap,
    periodic_returns,
    research_gate,
    trial_statistics,
)

UTC = timezone.utc
MON = datetime(2024, 1, 1, tzinfo=UTC)


def test_week_month_boundaries_and_missing_marks():
    marks = [(MON, 100), (MON + timedelta(days=1), 120),
             (MON + timedelta(days=7), 110), (MON + timedelta(days=14), None),
             (datetime(2024, 2, 1, tzinfo=UTC), 130)]
    weekly = periodic_returns(marks, MON, MON + timedelta(days=14), frequency='weekly')
    assert weekly[0]['return'] == pytest.approx(.1)
    assert weekly[1]['status'] == 'unavailable'
    monthly = periodic_returns(marks, MON, datetime(2024, 2, 1, tzinfo=UTC), frequency='monthly')
    assert monthly[0]['status'] == 'unavailable'
    assert periodic_returns([(MON + timedelta(seconds=1), 100), (MON + timedelta(days=7), 110)], MON, MON + timedelta(days=7), frequency='weekly')[0]['return'] is None
    with pytest.raises(ValueError):
        periodic_returns(marks, MON + timedelta(days=1), MON + timedelta(days=7), frequency='weekly')


def test_drawdown_uses_intraperiod_marks_and_refuses_gaps():
    marks = [(MON, 100), (MON + timedelta(days=1), 120), (MON + timedelta(days=2), 90), (MON + timedelta(days=7), 110)]
    assert max_drawdown(marks)['max_drawdown'] == pytest.approx(.25)
    assert max_drawdown(marks + [(MON + timedelta(days=8), None)])['status'] == 'unavailable'


def test_bootstrap_is_paired_deterministic_and_requires_complete_weeks():
    left = periodic_returns([(MON + timedelta(days=7*i), 100 * 1.01**i) for i in range(17)], MON, MON + timedelta(days=112), frequency='weekly')
    right = periodic_returns([(MON + timedelta(days=7*i), 100) for i in range(17)], MON, MON + timedelta(days=112), frequency='weekly')
    result = paired_block_bootstrap(left, right, samples=100)
    assert result == paired_block_bootstrap(left, right, samples=100)
    assert result['ci_low'] == pytest.approx(.01)
    assert paired_block_bootstrap(left[:7], right[:7])['status'] == 'insufficient'
    right[2]['status'] = 'unavailable'
    assert paired_block_bootstrap(left, right)['status'] == 'insufficient'


def test_incomplete_trial_log_never_claims_dsr_pbo():
    trials = [SimpleNamespace(trial_id='a', status='ok', oos_returns=(.1, .2)), SimpleNamespace(trial_id='b', status='failed', oos_returns=())]
    class Log(list):
        locked_hash = 'locked'
    result = trial_statistics(Log(trials), selected_id='a', weekly_boundaries={}, expected_trials=2)
    assert (result['status'], result['n_trials'], result['n_failed'], result['dsr'], result['pbo']) == ('insufficient', 2, 1, None, None)


def test_gate_never_goes_live_and_fails_before_insufficient():
    args = dict(clusters=100, weeks=52, base_return=.1, stress_return=.05, maxdd=.2, paired_ci=.001, dsr=.9, pbo=.2, integrity=True)
    assert research_gate(**args)['status'] == 'pass'
    assert research_gate(**args)['live_eligible'] is False
    assert research_gate(**{**args, 'dsr': None})['status'] == 'insufficient'
    assert research_gate(**{**args, 'dsr': None, 'stress_return': 0})['status'] == 'fail'
