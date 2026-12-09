from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .settings import DATABASE_URL


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass

class EvaluationTrace(Base):
    __tablename__ = "evaluation_traces"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    as_of: Mapped[int] = mapped_column(BigInteger, index=True)
    market: Mapped[str] = mapped_column(String(30))
    mode: Mapped[str] = mapped_column(String(30))
    symbol: Mapped[str] = mapped_column(String(30))
    strategy: Mapped[str | None] = mapped_column(String(100), nullable=True)
    strategy_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    config_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    snapshot: Mapped[dict] = mapped_column(JSON)
    order_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    label: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    epoch_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # risk cap epoch (0035)


class RiskHaltState(Base):
    __tablename__ = "risk_halt_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    halted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    __table_args__ = (CheckConstraint("id = 1", name="risk_halt_singleton"),)


class RunnerEvaluation(Base):
    """Outbox row: unique per closed candle so each is evaluated exactly once."""
    __tablename__ = "runner_evaluations"
    __table_args__ = (UniqueConstraint("venue", "account", "symbol", "strategy_version", "timeframe", "candle_close",
                                       name="uq_runner_evaluation"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    venue: Mapped[str] = mapped_column(String(30))
    account: Mapped[str] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(30))
    strategy: Mapped[str] = mapped_column(String(100))
    strategy_version: Mapped[str] = mapped_column(String(50))
    timeframe: Mapped[int] = mapped_column(Integer)
    candle_close: Mapped[int] = mapped_column(BigInteger)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(10))  # working | done
    phase: Mapped[str] = mapped_column(String(12), default="start")
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    position_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(300), nullable=True)

class RunnerPosition(Base):
    """Pending reservation and open position share one row; one active row per account/symbol/plugin (0034).

    Runner pair_policy "one" (default) still enforces one position per pair under the account lock; FWD1 uses
    "per_plugin": several plugins may each hold their own position on a pair."""
    __tablename__ = "runner_positions"
    __table_args__ = (Index("uq_runner_active_plugin_pair", "account", "symbol", "strategy", unique=True,
                            postgresql_where=text("status IN ('pending','open','closing')"),
                            sqlite_where=text("status IN ('pending','open','closing')")),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    venue: Mapped[str] = mapped_column(String(30))
    account: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(30))
    strategy: Mapped[str] = mapped_column(String(100))
    side: Mapped[str] = mapped_column(String(5))
    status: Mapped[str] = mapped_column(String(10))  # pending|open|closing|closed|cancelled
    size: Mapped[float] = mapped_column(Float)
    entry: Mapped[float] = mapped_column(Float)
    stop: Mapped[float] = mapped_column(Float)
    target: Mapped[float | None] = mapped_column(Float, nullable=True)
    risk: Mapped[float] = mapped_column(Float)
    notional: Mapped[float] = mapped_column(Float)
    stop_on_broker: Mapped[bool] = mapped_column(Boolean, default=False)
    order_id: Mapped[str] = mapped_column(String(64))
    broker_order_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    opened_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    closed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    net_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    epoch_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # risk cap epoch at open (0035)

class EquitySnapshot(Base):
    """UTC-midnight equity with provenance; the daily-loss baseline source."""
    __tablename__ = "equity_snapshots"
    utc_day: Mapped[str] = mapped_column(String(10), primary_key=True)
    equity: Mapped[str] = mapped_column(String(100))
    as_of: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(100))

class RunnerHeartbeat(Base):
    __tablename__ = "runner_heartbeats"
    worker: Mapped[str] = mapped_column(String(64), primary_key=True)
    beat_at: Mapped[int] = mapped_column(BigInteger)
    last_candle_close: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    lag_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stop_capable: Mapped[bool] = mapped_column(Boolean)
    issues: Mapped[list] = mapped_column(JSON)

class RiskHaltChallenge(Base):
    __tablename__ = "risk_halt_challenges"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False)


class RuntimeControl(Base):
    """Per-environment entry switch. Missing/unreadable row means entries are off (fail closed)."""
    __tablename__ = "runtime_controls"
    environment: Mapped[str] = mapped_column(String(20), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    mode: Mapped[str] = mapped_column(String(12), nullable=False)  # open | manage_only
    changed_by: Mapped[str] = mapped_column(String(64), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200))

class RuntimeControlAudit(Base):
    """Append-only (DB triggers reject UPDATE/DELETE)."""
    __tablename__ = "runtime_control_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    environment: Mapped[str] = mapped_column(String(20), nullable=False)
    action: Mapped[str] = mapped_column(String(5), nullable=False)
    principal: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    was_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    now_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    halted: Mapped[bool | None] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(String(200))

class RuntimeControlChallenge(Base):
    __tablename__ = "runtime_control_challenges"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    environment: Mapped[str] = mapped_column(String(20), nullable=False)
    action: Mapped[str] = mapped_column(String(12), nullable=False)
    principal: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)  # set_caps: binds step 2 to step 1

class RiskCapEpoch(Base):
    """Immutable paper-futures risk cap set (append-only, 0035). Revert = new epoch copying old caps."""
    __tablename__ = "risk_cap_epochs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200))
    risk_per_trade: Mapped[float] = mapped_column(Float, nullable=False)
    risk_per_pair: Mapped[float] = mapped_column(Float, nullable=False)
    risk_total: Mapped[float] = mapped_column(Float, nullable=False)
    beta_max: Mapped[int] = mapped_column(Integer, nullable=False)
    gross_max: Mapped[float] = mapped_column(Float, nullable=False)
    daily_loss: Mapped[float] = mapped_column(Float, nullable=False)
    daily_loss_mode: Mapped[str] = mapped_column(String(12), nullable=False)
    above_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prev_epoch_id: Mapped[int | None] = mapped_column(Integer)
    spec_hash_at_create: Mapped[str | None] = mapped_column(String(64), nullable=True)  # study hash (no caps)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)

class RiskCapEpochRuntime(Base):
    """Append-only run intervals per epoch: 30/90-day clocks count only time the runner ran.

    `ended_at` is a heartbeat (refreshed every tick) so a crashed runner still closes its interval."""
    __tablename__ = "risk_cap_epoch_runtime"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    epoch_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    started_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    effective_from: Mapped[int] = mapped_column(BigInteger, nullable=False)  # first H4 close new entries may use
    ended_at: Mapped[int] = mapped_column(BigInteger, nullable=False)  # heartbeat; run length = ended_at - started_at

class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[str] = mapped_column(String(30), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    venue: Mapped[str] = mapped_column(String(30), unique=True)
    symbol: Mapped[str] = mapped_column(String(30))

class WorkspaceCandle(Base):
    __tablename__ = "workspace_candles"
    __table_args__ = (
        CheckConstraint("price_type IN ('bid', 'ask')", name="ck_workspace_candle_price_type"),
        CheckConstraint("timeframe IN ('1m', '15m', '1h', '4h')", name="ck_workspace_candle_timeframe"),
        CheckConstraint("open > 0 AND low > 0 AND low <= open AND low <= close AND high >= open AND high >= close", name="ck_workspace_candle_prices"),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(10), primary_key=True)
    price_type: Mapped[str] = mapped_column(String(10), primary_key=True)
    time: Mapped[int] = mapped_column(Integer, primary_key=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    tick_volume: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

class WorkspaceFeedState(Base):
    __tablename__ = "workspace_feed_state"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True, default="XAUUSD")
    timeframe: Mapped[str] = mapped_column(String(10), primary_key=True)
    started_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked_until: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    worker_heartbeat: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ForexObservation(Base):
    __tablename__ = "forex_observations"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True, default="XAUUSD")
    candle_time: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict] = mapped_column(JSON)

class ForexGapAudit(Base):
    __tablename__ = "forex_gap_audits"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True, default="XAUUSD")
    after: Mapped[int] = mapped_column(Integer, primary_key=True)
    before: Mapped[int] = mapped_column(Integer, primary_key=True)
    checked_at: Mapped[int] = mapped_column(Integer)
    retry_at: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON)

class ForexInstrumentState(Base):
    __tablename__ = "forex_instrument_state"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True, default="XAUUSD")
    checked_at: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    retry_at: Mapped[int] = mapped_column(Integer)

class ForexPaperAccount(Base):
    __tablename__ = "forex_paper_accounts"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    channel: Mapped[str] = mapped_column(String(10), primary_key=True)
    started_at: Mapped[int] = mapped_column(Integer)
    last_candle: Mapped[int] = mapped_column(Integer)
    balance: Mapped[float] = mapped_column(Float, default=10000)
    blocked: Mapped[bool] = mapped_column(Boolean, default=False)

class ForexPaperTrade(Base):
    __tablename__ = "forex_paper_trades"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    channel: Mapped[str] = mapped_column(String(10), primary_key=True)
    confirm_time: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict] = mapped_column(JSON)

class ExnessExecutionState(Base):
    __tablename__ = "exness_execution_state"
    account: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON)

class ExnessExecutionTrade(Base):
    __tablename__ = "exness_execution_trades"
    account: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True, default="XAUUSD")
    signal_time: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict] = mapped_column(JSON)

class ExnessDeal(Base):
    __tablename__ = "exness_deals"
    account: Mapped[str] = mapped_column(String(32), primary_key=True)
    deal_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    position_id: Mapped[str | None] = mapped_column(String(30), index=True, nullable=True)
    event_time: Mapped[int] = mapped_column(Integer, index=True)
    snapshot: Mapped[dict] = mapped_column(JSON)

class BotState(Base):
    __tablename__ = "bot_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    heartbeat: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_bar: Mapped[int] = mapped_column(Integer, default=60)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    kind: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(String(500))
    epoch_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # would_halt/daily_loss_nobase (0035)


class Signal(Base):
    __tablename__ = "signals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    __table_args__ = (
        UniqueConstraint(
            "source", "symbol", "timeframe", "candle_time", name="uq_signal_market_time"
        ),
    )
    source: Mapped[str] = mapped_column(String(30), default="synthetic")
    timeframe: Mapped[str] = mapped_column(String(10), default="15m")
    candle_time: Mapped[int] = mapped_column(Integer)
    symbol: Mapped[str] = mapped_column(String(30))
    side: Mapped[str] = mapped_column(String(10))
    entry: Mapped[float] = mapped_column(Float)
    stop: Mapped[float] = mapped_column(Float)
    target: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String(500))


class MarketState(Base):
    __tablename__ = "market_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(30), default="synthetic")
    last_processed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)


class MarketCandle(Base):
    __tablename__ = "market_candles"
    source: Mapped[str] = mapped_column(String(30), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(10), primary_key=True)
    time: Mapped[int] = mapped_column(Integer, primary_key=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float)


class BacktestRun(Base):
    __tablename__ = "backtest_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[str] = mapped_column(String(30))
    result: Mapped[dict] = mapped_column(JSON)


class MtfObservationState(Base):
    __tablename__ = "mtf_observation_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_candle: Mapped[int | None] = mapped_column(Integer, nullable=True)
    snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MtfObservationEvent(Base):
    __tablename__ = "mtf_observation_events"
    candle_time: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    snapshot: Mapped[dict] = mapped_column(JSON)

class MtfResearchSample(Base):
    __tablename__ = "mtf_research_samples"
    confirm_time: Mapped[int] = mapped_column(Integer, primary_key=True)
    features: Mapped[dict] = mapped_column(JSON)
    evaluation: Mapped[dict] = mapped_column(JSON)


class PaperWallet(Base):
    __tablename__ = "paper_wallet"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    initial_balance: Mapped[float] = mapped_column(Float, default=10000)
    balance: Mapped[float] = mapped_column(Float, default=10000)
    fee_bps: Mapped[float] = mapped_column(Float, default=8)
    slippage_bps: Mapped[float] = mapped_column(Float, default=2)
    quote: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    contract: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    funding_cursor: Mapped[int] = mapped_column(Integer)
    funding_synced_at: Mapped[int] = mapped_column(Integer, default=0)
    funding_error: Mapped[str | None] = mapped_column(String(500), nullable=True)


class PaperTrade(Base):
    __tablename__ = "paper_trades"
    symbol: Mapped[str] = mapped_column(String(30), default="BTC_USDT", index=True)
    monitoring: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    origin: Mapped[str] = mapped_column(String(10), default="manual")
    signal_time: Mapped[int | None] = mapped_column(Integer, nullable=True)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    side: Mapped[str] = mapped_column(String(10))
    entry_time: Mapped[int] = mapped_column(Integer)
    entry: Mapped[float] = mapped_column(Float)
    quantity: Mapped[float] = mapped_column(Float)
    contracts: Mapped[float] = mapped_column(Float)
    leverage: Mapped[int] = mapped_column(Integer, default=1)
    stop: Mapped[float] = mapped_column(Float)
    target: Mapped[float | None] = mapped_column(Float, nullable=True)
    entry_fee: Mapped[float] = mapped_column(Float)
    exit_time: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exit: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_fee: Mapped[float] = mapped_column(Float, default=0)
    exit_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    funding_cost: Mapped[float] = mapped_column(Float, default=0)
    net_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)


class PaperPendingOrder(Base):
    __tablename__ = "paper_pending_orders"
    __table_args__ = (UniqueConstraint("symbol", "signal_time", name="uq_paper_pending_signal"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(30), index=True)
    signal_time: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)
    next_bar: Mapped[int] = mapped_column(Integer)
    side: Mapped[str] = mapped_column(String(10))
    entry_policy: Mapped[str] = mapped_column(String(30))
    level: Mapped[float] = mapped_column(Float)
    stop: Mapped[float] = mapped_column(Float)
    target: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    trade_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    snapshot: Mapped[dict] = mapped_column(JSON)


class PaperCommand(Base):
    __tablename__ = "paper_commands"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)


class PaperFunding(Base):
    __tablename__ = "paper_funding"
    trade_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    time: Mapped[int] = mapped_column(Integer, primary_key=True)
    rate: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)
    cost: Mapped[float] = mapped_column(Float)


class FuturesOpenInterest(Base):
    """Point-in-time MEXC holdVol, recorded forward only (no public history endpoint)."""
    __tablename__ = "futures_open_interest"
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True)
    time: Mapped[int] = mapped_column(Integer, primary_key=True)
    hold_vol: Mapped[float] = mapped_column(Float)


class FuturesLearningState(Base):
    __tablename__ = "futures_learning_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)

class AutoPaperState(Base):
    __tablename__ = "auto_paper_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    risk_percent: Mapped[float] = mapped_column(Float, default=1)
    leverage: Mapped[int] = mapped_column(Integer, default=1)
    max_daily_trades: Mapped[int] = mapped_column(Integer, default=5)
    daily_loss_percent: Mapped[float] = mapped_column(Float, default=3)
    max_portfolio_risk_percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_candle: Mapped[int | None] = mapped_column(Integer, nullable=True)
    day: Mapped[str] = mapped_column(String(10), default="")
    day_start_equity: Mapped[float] = mapped_column(Float, default=10000)
    status: Mapped[str] = mapped_column(String(500), default="Auto Paper đang tắt")


class AutoPaperDecision(Base):
    __tablename__ = "auto_paper_decisions"
    symbol: Mapped[str] = mapped_column(String(30), primary_key=True, default="BTC_USDT")
    candle_time: Mapped[int] = mapped_column(Integer, primary_key=True)
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    action: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(500))
    setup: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    trade_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parameters: Mapped[dict] = mapped_column(JSON)


engine = create_engine(
    DATABASE_URL,
    **(
        {"connect_args": {"check_same_thread": False}}
        if DATABASE_URL.startswith("sqlite")
        else {"pool_size": 20, "max_overflow": 20, "pool_pre_ping": True, "pool_recycle": 1800}
    ),
)
Session = sessionmaker(engine)


class ExnessEntryIntent(Base):
    __tablename__ = "exness_entry_intents"
    __table_args__ = (UniqueConstraint("account", "symbol", "setup_id", "side", name="uq_exness_entry_setup"),)
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(30), index=True)
    setup_id: Mapped[str] = mapped_column(String(64), index=True)
    strategy: Mapped[str] = mapped_column(String(64))
    side: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="waiting", index=True)
    limit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    available_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PaperNotification(Base):
    __tablename__ = "paper_notifications"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    message: Mapped[str] = mapped_column(String(4000))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    retry_at: Mapped[int] = mapped_column(Integer, default=0)
    sent_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
