"""Offline PORT1 selector and closed-candle plugin adapter; never submits orders."""
import hashlib
import json
import random
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from .exness_sessions import regular_session_gap
from .market import Candle
from .portfolio_simulator import Signal, simulate_portfolio
from .research_candles import resample
from .research_validation import Decision, Trial, TrialLog
from .strategies import discover, evaluate

TRADERS = ('bb_squeeze_breakout', 'donchian_ts_momentum', 'ema_pullback', 'rsi2_mean_reversion')
INTERVAL = {'bb_squeeze_breakout': 14400, 'donchian_ts_momentum': 14400,
            'ema_pullback': 14400, 'rsi2_mean_reversion': 86400, 'blocks': 14400}
RISK = 0.005 / 4


class BetaView:
    """Closed (close_ts, close) series exposed only up to `now`; no later price is reachable."""

    def __init__(self, series, keep=600):
        self._rows = {k: list(v) for k, v in series.items()}
        self._ts = {k: [t for t, _ in v] for k, v in self._rows.items()}
        self._keep = keep
        self.now = None

    def advance(self, now):
        self.now = now

    def get(self, name, default=()):
        rows = self._rows.get(name)
        if rows is None or self.now is None:
            return default
        hi = bisect_right(self._ts[name], self.now)
        return rows[max(0, hi - self._keep):hi]


def selected(selector, timestamp, daily_btc, seed=0):
    """Select entries once per UTC week using only candles closed at decision time."""
    if selector == 'equal':
        return frozenset(TRADERS)
    if selector.startswith('only:'):  # FWD1 baseline: a single plugin alone in the account
        if selector[5:] not in TRADERS:
            raise ValueError('unknown plugin')
        return frozenset((selector[5:],))
    week = (timestamp + 3 * 86400) // (7 * 86400)
    if selector == 'random':
        # Derive each week's seed independently; no dependence on callback count.
        key = hashlib.sha256(f'PORT1:{seed}:{week}'.encode()).digest()
        return frozenset((random.Random(int.from_bytes(key, 'big')).choice(TRADERS),))
    if selector != 'regime':
        raise ValueError('unknown selector')
    monday = week * 7 * 86400 - 3 * 86400
    rows = [c for c in daily_btc if c.time + 86400 <= monday][-200:]
    if len(rows) != 200 or rows[-1].time + 86400 != monday or any(b.time - a.time != 86400 for a, b in zip(rows, rows[1:])):
        return frozenset()
    if rows[-1].close > sum(c.close for c in rows) / 200:
        return frozenset(('donchian_ts_momentum', 'ema_pullback'))
    return frozenset(('bb_squeeze_breakout', 'rsi2_mean_reversion'))


def _venue_regime(timestamp, symbols, higher):
    """Select weekly regime from the venue's own closed D1 candles (basket majority above SMA200)."""
    week = (timestamp + 3 * 86400) // (7 * 86400)
    monday = week * 7 * 86400 - 3 * 86400
    valid = uptrend = 0
    for sym in symbols:
        rows = [c for c in higher[(sym, 86400)] if c.time + 86400 <= monday][-200:]
        if (
            len(rows) == 200
            and rows[-1].time + 86400 == monday
            and all(b.time - a.time == 86400 for a, b in zip(rows, rows[1:]))
        ):
            valid += 1
            if rows[-1].close > sum(c.close for c in rows) / 200:
                uptrend += 1
    if not valid:
        return frozenset()
    if uptrend * 2 >= valid:
        return frozenset(('donchian_ts_momentum', 'ema_pullback'))
    return frozenset(('bb_squeeze_breakout', 'rsi2_mean_reversion'))


def summarize(curve, step=900, grid='full', boundary_tolerance=0):
    """Calendar returns from marks. grid='full': every `step` mark must exist and be known.

    grid='events': only existing curve points are required (scheduled market closures
    cannot be told from missing data, so such gaps are counted, not classified).
    boundary_tolerance>0 (events grid): a week boundary with no mark uses the latest earlier
    mark if it is at most that many seconds old; every in-period mark must still be known.
    """
    if not curve:
        return {'weekly': [], 'monthly': [], 'coverage': {'expected_marks': 0, 'available_marks': 0, 'missing_marks': 0}}
    marks = {row['timestamp']: row['equity'] for row in curve}
    stamps = sorted(marks)
    first, last = stamps[0], stamps[-1]
    if grid == 'full':
        expected = range((first + step - 1) // step * step, last + 1, step)
        expected_count = len(expected)
        available = sum(marks.get(t) is not None for t in expected)
        extra = {}
    else:
        expected_count = len(stamps)
        available = sum(marks[t] is not None for t in stamps)
        extra = {'unclassified_gaps': sum(1 for a, b in zip(stamps, stamps[1:]) if b - a > step)}

    def at(t):
        if t in marks or grid == 'full' or not boundary_tolerance:
            return marks.get(t)
        i = bisect_right(stamps, t) - 1
        return marks[stamps[i]] if i >= 0 and t - stamps[i] <= boundary_tolerance else None

    def known(a, b):
        if grid == 'full':
            return all(marks.get(t) is not None for t in range(a, b + 1, step))
        points = stamps[bisect_left(stamps, a):bisect_right(stamps, b)]
        return at(a) is not None and at(b) is not None and all(marks[t] is not None for t in points)

    def periods(frequency):
        start = datetime.fromtimestamp(first, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        if frequency == 'weekly':
            start += timedelta(days=(-start.weekday()) % 7)
            if start.timestamp() < first:
                start += timedelta(days=7)
        else:
            start = start.replace(day=1)
            if start.timestamp() < first:
                start = start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
        out = []
        while True:
            end = start + timedelta(days=7) if frequency == 'weekly' else start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
            a, b = int(start.timestamp()), int(end.timestamp())
            if b > last:
                break
            valid = known(a, b) and at(a) > 0
            out.append({'start': a, 'end': b, 'status': 'ok' if valid else 'unavailable',
                        'equity_start': at(a), 'equity_end': at(b),
                        'return': at(b) / at(a) - 1 if valid else None})
            start = end
        return out
    return {'weekly': periods('weekly'), 'monthly': periods('monthly'),
            'coverage': {'expected_marks': expected_count, 'available_marks': available,
                         'missing_marks': expected_count - available, **extra}}


def decisions(result, bar_seconds=900, costs_complete_from=None):
    """Closed trades and open positions as Decision records; beta unknown => one cluster."""
    versions = {name: module.version for name, module in discover().items()}
    complete_from = costs_complete_from or {}
    out = []
    for t in result['trades']:
        strategy = t['strategy'] or 'unknown'
        r = t['pnl'] / t['risk'] if t['risk'] > 0 else None
        complete = t['opened_at'] >= complete_from.get(t['symbol'], float('inf'))
        out.append(Decision(strategy, versions.get(strategy, '0'), t['symbol'], t['side'],
                            t['opened_at'] - bar_seconds, t['opened_at'], t['closed_at'], None,
                            'closed', complete, r))
    last = result['curve'][-1]['timestamp'] if result['curve'] else 0
    for p in result['positions'].values():
        strategy = p['strategy'] or 'unknown'
        out.append(Decision(strategy, versions.get(strategy, '0'), p['symbol'], p['side'],
                            p['opened_at'] - bar_seconds, p['opened_at'], max(last, p['opened_at']),
                            None, 'censored', False, None))
    return out


def run_portfolio(bars, carry=(), selector='equal', seed=0, beta_candles=None, *, bar_seconds=900,
                  listing_start=None, grid='full', halt_on_missing_mark=True, plugin_cache=None,
                  session_tolerance=0, regime_daily=None, max_age=0, cluster='btc_beta',
                  per_plugin=False, risk=None, daily_loss_limit=0.05, scheduled_forex=False):
    """Replay closed bars with all registered plugins sharing one C3 account.

    bar_seconds 900 builds H4/D1 from M15; 14400 uses H4 bars directly and builds D1 from
    six contiguous H4 bars. Bars carry executable bid/ask; H4 forex indicators use bid,
    other indicators use midpoint.
    plugin_cache (a dict owned by the caller) reuses position-independent plugin results
    across trials of the same bars; every result is a pure function of closed candles.
    session_tolerance>0 (seconds, H4 mode only) retimes permitted closures and D1 uses UTC
    days holding >=3 H4 bars. Forex closures must also match the regular session calendar.
    0 keeps strict contiguity (24/7 markets).
    regime_daily: optional closed D1 BTC candles used by the regime selector instead of own feed.
    per_plugin=True (FWD1): one position per (symbol, plugin), opposite sides allowed, all counted in the caps.
    risk: per-signal risk fraction of equity (default RISK = 0.005 / 4, the locked PORT1 value; FWD1 uses 0.005).
    daily_loss_limit: in-memory daily latch (default 0.05 as PORT1); 1.0 never latches (FWD1 paper is observe-only).
    """
    if bar_seconds not in (900, 14400):
        raise ValueError('bar_seconds must be 900 or 14400')
    bars = tuple(bars)
    symbols = sorted({bar.symbol for bar in bars})
    opens = defaultdict(set)
    closes = defaultdict(set)
    for bar in bars:
        opens[bar.timestamp].add(bar.symbol)
        closes[bar.timestamp + bar_seconds].add(bar.symbol)
    registry = discover()
    if set(registry) != set(TRADERS) | {'blocks'}:
        raise ValueError('plugin registry differs from locked PORT1 universe')
    names = sorted(registry)
    configs = {name: dict(module.config_schema) for name, module in registry.items()}
    configs['blocks'] = {'version': 1, 'strategy': 'blocks',
                         'blocks': [{'id': 'ema', 'type': 'ema', 'period': 20}]}
    candles = defaultdict(lambda: deque(maxlen=96))
    higher = defaultdict(lambda: deque(maxlen=250))
    audit = defaultdict(lambda: defaultdict(int))
    submitted = defaultdict(list)
    flat_cache = pos_cache = shared = None
    if plugin_cache is not None:
        flat_cache = plugin_cache.setdefault('flat', {})
        pos_cache = plugin_cache.setdefault('pos', {})
        shared = plugin_cache.setdefault('values', {})
    sym_index = {s: i for i, s in enumerate(symbols)}

    shift = defaultdict(int)
    dshift = defaultdict(int)
    last_open = {}
    last_day = {}
    recent = defaultdict(lambda: deque(maxlen=12))
    min_day = 3 if session_tolerance else 6

    def add_h4(symbol, timestamp, prices, *, forex=False):
        rows = higher[(symbol, 14400)]
        daily = higher[(symbol, 86400)]
        bar_open = timestamp - 14400
        if symbol in last_open:
            gap = bar_open - last_open[symbol] - 14400
            if gap and ((forex and not regular_session_gap(last_open[symbol], bar_open, 14400, symbol))
                        or not session_tolerance or gap > session_tolerance):
                rows.clear()
                daily.clear()
                recent[symbol].clear()
                last_day.pop(symbol, None)
            elif gap:
                shift[symbol] += gap
        last_open[symbol] = bar_open
        candle = Candle(bar_open - shift[symbol], *prices, 0.0)
        rows.append(candle)
        recent[symbol].append((bar_open, candle))
        if timestamp % 86400 == 0:
            day_open = timestamp - 86400
            tail = [c for t, c in recent[symbol] if t >= day_open]
            if len(tail) >= min_day:
                if symbol in last_day:
                    gap = day_open - last_day[symbol] - 86400
                    if gap and (not session_tolerance or gap > session_tolerance):
                        daily.clear()
                    elif gap:
                        dshift[symbol] += gap
                last_day[symbol] = day_open
                daily.append(Candle(day_open - dshift[symbol], tail[0].open, max(c.high for c in tail),
                                    min(c.low for c in tail), tail[-1].close, 0.0))

    def on_close(timestamp, closed_bars, positions):
        if hasattr(beta_candles, 'advance'):
            beta_candles.advance(timestamp)
        for symbol, bar in closed_bars.items():
            mid = tuple((a + b) / 2 for a, b in zip(bar.bid, bar.ask))
            if bar_seconds == 14400:
                add_h4(symbol, timestamp, bar.bid if bar.venue == 'forex' else mid, forex=bar.venue == 'forex')
                continue
            rows = candles[symbol]
            bar_open = timestamp - 900
            if rows and bar_open != rows[-1].time + 900:
                rows.clear()
                higher[(symbol, 14400)].clear()
                higher[(symbol, 86400)].clear()
            rows.append(Candle(bar_open, *mid, 0.0))
        if bar_seconds == 900:
            for symbol in sorted(closed_bars):
                rows = candles[symbol]
                for seconds in (14400, 86400):
                    if timestamp % seconds:
                        continue
                    batch = resample(list(rows), seconds, as_of=timestamp)
                    if batch and batch[-1].time + seconds == timestamp:
                        target = higher[(symbol, seconds)]
                        if target and batch[-1].time != target[-1].time + seconds:
                            target.clear()
                        target.append(batch[-1])
        signals, exits = [], []
        enabled = None
        for symbol in sorted(closed_bars):
            for name in names:
                seconds = INTERVAL[name]
                if timestamp % seconds:
                    continue
                history = higher[(symbol, seconds)]
                as_of = timestamp - (shift[symbol] if seconds == 14400 else dshift[symbol])
                if not history or history[-1].time + seconds != as_of:
                    audit[name]['missing_candle'] += 1
                    continue
                position = positions.get((symbol, name) if per_plugin else symbol)
                side = ('long' if position['side'] == 1 else 'short') if position else 'flat'
                held = max(0, (timestamp - position['opened_at']) // seconds) if position else 0
                hit = None
                if flat_cache is not None:
                    if position is None:
                        key = ((timestamp // bar_seconds) * 16 + sym_index[symbol]) * 8 + names.index(name)
                        hit = flat_cache.get(key)
                    else:
                        key = (symbol, name, timestamp, side, held)
                        hit = pos_cache.get(key)
                if hit is None:
                    res = evaluate(list(history), {'config': configs[name], 'as_of': as_of,
                                                   'interval': seconds, 'position': side,
                                                   'bars_held': held, 'size': 1.0})
                    hit = (res['state'], res.get('side'), res.get('SL'), res.get('TP'), bool(res.get('exit_signal')))
                    if flat_cache is not None:
                        hit = shared.setdefault(hit, hit)
                        (flat_cache if position is None else pos_cache)[key] = hit
                state, pside, stop, target, exit_signal = hit
                audit[name][state] += 1
                if position and position['strategy'] == name and exit_signal:
                    exits.append((symbol, name) if per_plugin else symbol)
                if state == 'ready':
                    if enabled is None:
                        if selector == 'regime' and regime_daily is None and cluster == 'currency':
                            enabled = _venue_regime(timestamp, symbols, higher)
                        else:
                            enabled = selected(
                                selector,
                                timestamp,
                                regime_daily if regime_daily is not None else higher[('BTC_USDT', 86400)],
                                seed,
                            )
                    if name in enabled:
                        signals.append(Signal(timestamp, symbol, 1 if pside == 'long' else -1,
                                              stop, target, name, risk_fraction=RISK if risk is None else risk))
                        submitted[(timestamp, symbol)].append(name)
        return signals, exits

    result = simulate_portfolio(bars, (), carry, beta_candles=beta_candles, on_close=on_close,
                                bar_duration=bar_seconds, halt_on_missing_mark=halt_on_missing_mark,
                                max_age=max_age, cluster=cluster, per_plugin=per_plugin,
                                daily_loss_limit=daily_loss_limit, strict_defaults=True,
                                scheduled_forex=scheduled_forex)  # locked PORT: old ceilings
    # C3 rejections do not identify strategy; preserve ambiguity rather than invent attribution.
    rejected = defaultdict(lambda: defaultdict(int))
    for timestamp, symbol, strategy, reason in (result['rejected_detail'] if per_plugin else
                                                 ((t, sy, '', why) for t, sy, why in result['rejected'])):
        candidates = submitted.get((timestamp, symbol), [])
        # per_plugin: the rejected signal carries its own strategy; otherwise attribute only when unambiguous.
        name = strategy if per_plugin and strategy else candidates[0] if len(candidates) == 1 else 'unattributed'
        rejected[name][reason] += 1
    result['rejections_by_plugin'] = {name: dict(rejected[name]) for name in (*names, 'unattributed')}
    result['plugin_audit'] = {name: dict(audit[name]) for name in names}
    # A flat account still needs complete market coverage; C3 alone has no position to mark.
    if grid == 'full':
        first_seen = listing_start or {}
        last_open = max(opens, default=0)

        def covered(ts):
            need_open = {s for s in symbols if first_seen.get(s, -1) <= ts} if ts <= last_open else set()
            need_close = {s for s in symbols if first_seen.get(s, -1) + bar_seconds <= ts}
            return need_open <= opens.get(ts, set()) and need_close <= closes.get(ts, set())
        reporting_curve = [dict(row, equity=row['equity'] if covered(row['timestamp']) else None)
                           for row in result['curve']]
    else:
        reporting_curve = result['curve']
    result['curve'] = reporting_curve
    result['equity'] = reporting_curve[-1]['equity'] if reporting_curve else None
    open_carry = sum(p['carry'] - p['entry_fee'] for p in result['positions'].values())
    result['ledger_residual'] = result['cash'] - (10000.0 + sum(t['pnl'] for t in result['trades']) + open_carry)
    result['max_risk_over_equity'] = max((row['risk'] / row['equity'] for row in reporting_curve
                                          if row['equity'] and row['equity'] > 0), default=0.0)
    result.update(summarize(reporting_curve, bar_seconds, grid, session_tolerance))
    result['selector'] = selector
    result['seed'] = seed if selector == 'random' else None
    result['label'] = 'exploratory / paper_only'
    return result


TRIAL_CONFIGS = [('equal', 0)] + [('random', seed) for seed in range(100)] + [('regime', 0)]


def trial_spec(selector, seed, cluster='btc_beta'):
    config = {'selector': selector, 'seed': seed, 'risk': RISK, 'plugins': TRADERS}
    if cluster != 'btc_beta':  # PORT2: new trial family; PORT1 digests stay unchanged
        config['cluster'] = cluster
    digest = hashlib.sha256(json.dumps(config, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return f'{selector}:{seed}', digest


def run_trials(bars, carry=(), beta_candles=None, **kwargs):
    """Run locked 102 trials, recording even failures without selecting a winner."""
    bars, carry = tuple(bars), tuple(carry)
    log, results = TrialLog(), []
    for selector, seed in TRIAL_CONFIGS:
        trial_id, digest = trial_spec(selector, seed)
        try:
            result = run_portfolio(bars, carry, selector, seed, beta_candles, **kwargs)
            weekly = result['weekly']
            returns = tuple(row['return'] for row in weekly) if weekly and all(row['status'] == 'ok' for row in weekly) else ()
            log.add(Trial(trial_id, digest, oos_returns=returns, periods_per_year=52,
                          notes='development only; not independent OOS'))
            results.append({'id': trial_id, 'status': 'ok', 'result': result})
        except Exception as exc:
            log.add(Trial(trial_id, digest, status='failed', notes=f'{type(exc).__name__}: {exc}'))
            results.append({'id': trial_id, 'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'})
    log.lock()
    return log, results

def plugin_pnl(result, initial=10000.0):
    """Realized PnL per plugin from closed trades (pnl is net of fees and carry), total and per UTC year.

    max_dd_pct: peak-to-trough of the plugin's own cumulative realized PnL in close order, over
    initial equity. dd_window_pnl: plugin PnL closed inside the portfolio's equity max-drawdown window.
    Open positions are not included (reported as open_positions).
    """
    curve = [r for r in result['curve'] if r['equity'] is not None]
    peak = trough = None
    hi = curve[0] if curve else None
    worst = 0.0
    for row in curve:
        if row['equity'] > hi['equity']:
            hi = row
        if hi['equity'] - row['equity'] > worst:
            worst, peak, trough = hi['equity'] - row['equity'], hi['timestamp'], row['timestamp']
    out = {}
    for name in sorted({t['strategy'] or 'unknown' for t in result['trades']} | set(TRADERS)):
        rows = sorted((t for t in result['trades'] if (t['strategy'] or 'unknown') == name), key=lambda t: t['closed_at'])
        cum = top = dd = 0.0
        for t in rows:
            cum += t['pnl']
            top = max(top, cum)
            dd = max(dd, top - cum)
        years = {}
        for t in rows:
            y = str(datetime.fromtimestamp(t['closed_at'], timezone.utc).year)
            s = years.setdefault(y, {'trades': 0, 'wins': 0, 'net': 0.0})
            s['trades'] += 1
            s['wins'] += t['pnl'] > 0
            s['net'] += t['pnl']
        for s in years.values():
            s['win_rate'] = s['wins'] / s['trades']
            s['net_pct'] = s['net'] / initial
        n = len(rows)
        out[name] = {'trades': n, 'wins': sum(t['pnl'] > 0 for t in rows), 'win_rate': sum(t['pnl'] > 0 for t in rows) / n if n else None,
                     'net': cum, 'net_pct': cum / initial, 'max_dd': dd, 'max_dd_pct': dd / initial,
                     'dd_window_pnl': sum(t['pnl'] for t in rows if peak is not None and peak < t['closed_at'] <= trough),
                     'open_positions': sum((p['strategy'] or 'unknown') == name for p in result['positions'].values()),
                     'by_year': years}
    return {'plugins': out, 'portfolio_dd_window': {'peak': peak, 'trough': trough, 'drop': worst},
            'total_net': sum(v['net'] for v in out.values())}
