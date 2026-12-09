"""Persist closed market bars and recover missed bars using REST polling."""

from datetime import timedelta

from sqlalchemy import select

from .db import BotState, Event, MarketCandle, MarketState, Session, utcnow
from .futures_symbols import market_symbol, state_id
from .market import Candle
from .mexc import INTERVAL_SECONDS, SOURCE, TIMEFRAME, MarketDataError, MexcFuturesAdapter


def load_candles(
    session, limit: int | None = None, since: int | None = None, until: int | None = None
) -> list[Candle]:
    query = (
        select(
            MarketCandle.time,
            MarketCandle.open,
            MarketCandle.high,
            MarketCandle.low,
            MarketCandle.close,
            MarketCandle.volume,
        )
        .where(
            MarketCandle.source == SOURCE,
            MarketCandle.symbol == market_symbol(),
            MarketCandle.timeframe == TIMEFRAME,
        )
        .order_by(MarketCandle.time.desc())
    )
    if since is not None:
        query = query.where(MarketCandle.time >= since)
    if until is not None:
        query = query.where(MarketCandle.time < until)
    if limit:
        query = query.limit(limit)
    # Raw columns: skip ORM entity construction (CPU-bound under the GIL).
    return [Candle(*row) for row in reversed(session.execute(query).all())]


def save_candles(session, candles: list[Candle]):
    for candle in candles:
        session.merge(
            MarketCandle(
                source=SOURCE,
                symbol=market_symbol(),
                timeframe=TIMEFRAME,
                **candle.__dict__,
            )
        )


def sync_market(adapter: MexcFuturesAdapter | None = None) -> None:
    """Network outside transaction; cursor/analysis inside one locked transaction."""
    with Session() as session:
        market = session.get(MarketState, state_id())
        if market.source != SOURCE:
            return
        retry_at = market.retry_at
        if retry_at and retry_at.replace(tzinfo=utcnow().tzinfo) > utcnow():
            return
        existing = load_candles(session, limit=1)
        last_processed = market.last_processed

    client = adapter or MexcFuturesAdapter()
    try:
        now = client.server_time()
        end = now // INTERVAL_SECONDS * INTERVAL_SECONDS
        # Backtest downloads can populate newer bars before the worker catches up.
        # Resume from the analysis cursor, not just the newest cached candle.
        if last_processed is not None:
            start = last_processed - 20 * INTERVAL_SECONDS
        else:
            start = existing[-1].time if existing else end - 120 * INTERVAL_SECONDS
        end = min(end, start + 10_000 * INTERVAL_SECONDS)
        candles = client.history(start, end, now)
        with Session.begin() as session:
            # Always lock bot before market, also used by the control/config endpoints.
            bot = session.scalar(select(BotState).where(BotState.id == 1).with_for_update())
            market = session.scalar(
                select(MarketState).where(MarketState.id == state_id()).with_for_update()
            )
            if market.source != SOURCE:
                return
            save_candles(session, candles)
            session.flush()
            if candles:
                market.last_processed = max(market.last_processed or 0, candles[-1].time)
            _ = bot
            market.last_sync = utcnow()
            market.error = None
            market.retry_at = None
    except MarketDataError as exc:
        with Session.begin() as session:
            market = session.scalar(
                select(MarketState).where(MarketState.id == state_id()).with_for_update()
            )
            if market.source == SOURCE:
                if market.error != str(exc):
                    session.add(Event(kind="market_error", message=str(exc)))
                market.error = str(exc)
                market.retry_at = utcnow() + timedelta(seconds=exc.retry_after)
        raise
    finally:
        if adapter is None:
            client.close()
