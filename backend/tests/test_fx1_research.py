from datetime import date

import pytest

from backend.app import fx1_research as fx

COST = {'commission': 2.5, 'contract_size': 100000, 'conv': lambda s, t: 1.0, 'slip_bps': 2.0}


def bar(t, c, spread=0.0001, o=None, h=None, l=None):
    o = c if o is None else o
    h = max(o, c) + 0.00005 if h is None else h
    l = min(o, c) - 0.00005 if l is None else l
    return fx.B(t, (o - spread / 2, h - spread / 2, l - spread / 2, c - spread / 2), (o + spread / 2, h + spread / 2, l + spread / 2, c + spread / 2))


def day_bars(d, prices):
    """M15 bars from 8h before Tokyo 09:00 to 10h after London 08:00; prices(t)->close."""
    t0, t1, _ = fx.session_bounds(d)
    return [bar(t, prices(t)) for t in range(t0 - 28 * 3600 // 1 - (t0 - 28 * 3600) % 900, t1 + 10 * 3600, 900)]


def test_session_bounds_dst_aware():
    w = fx.session_bounds(date(2025, 1, 15))  # London GMT: 08:00 UTC
    s = fx.session_bounds(date(2025, 7, 15))  # London BST: 07:00 UTC
    assert w[1] % 86400 == 8 * 3600 and s[1] % 86400 == 7 * 3600
    assert w[0] % 86400 == 0 and s[0] % 86400 == 0  # Tokyo 09:00 = 00:00 UTC, no DST


def test_h1_long_breakout_stop_is_range_low():
    d = date(2025, 3, 5)  # Wednesday
    t0, t1, _ = fx.session_bounds(d)
    def px(t):
        if t < t0: return 1.0 + 0.0004 * (((t // 900) % 4) - 1.5) / 1.5  # warmup wiggle for ATR
        if t < t1: return 1.0 + 0.0003 * (((t // 900) % 2) * 2 - 1)
        return 1.0 + 0.0008 + 0.0004 * ((t - t1) // 900)  # grind up after London open
    bars = day_bars(d, px)
    med = {h: 0.00001 for h in range(24)}
    trades, sk = fx.h1_trades('EURUSD', bars, {'entry_window_hours': 2, 'target_R': 1.5}, med, COST)
    assert len(trades) == 1 and trades[0]['side'] == 1
    t = trades[0]
    assert t['stop'] < 1.0 and t['t_entry'] >= t1 and t['r_dist'] == pytest.approx(t['entry'] - t['stop'])
    assert t['gross_R'] > t['net_R'] and t['commission_R'] < 0 and t['spread_R'] < 0


def test_h1_skips_when_range_below_3x_spread():
    d = date(2025, 3, 5)
    bars = day_bars(d, lambda t: 1.0 + 0.00001 * ((t // 900) % 2))
    trades, sk = fx.h1_trades('EURUSD', bars, {'entry_window_hours': 2, 'target_R': 1.5}, {h: 0.01 for h in range(24)}, COST)
    assert trades == [] and sk


def test_stop_before_target_same_bar_and_gap_fill():
    bars = [bar(0, 1.0), fx.B(900, (1.0, 1.05, 0.90, 1.0), (1.0001, 1.0501, 0.9001, 1.0001)), bar(1800, 1.0)]
    t = fx.make_trade('EURUSD', 'x', 1, bars, 0, 0.95, 1.04, 99999, COST)
    assert t['reason'] == 'stop' and t['exit'] <= 0.95  # both hit in one bar -> stop first


def test_net_equals_waterfall_sum():
    bars = [bar(i * 900, 1.0 + 0.001 * i) for i in range(5)]
    t = fx.make_trade('EURUSD', 'x', 1, bars, 0, 0.99, None, 4 * 900, COST)
    assert t['net_R'] == pytest.approx(t['gross_R'] + t['spread_R'] + t['commission_R'] + t['slippage_R'] + t['swap_R'])
    assert t['commission_R'] == pytest.approx(-2 * 2.5 / 100000 / t['r_dist'])


def test_cutoff_never_exceeds_holdout():
    with pytest.raises(ValueError):
        fx.load_bars(':memory:', 'EURUSD', 'M15', cutoff=fx.CUTOFF + 1)


def test_usd_leg():
    assert (fx.usd_leg('EURUSD', 1), fx.usd_leg('USDJPY', 1), fx.usd_leg('EURJPY', 1), fx.usd_leg('USDJPY', -1)) == (-1, 1, 0, -1)
