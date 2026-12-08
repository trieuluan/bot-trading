"""Exness snapshots: no live broker execution is exposed."""
from decimal import Decimal, InvalidOperation

from .forex_costs import lot_size
from .market_adapter import CandleSnapshot, Capability, ExecutionResult, MarketCosts, MarketSpecs


class ExnessMarketAdapter:
    def __init__(self, profile, quote=None, conversion=None, candles=None):
        self.profile, self.quote, self.conversion = profile, quote, conversion
        self.candle_data = candles or {}

    def specs(self, symbol, as_of):
        p = self.profile
        try:
            if not p or p["instrument"] != symbol or p["observed_at"] > as_of:
                return None
            values = [Decimal(str(p[k])) for k in ("contract_size", "volume_step", "volume_min", "volume_max")]
            if any(not v.is_finite() or v <= 0 for v in values) or values[2] > values[3]:
                return None
            return MarketSpecs(symbol, *values, p["quote_currency"], p["observed_at"], "exness")
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return None

    def candles(self, symbol, timeframe, as_of, limit):
        data = self.candle_data.get((symbol, timeframe))
        steps = {"1m": 60, "15m": 900, "4h": 14400, "1d": 86400}
        if timeframe not in steps or limit <= 0 or not data:
            raise ValueError("candles unavailable")
        step = steps[timeframe]
        rows = [c for c in data if c.time + step <= as_of][-limit:]
        if len(rows) != limit or any(c.time % step for c in rows) or any(b.time - a.time != step for a, b in zip(rows, rows[1:])):
            raise ValueError("incomplete candles")
        return CandleSnapshot(tuple(rows), rows[-1].time + step, "exness")

    def costs(self, symbol, as_of):
        specs = self.specs(symbol, as_of)
        if not specs:
            return None
        try:
            q, fx, p = self.quote, self.conversion, self.profile
            if not q or q["symbol"] != symbol or q["time"] > as_of:
                return None
            bid, ask = Decimal(str(q["bid"])), Decimal(str(q["ask"]))
            if not bid.is_finite() or not ask.is_finite() or bid <= 0 or ask < bid:
                return None
            rate = None
            if fx and fx["time"] <= as_of and fx["from"] == specs.quote_currency and fx["to"] == p["account_currency"]:
                rate = Decimal(str(fx["rate"]))
                if not rate.is_finite() or rate <= 0:
                    rate = None
            commission = p.get("commission_account_per_unit")
            commission = Decimal(str(commission)) if commission is not None else None
            if commission is not None and (not commission.is_finite() or commission < 0):
                commission = None
            # ponytail: swap units/rollover are unverified; expose only after calibration exists.
            return MarketCosts(q["time"], "exness", bid=bid, ask=ask, quote_to_account=rate,
                               commission=commission, assumptions="commission is round-turn per unit; swap unverified")
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return None

    def capabilities(self, symbol, as_of):
        specs, costs = self.specs(symbol, as_of), self.costs(symbol, as_of)
        return {
            "specs": Capability(specs is not None, specs.as_of if specs else None, "exness"),
            "bid_ask": Capability(costs is not None, costs.as_of if costs else None, "exness"),
            "conversion": Capability(costs is not None and costs.quote_to_account is not None, self.conversion["time"] if costs and costs.quote_to_account is not None else None, "exness"),
            "commission": Capability(costs is not None and costs.commission is not None, specs.as_of if costs and costs.commission is not None else None, "exness"),
            "swap": Capability(False, None, "exness", "swap units and rollover unverified"),
        }

    def size(self, symbol, request, as_of):
        if not self.specs(symbol, as_of) or not request.units.is_finite() or request.units <= 0:
            return None
        result = lot_size(request.units, self.profile)
        return Decimal(str(result[1])) if result else None

    def execute(self, order, environment):
        if environment != "shadow":
            from .db import Session
            from .risk_halt import require_entries_allowed
            with Session.begin() as session:
                require_entries_allowed(session)
                return ExecutionResult("unavailable", reason="execution not connected")
        return ExecutionResult("shadow", reason="execution not connected")
