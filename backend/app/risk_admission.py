"""Atomic admission contract for the new portfolio runner.

The reader and writer must use the supplied connection and cover every open and
pending exposure in the same account. Values are in the account currency, after
costs, conversion and rounding; unavailable values must be passed as None.
"""

import hashlib
import math
from dataclasses import dataclass

from sqlalchemy import text

from .risk_caps import validate_limits


@dataclass(frozen=True)
class Exposure:
    symbol: str
    side: str
    risk: float | None
    notional: float | None


class AdmissionRejected(ValueError):
    pass


def btc_beta(symbol, candles, as_of, timeframe):
    """Classify from 90 days of contiguous, closed H4/D1 prices; unknown is beta.

    candles maps symbols to (close timestamp in seconds, close price) sequences.
    No price after as_of participates. Incomplete or degenerate data is unknown.
    """
    if symbol == "BTC_USDT":
        return True
    if timeframe not in (14400, 86400) or not isinstance(as_of, int):
        return True
    count = 90 * 86400 // timeframe + 1
    end = as_of // timeframe * timeframe
    def returns(name):
        rows = [(t, p) for t, p in candles.get(name, ()) if end - (count - 1) * timeframe <= t <= end]
        if len(rows) != count:
            return None
        rows.sort()
        if any(t != end - (count - 1 - i) * timeframe or not isinstance(p, (int, float))
               or not math.isfinite(p) or p <= 0 for i, (t, p) in enumerate(rows)):
            return None
        return [rows[i][1] / rows[i - 1][1] - 1 for i in range(1, count)]
    try:
        a, b = returns("BTC_USDT"), returns(symbol)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return True
    if a is None or b is None:
        return True
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return True
    try:
        correlation = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)
    except (OverflowError, ZeroDivisionError):
        return True
    return not math.isfinite(correlation) or correlation >= 0.7


def currency_legs(symbol):
    """Forex/metal symbol -> ((base, +1), (quote, -1)): long EURUSD = long EUR, short USD. Unknown => None."""
    if not isinstance(symbol, str) or len(symbol) != 6 or not symbol.isalpha() or not symbol.isupper():
        return None
    return (symbol[:3], 1), (symbol[3:], -1)

def _positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _non_negative(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def check_admission(equity, exposures, candidate, candles, as_of, timeframe, *,
                    portfolio_limit=0.04, order_limit=0.005, beta_limit=3, notional_limit=2.0,
                    cluster="btc_beta", allow_same_pair=False, pair_limit=0.02, strict_defaults=False):
    """Reject invalid/incomplete snapshots and limits; exposure includes pending orders.

    strict_defaults=True keeps the locked PORT behaviour (limits may not exceed the defaults). Otherwise limits
    are only validated for absurd values (risk_caps.validate_limits); pair_limit caps one symbol's summed risk."""
    if strict_defaults:
        bad = (not _positive(portfolio_limit) or portfolio_limit > 0.04 or not _positive(order_limit)
               or order_limit > 0.005 or beta_limit not in (1, 2, 3) or not _positive(notional_limit)
               or notional_limit > 3)
    else:
        try:
            # pair cap can never bind above the total cap; clamp keeps small portfolio_limit callers valid.
            validate_limits(order_limit, None if pair_limit is None else min(pair_limit, portfolio_limit),
                            portfolio_limit, beta_limit, notional_limit)
            bad = False
        except ValueError:
            bad = True
    if not _positive(equity) or bad:
        raise AdmissionRejected("invalid limits or equity")
    rows = [*exposures, candidate]
    for idx, row in enumerate(rows):
        # Active exposures may have risk == 0.0 (e.g. BE-locked positions), while the new candidate must have risk > 0.
        risk_ok = _positive(row.risk) if idx == len(rows) - 1 else _non_negative(row.risk)
        if (not isinstance(row.symbol, str) or not row.symbol.strip() or row.side not in ("long", "short")
                or not risk_ok or not _positive(row.notional)):
            raise AdmissionRejected("missing or invalid exposure")
    # allow_same_pair (FWD1 per-plugin positions): same-pair rows are separate positions; they still add to every cap below.
    if not allow_same_pair and any(row.symbol == candidate.symbol for row in exposures):
        raise AdmissionRejected("pair already occupied")
    if candidate.risk > equity * order_limit:
        raise AdmissionRejected("order risk limit")
    if sum(row.risk for row in rows) > equity * portfolio_limit:
        raise AdmissionRejected("portfolio risk limit")
    if (pair_limit is not None and not strict_defaults
            and sum(r.risk for r in rows if r.symbol == candidate.symbol) > equity * pair_limit * (1 + 1e-9)):
        raise AdmissionRejected("pair risk limit")  # UI1 per-pair cap; strict/locked PORT runs never see it
    if sum(row.notional for row in rows) > equity * notional_limit:
        raise AdmissionRejected("gross notional limit")
    if cluster == "currency":
        # PORT2 forex rule: at most beta_limit same-direction positions (candidate included) per currency.
        legs = currency_legs(candidate.symbol)
        if legs is None:
            raise AdmissionRejected("unknown currency symbol")
        sign = 1 if candidate.side == "long" else -1
        for ccy, leg in legs:
            count = 0
            for row in rows:
                row_legs = currency_legs(row.symbol)
                if row_legs is None:
                    raise AdmissionRejected("unknown currency symbol")
                count += any(c == ccy and leg_sign * (1 if row.side == "long" else -1) == leg * sign for c, leg_sign in row_legs)
            if count > beta_limit:
                raise AdmissionRejected("currency direction limit")
    elif cluster != "btc_beta":
        raise AdmissionRejected("invalid cluster mode")
    elif btc_beta(candidate.symbol, candles, as_of, timeframe):
        count = sum(row.side == candidate.side and btc_beta(row.symbol, candles, as_of, timeframe) for row in rows)
        if count > beta_limit:
            raise AdmissionRejected("BTC-beta direction limit")


def account_lock_key(account):
    return int.from_bytes(hashlib.sha256(account.encode()).digest()[:8], "big", signed=True)

def admit(engine, account, candidate, read_snapshot, write_reservation, *,
          portfolio_limit=0.04, order_limit=0.005, beta_limit=3, notional_limit=2.0, allow_same_pair=False,
          pair_limit=0.02, cluster="btc_beta"):
    """Lock account, read (equity, exposures, candles, as_of, timeframe), then reserve.

    Both callbacks receive the same connection. The writer must persist the
    candidate before returning; exceptions roll the entire transaction back.
    All account exposure writers must take this same lock.
    """
    if not isinstance(account, str) or not account.strip():
        raise AdmissionRejected("invalid account")
    with engine.connect() as connection:
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        elif connection.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": account_lock_key(account)})
        else:
            raise AdmissionRejected("unsupported database locking")
        try:
            equity, exposures, candles, as_of, timeframe = read_snapshot(connection)
            check_admission(equity, exposures, candidate, candles, as_of, timeframe,
                            portfolio_limit=portfolio_limit, order_limit=order_limit,
                            beta_limit=beta_limit, notional_limit=notional_limit, allow_same_pair=allow_same_pair,
                            pair_limit=pair_limit, cluster=cluster)
            result = write_reservation(connection, candidate)
            connection.commit()
            return result
        except BaseException:
            connection.rollback()
            raise
