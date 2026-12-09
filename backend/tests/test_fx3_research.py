from backend.app import fx1_research as fx1
from backend.app import fx3_research as fx

M = fx.M15
COST = {'commission': 2.5, 'contract_size': 100000, 'conv': lambda s, t: 1.0, 'slip_bps': 2.0}

def b(t, o, h, l, c, sp=0.0001):
    s = sp / 2
    return fx1.B(t, (o - s, h - s, l - s, c - s), (o + s, h + s, l + s, c + s))

def seq(rows, t0=0):
    return [b(t0 + i * M, *r) for i, r in enumerate(rows)]

def test_scan_stop_first_when_same_bar_touches_both():
    bars = seq([(1.1, 1.1, 1.1, 1.1), (1.1, 1.103, 1.097, 1.1)])
    px, t, why, k, amb = fx.scan(bars, 1, 1, 1.098, 1.102, 10 * M)
    assert why == 'stop' and amb and k == 1
    px, t, why, k, amb = fx.scan(bars, 1, 1, 1.098, 1.102, 10 * M, stop_first=False)
    assert why == 'target' and amb

def test_scan_resolves_order_across_m15_bars_where_h4_would_not():
    # target bar comes first (bar 1), stop later (bar 2): one H4 bar would say stop-first; M15 says target
    bars = seq([(1.1, 1.1, 1.1, 1.1), (1.1, 1.103, 1.1, 1.102), (1.102, 1.102, 1.096, 1.097)])
    px, t, why, k, amb = fx.scan(bars, 0, 1, 1.098, 1.102, 10 * M)
    assert why == 'target' and k == 1 and not amb

def test_short_stop_gap_fills_at_worse():
    bars = seq([(1.1, 1.1, 1.1, 1.1), (1.105, 1.106, 1.104, 1.105)])
    px, *_ = fx.scan(bars, 1, -1, 1.102, None, 10 * M)
    assert px >= 1.105

def test_entry_bars_requires_complete_h4():
    full = seq([(1.1, 1.1, 1.1, 1.1)] * fx.PER_H4)
    assert fx.entry_bars(full, fx.index(full), 0) == 0
    gap = full[:5] + full[6:]
    assert fx.entry_bars(gap, fx.index(gap), 0) is None

def test_trade_costs_waterfall_adds_up():
    bars = seq([(1.1, 1.1, 1.1, 1.1), (1.1, 1.103, 1.1, 1.102)])
    t = fx.trade_at('EURUSD', 'x', 1, bars, 0, 1.1, 1.098, 1.102, 10 * M, COST, 'zone', 'kangaroo')
    assert abs(t['net_R'] - (t['gross_R'] + t['spread_R'] + t['commission_R'] + t['swap_R'] + t['slippage_R'])) < 1e-12
    assert t['reason'] == 'target' and t['gross_R'] > 0
