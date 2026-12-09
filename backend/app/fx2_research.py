"""FX2 research (exploratory / paper_only): Naked-Forex style price action on H4, fixed deterministic rules.

Pure functions over historical bid/ask H4 candles. No network, no orders, no execution imports.
Rules are fixed in scripts/fx2-prereg.json; nothing here is tuned. Reuses FX1 fills/waterfall (fx1_research).
Zones are fractal swings (N bars each side), NOT hand-drawn zones as in the book (disclosed deviation).
Entry = stop order beyond the signal candle, valid for ONE next bar. R = |entry - stop| (measured).
"""

from backend.app.fx1_research import CUTOFF, H4, B, _scan, load_bars, mid  # noqa: F401

D1 = 86400
P = {'fractal_n': 5, 'zone_atr': 0.25, 'zone_life': 200, 'atr_n': 14, 'stop_atr': 0.1, 'r_min_atr': 0.5, 'r_max_atr': 3.0,
     'fallback_R': 2.0, 'min_rr': 1.0, 'tp_inset_atr': 0.1, 'max_hold_bars': 12, 'cost_filter_x': 0.10,
     'roo_third': 1 / 3, 'tail_prior_atr': 2.0, 'shadow_lookback': 5, 'shadow_close_frac': 0.25,
     'break_atr': 0.2, 'kiss_window': 12, 'kiss_touch_atr': 0.1, 'trend_sma': 50, 'trend_lag_days': 10}


def atr_series(bars, n=14):
    """SMA(n) of true range from mids; atr[i] uses bars[..i] (closed bar i). None until n+1 bars."""
    out, tr = [None] * len(bars), []
    for i, b in enumerate(bars):
        pc = mid(bars[i - 1], 3) if i else None
        h, l = mid(b, 1), mid(b, 2)
        tr.append(h - l if pc is None else max(h - l, abs(h - pc), abs(l - pc)))
        if i >= n:
            out[i] = sum(tr[i - n + 1:i + 1]) / n
    return out


def fractals(bars, n=5):
    """[(confirm_idx, level, kind)] kind 'H'/'L'. Swing at i is confirmed when bar i+n has closed => confirm_idx=i+n
    (usable from the NEXT bar's decisions: signals evaluated at close of bar j may use confirm_idx <= j)."""
    out = []
    for i in range(n, len(bars) - n):
        hi, lo = mid(bars[i], 1), mid(bars[i], 2)
        win = range(i - n, i + n + 1)
        if all(hi > mid(bars[k], 1) for k in win if k != i):
            out.append((i + n, hi, 'H', i))
        if all(lo < mid(bars[k], 2) for k in win if k != i):
            out.append((i + n, lo, 'L', i))
    return sorted(out)


def active_zones(fr, atr, j, p=P):
    """Zones usable when deciding at close of bar j: confirmed (confirm_idx <= j) within zone_life bars.
    Returns [(lo, hi, kind, level, swing_idx)] with half-width zone_atr * ATR14 at confirmation."""
    out = []
    for ci, lvl, kind, si in fr:
        if ci > j:
            break
        if j - ci <= p['zone_life'] and atr[ci] is not None:
            w = p['zone_atr'] * atr[ci]
            out.append((lvl - w, lvl + w, kind, lvl, si))
    return out


def d1_trend(bars, p=P):
    """{day_epoch: +1/-1/0} computed from fully closed UTC days only, keyed by the day it may be used (next day).
    UP: close>SMA50 and SMA50 > SMA50 lagged 10d. DOWN: mirror. else 0 (range)."""
    days = {}
    for b in bars:
        days[b.t // D1 * D1] = mid(b, 3)  # last H4 mid close of the day (H4 bars ascend)
    ds = sorted(days)
    cl = [days[d] for d in ds]
    n, lag = p['trend_sma'], p['trend_lag_days']
    out = {}
    for i in range(n + lag - 1, len(ds)):
        sma = sum(cl[i - n + 1:i + 1]) / n
        prev = sum(cl[i - lag - n + 1:i - lag + 1]) / n
        out[ds[i] + D1] = 1 if cl[i] > sma and sma > prev else -1 if cl[i] < sma and sma < prev else 0
    return out


def trend_at(trend, t):
    return trend.get(t // D1 * D1)


def _body(b):
    return abs(mid(b, 3) - mid(b, 0))


def kangaroo(bars, j, zones, atr, p=P):
    """Kangaroo Tail at closed bar j. Returns (side, extreme_stop, trigger) or None.
    bullish: long lower tail; open&close in top third; open&close inside prior bar's range; tail low below the
    prior 2 bars' lows; tail low inside a support (L) zone; prior bar range <= tail_prior_atr*ATR."""
    if j < 2 or atr[j] is None:
        return None
    b, pr = bars[j], bars[j - 1]
    h, l, o, c = mid(b, 1), mid(b, 2), mid(b, 0), mid(b, 3)
    rng = h - l
    if rng <= 0 or mid(pr, 1) - mid(pr, 2) > p['tail_prior_atr'] * atr[j]:
        return None
    third = p['roo_third'] * rng
    inside = mid(pr, 2) <= min(o, c) and max(o, c) <= mid(pr, 1)
    if not inside:
        return None
    if min(o, c) >= h - third and l < min(mid(bars[j - 1], 2), mid(bars[j - 2], 2)) \
            and any(z[2] == 'L' and z[0] <= l <= z[1] for z in zones):
        return 1, l, h  # long: buy stop above tail high, stop below tail low
    if max(o, c) <= l + third and h > max(mid(bars[j - 1], 1), mid(bars[j - 2], 1)) \
            and any(z[2] == 'H' and z[0] <= h <= z[1] for z in zones):
        return -1, h, l
    return None


def big_shadow(bars, j, zones, atr, p=P):
    """Big Shadow at closed bar j: bar j engulfs bar j-1's range, range > max range of the previous
    shadow_lookback bars, close in the outer shadow_close_frac, bullish low in support zone / bearish high in resistance."""
    k = p['shadow_lookback']
    if j < k + 1 or atr[j] is None:
        return None
    b, pr = bars[j], bars[j - 1]
    h, l, c = mid(b, 1), mid(b, 2), mid(b, 3)
    rng = h - l
    if not (h > mid(pr, 1) and l < mid(pr, 2)) or rng <= max(mid(x, 1) - mid(x, 2) for x in bars[j - k:j]):
        return None
    if c >= h - p['shadow_close_frac'] * rng and any(z[2] == 'L' and z[0] <= l <= z[1] for z in zones):
        return 1, l, h
    if c <= l + p['shadow_close_frac'] * rng and any(z[2] == 'H' and z[0] <= h <= z[1] for z in zones):
        return -1, h, l
    return None


def last_kiss_state(bars, atr, fr, j, p=P):
    """Last Kiss at closed bar j. Look back up to kiss_window bars for a break candle (close beyond a zone edge
    by >= break_atr*ATR), then bar j touches the zone edge (+/- kiss_touch_atr*ATR) and closes on the break side.
    Zone is the one valid at the break bar. Returns (side, stop_extreme, trigger, zone_level) or None."""
    if atr[j] is None:
        return None
    b = bars[j]
    c = mid(b, 3)
    for kb in range(j - 1, max(j - p['kiss_window'] - 1, 0), -1):
        if atr[kb] is None:
            break
        cb = mid(bars[kb], 3)
        for lo, hi, kind, lvl, si in active_zones(fr, atr, kb - 1, p):
            if kind == 'H' and cb >= hi + p['break_atr'] * atr[kb] and mid(bars[kb - 1], 3) <= hi:
                edge, side = hi, 1  # resistance broken up -> retest from above, long
            elif kind == 'L' and cb <= lo - p['break_atr'] * atr[kb] and mid(bars[kb - 1], 3) >= lo:
                edge, side = lo, -1
            else:
                continue
            tol = p['kiss_touch_atr'] * atr[j]
            h, l = mid(b, 1), mid(b, 2)
            if side > 0 and l <= edge + tol and c > edge:
                return 1, l, h, lvl
            if side < 0 and h >= edge - tol and c < edge:
                return -1, h, l, lvl
    return None


def opposing_target(zones, side, entry, atr_j, p=P):
    """Nearest opposite-side zone (current, valid at decision time): long -> nearest H zone above entry, short -> nearest
    L zone below; edge nearest to price, pulled in by tp_inset_atr*ATR. None if no zone."""
    inset = p['tp_inset_atr'] * atr_j
    if side > 0:
        c = [z[0] - inset for z in zones if z[2] == 'H' and z[0] > entry]
        return min(c) if c else None
    c = [z[1] + inset for z in zones if z[2] == 'L' and z[1] < entry]
    return max(c) if c else None


def trades_for(sym, bars, trial, cost, p=P):
    """Generate trades for one pair. trial = {'id','kind': kangaroo|big_shadow|last_kiss, 'd1': bool}.
    Returns (trades, skips). Entry stop order valid for bar j+1 only; fill at trigger or the open if gapped through it."""
    atr, fr = atr_series(bars, p['atr_n']), fractals(bars, p['fractal_n'])
    trend = d1_trend(bars, p) if trial.get('d1') else None
    out, skips = [], {}
    def skip(k): skips[k] = skips.get(k, 0) + 1
    busy_until = -1
    for j in range(p['fractal_n'] * 2 + p['atr_n'] + 2, len(bars) - 1):
        if j <= busy_until or atr[j] is None:
            continue
        if bars[j + 1].t - bars[j].t != H4:
            continue  # gap (weekend/missing): no stop order carried across
        zones = active_zones(fr, atr, j, p)
        if not zones:
            continue
        kind = trial['kind']
        sig = (kangaroo(bars, j, zones, atr, p) if kind == 'kangaroo' else big_shadow(bars, j, zones, atr, p)
               if kind == 'big_shadow' else last_kiss_state(bars, atr, fr, j, p))
        if not sig:
            continue
        side, ext, trig = sig[0], sig[1], sig[2]
        if trend is not None:
            tr = trend_at(trend, bars[j].t)
            if tr is None or tr != side:
                skip('d1_filter'); continue
        nb = bars[j + 1]
        if side > 0:
            if nb.ask[1] < trig:
                skip('stop_order_not_triggered'); continue
            fill = max(trig, nb.ask[0])
        else:
            if nb.bid[2] > trig:
                skip('stop_order_not_triggered'); continue
            fill = min(trig, nb.bid[0])
        stop = ext - side * p['stop_atr'] * atr[j]
        r = abs(fill - stop)
        if not (p['r_min_atr'] * atr[j] <= r <= p['r_max_atr'] * atr[j]) or side * (fill - stop) <= 0:
            skip('r_out_of_band'); continue
        tgt = opposing_target(zones, side, fill, atr[j], p)
        tp_kind = 'zone'
        if tgt is None:
            tgt, tp_kind = fill + side * p['fallback_R'] * r, 'fallback_2R'
        elif side * (tgt - fill) < p['min_rr'] * r:
            skip('rr_below_1'); continue
        t_end = nb.t + p['max_hold_bars'] * H4
        half0 = nb.ask[0] - nb.bid[0]  # entry-bar open spread (approximation, as FX1)
        # cost filter: (spread + round-turn commission) / R < X
        c = 2 * cost['commission'] / (cost['contract_size'] * cost['conv'](sym, nb.t))
        if (half0 + c) / r >= p['cost_filter_x']:
            skip('cost_filter'); continue
        tdict = _trade_from_fill(sym, trial['id'], side, bars, j + 1, fill, stop, tgt, t_end, cost, tp_kind, kind)
        if tdict is None:
            skip('bad_stop'); continue
        tdict['signal_t'] = bars[j].t
        out.append(tdict)
        busy_until = tdict['exit_idx']  # one position per pair at a time
    return out, skips


def _trade_from_fill(sym, tid, side, bars, i0, entry, stop, target, t_end, cost, tp_kind, kind):
    """Like fx1.make_trade but entry is a stop-order fill inside bar i0 (not its open). The entry bar itself is scanned
    for stop/target AFTER the fill, conservatively treating the bar as: fill first, then stop checked before target."""
    eb = bars[i0]
    rd = abs(entry - stop)
    if rd <= 0 or (side > 0 and stop >= entry) or (side < 0 and stop <= entry):
        return None
    # scan from the entry bar itself (stop before target); synthetic bar keeps real hi/lo
    exit_px, exit_t, reason, k = _scan(bars, i0, side, stop, target, t_end)
    xb = bars[k]
    xi = 3 if reason == 'time_eod' else 0
    half = ((eb.ask[0] - eb.bid[0]) + (xb.ask[xi] - xb.bid[xi])) / 2
    pnl = side * (exit_px - entry)
    comm = 2 * cost['commission'] / (cost['contract_size'] * cost['conv'](sym, eb.t))
    slip = 2 * cost.get('slip_bps', 2.0) / 1e4 * entry
    t = {'symbol': sym, 'trial': tid, 'side': side, 't_entry': eb.t, 't_exit': exit_t, 'entry': entry, 'exit': exit_px,
         'stop': stop, 'r_dist': rd, 'reason': reason, 'tp_kind': tp_kind, 'pattern': kind, 'exit_idx': k,
         'gross_R': (pnl + half) / rd, 'spread_R': -half / rd, 'commission_R': -comm / rd, 'slippage_R': -slip / rd, 'swap_R': 0.0}
    t['after_spread_R'] = t['gross_R'] + t['spread_R']
    t['after_commission_R'] = t['after_spread_R'] + t['commission_R']
    t['net_R'] = t['after_commission_R'] + t['swap_R'] + t['slippage_R']
    return t


def run_trial(trial, ctx):
    """ctx: h4 {sym: bars}, cost {sym: cost}. Returns (trades, skips)."""
    out, skips = [], {}
    for s, bars in ctx['h4'].items():
        t, sk = trades_for(s, bars, trial, ctx['cost'][s])
        out += t
        for k, v in sk.items():
            skips[k] = skips.get(k, 0) + v
    return out, skips

