"""H4/D1 closed-candle runner worker. Target/source wiring is injected; no Live switch lives here.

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
