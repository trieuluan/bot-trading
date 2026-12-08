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
    results = []
    for t in targets:
        quote = t.quote()
        quote_at = int(quote["time"]) if quote else None
        if quote:
            results += runner.on_quote(account=t.account, symbol=t.symbol, bid=quote["bid"], ask=quote["ask"],
                                       quote_at=quote_at, broker=t.broker, now=now)
        for tf in t.timeframes:
            close = now // tf * tf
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
                res = runner.process_close(
                    venue=t.venue, account=t.account, symbol=t.symbol, strategy=t.strategy, timeframe=tf,
                    candle_close=close, candles=rows, mode=t.mode, broker=t.broker, size=t.size,
                    equity=got[0] if got else 0, equity_at=datetime.fromtimestamp(got[1] if got else 0, timezone.utc),
                    health_issues=issues + ([] if got else ["equity_unavailable"]),
                    c6_passed=bool(c6_passed()), now=now)
            except Exception:  # fail closed: next tick retries; the runner claim keeps this exactly-once
                log.exception("process_close failed %s %s", t.symbol, tf)
                continue
            if res["status"] not in ("retry", "busy"):
                t.done[tf] = close
            results.append(res)
    return results

def main(targets, interval=5, c6_passed=lambda: False, stop=None):
    startup(targets)
    while not (stop and stop.is_set()):
        try:
            tick(targets, c6_passed=c6_passed)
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
    def read(tf, close):
        with Session() as s:
            if price_type is None:
                rows = s.execute(select(MarketCandle.time, MarketCandle.open, MarketCandle.high, MarketCandle.low,
                                        MarketCandle.close, MarketCandle.volume).where(
                    MarketCandle.source == source, MarketCandle.symbol == symbol, MarketCandle.timeframe == timeframe,
                    MarketCandle.time < close).order_by(MarketCandle.time.desc()).limit(400 * tf // 900)).all()
            else:
                rows = s.execute(select(WorkspaceCandle.time, WorkspaceCandle.open, WorkspaceCandle.high,
                                        WorkspaceCandle.low, WorkspaceCandle.close, WorkspaceCandle.tick_volume).where(
                    WorkspaceCandle.workspace_id == source, WorkspaceCandle.symbol == symbol,
                    WorkspaceCandle.timeframe == timeframe, WorkspaceCandle.price_type == price_type,
                    WorkspaceCandle.time < close).order_by(WorkspaceCandle.time.desc()).limit(400 * tf // 14400 + 6)).all()
        return [Candle(t, o, h, l, c, float(v or 0)) for t, o, h, l, c, v in reversed(rows)]
    return read

def futures_targets(symbols, size, strategy="donchian_ts_momentum"):
    from backend.app import paper
    from backend.app.db import PaperWallet, Session
    from backend.app.futures_symbols import SYMBOLS
    from backend.app.mexc import SOURCE, TIMEFRAME
    from backend.app.runner_broker import MexcPaperBroker
    broker, out = MexcPaperBroker(), []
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
        out.append(Target("mexc", "mexc_paper", symbol, strategy, "paper", broker,
                          lambda tf, close, read=read: aggregate(read(tf, close), 900, tf), quote, equity, size))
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
    targets, accounts = [], set()
    fsyms = [x for x in os.getenv("RUNNER_FUTURES_SYMBOLS", "").split(",") if x]
    if fsyms:
        targets += futures_targets(fsyms, float(os.environ["RUNNER_FUTURES_SIZE"]))
    esyms = [x for x in os.getenv("RUNNER_EXNESS_SYMBOLS", "").split(",") if x]
    if esyms:
        from backend.app.exness_feed import connect_exness
        api = connect_exness()
        targets += exness_targets(api, esyms, float(os.environ["RUNNER_EXNESS_SIZE"]))
        accounts.add(api.account_id)
    if not targets:
        raise SystemExit("No runner targets: set RUNNER_FUTURES_SYMBOLS and/or RUNNER_EXNESS_SYMBOLS (+ *_SIZE)")
    main(targets, c6_passed=lambda: bool(accounts) and all(c6_passed(a) for a in accounts), stop=stop)

if __name__ == "__main__":
    run()
