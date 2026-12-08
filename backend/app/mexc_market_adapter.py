"""As-of MEXC data adapter. No exchange order endpoint is exposed."""
from decimal import ROUND_DOWN, Decimal, InvalidOperation

from .market_adapter import CandleSnapshot, Capability, ExecutionResult, MarketCosts, MarketSpecs
from .mexc import MarketDataError, validate_candles


class MexcMarketAdapter:
    def __init__(self, market, *, specs_snapshot=None, fee_snapshot=None, funding=None):
        self.market = market
        self.specs_snapshot = specs_snapshot
        self.fee_snapshot = fee_snapshot
        self.funding = funding or []

    def _symbol(self, symbol):
        if symbol != self.market.symbol:
            raise ValueError("MEXC symbol mismatch")

    def candles(self, symbol, timeframe, as_of, limit):
        self._symbol(symbol)
        intervals = {"1m": (60, "Min1"), "15m": (900, "Min15")}
        if timeframe not in intervals or not 0 < limit <= 10000:
            raise ValueError("unsupported timeframe or limit")
        step, interval = intervals[timeframe]
        end = as_of // step * step
        candles = self.market.history(end - limit * step, end, interval=interval)
        validate_candles(candles, step)
        if len(candles) != limit or any(c.time + step > as_of for c in candles):
            raise MarketDataError("Incomplete or future candles")
        return CandleSnapshot(tuple(candles), end, "mexc_futures")

    def specs(self, symbol, as_of):
        self._symbol(symbol)
        snap = self.specs_snapshot
        if not snap or snap[0] > as_of:
            return None
        try:
            stamp, data = snap
            if data["symbol"] != symbol or data["settleCoin"] != "USDT" or data["futureType"] != 1:
                return None
            values = [Decimal(str(data[k])) for k in ("contractSize", "volUnit", "minVol", "maxVol")]
            if any(not v.is_finite() or v <= 0 for v in values) or values[2] > values[3]:
                return None
            return MarketSpecs(symbol, *values, "USDT", stamp, "mexc_futures")
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return None

    def costs(self, symbol, as_of):
        self._symbol(symbol)
        snap = self.fee_snapshot
        if not snap or snap[0] > as_of:
            return None
        try:
            stamp, maker_bps, taker_bps = snap
            maker, taker = (Decimal(str(v)) / 10000 for v in (maker_bps, taker_bps))
            if any(not v.is_finite() or v < 0 for v in (maker, taker)):
                return None
            past = [r for r in self.funding if r["time"] <= as_of]
            rate = Decimal(str(max(past, key=lambda r: r["time"])["rate"])) if past else None
            if rate is not None and not rate.is_finite():
                return None
            return MarketCosts(stamp, "mexc_futures", maker_fee=maker, taker_fee=taker, funding=rate,
                               assumptions="fee rates are fractions; funding is latest observed settlement")
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return None

    def capabilities(self, symbol, as_of):
        specs = self.specs(symbol, as_of)
        costs = self.costs(symbol, as_of)
        past = [r for r in self.funding if r.get("time", as_of + 1) <= as_of]
        funding_time = max((r["time"] for r in past), default=None)
        return {
            "specs": Capability(specs is not None, specs.as_of if specs else None, "mexc_futures"),
            "fees": Capability(costs is not None, costs.as_of if costs else None, "mexc_futures"),
            "funding": Capability(costs is not None and costs.funding is not None, funding_time, "mexc_futures"),
        }

    def size(self, symbol, request, as_of):
        specs = self.specs(symbol, as_of)
        if specs is None or not request.units.is_finite() or request.units <= 0:
            return None
        contracts = (request.units / specs.contract_size / specs.size_step).to_integral_value(rounding=ROUND_DOWN) * specs.size_step
        return contracts if specs.min_size <= contracts <= specs.max_size else None

    def execute(self, order, environment):
        if environment != "shadow":
            from .db import Session
            from .risk_halt import require_entries_allowed
            with Session.begin() as session:
                require_entries_allowed(session)
                return ExecutionResult("unavailable", reason="execution not connected")
        return ExecutionResult("shadow", reason="execution not connected")
