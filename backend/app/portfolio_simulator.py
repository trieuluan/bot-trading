"""Deterministic UTC bar replay; inputs are historical snapshots, never live adapters.

Bars carry executable bid/ask OHLC, account-currency conversion and round-trip
cost assumptions. No volume, partial fills or liquidation are modelled.
Missing bars make equity unavailable and block entries, never manufacture PnL.
"""
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, Decimal
from math import isfinite

from .risk_admission import AdmissionRejected, Exposure, check_admission


@dataclass(frozen=True)
class Bar:
    timestamp: int  # UTC Unix seconds, bar open
    symbol: str
    bid: tuple[float, float, float, float]  # open, high, low, close
    ask: tuple[float, float, float, float]
    conversion: float  # quote currency to account currency
    contract_size: float
    step: float
    min_size: float
    max_size: float
    fee_rate: float  # charged on notional at each fill
    slippage: float  # adverse price fraction at each fill
    margin_rate: float
    venue: str = "forex"


@dataclass(frozen=True)
class Signal:
    timestamp: int  # signal close; fill at a strictly later bar open
    symbol: str
    side: int  # +1 long, -1 short
    stop: float
    target: float | None = None
    strategy: str = ""
    risk_fraction: float | None = None


@dataclass(frozen=True)
class Carry:
    timestamp: int
    symbol: str
    amount_per_unit: float  # signed account-currency funding/swap per unit
    per_side: bool = False  # True: amount is the long-side flow; shorts receive the opposite sign


def _positive(value):
    return isinstance(value, (int, float)) and isfinite(value) and value > 0


def _validate_bar(bar):
    if not isinstance(bar.timestamp, int) or isinstance(bar.timestamp, bool):
        raise ValueError("timestamps must be UTC Unix seconds")
    if not bar.symbol or bar.venue not in ("forex", "futures"):
        raise ValueError("invalid symbol or venue")
    if not all(_positive(x) for x in (bar.conversion, bar.contract_size, bar.step, bar.min_size, bar.max_size, bar.margin_rate)):
        raise ValueError("invalid specs or conversion")
    if bar.max_size < bar.min_size or not all(isfinite(x) and 0 <= x < 1 for x in (bar.fee_rate, bar.slippage)):
        raise ValueError("invalid costs or size bounds")
    for side in (bar.bid, bar.ask):
        if len(side) != 4 or not all(_positive(x) for x in side):
            raise ValueError("invalid OHLC")
        opening, high, low, closing = side
        if low > min(opening, closing) or high < max(opening, closing) or low > high:
            raise ValueError("invalid OHLC")
    if any(b > a for b, a in zip(bar.bid, bar.ask)):
        raise ValueError("crossed bid/ask")


def simulate_portfolio(bars, signals, carry=(), *, initial_equity=10000.0,
                       risk_fraction=0.005, risk_cap=0.04, max_age=0,
                       beta_candles=None, beta_timeframe=14400, beta_limit=3,
                       notional_limit=2.0, pending_exposures=(), daily_loss_limit=0.05,
                       on_close=None, bar_duration=None, halt_on_missing_mark=True, cluster="btc_beta"):
    """Replay one account. Signal fills at its symbol's next available open.

    max_age is seconds permitted for marks; default requires synchronized bars.
    Signals reserve risk at the signal close using available marks; external
    reservations must be supplied as pending_exposures. Reservations expire at
    the next global bar if their symbol is absent. Carry applies before fills.
    The daily latch is in-memory and observes open/close marks only; no rearm.
    Gross notional includes all venues, a conservative limit for forex accounts.
    With bar_duration, bars close that many seconds after their open; callback
    on_close(timestamp, closed_bars, positions) returns (signals, exit_symbols).
    Snapshots are copies. Entries and requested exits fill strictly after close.
    Without bar_duration, legacy bars are treated as already closed at timestamp.
    halt_on_missing_mark=False keeps entries blocked while equity is unavailable but does
    not latch the loss halt; only a real loss-limit breach latches (research replays).
    cluster 'btc_beta' (default) or 'currency' (forex: same-direction cap per base/quote currency).
    """
    if (not _positive(initial_equity) or not 0 < risk_fraction <= 0.005 or not risk_fraction <= risk_cap <= 0.04
            or not isinstance(max_age, int) or max_age < 0 or not 0 < daily_loss_limit <= 1
            or beta_limit not in (1, 2, 3) or not 0 < notional_limit <= 3):
        raise ValueError("invalid account configuration")
    if on_close is not None and bar_duration is None:
        raise ValueError("on_close requires bar_duration")
    if bar_duration is not None and (not isinstance(bar_duration, int) or isinstance(bar_duration, bool) or bar_duration <= 0):
        raise ValueError("invalid bar_duration")
    beta_candles = {} if beta_candles is None else beta_candles
    pending_exposures = tuple(pending_exposures)
    bars = list(bars)
    signals = list(signals)
    carry = list(carry)
    by_time = {}
    for bar in bars:
        _validate_bar(bar)
        group = by_time.setdefault(bar.timestamp, {})
        if bar.symbol in group:
            raise ValueError("duplicate symbol bar")
        group[bar.symbol] = bar
    def validate_signal(s):
        if not isinstance(s, Signal) or not isinstance(s.timestamp, int) or isinstance(s.timestamp, bool) or not s.symbol or s.side not in (-1, 1) or not _positive(s.stop) or (s.target is not None and not _positive(s.target)):
            raise ValueError("invalid signal")
        if s.risk_fraction is not None and (not _positive(s.risk_fraction) or s.risk_fraction > risk_fraction):
            raise ValueError("invalid signal risk_fraction")
    for s in signals:
        validate_signal(s)
    for c in carry:
        if not isinstance(c.timestamp, int) or isinstance(c.timestamp, bool) or not c.symbol or not isfinite(c.amount_per_unit):
            raise ValueError("invalid carry")
    close_times = {}
    if bar_duration is not None:
        previous = {}
        for b in sorted(bars, key=lambda item: (item.symbol, item.timestamp)):
            if b.symbol in previous and b.timestamp < previous[b.symbol] + bar_duration:
                raise ValueError("overlapping symbol bars")
            previous[b.symbol] = b.timestamp
        for b in bars:
            close_times.setdefault(b.timestamp + bar_duration, {})[b.symbol] = replace(b, timestamp=b.timestamp + bar_duration)
    events = sorted(set(close_times) | set(by_time) | {s.timestamp for s in signals} | {c.timestamp for c in carry})
    signal_events = {}
    carry_events = {}
    for s in signals:
        signal_events.setdefault(s.timestamp, []).append(s)
    for c in carry:
        carry_events.setdefault(c.timestamp, []).append(c)
    cash = float(initial_equity)
    positions = {}
    marks = {}
    pending = []
    pending_exits = {}
    trades = []
    rejected = []
    curve = []
    costs = 0.0
    halted = False
    day = None
    day_start = None

    def check_daily(timestamp):
        nonlocal day, day_start, halted
        current_day = timestamp // 86400
        current_equity = equity(timestamp)
        if day is None:
            day, day_start = current_day, initial_equity
        elif day != current_day:
            day = current_day
            day_start = current_equity
        if day_start is None and current_equity is not None and not halt_on_missing_mark:
            day_start = current_equity
        if current_equity is None or day_start is None or day_start <= 0:
            if current_equity is not None or halt_on_missing_mark:
                halted = True
        elif current_equity <= day_start * (1 - daily_loss_limit):
            halted = True

    def equity(now):
        total = cash
        for symbol, p in positions.items():
            b = marks.get(symbol)
            if b is None or now - b.timestamp > max_age:
                return None
            price = b.bid[3] if p['side'] == 1 else b.ask[3]
            total += (price - p['entry']) * p['side'] * p['size'] * p['contract'] * b.conversion
        return total

    def close(symbol, bar, price, reason):
        nonlocal cash, costs
        p = positions.pop(symbol)
        price *= 1 - p['side'] * bar.slippage
        notional = price * p['size'] * p['contract'] * bar.conversion
        fee = notional * bar.fee_rate
        pnl = (price - p['entry']) * p['side'] * p['size'] * p['contract'] * bar.conversion
        cash += pnl - fee
        costs += fee
        trades.append({**p, 'exit': price, 'closed_at': bar.timestamp, 'reason': reason, 'pnl': pnl - fee - p['entry_fee'] + p['carry']})

    def exits(symbol, bar, opening_only=False):
        p = positions[symbol]
        opening, high, low, _ = bar.bid if p['side'] == 1 else bar.ask
        if opening_only:
            high = low = opening
        stop_hit = low <= p['stop'] if p['side'] == 1 else high >= p['stop']
        target_hit = p['target'] is not None and (high >= p['target'] if p['side'] == 1 else low <= p['target'])
        if stop_hit:
            close(symbol, bar, min(opening, p['stop']) if p['side'] == 1 else max(opening, p['stop']), 'stop')
        elif target_hit:
            close(symbol, bar, p['target'], 'target')

    def process_close(timestamp, closed):
        for symbol in sorted(set(positions) & set(closed)):
            exits(symbol, closed[symbol])
        marks.update(closed)
        check_daily(timestamp)
        generated = []
        if on_close is not None and closed:
            generated, requested_exits = on_close(timestamp, dict(closed), {symbol: dict(p) for symbol, p in positions.items()})
            generated = list(generated)
            for s in generated:
                validate_signal(s)
                if s.timestamp != timestamp:
                    raise ValueError("callback signal timestamp must equal close timestamp")
            for symbol in requested_exits:
                if symbol in positions:
                    pending_exits.setdefault(symbol, timestamp)
        for s in sorted(signal_events.get(timestamp, []) + generated, key=lambda x: (x.symbol, x.strategy, x.side)):
            b = marks.get(s.symbol)
            eq = equity(timestamp)
            if halted:
                rejected.append((timestamp, s.symbol, 'daily_halt'))
                continue
            if b is None or timestamp - b.timestamp > max_age or eq is None or eq <= 0:
                rejected.append((timestamp, s.symbol, 'overlap_or_stale_equity'))
                continue
            if s.symbol in positions or any(item[0].symbol == s.symbol for item in pending):
                rejected.append((timestamp, s.symbol, 'overlap_or_stale_equity'))
                continue
            entry = (b.ask[3] if s.side == 1 else b.bid[3]) * (1 + s.side * b.slippage)
            stop_fill = s.stop * (1 - s.side * b.slippage)
            if s.side * (entry - s.stop) <= 0 or (s.target is not None and s.side * (s.target - entry) <= 0):
                rejected.append((timestamp, s.symbol, 'invalid_stop_or_target'))
                continue
            if any(not isinstance(p, Exposure) or not _positive(p.risk) or not _positive(p.notional)
                   for p in pending_exposures):
                rejected.append((timestamp, s.symbol, 'invalid pending exposure'))
                continue
            unit_risk = (abs(entry - stop_fill) + b.fee_rate * (entry + stop_fill)) * b.contract_size * b.conversion
            remaining = max(0, eq * risk_cap - sum(p['risk'] for p in positions.values())
                            - sum(p.risk for p in pending_exposures) - sum(item[2].risk for item in pending))
            raw = min(eq * (s.risk_fraction if s.risk_fraction is not None else risk_fraction), remaining) / unit_risk
            size = float((Decimal(str(min(raw, b.max_size))) / Decimal(str(b.step))).to_integral_value(rounding=ROUND_DOWN) * Decimal(str(b.step)))
            margin = size * entry * b.contract_size * b.conversion * b.margin_rate
            if size < b.min_size or margin + sum(p['margin'] for p in positions.values()) + sum(item[3] for item in pending) > eq:
                rejected.append((timestamp, s.symbol, 'risk_size_or_margin'))
                continue
            exposures = list(pending_exposures) + [item[2] for item in pending]
            for symbol, position in positions.items():
                mark = marks[symbol]
                price = mark.bid[3] if position['side'] == 1 else mark.ask[3]
                exposures.append(Exposure(symbol, 'long' if position['side'] == 1 else 'short', position['risk'],
                                          price * position['size'] * position['contract'] * mark.conversion))
            candidate = Exposure(s.symbol, 'long' if s.side == 1 else 'short', size * unit_risk,
                                 size * entry * b.contract_size * b.conversion)
            try:
                check_admission(eq, exposures, candidate, beta_candles, timestamp, beta_timeframe,
                                portfolio_limit=risk_cap, order_limit=risk_fraction,
                                beta_limit=beta_limit, notional_limit=notional_limit, cluster=cluster)
            except AdmissionRejected as exc:
                rejected.append((timestamp, s.symbol, str(exc)))
                continue
            pending.append((s, size, candidate, margin))

    for timestamp in events:
        current = by_time.get(timestamp, {})
        if bar_duration is not None and (timestamp in close_times or timestamp in signal_events):
            process_close(timestamp, close_times.get(timestamp, {}))
        # Existing positions pay scheduled carry before any fills at this time.
        for c in carry_events.get(timestamp, []):
            if c.symbol in positions:
                amount = c.amount_per_unit * positions[c.symbol]['size'] * (positions[c.symbol]['side'] if c.per_side else 1)
                positions[c.symbol]['carry'] += amount
                cash += amount
        # Only opening gaps are known before new orders; intrabar exits follow.
        for symbol in sorted(set(positions) & set(current)):
            exits(symbol, current[symbol], opening_only=True)
        for symbol, requested_at in list(pending_exits.items()):
            if symbol not in positions:
                del pending_exits[symbol]
            elif timestamp > requested_at and symbol in current:
                b = current[symbol]
                close(symbol, b, b.bid[0] if positions[symbol]['side'] == 1 else b.ask[0], 'exit_signal')
                del pending_exits[symbol]
        # Current opens are known; current highs, lows and closes are not.
        for symbol, bar in current.items():
            marks[symbol] = replace(bar, bid=(bar.bid[0],) * 4, ask=(bar.ask[0],) * 4)
        check_daily(timestamp)
        filling = [item for item in pending if item[0].timestamp < timestamp] if current else []
        if current:
            pending = [item for item in pending if item[0].timestamp >= timestamp]
        for index, (s, reserved_size, reserved_exposure, reserved_margin) in enumerate(filling):
            b = current.get(s.symbol)
            if b is None:
                rejected.append((timestamp, s.symbol, 'missing_next_bar'))
                continue
            eq = equity(timestamp)
            if halted:
                rejected.append((timestamp, s.symbol, 'daily_halt'))
                continue
            if s.symbol in positions or eq is None or eq <= 0:
                rejected.append((timestamp, s.symbol, 'overlap_or_stale_equity'))
                continue
            entry = (b.ask[0] if s.side == 1 else b.bid[0]) * (1 + s.side * b.slippage)
            stop_fill = s.stop * (1 - s.side * b.slippage)
            if s.side * (entry - s.stop) <= 0 or (s.target is not None and s.side * (s.target - entry) <= 0):
                rejected.append((timestamp, s.symbol, 'invalid_stop_or_target'))
                continue
            unit_risk = (abs(entry - stop_fill) + b.fee_rate * (entry + stop_fill)) * b.contract_size * b.conversion
            if any(not isinstance(p, Exposure) or not _positive(p.risk) or not _positive(p.notional)
                   for p in pending_exposures):
                rejected.append((timestamp, s.symbol, 'invalid pending exposure'))
                continue
            other_reservations = filling[index + 1:] + pending
            remaining = max(0, eq * risk_cap - sum(p['risk'] for p in positions.values())
                            - sum(p.risk for p in pending_exposures)
                            - sum(item[2].risk for item in other_reservations))
            raw = min(reserved_size, min(reserved_exposure.risk, eq * (s.risk_fraction if s.risk_fraction is not None else risk_fraction), remaining) / unit_risk)
            size = float((Decimal(str(min(raw, b.max_size))) / Decimal(str(b.step))).to_integral_value(rounding=ROUND_DOWN) * Decimal(str(b.step)))
            margin = size * entry * b.contract_size * b.conversion * b.margin_rate
            used_margin = sum(p['margin'] for p in positions.values()) + sum(item[3] for item in other_reservations)
            if size < b.min_size or margin + used_margin > eq:
                rejected.append((timestamp, s.symbol, 'risk_size_or_margin'))
                continue
            exposures = list(pending_exposures) + [item[2] for item in other_reservations]
            for symbol, position in positions.items():
                mark = marks[symbol]
                price = mark.bid[3] if position['side'] == 1 else mark.ask[3]
                notional = price * position['size'] * position['contract'] * mark.conversion
                exposures.append(Exposure(symbol, 'long' if position['side'] == 1 else 'short', position['risk'], notional))
            candidate = Exposure(s.symbol, 'long' if s.side == 1 else 'short', size * unit_risk,
                                 size * entry * b.contract_size * b.conversion)
            try:
                check_admission(eq, exposures, candidate, beta_candles, timestamp, beta_timeframe,
                                portfolio_limit=risk_cap, order_limit=risk_fraction,
                                beta_limit=beta_limit, notional_limit=notional_limit, cluster=cluster)
            except AdmissionRejected as exc:
                rejected.append((timestamp, s.symbol, str(exc)))
                continue
            fee = size * entry * b.contract_size * b.conversion * b.fee_rate
            cash -= fee
            costs += fee
            positions[s.symbol] = {'symbol': s.symbol, 'side': s.side, 'entry': entry, 'stop': s.stop, 'target': s.target, 'size': size, 'contract': b.contract_size, 'risk': size * unit_risk, 'margin': margin, 'entry_fee': fee, 'carry': 0.0, 'opened_at': timestamp, 'strategy': s.strategy, 'venue': b.venue}
        if bar_duration is None:
            process_close(timestamp, current)
        curve.append({'timestamp': timestamp, 'equity': equity(timestamp), 'cash': cash, 'margin': sum(p['margin'] for p in positions.values()), 'risk': sum(p['risk'] for p in positions.values()) + sum(item[2].risk for item in pending)})
    for s, _, _, _ in pending:
        rejected.append((s.timestamp, s.symbol, 'no_next_bar'))
    return {'cash': cash, 'equity': equity(events[-1]) if events else cash, 'positions': positions, 'trades': trades, 'rejected': rejected, 'curve': curve, 'fees': costs, 'halted': halted, 'assumptions': ['no volume limits or partial fills', 'no liquidation', 'missing marks make equity unavailable', 'historical carry must be supplied explicitly']}
