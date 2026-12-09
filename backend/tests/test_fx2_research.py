import importlib.util
from pathlib import Path

from backend.app import fx1_research as fx1
from backend.app import fx2_research as fx

H = fx.H4
COST = {'commission': 2.5, 'contract_size': 100000, 'conv': lambda s, t: 1.0, 'slip_bps': 2.0}


def bar(i, o, h, l, c, spread=0.0001):
    s = spread / 2
    return fx1.B(i * H, (o - s, h - s, l - s, c - s), (o + s, h + s, l + s, c + s))


def flat(n, p=1.1000, rng=0.0020):
    return [bar(i, p, p + rng / 2, p - rng / 2, p) for i in range(n)]


def test_fractal_not_lookahead():
    bars = flat(30)
    bars[10] = bar(10, 1.1, 1.2, 1.09, 1.1)  # lone spike high
    fr = fx.fractals(bars, 5)
    hs = [f for f in fr if f[2] == 'H']
    assert hs and hs[0][3] == 10 and hs[0][0] == 15  # confirmed only after bar 15 closes
    assert fx.active_zones(fr, fx.atr_series(bars), 14) == []  # invisible at bar 14
    assert any(z[2] == 'H' for z in fx.active_zones(fr, fx.atr_series(bars), 15))


def test_prereg_n_941_and_four_trials():
    p = Path(__file__).resolve().parents[2] / 'scripts' / 'fx2_prereg_lock.py'
    s = importlib.util.spec_from_file_location('fx2p', p)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    assert sum(m.PRIOR.values()) + len(m.TRIALS) == 941 and len(m.TRIALS) == 4
    assert m.trial_log().locked_hash


def _support_world():
    """Flat range, swing low at bar 20 (support), bars 21..40 above; then a bullish kangaroo tail at bar 45 into the zone."""
    bars = flat(60)
    for i in range(10, 31):
        bars[i] = bar(i, 1.1, 1.1010, 1.0990, 1.1)
    bars[20] = bar(20, 1.1, 1.1010, 1.0900, 1.1)  # swing low 1.0900
    return bars


def test_kangaroo_long_triggers_and_entry_is_stop_order():
    bars = _support_world()
    atr = fx.atr_series(bars)
    fr = fx.fractals(bars)
    j = 50
    bars[j - 1] = bar(j - 1, 1.0960, 1.0965, 1.0935, 1.0950)  # prior bar contains tail open/close
    bars[j] = bar(j, 1.0950, 1.0955, 1.0895, 1.0953)  # long lower tail into zone, open/close top third
    atr = fx.atr_series(bars)
    zones = fx.active_zones(fr, atr, j)
    sig = fx.kangaroo(bars, j, zones, atr)
    assert sig and sig[0] == 1 and sig[2] > 1.0950  # trigger above tail high
    # next bar does not reach trigger => no trade
    bars[j + 1] = bar(j + 1, 1.0950, 1.0952, 1.0940, 1.0945)
    out, sk = fx.trades_for('EURUSD', bars[:j + 2], {'id': 'A', 'kind': 'kangaroo', 'd1': False}, COST)
    assert out == [] and sk.get('stop_order_not_triggered', 0) >= 1


def test_stop_before_target_same_bar_and_gap_fill():
    bars = flat(5)
    bars[1] = bar(1, 1.1, 1.1060, 1.0940, 1.1)  # both stop (1.09) and target hit? stop at 1.0950, tgt 1.1050
    px, _, reason, _ = fx1._scan(bars, 1, 1, 1.0950, 1.1050, 99 * H)
    assert reason == 'stop'
    t = fx._trade_from_fill('EURUSD', 'x', 1, bars, 1, 1.1000, 1.0950, 1.1050, 99 * H, COST, 'zone', 'kangaroo')
    assert t['reason'] == 'stop' and t['gross_R'] < 0
    assert abs(t['net_R'] - (t['gross_R'] + t['spread_R'] + t['commission_R'] + t['slippage_R'])) < 1e-12


def test_cost_filter_blocks_wide_cost_vs_small_r():
    bars = _support_world()
    j = 50
    bars[j - 1] = bar(j - 1, 1.0960, 1.0965, 1.0935, 1.0950)
    bars[j] = bar(j, 1.0950, 1.0955, 1.0895, 1.0953)
    bars[j + 1] = bar(j + 1, 1.0954, 1.1100, 1.0950, 1.1050)  # triggers
    big_cost = {**COST, 'commission': 500.0}  # absurd commission => (spread+comm)/R >= 10%
    out, sk = fx.trades_for('EURUSD', bars[:j + 2], {'id': 'A', 'kind': 'kangaroo', 'd1': False}, big_cost)
    assert out == [] and sk.get('cost_filter', 0) == 1


def test_d1_trend_uses_closed_days_only():
    def world(last_close):
        bars = []
        for d in range(80):
            for k in range(6):
                p = 1.0 + 0.001 * d if d < 79 else last_close
                bars.append(fx1.B(d * 86400 + k * H, (p,) * 4, (p,) * 4))
        return bars
    up, crash = fx.d1_trend(world(1.079)), fx.d1_trend(world(0.5))
    last_day = 79 * 86400
    assert up[last_day] == 1 and crash[last_day] == 1  # day-79 close must not affect day-79 decisions
    assert up[last_day + 86400] == 1 and crash[last_day + 86400] != 1  # it only applies from the next day
