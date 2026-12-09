"""FX1 research (exploratory / paper_only): H1/H2/H3 trade generators + per-trade cost waterfall.

Pure functions over historical bid/ask candles. No network, no orders, no execution imports.
Rules are fixed in scripts/fx1-prereg.json; nothing here is tuned. R = |entry - stop| (measured).
Per trade: gross_R (mid, no spread) -> spread -> commission -> slippage; swap is not charged
(H1/H2 flat intraday; H3 is gross-only, swap net unverified).
"""
import sqlite3
from bisect import bisect_left
from datetime import date, datetime, timedelta
from statistics import median, pstdev
from typing import NamedTuple
from zoneinfo import ZoneInfo

LON, TYO = ZoneInfo('Europe/London'), ZoneInfo('Asia/Tokyo')
M15, H4, D1 = 900, 14400, 86400
CUTOFF = 1768694400  # 2026-01-18Z: consumed holdout; rows >= CUTOFF are never loaded
MIN_RANGE_BARS = 24  # of ~28-32 M15 bars in the Tokyo09:00 -> London08:00 range


class B(NamedTuple):
    t: int  # UTC open
    bid: tuple  # o,h,l,c
    ask: tuple


def load_bars(path, symbol, tf, cutoff=CUTOFF):
    if cutoff > CUTOFF:
        raise ValueError('cutoff beyond consumed holdout boundary')
    with sqlite3.connect(f'file:{path}?mode=ro', uri=True) as db:
        q = ("SELECT b.time,b.open,b.high,b.low,b.close,a.open,a.high,a.low,a.close FROM candles b JOIN candles a "
             "ON a.symbol=b.symbol AND a.tf=b.tf AND a.time=b.time AND a.price_type='ask' "
             "WHERE b.symbol=? AND b.tf=? AND b.price_type='bid' AND b.time<? ORDER BY b.time")
        return [B(r[0], tuple(r[1:5]), tuple(r[5:9])) for r in db.execute(q, (symbol, tf, cutoff)) if r[5] >= r[1] > 0]


def hour_spread_median(bars):
    """{utc_hour: median ask-bid at M15 close} in price units (the A1 table, per symbol)."""
    by = {}
    for b in bars:
        by.setdefault(b.t // 3600 % 24, []).append(b.ask[3] - b.bid[3])
    return {h: median(v) for h, v in by.items()}


def mid(b, i):
    return (b.bid[i] + b.ask[i]) / 2


def _ts(d, hour, tz):
    return int(datetime(d.year, d.month, d.day, hour, tzinfo=tz).timestamp())


def session_bounds(d):
    """(tokyo_09, london_08, london_16) UTC epochs for local date d; DST-aware via ZoneInfo."""
    return _ts(d, 9, TYO), _ts(d, 8, LON), _ts(d, 16, LON)


def _days(bars):
    d, end = datetime.utcfromtimestamp(bars[0].t).date(), datetime.utcfromtimestamp(bars[-1].t).date()
    while d <= end:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def _scan(bars, i0, side, stop, target, t_end):
    """Fill rules: long exits at bid, short at ask; stop checked before target in the same bar (conservative);
    stop gaps fill at the worse of stop/open. Returns (price, exit_t, reason, exit_idx)."""
    n, j = len(bars), i0
    while j < n and bars[j].t < t_end:
        b = bars[j]
        if side > 0:
            if b.bid[2] <= stop:
                return min(stop, b.bid[0]), b.t, 'stop', j
            if target is not None and b.bid[1] >= target:
                return target, b.t, 'target', j
        else:
            if b.ask[1] >= stop:
                return max(stop, b.ask[0]), b.t, 'stop', j
            if target is not None and b.ask[2] <= target:
                return target, b.t, 'target', j
        j += 1
    if j < n:
        return (bars[j].bid[0] if side > 0 else bars[j].ask[0]), bars[j].t, 'time', j
    b = bars[-1]
    return (b.bid[3] if side > 0 else b.ask[3]), b.t, 'time_eod', n - 1


def make_trade(sym, trial, side, bars, i0, stop, target, t_end, cost, **extra):
    """cost: {'commission': usd/lot/side, 'contract_size': float, 'conv': f(sym,t)->quote->USD, 'slip_bps': float}."""
    eb = bars[i0]
    entry = eb.ask[0] if side > 0 else eb.bid[0]
    rd = abs(entry - stop)
    if rd <= 0 or (side > 0 and stop >= entry) or (side < 0 and stop <= entry):
        return None
    exit_px, exit_t, reason, k = _scan(bars, i0, side, stop, target, t_end)
    xb = bars[k]
    xi = 3 if reason == 'time_eod' else 0  # level exits use the exit bar's open spread (approximation)
    half = ((eb.ask[0] - eb.bid[0]) + (xb.ask[xi] - xb.bid[xi])) / 2
    pnl = side * (exit_px - entry)
    comm = 2 * cost['commission'] / (cost['contract_size'] * cost['conv'](sym, eb.t))
    slip = 2 * cost.get('slip_bps', 2.0) / 1e4 * entry
    t = {'symbol': sym, 'trial': trial, 'side': side, 't_entry': eb.t, 't_exit': exit_t, 'entry': entry, 'exit': exit_px,
         'stop': stop, 'r_dist': rd, 'reason': reason,
         'gross_R': (pnl + half) / rd, 'spread_R': -half / rd, 'commission_R': -comm / rd, 'slippage_R': -slip / rd, 'swap_R': 0.0}
    t['after_spread_R'] = t['gross_R'] + t['spread_R']
    t['after_commission_R'] = t['after_spread_R'] + t['commission_R']
    t['net_R'] = t['after_commission_R'] + t['swap_R'] + t['slippage_R']
    t.update(extra)
    return t


def _contig(bars, a, b):  # bars[a..b] inclusive is gap-free M15
    return a >= 0 and bars[b].t - bars[a].t == (b - a) * M15


def _hourly_atr14(bars, b):
    """SMA of 14 hourly true ranges from M15 mids ending before index b; None if history incomplete."""
    a = b - 60
    if a < 0 or not _contig(bars, a, b - 1) or bars[a].t % 3600:
        return None
    hours = [(max(mid(x, 1) for x in bars[i:i + 4]), min(mid(x, 2) for x in bars[i:i + 4]), mid(bars[i + 3], 3)) for i in range(a, b, 4)]
    tr = [max(h - l, abs(h - hours[i][2]), abs(l - hours[i][2])) for i, (h, l, _) in enumerate(hours[1:])]
    return sum(tr) / 14


def h1_trades(sym, bars, params, spread_med, cost, trial='H1'):
    """Asia->London breakout. params: entry_window_hours, target_R. Returns (trades, skip_counts)."""
    w, tr_ = params['entry_window_hours'], params['target_R']
    times = [b.t for b in bars]
    out, skips = [], {}
    def skip(k): skips[k] = skips.get(k, 0) + 1
    for d in _days(bars):
        t0, t1, t_end = session_bounds(d)
        a, b = bisect_left(times, t0), bisect_left(times, t1)
        if b - a < MIN_RANGE_BARS:
            skip('range_incomplete'); continue
        hi, lo = max(mid(x, 1) for x in bars[a:b]), min(mid(x, 2) for x in bars[a:b])
        atr = _hourly_atr14(bars, b)
        if atr is None:
            skip('atr_unavailable'); continue
        med = spread_med.get(t1 // 3600 % 24)
        if med is None or hi - lo < 3 * med:
            skip('range_below_3x_spread'); continue
        if hi - lo > 2.5 * atr:
            skip('range_above_2.5atr'); continue
        j = b
        while j < len(bars) - 1 and bars[j].t < t1 + w * 3600:
            c = mid(bars[j], 3)
            side = 1 if c > hi else -1 if c < lo else 0
            if side:
                if not _contig(bars, j, j + 1):
                    skip('no_next_bar'); break
                entry = bars[j + 1].ask[0] if side > 0 else bars[j + 1].bid[0]
                stop = lo if side > 0 else hi
                tgt = entry + side * tr_ * abs(entry - stop)
                t = make_trade(sym, trial, side, bars, j + 1, stop, tgt, t_end, cost, day=str(d))
                if t: out.append(t)
                else: skip('bad_stop')
                break
            j += 1
    return out, skips


def h2_trades(sym, bars, params, cost, trial='H2'):
    """Asia-range mean reversion. params: band_sd, stop_sd. One trade per pair-day."""
    bsd, ssd = params['band_sd'], params['stop_sd']
    times = [b.t for b in bars]
    out, skips = [], {}
    def skip(k): skips[k] = skips.get(k, 0) + 1
    for d in _days(bars):
        t0, t1, _ = session_bounds(d)
        a, b = bisect_left(times, t0), bisect_left(times, t1)
        if b - a < MIN_RANGE_BARS:
            skip('range_incomplete'); continue
        for j in range(a, b - 1):
            if 21 <= bars[j].t // 3600 % 24 < 23 or not _contig(bars, j - 19, j + 1) or bars[j + 1].t >= t1:
                continue
            cl = [mid(x, 3) for x in bars[j - 19:j + 1]]
            sma, sd = sum(cl) / 20, pstdev(cl)
            if sd <= 0:
                continue
            side = -1 if cl[-1] >= sma + bsd * sd else 1 if cl[-1] <= sma - bsd * sd else 0
            if not side:
                continue
            nb = bars[j + 1]
            entry = nb.ask[0] if side > 0 else nb.bid[0]
            if side * (sma - entry) <= 0:
                skip('already_past_mean'); break
            t = make_trade(sym, trial, side, bars, j + 1, entry - side * ssd * sd, sma, t1, cost, day=str(d))
            if t: out.append(t)
            else: skip('bad_stop')
            break
    return out, skips


def usd_leg(sym, side):
    """USD delta of one leg in +/-1 units: long XXXUSD short USD, long USDXXX long USD, crosses 0."""
    return -side if sym.endswith('USD') and sym != 'USD' else side if sym.startswith('USD') else 0


def _daily(bars):
    days = {}
    for b in bars:
        d = b.t // D1 * D1
        h, l = days.get(d, (0, 1e18))[:2]
        days[d] = (max(h, mid(b, 1)), min(l, mid(b, 2)), mid(b, 3))
    return sorted(days.items())


def _atr_d1(daily, t):
    """SMA14 of daily TR over fully completed UTC days before t; None if < 15 days."""
    i = bisect_left([d for d, _ in daily], t // D1 * D1)
    if i < 15:
        return None
    seg = [v for _, v in daily[i - 15:i]]
    return sum(max(h - l, abs(h - seg[k][2]), abs(l - seg[k][2])) for k, (h, l, _) in enumerate(seg[1:])) / 14


def h3_trades(data, swaps, params, cost, trial='H3'):
    """Weekly top-k long / bottom-k short by (swap_long - swap_short)/price. GROSS ONLY: swap units unverified
    and the swap snapshot is constant over history. data: {sym: H4 bars}; swaps: {sym: (swap_long, swap_short)}.
    Returns (trades, stats) where stats['usd_delta'] lists the net USD delta of each rebalance."""
    k = params['k']
    firsts = {}
    for sym, bars in data.items():
        for b in bars:
            wk = datetime.utcfromtimestamp(b.t).isocalendar()[:2]
            firsts[wk] = min(firsts.get(wk, b.t), b.t)
    reb = sorted(firsts.values())
    daily = {s: _daily(b) for s, b in data.items()}
    times = {s: [b.t for b in bars] for s, bars in data.items()}
    out, deltas = [], []
    for n, tr_ in enumerate(reb[:-1]):
        t_end, scores = reb[n + 1], {}
        for s, bars in data.items():
            i = bisect_left(times[s], tr_)
            if i == 0 or i >= len(bars) or bars[i].t >= t_end or s not in swaps or _atr_d1(daily[s], tr_) is None:
                continue
            scores[s] = (swaps[s][0] - swaps[s][1]) / mid(bars[i - 1], 3)
        if len(scores) < 2 * k:
            continue
        rank = sorted(scores, key=lambda s: (scores[s], s))
        legs = [(s, -1) for s in rank[:k]] + [(s, 1) for s in rank[-k:]]
        deltas.append(sum(usd_leg(s, sd) for s, sd in legs))
        for s, sd in legs:
            bars, i = data[s], bisect_left(times[s], tr_)
            entry, atr = (bars[i].ask[0] if sd > 0 else bars[i].bid[0]), _atr_d1(daily[s], tr_)
            t = make_trade(s, trial, sd, bars, i, entry - sd * 3 * atr, None, t_end, cost, label='gross_only')
            if t: out.append(t)
    return out, {'usd_delta': deltas}


def run_trial(trial, ctx):
    """trial: one entry of fx1-prereg.json 'trials'. ctx: m15/h4 {sym: bars}, spread_med {sym: tbl}, cost {sym: cost}, swaps."""
    fam, p, tid = trial['family'], trial['params'], trial['id']
    if fam.startswith('H3'):
        return h3_trades(ctx['h4'], ctx['swaps'], p, ctx['cost']['*'], tid)
    out, skips = [], {}
    for s, bars in ctx['m15'].items():
        t, sk = (h1_trades(s, bars, p, ctx['spread_med'][s], ctx['cost'][s], tid) if fam.startswith('H1')
                 else h2_trades(s, bars, p, ctx['cost'][s], tid))
        out += t
        for key, v in sk.items():
            skips[key] = skips.get(key, 0) + v
    return out, skips
