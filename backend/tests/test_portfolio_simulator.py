from dataclasses import replace

import pytest

from backend.app.portfolio_simulator import Bar, Carry, Signal, simulate_portfolio
from backend.app.risk_admission import Exposure


def bar(t, symbol="EURUSD", *, bid=(100, 101, 99, 100), ask=(100, 101, 99, 100), **kwargs):
    return Bar(t, symbol, bid, ask, 1, 1, 1, 1, 1000, 0.001, 0, 0.1, **kwargs)


def test_forex_close_signal_fills_same_timestamp_open():
    bars = [bar(0, bid=(100, 101, 99, 100), ask=(101, 102, 100, 101)),
            bar(14400, bid=(102, 103, 101, 102), ask=(103, 104, 102, 103))]
    result = simulate_portfolio(bars, [Signal(14400, 'EURUSD', 1, 95, 110)],
                                bar_duration=14400, scheduled_forex=True)
    assert result['positions']['EURUSD']['opened_at'] == 14400
    assert result['positions']['EURUSD']['entry'] == 103


def test_forex_next_open_short_and_invalid_setup():
    bars = [bar(0, bid=(100, 101, 99, 100), ask=(101, 102, 100, 101)),
            bar(14400, bid=(102, 103, 101, 102), ask=(103, 104, 102, 103))]
    result = simulate_portfolio(bars, [Signal(14400, 'EURUSD', -1, 108, 95)],
                                bar_duration=14400, scheduled_forex=True)
    assert result['positions']['EURUSD']['entry'] == 102
    rejected = simulate_portfolio(bars, [Signal(14400, 'EURUSD', 1, 104, 110)],
                                  bar_duration=14400, scheduled_forex=True)
    assert not rejected['positions']
    assert any(reason == 'invalid_stop_or_target' for _, _, reason in rejected['rejected'])


def test_forex_missing_bar_does_not_skip_entry_or_open_position():
    bars = [bar(0), bar(28800)]
    result = simulate_portfolio(bars, [Signal(14400, 'EURUSD', 1, 95, 110)],
                                bar_duration=14400, scheduled_forex=True)
    assert not result['positions']
    assert any(reason == 'missing_next_bar' for _, _, reason in result['rejected'])
    with pytest.raises(ValueError, match='missing scheduled forex quote'):
        simulate_portfolio([bar(0), bar(14400), bar(43200)], [Signal(14400, 'EURUSD', 1, 95, 110)],
                           bar_duration=14400, scheduled_forex=True)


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


def test_causal_callback_exit_and_signal_budget():
    seen = []
    def callback(timestamp, bars, positions):
        seen.append((timestamp, bars['EURUSD'].bid[3], dict(positions)))
        if timestamp == 20:
            return [Signal(timestamp, 'EURUSD', 1, 90, strategy='owner', risk_fraction=0.00125)], []
        return [], ['EURUSD'] if timestamp >= 40 and positions else []

    bars = [bar(t) for t in (10, 20, 30, 40, 50)]
    result = simulate_portfolio(bars, [], on_close=callback, bar_duration=10)
    trade = result['trades'][0]
    assert seen[0][0] == 20
    assert not seen[1][2]
    assert seen[2][2]['EURUSD']['strategy'] == 'owner'
    assert trade['opened_at'] == 30
    assert trade['closed_at'] == 50
    assert trade['reason'] == 'exit_signal'
    assert trade['risk'] <= 12.5
    assert result['cash'] == pytest.approx(10000 + trade['pnl'])


def test_causal_close_cannot_see_future_ohlc():
    bars = [bar(10), bar(20, bid=(100, 120, 99, 120), ask=(100, 120, 99, 120)), bar(30)]
    result = simulate_portfolio(bars, [Signal(20, 'EURUSD', 1, 90)], bar_duration=10)
    assert result['positions']['EURUSD']['opened_at'] == 30
    assert result['positions']['EURUSD']['size'] == 4


@pytest.mark.parametrize('strategy', ['donchian_ts_momentum', 'rsi2_mean_reversion'])
def test_plugin_exit_uses_position_snapshot(strategy):
    from backend.app.market import Candle
    from backend.app.strategies import donchian_ts_momentum, rsi2_mean_reversion
    plugin = {'donchian_ts_momentum': donchian_ts_momentum, 'rsi2_mean_reversion': rsi2_mean_reversion}[strategy]
    candles = [Candle(i * 86400, 100, 101, 99, 100, 1) for i in range(200)]
    candles[-1] = Candle(199 * 86400, 100, 101, 79, 80, 1)
    snapshots = []
    def callback(timestamp, closed, positions):
        if timestamp == 20:
            return [Signal(timestamp, 'EURUSD', 1, 70, strategy=strategy)], []
        if positions:
            position = positions['EURUSD']
            held = (timestamp - position['opened_at']) // 10
            snapshots.append(held)
            context = {'interval': 86400, 'config': plugin.config_schema,
                       'position': 'long', 'bars_held': held, 'size': 1, 'as_of': timestamp}
            return [], ['EURUSD'] if plugin.evaluate(candles, context)['exit_signal'] else []
        return [], []
    result = simulate_portfolio([bar(t) for t in range(10, 150, 10)], [], on_close=callback, bar_duration=10)
    assert snapshots
    assert result['trades'][0]['strategy'] == strategy
    assert result['trades'][0]['reason'] == 'exit_signal'
    assert result['trades'][0]['closed_at'] > result['trades'][0]['opened_at']
    assert result['cash'] == pytest.approx(10000 + result['trades'][0]['pnl'])


def test_legacy_matches_original_simulator_without_callback():
    import subprocess
    import sys
    import types
    source = subprocess.check_output(['git', 'show', 'ab519bd:backend/app/portfolio_simulator.py'], text=True)
    name = 'backend.app._portfolio_simulator_before_port1'
    module = types.ModuleType(name)
    module.__package__ = 'backend.app'
    sys.modules[name] = module
    try:
        exec(compile(source, name, 'exec'), module.__dict__)
        old_bars = [module.Bar(**b.__dict__) for b in (bar(10), bar(20), bar(30))]
        old = module.simulate_portfolio(old_bars, [module.Signal(10, 'EURUSD', 1, 95)])
        new = simulate_portfolio([bar(10), bar(20), bar(30)], [Signal(10, 'EURUSD', 1, 95)])
        assert old == new
    finally:
        del sys.modules[name]


def test_new_reservation_counts_when_old_reservation_fills():
    def callback(t, closed, positions):
        if t == 20:
            return [Signal(t, 'A', 1, 90)], []
        if t == 30:
            return [Signal(t, 'B', 1, 90)], []
        return [], []
    bars = [bar(t, symbol) for t in (10, 20, 30, 40) for symbol in ('A', 'B')]
    result = simulate_portfolio(bars, [], on_close=callback, bar_duration=10, beta_limit=1)
    assert len(result['positions']) == 1
    assert any(reason == 'BTC-beta direction limit' for _, _, reason in result['rejected'])


def test_callback_halt_and_double_slippage_reconcile():
    def callback(t, closed, positions):
        if t == 20:
            return [Signal(t, 'EURUSD', 1, 90, strategy='test')], []
        return [], []
    bars = [replace(bar(t), slippage=.002) for t in (10, 20, 30, 40, 50)]
    result = simulate_portfolio(bars, [], [Carry(40, 'EURUSD', -200)], on_close=callback, bar_duration=10)
    assert result['halted']
    assert result['positions']['EURUSD']['entry'] == pytest.approx(100.2)
    assert result['cash'] == pytest.approx(10000 - result['fees'] - 200 * result['positions']['EURUSD']['size'])
    gap = replace(bar(40, bid=(80, 81, 79, 80), ask=(80, 81, 79, 80)), slippage=.002)
    stopped = simulate_portfolio(bars[:3] + [gap], [], on_close=callback, bar_duration=10)
    assert stopped['trades'][0]['exit'] == pytest.approx(80 * (1 - .002))
    assert stopped['cash'] == pytest.approx(10000 + stopped['trades'][0]['pnl'])


def test_callback_same_symbol_priority_and_shared_budget():
    def callback(timestamp, closed, positions):
        if timestamp == 20:
            return [Signal(20, 'A', 1, 90, strategy='z', risk_fraction=.00125),
                    Signal(20, 'A', 1, 90, strategy='a', risk_fraction=.00125),
                    Signal(20, 'B', -1, 110, strategy='b', risk_fraction=.00125)], []
        return [], []
    result = simulate_portfolio([bar(t, s) for t in (10, 20, 30) for s in ('A', 'B')], [], on_close=callback, bar_duration=10)
    assert result['positions']['A']['strategy'] == 'a'
    assert sum(p['risk'] for p in result['positions'].values()) <= 25
    assert any(reason == 'overlap_or_stale_equity' for _, _, reason in result['rejected'])


def test_strict_defaults_toggle():
    with pytest.raises(ValueError):
        simulate_portfolio([bar(10)], [], risk_fraction=0.006, strict_defaults=True)  # locked PORT: old ceilings
    with pytest.raises(ValueError):
        simulate_portfolio([bar(10)], [], risk_fraction=0.006, beta_limit=1.5)  # absurd values still rejected
    simulate_portfolio([bar(10)], [], risk_fraction=0.006, risk_cap=0.05, beta_limit=5, notional_limit=4)  # UI mode

def test_callback_validation_and_signal_cap():
    with pytest.raises(ValueError):
        simulate_portfolio([bar(10)], [], on_close=lambda *args: ([], []))
    with pytest.raises(ValueError):
        simulate_portfolio([bar(10)], [Signal(10, 'EURUSD', 1, 90, risk_fraction=0.006)])
    with pytest.raises(ValueError):
        simulate_portfolio([bar(10)], [], bar_duration=10,
                           on_close=lambda *args: ([Signal(10, 'EURUSD', 1, 90)], []))
