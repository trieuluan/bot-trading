"""H4/D1 closed-candle runner worker. Entry on/off lives in the DB (runtime_controls), read per entry by the runner.

Per tick: heartbeat -> 00:00 UTC equity snapshot -> quote-driven stops -> new closed candles -> process_close.
Startup: recover() per account. Shadow mode only writes traces (runner enforces); demo is blocked until c6_passed().
"""
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from backend.app import runner
from backend.app.market import Candle

log = logging.getLogger("runner_worker")

@dataclass
class Target:
    venue: str
    account: str
    symbol: str
    strategy: str
    mode: str                      # shadow | paper | demo
    broker: object                 # runner Broker (find_order/submit/close) + .stop_capable
    candles: Callable              # (timeframe, candle_close) -> list[Candle], oldest first
    quote: Callable                # () -> {"bid","ask","time"} or None
    equity: Callable               # () -> (equity, as_of_epoch, source) or None
    size: float
    timeframes: tuple = runner.TIMEFRAMES
    start_at: int = 0              # FWD1: closes before this epoch are never evaluated (forward starts on a fresh bar)
    risk_pct: float = 0.0          # >0: size = risk_pct * equity / (stop distance); else fixed `size`
    config: dict = None            # pinned strategy config (locked params)
    label: str = None              # trace label, e.g. "exploratory/paper_only"
    beta: Callable = None          # (timeframe, close) -> {symbol: [(close_ts, close)]} for the BTC-beta cap; None = all beta
    pair_policy: str = "one"       # "per_plugin" (FWD1): every plugin holds its own position on a pair
    daily_loss: str = "halt"       # "observe" (FWD1 paper): log would_halt, never latch/block
    caps: object = None            # UI1: risk_caps.RiskCaps of the loaded epoch; None = admission defaults
    epoch_id: int = None           # UI1: epoch the caps came from (tags positions/traces/events)
    entry_from: int = 0            # UI1: first H4 close new entries may use after (re)start
    done: dict = field(default_factory=dict)  # timeframe -> last candle_close handed to the runner

def aggregate(candles, step, frame):
    """Complete `frame`-second buckets from `step`-second candles; partial buckets are dropped."""
    per, out, bucket = frame // step, [], {}
    for c in candles:
        bucket.setdefault(c.time // frame * frame, []).append(c)
    for start in sorted(bucket):
        rows = bucket[start]
        if len(rows) == per and all(r.time == start + i * step for i, r in enumerate(rows)):
            out.append(Candle(start, rows[0].open, max(r.high for r in rows), min(r.low for r in rows),
                              rows[-1].close, sum(r.volume for r in rows)))
    return out

def risk_size(rows, equity, risk_pct, strategy_config):
    """Units so that the stop distance (stop_atr x ATR) risks risk_pct of equity; 0 if inputs unusable."""
    from backend.app.strategies._common import atr
    cfg = strategy_config or {}
    period, mult = cfg.get("atr_period", 14), cfg.get("stop_atr", 2.0)
    if not rows or len(rows) <= period or not equity or equity <= 0:
        return 0.0
    distance = atr(rows, period) * mult
    # 0.99: keep float noise from tripping admission's `risk > 0.5% equity` check.
    return risk_pct * 0.99 * equity / distance if distance > 0 else 0.0

def snapshot_tick(targets, now):
    """Record the day's baseline once per account inside the 60s window after 00:00 UTC."""
    at = datetime.fromtimestamp(now, timezone.utc)
    if at.hour or at.minute:
        return False
    for t in targets:
        got = t.equity()
        if got:
            equity, as_of, source = got
            if runner.snapshot_opening_equity(equity, datetime.fromtimestamp(as_of, timezone.utc), source):
                return True
    return False

def startup(targets, now=None):
    for account in {(t.account, id(t.broker)): t for t in targets}.values():
        runner.recover(account.account, account.broker, now)

def tick(targets, *, worker="runner", c6_passed=lambda: False, now=None, pre=None):
    now = int(time.time()) if now is None else int(now)
    snapshot_tick(targets, now)
    for t in {id(t.broker): t for t in targets if t.daily_loss == "observe"}.values():
        got = t.equity()
        if got:
            runner.observe_daily_loss(got[0], now, t.caps.daily_loss if t.caps else 0.05, t.epoch_id)
    for t in {(t.account, id(t.broker)): t for t in targets}.values():
        try:  # paper worker closes stops itself: adopt those exits so the pair/exposure are freed
            runner.recover(t.account, t.broker, now)
        except Exception:
            log.exception("reconcile failed %s", t.account)
    results = []
    for t in targets:
        quote = t.quote()
        quote_at = int(quote["time"]) if quote else None
        if quote:
            results += runner.on_quote(account=t.account, symbol=t.symbol, bid=quote["bid"], ask=quote["ask"],
                                       quote_at=quote_at, broker=t.broker, now=now)
        for tf in t.timeframes:
            close = now // tf * tf
            if close < t.start_at:
                continue
            try:
                rows = t.candles(tf, close) if t.done.get(tf) != close else []
            except Exception:
                log.exception("candle fetch failed %s %s", t.symbol, tf)
                rows = []
            last = rows[-1].time + tf if rows else t.done.get(tf)
            issues = runner.heartbeat(f"{worker}:{t.account}:{t.symbol}", now=now, timeframe=tf,
                                      last_candle_close=last, quote_at=quote_at,
                                      stop_capable=bool(getattr(t.broker, "stop_capable", False)))
            if t.done.get(tf) == close:
                continue
            try:
                got = t.equity()
                size = (risk_size(rows, got[0] if got else 0, t.risk_pct, t.config) if t.risk_pct else t.size)
                res = runner.process_close(
                    venue=t.venue, account=t.account, symbol=t.symbol, strategy=t.strategy, timeframe=tf,
                    candle_close=close, candles=rows, mode=t.mode, broker=t.broker, size=size,
                    config=t.config, label=t.label, daily_loss=t.daily_loss, pair_policy=t.pair_policy,
                    beta_candles=t.beta(tf, close) if t.beta else None,
                    equity=got[0] if got else 0, equity_at=datetime.fromtimestamp(got[1] if got else 0, timezone.utc),
                    health_issues=issues + ([] if got else ["equity_unavailable"]),
                    c6_passed=bool(c6_passed()), now=now, caps=t.caps, epoch_id=t.epoch_id, entry_from=t.entry_from)
            except Exception:  # fail closed: next tick retries; the runner claim keeps this exactly-once
                log.exception("process_close failed %s %s", t.symbol, tf)
                continue
            if res["status"] not in ("retry", "busy"):
                t.done[tf] = close
            results.append(res)
    return results

def main(targets, interval=5, c6_passed=lambda: False, stop=None, run_id=None):
    startup(targets)
    while not (stop and stop.is_set()):
        try:
            tick(targets, c6_passed=c6_passed)
            if run_id is not None:
                touch_epoch_run(run_id, int(time.time()))
        except Exception:
            log.exception("runner tick failed")
        time.sleep(interval)


# --- process entrypoint: python -m bot.runner_worker ---------------------------------------------
def c6_passed(account, now=None, max_age=300):
    """Real C6 gate: the executor recently verified this demo account AND broker stop modification works."""
    from backend.app.db import ExnessExecutionState, Session
    now = time.time() if now is None else now
    try:
        with Session() as s:
            row = s.get(ExnessExecutionState, account)
            snap = row.snapshot if row else {}
    except Exception:
        return False
    return (snap.get("stop_management_available") is True and snap.get("account_mode") == "demo"
            and 0 <= now - snap.get("verified_at", 0) <= max_age)

def _stored(source, symbol, timeframe, price_type=None):
    from sqlalchemy import select

    from backend.app.db import MarketCandle, Session, WorkspaceCandle
    def read(tf, close, bars=400):
        with Session() as s:
            if price_type is None:
                rows = s.execute(select(MarketCandle.time, MarketCandle.open, MarketCandle.high, MarketCandle.low,
                                        MarketCandle.close, MarketCandle.volume).where(
                    MarketCandle.source == source, MarketCandle.symbol == symbol, MarketCandle.timeframe == timeframe,
                    MarketCandle.time < close).order_by(MarketCandle.time.desc()).limit(bars * tf // 900)).all()
            else:
                rows = s.execute(select(WorkspaceCandle.time, WorkspaceCandle.open, WorkspaceCandle.high,
                                        WorkspaceCandle.low, WorkspaceCandle.close, WorkspaceCandle.tick_volume).where(
                    WorkspaceCandle.workspace_id == source, WorkspaceCandle.symbol == symbol,
                    WorkspaceCandle.timeframe == timeframe, WorkspaceCandle.price_type == price_type,
                    WorkspaceCandle.time < close).order_by(WorkspaceCandle.time.desc()).limit(400 * tf // 14400 + 6)).all()
        return [Candle(t, o, h, lo, c, float(v or 0)) for t, o, h, lo, c, v in reversed(rows)]
    return read

FWD1_LABEL = "exploratory/paper_only"
# Locked FWD1 params = plugin v1.0.0 defaults, frozen here so a later plugin default change cannot move the study
# (test_fwd1 asserts they still equal config_schema). Changing any value is a new study (FWD2).
FWD1_CONFIGS = {
    "donchian_ts_momentum": {"version": 1, "strategy": "donchian_ts_momentum", "entry_window": 20, "exit_window": 10,
                             "atr_period": 14, "stop_atr": 2.0},
    "ema_pullback": {"version": 1, "strategy": "ema_pullback", "fast": 50, "slow": 200, "atr_period": 14,
                     "stop_atr": 2.0},
    "bb_squeeze_breakout": {"version": 1, "strategy": "bb_squeeze_breakout", "bb_period": 20, "bb_std": 2.0,
                            "squeeze_lookback": 100, "stop_atr": 2.0},
    "rsi2_mean_reversion": {"version": 1, "strategy": "rsi2_mean_reversion", "rsi_period": 2, "rsi_low": 10,
                            "trend_sma": 200, "exit_sma": 5, "max_hold": 5, "atr_period": 14, "stop_atr": 2.0},
}
FWD1_TIMEFRAMES = {"donchian_ts_momentum": (14400,), "ema_pullback": (14400,), "bb_squeeze_breakout": (14400,),
                   "rsi2_mean_reversion": (86400,)}
FWD1_RISK_PCT = 0.005  # epoch-1 default (risk_caps.DEFAULTS); the live value comes from the current epoch (UI1)

def load_epoch(now=None):
    """Current risk cap epoch -> (RiskCaps, epoch_id). Read once at startup; caps change only while the bot is stopped."""
    from sqlalchemy import select

    from backend.app import risk_caps
    from backend.app.db import RiskCapEpoch, Session
    with Session() as s:
        e = s.scalar(select(RiskCapEpoch).order_by(RiskCapEpoch.id.desc()).limit(1))
        if e is None:
            raise SystemExit("No risk cap epoch: run migrations")
        return risk_caps.validate_caps(risk_caps.from_row(e)), e.id

def study_spec_inputs():
    """The study's `start_at` = the env the runner boots with. Changing it moves spec_hash (new study, UI1)."""
    import os
    return {"start_at": int(os.environ.get("RUNNER_FUTURES_START_AT", "0"))}

def start_epoch_run(epoch_id, now):
    """Append a run interval (clock counts running time only). New caps apply from the next H4 close after `now`."""
    from backend.app.db import RiskCapEpochRuntime, Session
    h4 = runner.TIMEFRAMES[0]
    effective = (now // h4 + 1) * h4
    with Session.begin() as s:
        run = RiskCapEpochRuntime(epoch_id=epoch_id, started_at=now, effective_from=effective, ended_at=now)
        s.add(run)
        s.flush()
        return run.id, effective

def touch_epoch_run(run_id, now):
    from backend.app.db import RiskCapEpochRuntime, Session
    with Session.begin() as s:
        s.get(RiskCapEpochRuntime, run_id).ended_at = now

def fwd1_targets(symbols, start_at, caps=None, epoch_id=None, entry_from=0):
    """All 4 plugins x symbols enter paper in ONE shared MEXC paper wallet (one position per pair across plugins).
    Daily loss is observe-only (would_halt event, no latch). No Live/exchange path exists for these targets."""
    if start_at <= 0 or start_at % runner.TIMEFRAMES[0]:
        raise ValueError("RUNNER_FUTURES_START_AT must be an H4 boundary (UTC epoch)")
    from backend.app.runner_broker import MexcPaperBroker
    out, broker = [], MexcPaperBroker()
    from backend.app import risk_caps
    caps = caps or risk_caps.DEFAULTS
    for name, cfg in FWD1_CONFIGS.items():
        out += futures_targets(symbols, 0.0, name, timeframes=FWD1_TIMEFRAMES[name], start_at=start_at,
                               risk_pct=caps.risk_per_trade, config=cfg, label=FWD1_LABEL,
                               daily_loss="observe" if caps.daily_loss_mode == "would_halt" else "halt",
                               pair_policy="per_plugin", broker=broker)
    for t in out:
        t.caps, t.epoch_id, t.entry_from = caps, epoch_id, entry_from
    out.sort(key=lambda t: (t.symbol, t.strategy))  # same admission order as the PORT harness (symbol, strategy)
    assert all(t.mode == "paper" and t.venue == "mexc" and t.account == "mexc_paper" for t in out)
    return out

_BETA_CACHE = {}

def beta_series(symbols, read_for):
    """beta_candles for risk_admission.btc_beta: {symbol: [(close_ts, close)]}, 90d+1 closed bars at the target timeframe.
    Cached per (timeframe, close) so every target of a bar shares one read; missing history => the cap treats it as beta."""
    def get(tf, close):
        key = (tf, close)
        if key not in _BETA_CACHE:
            if len(_BETA_CACHE) > 4:
                _BETA_CACHE.clear()
            need = 90 * 86400 // tf + 1
            _BETA_CACHE[key] = {
                sym: [(c.time + tf, c.close) for c in aggregate(read_for[sym](tf, close, bars=need + 1), 900, tf)[-need:]]
                for sym in symbols}
        return _BETA_CACHE[key]
    return get

def futures_targets(symbols, size, strategy="donchian_ts_momentum", *, mode="paper", timeframes=runner.TIMEFRAMES,
                    start_at=0, risk_pct=0.0, config=None, label=None, daily_loss="halt", broker=None, pair_policy="one"):
    from backend.app import paper
    from backend.app.db import PaperWallet, Session
    from backend.app.futures_symbols import SYMBOLS
    from backend.app.mexc import SOURCE, TIMEFRAME
    from backend.app.runner_broker import MexcPaperBroker
    broker, out, readers = broker or MexcPaperBroker(), [], {}
    beta = beta_series(list(symbols), readers) if "BTC_USDT" in symbols else None
    def equity():
        with Session() as s:
            cash, unrealized, _ = paper.portfolio(s)
        return cash + unrealized, int(time.time()), "mexc_paper_wallet"
    for symbol in symbols:
        if symbol not in SYMBOLS:
            raise ValueError(f"unsupported futures symbol {symbol}")
        def quote(symbol=symbol):
            with Session() as s:
                q = (s.get(PaperWallet, SYMBOLS.index(symbol) + 1) or PaperWallet()).quote
            return {"bid": q["bid1"], "ask": q["ask1"], "time": q["time"]} if q else None
        read = _stored(SOURCE, symbol.replace("_", "/") + ":USDT", TIMEFRAME)
        readers[symbol] = read
        out.append(Target("mexc", "mexc_paper", symbol, strategy, mode, broker,
                          lambda tf, close, read=read: aggregate(read(tf, close), 900, tf), quote, equity, size,
                          timeframes=timeframes, start_at=start_at, risk_pct=risk_pct, config=config, label=label,
                          daily_loss=daily_loss, pair_policy=pair_policy, beta=beta))
    return out

def exness_targets(api, symbols, size, strategy="donchian_ts_momentum"):
    """H4 from stored 4h bid candles; D1 aggregated from them. Missing/partial buckets fail closed in the runner."""
    from backend.app.exness_execution import execution_client, history, live_quote
    from backend.app.runner_broker import ExnessDemoBroker
    client = execution_client(api)
    broker = ExnessDemoBroker(client, live_quote, history)
    def equity():
        return float(client.snapshot()["account_state"]["equity"]), int(time.time()), "exness_snapshot"
    out = []
    for symbol in symbols:
        read = _stored("exness_forex", symbol, "4h", "bid")
        def candles(tf, close, read=read):
            rows = read(14400, close)
            return rows if tf == 14400 else aggregate(rows, 14400, tf)
        out.append(Target("exness", api.account_id, symbol, strategy, "demo", broker, candles,
                          lambda symbol=symbol: live_quote(symbol), equity, size))
    return out

def run():
    import os
    import signal
    import threading
    logging.basicConfig(level=logging.INFO)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    targets, accounts, run_id = [], set(), None
    fsyms = [x for x in os.getenv("RUNNER_FUTURES_SYMBOLS", "").split(",") if x]
    if fsyms and os.getenv("RUNNER_FUTURES_START_AT"):  # FWD1 forward study (4 plugins, shared paper wallet)
        caps, epoch_id = load_epoch()
        run_id, entry_from = start_epoch_run(epoch_id, int(time.time()))
        targets += fwd1_targets(fsyms, int(os.environ["RUNNER_FUTURES_START_AT"]), caps, epoch_id, entry_from)
    elif fsyms:
        targets += futures_targets(fsyms, float(os.environ["RUNNER_FUTURES_SIZE"]))
    esyms = [x for x in os.getenv("RUNNER_EXNESS_SYMBOLS", "").split(",") if x]
    if esyms:
        from backend.app.exness_feed import connect_exness
        api = connect_exness()
        targets += exness_targets(api, esyms, float(os.environ["RUNNER_EXNESS_SIZE"]))
        accounts.add(api.account_id)
    if not targets:
        raise SystemExit("No runner targets: set RUNNER_FUTURES_SYMBOLS and/or RUNNER_EXNESS_SYMBOLS (+ *_SIZE)")
    main(targets, c6_passed=lambda: bool(accounts) and all(c6_passed(a) for a in accounts), stop=stop, run_id=run_id)

if __name__ == "__main__":
    run()
