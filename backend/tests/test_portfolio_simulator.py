from dataclasses import replace

import pytest

from backend.app.portfolio_simulator import Bar, Carry, Signal, simulate_portfolio
from backend.app.risk_admission import Exposure


def bar(t, symbol="EURUSD", *, bid=(100, 101, 99, 100), ask=(100, 101, 99, 100), **kwargs):
    return Bar(t, symbol, bid, ask, 1, 1, 1, 1, 1000, 0.001, 0, 0.1, **kwargs)


def test_next_open_gap_stop_fee_and_carry():
    bars = [bar(10), bar(20), bar(30, bid=(90, 92, 89, 91), ask=(90, 92, 89, 91))]
    result = simulate_portfolio(bars, [Signal(10, 'EURUSD', 1, 95, 110)], [Carry(30, 'EURUSD', -1)])
    trade = result['trades'][0]
    assert trade['opened_at'] == 20
    assert trade['exit'] == 90
    assert trade['reason'] == 'stop'
    assert trade['carry'] == -trade['size']
    assert result['cash'] == pytest.approx(10000 + trade['pnl'])


def test_stop_wins_over_target_and_spread_is_not_charged_twice():
    b = bar(20, bid=(99, 111, 94, 100), ask=(100, 112, 95, 101))
    result = simulate_portfolio([bar(10), b], [Signal(10, 'EURUSD', 1, 95, 110)])
    assert result['trades'][0]['exit'] == 95
    assert result['trades'][0]['reason'] == 'stop'
    assert result['trades'][0]['entry'] == 100


def test_concurrent_orders_share_risk_and_overlap():
    bars = [bar(t, symbol) for t in (10, 20) for symbol in ('A', 'B')]
    signals = [Signal(10, 'B', 1, 90), Signal(10, 'A', 1, 90), Signal(10, 'A', 1, 90, strategy='other')]
    result = simulate_portfolio(bars, signals)
    assert len(result['positions']) == 2
    assert result['curve'][-1]['risk'] <= 400
    assert result['positions']['A']['size'] == 4
    assert any(reason == 'overlap_or_stale_equity' for _, _, reason in result['rejected'])


def test_missing_marks_block_entries_and_make_equity_unavailable():
    bars = [bar(10, 'A'), bar(20, 'A'), bar(30, 'B'), bar(40, 'B')]
    result = simulate_portfolio(bars, [Signal(10, 'A', 1, 90), Signal(30, 'B', 1, 90)])
    assert result['equity'] is None
    assert 'B' not in result['positions']
    assert (30, 'B', 'daily_halt') in result['rejected']


def test_invalid_inputs_and_duplicate_bars_fail_closed():
    with pytest.raises(ValueError):
        simulate_portfolio([bar(10), bar(10)], [])
    with pytest.raises(ValueError):
        simulate_portfolio([replace(bar(10), conversion=0)], [])
    with pytest.raises(ValueError):
        simulate_portfolio([bar(10)], [Signal(10, 'EURUSD', 1, float('nan'))])


def test_pending_exposures_beta_and_notional_block_entries():
    bars = [bar(t, symbol) for t in (10, 20) for symbol in ('A', 'B', 'C', 'D')]
    signals = [Signal(10, symbol, 1, 90) for symbol in ('A', 'B', 'C', 'D')]
    result = simulate_portfolio(bars, signals, pending_exposures=[Exposure('OTHER', 'long', 10, 100)])
    assert len(result['positions']) == 2
    assert any(reason == 'BTC-beta direction limit' for _, _, reason in result['rejected'])
    result = simulate_portfolio(bars, signals[:1], pending_exposures=[Exposure('OTHER', 'short', 10, 19900)])
    assert any(reason == 'gross notional limit' for _, _, reason in result['rejected'])


def test_daily_loss_latches_after_carry_and_never_auto_resets():
    bars = [bar(t, symbol) for t in (10, 20, 30, 86410, 86420) for symbol in ('A', 'B')]
    signals = [Signal(10, 'A', 1, 90), Signal(86410, 'B', 1, 90)]
    result = simulate_portfolio(bars, signals, [Carry(30, 'A', -200)])
    assert result['halted']
    assert (86410, 'B', 'daily_halt') in result['rejected']
    assert 'A' in result['positions']


def test_event_between_bars_does_not_expire_pending_signal():
    result = simulate_portfolio([bar(10), bar(20)], [Signal(10, 'EURUSD', 1, 90)], [Carry(15, 'EURUSD', -1)])
    assert result['positions']['EURUSD']['opened_at'] == 20


def test_signal_reserves_immediately_and_releases_missing_next_bar():
    bars = [bar(10, 'A'), bar(10, 'B'), bar(20, 'B'), bar(30, 'A')]
    signals = [Signal(10, 'A', 1, 90), Signal(15, 'A', 1, 90), Signal(20, 'B', 1, 90)]
    result = simulate_portfolio(bars, signals, max_age=10, beta_limit=1)
    assert result['curve'][0]['risk'] > 0
    assert (15, 'A', 'overlap_or_stale_equity') in result['rejected']
    assert (20, 'A', 'missing_next_bar') in result['rejected']
    assert (30, 'B', 'missing_next_bar') in result['rejected']


def test_fill_gap_does_not_increase_reserved_size_and_rechecks_risk():
    result = simulate_portfolio([bar(10), bar(20, bid=(105, 106, 104, 105), ask=(105, 106, 104, 105))],
                                [Signal(10, 'EURUSD', 1, 90)])
    assert result['positions']['EURUSD']['size'] == 2
    assert result['positions']['EURUSD']['risk'] <= result['curve'][0]['risk']


def test_signal_without_fresh_symbol_mark_cannot_reserve():
    result = simulate_portfolio([bar(10, 'A'), bar(20, 'B')], [Signal(20, 'A', 1, 90)])
    assert (20, 'A', 'overlap_or_stale_equity') in result['rejected']
    assert not result['positions']
