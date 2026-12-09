"""FX4 research (exploratory / paper_only): multi-timeframe price action D1/H4 -> H1 -> M15, fixed deterministic rules.

Pure functions over historical bid/ask candles. No network, no orders, no execution imports.
Rules are fixed in scripts/fx4-prereg.json; nothing here is tuned. Encodes mechanisms described in medio-rules.md
(key level = swing extreme broken by ONE strong-body candle and not reset; order block; MSS; false-break acceptance).
The numeric thresholds are FX4 specifications, NOT quotes from the source videos (disclosed in the prereg).
H1 = bucket of M15 (needs M15, so H1-dependent trials start 2022-05); D1 = bucket of H4. Closed-bar only: a higher-timeframe
object is visible only after its bar has closed. R = |fill - stop| (measured). Fills/waterfall reuse FX1/FX2 (_scan, _trade_from_fill).
"""
from bisect import bisect_left, bisect_right

from backend.app.fx1_research import CUTOFF, H4, M15, B, load_bars, mid  # noqa: F401
from backend.app.fx2_research import _trade_from_fill, atr_series, fractals

H1, D1 = 3600, 86400
P = {'atr_n': 14, 'frac_n': 3, 'h1_frac_n': 2, 'm15_frac_n': 2, 'body_atr': 1.5, 'reset_bars': 3, 'ev_life': 100,
     'ob_lookback': 10, 'zone_atr': 0.25, 'r_min_atr': 0.8, 'r_max_atr': 3.0, 'cost_filter_x': 0.10,
     'a_stop_atr': 0.3, 'a_valid_m15': 8, 'a_min_rr': 1.5, 'a_fallback_rr': 2.0, 'a_hold_m15': 80,
     'b_stop_atr': 0.25, 'b_window_m15': 8, 'b_body_frac': 0.5, 'b_rr_band': (2.7, 4.0), 'b_hold_m15': 48, 'b_swings': 3,
     'c_stop_atr': 0.5, 'c_sweep_atr': 0.1, 'c_reject_h1': 2, 'c_window_m15': 8, 'c_body_frac': 0.5, 'c_retest_atr': 0.25,
     'c_rr': 2.0, 'c_hold_m15': 32,
     'd_stop_atr': 0.3, 'd_valid_m15': 8, 'd_partial_frac': 0.6, 'd_partial_r': 1.5, 'd_runner_r': 3.0, 'd_hold_m15': 160}

def bucket(bars, sec, per, step):
    """Aggregate base bars into `sec` buckets; keep only complete buckets (exactly `per` bars spaced `step`)."""
    groups = {}
    for b in bars:
        groups.setdefault(b.t // sec * sec, []).append(b)
    out = []
    for k in sorted(groups):
        v = groups[k]
        if len(v) == per and all(b.t == k + i * step for i, b in enumerate(v)):
            out.append(B(k, (v[0].bid[0], max(b.bid[1] for b in v), min(b.bid[2] for b in v), v[-1].bid[3]),
                         (v[0].ask[0], max(b.ask[1] for b in v), min(b.ask[2] for b in v), v[-1].ask[3])))
    return out

def key_events(bars, atr, p=P):
    """Key-level events. Swing = fractal (frac_n). Break = FIRST close beyond the latest confirmed swing extreme, by ONE candle
    with body >= body_atr*ATR in the break direction; valid only if none of the next reset_bars bars trades back to the broken
    extreme (not 'reset'). 'Staircase' (weak/choppy breaks) therefore yields no event. origin = latest confirmed opposite swing
    before the break (the key level / supply-demand origin); ob = body of the last opposite-colour candle before the break.
    Event is visible only from bar ci = k + reset_bars (closed)."""
    fr, fi, sh, sl, out = fractals(bars, p['frac_n']), 0, None, None, []
    for k, b in enumerate(bars):
        while fi < len(fr) and fr[fi][0] < k:
            _, lvl, kind, si = fr[fi]
            fi += 1
            if kind == 'H':
                sh = [lvl, si, False]
            else:
                sl = [lvl, si, False]
        a, o, c = atr[k], mid(b, 0), mid(b, 3)
        if a is None:
            continue
        for cur, d in ((sh, 1), (sl, -1)):
            if cur is None or cur[2] or d * (c - cur[0]) <= 0:
                continue
            cur[2] = True  # the first close beyond consumes the level
            org = sl if d > 0 else sh
            if org is None or d * (c - o) < p['body_atr'] * a or k + p['reset_bars'] >= len(bars) or d * (org[0] - cur[0]) >= 0:
                continue
            if any(d * (mid(bars[q], 2 if d > 0 else 1) - cur[0]) <= 0 for q in range(k + 1, k + 1 + p['reset_bars'])):
                continue
            ob = None
            for q in range(k - 1, max(k - 1 - p['ob_lookback'], -1), -1):
                qo, qc = mid(bars[q], 0), mid(bars[q], 3)
                if d * (qc - qo) < 0:
                    ob = (max(qo, qc), min(qo, qc))
                    break
            out.append({'dir': d, 'k': k, 'ci': k + p['reset_bars'], 't_break': b.t, 'level': cur[0], 'origin': org[0],
                        'ob': ob, 'atr': a, 'end': None})
    return out

def state_series(bars, events, p=P):
    """cur[i] = active event after bar i closed (newest wins). Dies when a bar closes beyond its origin or after ev_life bars.
    Sets e['end'] = last bar index at which e was active (used only to bound event-level scans, causal)."""
    by_ci = {}
    for e in events:
        by_ci.setdefault(e['ci'], []).append(e)
    cur, out = None, []
    for i, b in enumerate(bars):
        if cur is not None and (cur['dir'] * (mid(b, 3) - cur['origin']) < 0 or i - cur['ci'] > p['ev_life']):
            cur = None
        for e in by_ci.get(i, ()):
            cur = e
        if cur is not None:
            cur['end'] = i
        out.append(cur)
    return out

def build_ctx(m15, h4, p=P):
    h1, d1 = bucket(m15, H1, 4, M15), bucket(h4, D1, 6, H4)
    c = {'m15': m15, 'h1': h1, 'h4': h4, 'd1': d1, 'm15t': [b.t for b in m15],
         'h4c': [b.t + H4 for b in h4], 'd1c': [b.t + D1 for b in d1], 'h1c': [b.t + H1 for b in h1]}
    for name, bars in (('h1', h1), ('h4', h4), ('d1', d1)):
        atr = atr_series(bars, p['atr_n'])
        ev = key_events(bars, atr, p)
        c['atr_' + name], c['ev_' + name], c['st_' + name] = atr, ev, state_series(bars, ev, p)
    c['fr_h1'], c['fr_m15'] = fractals(h1, p['h1_frac_n']), fractals(m15, p['m15_frac_n'])
    return c

def _ev_at(c, name, t):
    j = bisect_right(c[name + 'c'], t) - 1
    return c['st_' + name][j] if j >= 0 else None

def _ext0(c, e):
    bars = c['h4'][e['k']:e['ci'] + 1]
    return max(mid(b, 1) for b in bars) if e['dir'] > 0 else min(mid(b, 2) for b in bars)

def _sig(m0, t_dec, valid, side, mode, trig, stop, atr, kind, hold, **kw):
    return {'m0': m0, 't_dec': t_dec, 'valid': valid, 'side': side, 'mode': mode, 'trig': trig, 'stop': stop, 'atr': atr,
            'kind': kind, 'hold': hold, **kw}

def _strong(b1, b2, d, frac):
    """b2 closes beyond b1's extreme in direction d, b2 body in direction d, body >= frac*range (not a spinning top)."""
    rng = mid(b2, 1) - mid(b2, 2)
    return (rng > 0 and d * (mid(b2, 3) - mid(b2, 0)) > 0 and abs(mid(b2, 3) - mid(b2, 0)) >= frac * rng
            and d * (mid(b2, 3) - mid(b1, 1 if d > 0 else 2)) > 0)

def gen_a(c, p=P):
    """A key_level_ob_limit: H4 key-level break (trend) -> H1 HH/HL (LL/LH) since the break, no opposite H1 event ->
    limit at the unused order-block edge; one order never re-placed once the zone was touched."""
    h1, atr, fr, mt, out = c['h1'], c['atr_h1'], c['fr_h1'], c['m15t'], []
    lows, highs, fi, st = [], [], 0, {}
    for hi in range(len(h1)):
        while fi < len(fr) and fr[fi][0] <= hi:
            _, lvl, kind, si = fr[fi]
            fi += 1
            (highs if kind == 'H' else lows).append((lvl, h1[si].t))
        a, t = atr[hi], h1[hi].t + H1
        e = _ev_at(c, 'h4', t)
        if a is None or e is None or e['ob'] is None:
            continue
        d = e['dir']
        s = st.get(e['ci'])
        if s is None:
            s = st[e['ci']] = {'w': p['zone_atr'] * a, 'last': hi - 1, 'touched': False, 'ext': _ext0(c, e)}
        for q in range(s['last'] + 1, hi + 1):
            b = h1[q]
            if d > 0:
                s['ext'] = max(s['ext'], mid(b, 1))
                s['touched'] |= mid(b, 2) <= e['ob'][0] + s['w']
            else:
                s['ext'] = min(s['ext'], mid(b, 2))
                s['touched'] |= mid(b, 1) >= e['ob'][1] - s['w']
        s['last'] = hi
        if s['touched']:
            continue
        lo2, hi2 = [x for x, ts in lows if ts > e['t_break']][-2:], [x for x, ts in highs if ts > e['t_break']][-2:]
        if len(lo2) < 2 or len(hi2) < 2 or d * (lo2[1] - lo2[0]) <= 0 or d * (hi2[1] - hi2[0]) <= 0:
            continue
        hs = c['st_h1'][hi]
        if hs is not None and hs['dir'] == -d:
            continue
        trig = e['ob'][0] + s['w'] if d > 0 else e['ob'][1] - s['w']
        out.append(_sig(bisect_left(mt, t), t, p['a_valid_m15'], d, 'limit', trig, e['origin'] - d * p['a_stop_atr'] * a, a,
                        'A', p['a_hold_m15'], tp_level=s['ext'], tp_min_r=p['a_min_rr'], tp_fb_r=p['a_fallback_rr']))
    return out

def gen_b(c, p=P):
    """B mss_reversal_pair: large wave = D1 key-event state; H1 key event AGAINST it (market-structure shift of the small wave) ->
    M15 'third candle' pair (strong close beyond previous bar, no spinning top) -> stop order; target = origin of the small wave."""
    h1, m15, mt, fr, out = c['h1'], c['m15'], c['m15t'], c['fr_h1'], []
    for e in c['ev_h1']:
        t = h1[e['ci']].t + H1
        big = _ev_at(c, 'd1', t)
        d, a = e['dir'], c['atr_h1'][e['ci']]
        if big is None or big['dir'] != -d or a is None:
            continue
        want = 'L' if d < 0 else 'H'  # short: origin of the small up-wave = lowest of the last swing lows; long: highest highs
        sw = [lvl for ci, lvl, kind, si in fr if ci < e['k'] and kind == want][-p['b_swings']:]
        if not sw:
            continue
        tp = min(sw) if d < 0 else max(sw)
        m0 = bisect_left(mt, t)
        for j in range(m0 + 1, min(m0 + 1 + p['b_window_m15'], len(m15) - 1)):
            if m15[j].t - m15[j - 1].t != M15 or m15[j + 1].t - m15[j].t != M15:
                continue
            if _strong(m15[j - 1], m15[j], d, p['b_body_frac']):
                trig = mid(m15[j], 2) if d < 0 else mid(m15[j], 1)
                out.append(_sig(j + 1, m15[j].t + M15, 1, d, 'stop', trig, e['origin'] - d * p['b_stop_atr'] * a, a, 'B',
                                p['b_hold_m15'], tp_level=tp, tp_band=p['b_rr_band']))
                break
    return out

def gen_c(c, p=P):
    """C fake_break_fade: price sweeps the H4 key level (origin) by >= c_sweep_atr and closes back within c_reject_h1 H1 bars
    (not accepted) -> M15 strong engulfing at the level that stays inside the sweep extreme -> stop order; stop beyond sweep."""
    h1, atr, m15, mt, out, seen = c['h1'], c['atr_h1'], c['m15'], c['m15t'], [], set()
    for hi in range(len(h1)):
        a, t = atr[hi], h1[hi].t + H1
        e = _ev_at(c, 'h4', t)
        if a is None or e is None:
            continue
        d, K = e['dir'], e['origin']
        if d * (mid(h1[hi], 3) - K) <= 0:
            continue
        for s in range(max(0, hi - p['c_reject_h1']), hi + 1):
            if (e['ci'], s) in seen or atr[s] is None:
                continue
            px = mid(h1[s], 2) if d > 0 else mid(h1[s], 1)
            if d * (K - px) <= p['c_sweep_atr'] * atr[s] or any(d * (mid(h1[q], 3) - K) > 0 for q in range(s, hi)):
                continue
            seen.add((e['ci'], s))
            win = h1[s:hi + 1]
            ext = min(mid(b, 2) for b in win) if d > 0 else max(mid(b, 1) for b in win)
            m0 = bisect_left(mt, t)
            for j in range(m0 + 1, min(m0 + 1 + p['c_window_m15'], len(m15) - 1)):
                if m15[j].t - m15[j - 1].t != M15 or m15[j + 1].t - m15[j].t != M15 or not _strong(m15[j - 1], m15[j], d, p['c_body_frac']):
                    continue
                lo, hi_ = mid(m15[j], 2), mid(m15[j], 1)
                if d > 0 and not (lo <= K + p['c_retest_atr'] * a and lo > ext) or d < 0 and not (hi_ >= K - p['c_retest_atr'] * a and hi_ < ext):
                    continue
                out.append(_sig(j + 1, m15[j].t + M15, 1, d, 'stop', hi_ if d > 0 else lo, ext - d * p['c_stop_atr'] * a, a, 'C',
                                p['c_hold_m15'], tp_level=None, tp_min_r=0, tp_fb_r=p['c_rr']))
                break
    return out

def gen_d(c, p=P):
    """D pullback_runner_partial: H4 key-level break; price pulls back INTO the OB zone and H1 closes hold it; M15 break of the
    pullback swing (BOS) then limit at the broken swing (retest). 60% off at d_partial_r, runner to the post-break extreme (>= d_runner_r)."""
    m15, mt, fr, h1c, out = c['m15'], c['m15t'], c['fr_m15'], c['h1c'], []
    for e in c['ev_h4']:
        if e['ob'] is None or e['end'] is None:
            continue
        d, t0, t1 = e['dir'], c['h4'][e['ci']].t + H4, c['h4'][e['end']].t + H4
        q = bisect_right(h1c, t0) - 1
        a = c['atr_h1'][q] if q >= 0 else None
        if a is None:
            continue
        w, ext, ext_t = p['zone_atr'] * a, _ext0(c, e), c['h4'][e['k']].t
        pb, entered, sw, pi = None, False, None, 0
        for j in range(bisect_left(mt, t0), bisect_left(mt, t1)):
            b = m15[j]
            hi_, lo_, cl = (mid(b, 1), mid(b, 2), mid(b, 3)) if d > 0 else (mid(b, 2), mid(b, 1), mid(b, 3))
            if d * (cl - e['origin']) < 0:
                break
            while pi < len(fr) and fr[pi][0] <= j:
                _, lvl, kind, si = fr[pi]
                pi += 1
                if kind == ('H' if d > 0 else 'L') and mt[si] >= ext_t:
                    sw = lvl
            if not entered and d * (hi_ - ext) > 0:
                ext, ext_t, pb, sw = hi_, b.t, lo_, None
            pb = lo_ if pb is None else (min(pb, lo_) if d > 0 else max(pb, lo_))
            entered |= (lo_ <= e['ob'][0] + w) if d > 0 else (lo_ >= e['ob'][1] - w)
            if entered and b.t % H1 == H1 - M15 and (cl < e['ob'][1] - w if d > 0 else cl > e['ob'][0] + w):
                break  # H1 close through the far edge of the zone: not held
            if entered and sw is not None and d * (cl - sw) > 0 and j + 1 < len(m15):
                out.append(_sig(j + 1, b.t + M15, p['d_valid_m15'], d, 'limit', sw, pb - d * p['d_stop_atr'] * a, a, 'D',
                                p['d_hold_m15'], tp_level=ext, tp_min_r=p['d_runner_r'], tp_fb_r=p['d_runner_r'],
                                partial=(p['d_partial_frac'], p['d_partial_r'])))
                break
    return out

GEN = {'key_level_ob_limit': gen_a, 'mss_reversal_pair': gen_b, 'fake_break_fade': gen_c, 'pullback_runner_partial': gen_d}

def _fill(b, side, mode, trig):
    """Fill price inside bar b or None. Buys at ask, sells at bid; a gap through the trigger fills at the open."""
    if side > 0:
        if mode == 'limit':
            return min(trig, b.ask[0]) if b.ask[2] <= trig else None
        return max(trig, b.ask[0]) if b.ask[1] >= trig else None
    if mode == 'limit':
        return max(trig, b.bid[0]) if b.bid[1] >= trig else None
    return min(trig, b.bid[0]) if b.bid[2] <= trig else None

_BLEND = ('gross_R', 'spread_R', 'commission_R', 'slippage_R', 'swap_R', 'after_spread_R', 'after_commission_R', 'net_R')

def execute(sym, c, sigs, trial_id, cost, p=P):
    """Signals -> trades. One position per pair at a time, max 1 trade per UTC day per pair, cost filter
    (spread + round-turn commission)/R < cost_filter_x, R in [r_min, r_max]*ATR_H1. Stop checked before target (also on the fill bar)."""
    m15 = c['m15']
    out, skips, busy, last_day = [], {}, -1, None
    def skip(k):
        skips[k] = skips.get(k, 0) + 1
    for s in sorted(sigs, key=lambda x: x['m0']):
        m0, side, stop, a = s['m0'], s['side'], s['stop'], s['atr']
        if m0 >= len(m15) or m15[m0].t != s['t_dec']:
            skip('gap_at_decision')
            continue
        f, fill = None, None
        for j in range(m0, min(m0 + s['valid'], len(m15))):
            if j > m0 and m15[j].t - m15[j - 1].t != M15:
                break
            fill = _fill(m15[j], side, s['mode'], s['trig'])
            if fill is not None:
                f = j
                break
            if side * (mid(m15[j], 3) - stop) <= 0:
                break  # invalidated before fill: cancel, never re-placed
        if f is None:
            skip('not_filled')
            continue
        fb = m15[f]
        day = fb.t // D1
        if f <= busy:
            skip('busy')
            continue
        if day == last_day:
            skip('day_cap')
            continue
        r = abs(fill - stop)
        if side * (fill - stop) <= 0 or not (p['r_min_atr'] * a <= r <= p['r_max_atr'] * a):
            skip('r_out_of_band')
            continue
        comm = 2 * cost['commission'] / (cost['contract_size'] * cost['conv'](sym, fb.t))
        if ((fb.ask[0] - fb.bid[0]) + comm) / r >= p['cost_filter_x']:
            skip('cost_filter')
            continue
        lvl = s.get('tp_level')
        if s.get('tp_band'):
            if lvl is None or not s['tp_band'][0] <= side * (lvl - fill) / r <= s['tp_band'][1]:
                skip('rr_band')
                continue
            tgt, kind = lvl, 'level'
        elif lvl is not None and side * (lvl - fill) >= s['tp_min_r'] * r:
            tgt, kind = lvl, 'level'
        else:
            tgt, kind = fill + side * s['tp_fb_r'] * r, 'fallback'
        t_end = fb.t + s['hold'] * M15
        t = _trade_from_fill(sym, trial_id, side, m15, f, fill, stop, tgt, t_end, cost, kind, s['kind'])
        if t is not None and s.get('partial'):
            frac, pr = s['partial']
            t1 = _trade_from_fill(sym, trial_id, side, m15, f, fill, stop, fill + side * pr * r, t_end, cost, 'partial', s['kind'])
            if t1 is None:
                t = None
            else:
                for k in _BLEND:
                    t[k] = frac * t1[k] + (1 - frac) * t[k]
                t.update(reason=t1['reason'] + '+' + t['reason'], t_exit=max(t1['t_exit'], t['t_exit']),
                         exit_idx=max(t1['exit_idx'], t['exit_idx']), partial_frac=frac)
        if t is None:
            skip('bad_stop')
            continue
        t['signal_t'], t['atr_h1'] = s['t_dec'], a
        out.append(t)
        busy, last_day = t['exit_idx'], day
    return out, skips

def trades_for(sym, c, trial, cost, p=P):
    sigs = GEN[trial['kind']](c, p)
    out, skips = execute(sym, c, sigs, trial['id'], cost, p)
    skips['signals'] = len(sigs)
    return out, skips
