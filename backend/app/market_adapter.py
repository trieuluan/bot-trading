"""Market snapshots and execution contract for the strategy engine.

Timestamps are UTC Unix seconds. Missing observations stay None, never zero.
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from .market import Candle


@dataclass(frozen=True)
class Capability:
    available: bool
    as_of: int | None
    source: str
    reason: str | None = None


@dataclass(frozen=True)
class CandleSnapshot:
    candles: tuple[Candle, ...]
    as_of: int
    source: str


@dataclass(frozen=True)
class MarketSpecs:
    symbol: str
    contract_size: Decimal
    size_step: Decimal
    min_size: Decimal
    max_size: Decimal
    quote_currency: str
    as_of: int
    source: str


@dataclass(frozen=True)
class MarketCosts:
    as_of: int
    source: str
    maker_fee: Decimal | None = None
    taker_fee: Decimal | None = None
    funding: Decimal | None = None
    bid: Decimal | None = None
    ask: Decimal | None = None
    quote_to_account: Decimal | None = None
    commission: Decimal | None = None
    swap_long: Decimal | None = None
    swap_short: Decimal | None = None
    assumptions: str = ""


@dataclass(frozen=True)
class SizeRequest:
    units: Decimal


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: Literal["buy", "sell"]
    size: Decimal
    idempotency_key: str


@dataclass(frozen=True)
class ExecutionResult:
    status: Literal["accepted", "shadow", "unavailable"]
    order_id: str | None = None
    reason: str | None = None


class MarketAdapter(Protocol):
    def candles(self, symbol: str, timeframe: str, as_of: int, limit: int) -> CandleSnapshot: ...
    def specs(self, symbol: str, as_of: int) -> MarketSpecs | None: ...
    def capabilities(self, symbol: str, as_of: int) -> dict[str, Capability]: ...
    def costs(self, symbol: str, as_of: int) -> MarketCosts | None: ...
    def size(self, symbol: str, request: SizeRequest, as_of: int) -> Decimal | None: ...
    def execute(self, order: OrderRequest, environment: str) -> ExecutionResult: ...
