"""FX3 step 1 (exploratory / paper_only): FX2 signal rules unchanged, execution replayed on M15 bid/ask.

Signals (zones, Kangaroo/Big Shadow/Last Kiss, stop, target, filters) come from fx2_research on H4 and are NOT changed.
Only the fill and the stop/target order inside candles change: the entry H4 bar and the hold window are walked with M15 bars,
so stop-vs-target order is resolved at M15 instead of "stop first on a whole H4 bar".
Pure functions over local candles. No network, no orders, no execution imports.
"""

from bisect import bisect_left

from backend.app import fx2_research as f2
from backend.app.fx1_research import H4, B, mid  # noqa: F401

M15 = 900
PER_H4 = H4 // M15

def index(m15):
    return [b.t for b in m15]

def entry_bars(m15, times, t0):
    """The PER_H4 M15 bars of the H4 bar opening at t0, or None if any is missing."""
    i = bisect_left(times, t0)
    seg = m15[i:i + PER_H4]
    if len(seg) < PER_H4 or [b.t for b in seg] != [t0 + k * M15 for k in range(PER_H4)]:
        return None
    return i

def scan(m15, i0, side, stop, target, t_end, stop_first=True):
    """M15 version of fx1._scan. Long exits at bid, short at ask; stop gaps fill at the worse of stop/open.
    stop_first=False is the optimistic bound for bars touching both levels (reported, never primary).
    Returns (price, t, reason, idx, ambiguous_bar)."""
    n, j = len(m15), i0
    while j < n and m15[j].t < t_end:
        b = m15[j]
        if side > 0:
            hit_s, hit_t = b.bid[2] <= stop, target is not None and b.bid[1] >= target
        else:
            hit_s, hit_t = b.ask[1] >= stop, target is not None and b.ask[2] <= target
        if hit_s and (stop_first or not hit_t):
            px = min(stop, b.bid[0]) if side > 0 else max(stop, b.ask[0])
            return px, b.t, 'stop', j, hit_t
        if hit_t:
            return target, b.t, 'target', j, hit_s
        j += 1
    if j < n:
        return (m15[j].bid[0] if side > 0 else m15[j].ask[0]), m15[j].t, 'time', j, False
    b = m15[-1]
    return (b.bid[3] if side > 0 else b.ask[3]), b.t, 'time_eod', n - 1, False

def trade_at(sym, tid, side, m15, k, fill, stop, target, t_end, cost, tp_kind, kind, stop_first=True):
    eb = m15[k]
    rd = abs(fill - stop)
    px, xt, reason, xk, amb = scan(m15, k, side, stop, target, t_end, stop_first)
    xb = m15[xk]
    xi = 3 if reason == 'time_eod' else 0
    half = ((eb.ask[0] - eb.bid[0]) + (xb.ask[xi] - xb.bid[xi])) / 2
    pnl = side * (px - fill)
    comm = 2 * cost['commission'] / (cost['contract_size'] * cost['conv'](sym, eb.t))
    slip = 2 * cost.get('slip_bps', 2.0) / 1e4 * fill
    t = {'symbol': sym, 'trial': tid, 'side': side, 't_entry': eb.t, 't_exit': xt, 'entry': fill, 'exit': px, 'stop': stop,
         'r_dist': rd, 'reason': reason, 'tp_kind': tp_kind, 'pattern': kind, 'exit_t': xt, 'ambiguous_bar': bool(amb),
         'same_bar_exit': xk == k,
         'gross_R': (pnl + half) / rd, 'spread_R': -half / rd, 'commission_R': -comm / rd, 'slippage_R': -slip / rd, 'swap_R': 0.0}
    t['after_spread_R'] = t['gross_R'] + t['spread_R']
    t['after_commission_R'] = t['after_spread_R'] + t['commission_R']
    t['net_R'] = t['after_commission_R'] + t['swap_R'] + t['slippage_R']
    return t

def trades_for(sym, h4, m15, trial, cost, p=f2.P):
    """Same signals as fx2_research.trades_for; execution on M15. Returns (trades, trades_optimistic_bound, skips).
    Both trade lists contain the same signals/fills; they differ only in same-M15-bar stop/target ties."""
    atr, fr = f2.atr_series(h4, p['atr_n']), f2.fractals(h4, p['fractal_n'])
    trend = f2.d1_trend(h4, p) if trial.get('d1') else None
    times = index(m15)
    out, opt, skips = [], [], {}
    def skip(k): skips[k] = skips.get(k, 0) + 1
    busy_until = -1  # time; one position per pair, flat before the next entry
    for j in range(p['fractal_n'] * 2 + p['atr_n'] + 2, len(h4) - 1):
        if atr[j] is None or h4[j + 1].t <= busy_until:
            continue
        if h4[j + 1].t - h4[j].t != H4:
            continue
        zones = f2.active_zones(fr, atr, j, p)
        if not zones:
            continue
        kind = trial['kind']
        sig = (f2.kangaroo(h4, j, zones, atr, p) if kind == 'kangaroo' else f2.big_shadow(h4, j, zones, atr, p)
               if kind == 'big_shadow' else f2.last_kiss_state(h4, atr, fr, j, p))
        if not sig:
            continue
        if not times or h4[j + 1].t < times[0]:
            skip('before_m15_history'); continue
        side, ext, trig = sig[0], sig[1], sig[2]
        if trend is not None:
            tr = f2.trend_at(trend, h4[j].t)
            if tr is None or tr != side:
                skip('d1_filter'); continue
        nb = h4[j + 1]
        i0 = entry_bars(m15, times, nb.t)
        if i0 is None:
            skip('m15_incomplete_entry_bar'); continue
        k = None
        for q in range(i0, i0 + PER_H4):
            b = m15[q]
            if (side > 0 and b.ask[1] >= trig) or (side < 0 and b.bid[2] <= trig):
                k = q; break
        if k is None:
            skip('stop_order_not_triggered'); continue
        fill = max(trig, m15[k].ask[0]) if side > 0 else min(trig, m15[k].bid[0])
        stop = ext - side * p['stop_atr'] * atr[j]
        r = abs(fill - stop)
        if not (p['r_min_atr'] * atr[j] <= r <= p['r_max_atr'] * atr[j]) or side * (fill - stop) <= 0:
            skip('r_out_of_band'); continue
        tgt = f2.opposing_target(zones, side, fill, atr[j], p)
        tp_kind = 'zone'
        if tgt is None:
            tgt, tp_kind = fill + side * p['fallback_R'] * r, 'fallback_2R'
        elif side * (tgt - fill) < p['min_rr'] * r:
            skip('rr_below_1'); continue
        half0 = m15[k].ask[0] - m15[k].bid[0]
        c = 2 * cost['commission'] / (cost['contract_size'] * cost['conv'](sym, m15[k].t))
        if (half0 + c) / r >= p['cost_filter_x']:
            skip('cost_filter'); continue
        t_end = nb.t + p['max_hold_bars'] * H4
        a = trade_at(sym, trial['id'], side, m15, k, fill, stop, tgt, t_end, cost, tp_kind, kind, True)
        b = trade_at(sym, trial['id'], side, m15, k, fill, stop, tgt, t_end, cost, tp_kind, kind, False)
        a['signal_t'] = b['signal_t'] = h4[j].t
        out.append(a); opt.append(b)
        busy_until = a['t_exit']
    return out, opt, skips
