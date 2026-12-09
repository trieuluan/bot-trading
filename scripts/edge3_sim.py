"""Offline EDGE3 H4 simulation; no data access or order submission.

EDGE1 b0 uses Wilder ATR14 at t-1 and EMA seeded from the first close.
Regime and risk use simple ATR14, as in strategies._common.atr.
Timestamps are UTC seconds; each candle time denotes its opening time.
"""
import math
from collections import defaultdict

H4 = 14400
WEEK = 604800
MONDAY = 3 * 86400


def trade_r(entry, exit_price, atr, slippage_bps=1):
    """Long R, 4 bps fee per side, slippage per side, funding estimated zero."""
    if slippage_bps not in (1, 2, 3) or any(not math.isfinite(x) or x <= 0 for x in (entry, exit_price, atr)):
        raise ValueError('invalid price, ATR, or slippage')
    buy = entry * (1 + slippage_bps / 10000)
    sell = exit_price * (1 - slippage_bps / 10000)
    return (sell - buy - .0004 * (buy + sell)) / atr


def events(symbol, candles, feature, horizon, *, as_of):
    """Generate both regime labels for a feature/horizon using closed candles only.

    Input Candle objects must be ordered, aligned, valid and closed by as_of.
    Gaps restart EDGE1 indicator warmup and cannot be crossed by a trade.
    """
    if not isinstance(symbol, str) or not symbol or feature not in ('dist_sma20', 'dist_ema20') or horizon not in (3, 6) or type(as_of) is not int:
        raise ValueError('invalid event configuration')
    candles = list(candles)
    indicators = []
    closes, ranges = [], []
    prev, ema, wilder = None, None, None
    for c in candles:
        vals = (c.open, c.high, c.low, c.close, c.volume)
        if (type(c.time) is not int or c.time % H4 or c.time + H4 > as_of or
            any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in vals) or
            min(vals[:4]) <= 0 or c.volume < 0 or c.low > min(c.open, c.close) or c.high < max(c.open, c.close) or
            (prev is not None and c.time <= prev.time)):
            raise ValueError('invalid, unordered or unclosed H4 candle')
        if prev is not None and c.time != prev.time + H4:
            closes, ranges, prev, ema, wilder = [], [], None, None, None
        prior = wilder
        tr = max(c.high - c.low, abs(c.high - prev.close), abs(c.low - prev.close)) if prev else 0.0
        ranges.append(tr)
        closes.append(c.close)
        ema = c.close if ema is None else (2 * c.close + 19 * ema) / 21
        if len(ranges) == 15:
            wilder = sum(ranges[1:15]) / 14
        elif len(ranges) > 15:
            wilder = (13 * wilder + tr) / 14
        atr = sum(ranges[-14:]) / 14 if len(ranges) >= 21 else None
        old = sum(ranges[-20:-6]) / 14 if len(ranges) >= 21 else None
        avg = sum(closes[-20:]) / 20 if feature == 'dist_sma20' else ema
        selected = len(closes) > 300 and prior is not None and prior > 0 and (c.close - avg) / prior < -3
        regime = ('expansion' if atr > old else 'contraction') if atr and old else None
        indicators.append((selected, atr, regime))
        prev = c
    out = []
    for i, (selected, atr, regime) in enumerate(indicators):
        j = i + horizon
        if not selected or not regime or j >= len(candles):
            continue
        if any(candles[k].time != candles[i].time + (k-i) * H4 for k in range(i+1, j+1)):
            continue
        out.append({'symbol': symbol, 'feature': feature, 'horizon': horizon, 'regime': regime,
                    'signal': candles[i].time + H4, 'start': candles[i+1].time,
                    'end': candles[j].time + H4, 'entry': candles[i+1].open,
                    'exit': candles[j].close, 'atr': atr, 'funding': 0.0,
                    'funding_estimated': True,
                    'marks': tuple((candles[k].time + H4, candles[k].close) for k in range(i+1, j+1))})
    return out


def simulate(rows, *, slippage_bps=1, initial_equity=1.0):
    """Simulate long-only portfolio; simultaneous entries sorted by symbol.

    Marks occur at H4 closes before entries at that timestamp. Risk is 0.5% of
    pre-entry portfolio equity per position. No notional/leverage cap or stop.
    Returns include empty UTC weeks between the first and last event.
    """
    if slippage_bps not in (1, 2, 3) or not math.isfinite(initial_equity) or initial_equity <= 0:
        raise ValueError('invalid simulation settings')
    rows = list(rows)
    starts, marks = defaultdict(list), defaultdict(dict)
    for e in rows:
        if (not isinstance(e.get('symbol'), str) or not e['symbol'] or
            type(e['start']) is not int or type(e['end']) is not int or
            e['start'] % H4 or e['end'] <= e['start'] or e['end'] % H4 or
            not math.isfinite(e['entry']) or e['entry'] <= 0 or
            not math.isfinite(e['exit']) or e['exit'] <= 0 or
            not math.isfinite(e['atr']) or e['atr'] <= 0):
            raise ValueError('invalid event')
        expected = tuple(range(e['start'] + H4, e['end'] + 1, H4))
        path = tuple(e['marks'])
        if tuple(t for t, _ in path) != expected or not path or path[-1][1] != e['exit']:
            raise ValueError('incomplete mark path')
        for t, price in path:
            if not math.isfinite(price) or price <= 0:
                raise ValueError('invalid mark')
            old = marks[t].get(e['symbol'])
            if old is not None and old != price:
                raise ValueError('conflicting marks')
            marks[t][e['symbol']] = price
        starts[e['start']].append(e)
    if not rows:
        return {'equity': [], 'weekly_returns': [], 'trades': [], 'max_drawdown': None}
    cash, positions, equity, peak, dd = initial_equity, [], [], initial_equity, 0.0
    trades, weekly_equity = [], {}
    slip = slippage_bps / 10000
    timeline = sorted(set(starts) | set(marks) | set(range(((min(starts) + MONDAY) // WEEK + 1) * WEEK - MONDAY, max(e['end'] for e in rows) + 1, WEEK)))
    last = {}
    for t in timeline:
        last.update(marks[t])
        if any(p['symbol'] not in last for p in positions):
            raise ValueError('missing position mark')
        for p in positions[:]:
            if p['end'] == t:
                sell = p['exit'] * (1-slip)
                cash += p['size'] * sell * (1-.0004)
                trades.append({**p, 'r': trade_r(p['entry'], p['exit'], p['atr'], slippage_bps), 'funding_estimated': True})
                positions.remove(p)
        value = cash + sum(p['size'] * last[p['symbol']] for p in positions)
        if value <= 0:
            raise ValueError('nonpositive equity')
        if (t + MONDAY) % WEEK == 0:
            weekly_equity[(t + MONDAY) // WEEK - 1] = value
        entry_equity = value
        for e in sorted(starts[t], key=lambda x: x['symbol']):
            if len(positions) >= 3 or any(p['symbol'] == e['symbol'] for p in positions):
                continue
            size = .005 * entry_equity / e['atr']
            buy = e['entry'] * (1+slip)
            cash -= size * buy * (1+.0004)
            positions.append({**e, 'size': size})
            last[e['symbol']] = e['entry']
        value = cash + sum(p['size'] * last[p['symbol']] for p in positions)
        if value <= 0:
            raise ValueError('nonpositive equity')
        peak = max(peak, value)
        dd = max(dd, (peak-value)/peak)
        equity.append((t, value))
    if positions:
        raise ValueError('unclosed positions')
    final_week = (timeline[-1] - 1 + MONDAY) // WEEK
    weekly_equity[final_week] = equity[-1][1]
    weekly, prior = [], initial_equity
    for week in range((timeline[0] + MONDAY) // WEEK, final_week + 1):
        value = weekly_equity[week]
        weekly.append((week * WEEK - MONDAY, value / prior - 1))
        prior = value
    return {'equity': equity, 'weekly_returns': weekly, 'trades': trades, 'max_drawdown': dd}
