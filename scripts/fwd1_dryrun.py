"""FWD1 local dry-run on a throwaway sqlite DB with synthetic candles. Never touches a real DB.

usage (repo root): python -m scripts.fwd1_dryrun [out.json]
Real path: fwd1_targets (4 plugins x symbols, one shared paper wallet) -> tick -> runner.process_close ->
risk_admission -> MexcPaperBroker -> paper_trades -> fwd1_report. Only candles/quotes are fake (one scripted
setup per plugin on its own pair, plus a Donchian-vs-EMA fight for one pair to show slot contention).
"""
import json
import math
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

_dir = tempfile.mkdtemp(prefix="fwd1-dryrun-")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_dir, "dry.db")  # must precede backend imports
os.environ["TRADING_MODE"] = "paper"

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import select, text  # noqa: E402

from backend.app import db, runner  # noqa: E402
from backend.app.db import MarketCandle, PaperTrade, RunnerPosition  # noqa: E402
from backend.app.futures_symbols import symbol_scope  # noqa: E402
from backend.app.paper import sync_paper_quote  # noqa: E402
from bot import runner_worker as w  # noqa: E402
from scripts import fwd1_report  # noqa: E402

H4, D1, M15 = 14400, 86400, 900
PAIRS = {"donchian_ts_momentum": "BTC_USDT", "ema_pullback": "DOGE_USDT", "bb_squeeze_breakout": "SOL_USDT",
         "rsi2_mean_reversion": "XRP_USDT"}
# SOL is shared: BB and Donchian both fire and BOTH enter (per-plugin positions on one pair).
# XRP goes short so the 4 entries respect the max-3-same-direction BTC-beta cap.

def closes_to_m15(sym, closes, close_ts, step, extra=None):
    """closes[i] = close of the i-th `step` bar ending at close_ts; emitted as 15m rows (O=prev close, flat inside)."""
    rows, n = [], len(closes)
    for i, c in enumerate(closes):
        start = close_ts - (n - i) * step
        o = closes[i - 1] if i else c
        hi, lo = max(o, c) + 0.2, min(o, c) - 0.2
        if extra and i in extra:  # (high, low) overrides; None keeps the default. low must stay <= min(open, close)
            hi = extra[i][0] if extra[i][0] is not None else hi
            lo = extra[i][1] if extra[i][1] is not None else lo
        for k in range(step // M15):
            first, last = k == 0, k == step // M15 - 1
            rows.append(MarketCandle(source="mexc_futures", symbol=sym.replace("_", "/") + ":USDT", timeframe="15m",
                                     time=start + k * M15, open=o if first else c, high=hi if k == 0 else c + .01,
                                     low=lo if k == 1 else c - .01, close=c if last else o, volume=1))
    return rows

def build(close):
    """D1 history for RSI2 pair; H4 history (long enough for 90d beta window) for the rest."""
    rows = []
    n = 90 * 6 + 60
    # Donchian: flat range, last bar breaks out up
    don = [100.0 + (0.6 if i % 2 else -0.6) * (1 + (i % 7) / 3) for i in range(n - 1)] + [103.0 + 2]
    rows += closes_to_m15("BTC_USDT", don, close, H4, {n - 1: (105.5, None)})
    # EMA pullback on ETH: steady uptrend, dip bar touches fast EMA, close back above
    # uptrend; a quiet stretch inside the last 100 bars makes the current Bollinger width NOT a new minimum (no BB squeeze)
    up = [100 + i * 0.5 + (0 if n - 80 <= i < n - 40 else (0.8 if i % 2 else -0.8) * (1 + (i % 5) / 2))
          for i in range(n - 2)]
    last = up[-1]
    ema = up + [last - 5, last + 2]
    rows += closes_to_m15("DOGE_USDT", ema, close, H4, {n - 2: (last + 4, last - 14), n - 1: (last + 3, last - 5.2)})
    # BB squeeze on SOL: shrinking oscillation then close far above the band
    bb = [100 + (3.0 * (1 - i / (n - 1)) + 0.05) * math.sin(i * 1.3) for i in range(n - 1)] + [109.0]
    rows += closes_to_m15("SOL_USDT", bb, close, H4, {n - 1: (110, None)})
    # RSI2 on XRP (D1): 300 days down then two sharp up closes (short below the 200d SMA)
    d = [400 - i * 0.3 + (0 if i < 298 else (4 if i == 298 else 9)) for i in range(300)]
    rows += closes_to_m15("XRP_USDT", d, close, D1)
    return rows

class FakeMarket:
    def __init__(self, price):
        self.price = price
    def ticker(self):
        p = self.price
        return dict(lastPrice=p, bid1=p - 0.01, ask1=p + 0.01, fairPrice=p, time=time.time(), received_at=time.time())
    def contract_info(self):
        return dict(contractSize=0.001, volUnit=1, minVol=1, maxVol=100000000, priceUnit=0.01, maxLeverage=20,
                    maintenanceMarginRate=0.004)

def main(out=None):
    command.upgrade(Config("alembic.ini"), "head")
    now = int(time.time())
    close = now // D1 * D1 + 0  # a UTC midnight: both the H4 and D1 closes coincide
    close = close if close <= now else close - D1
    rows = build(close)
    with db.Session.begin() as s:
        s.add_all(rows)
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))
        s.execute(text("UPDATE runtime_controls SET enabled = 1, mode = 'open' WHERE environment = 'futures_paper'"))
    for sym in PAIRS.values():
        with db.Session() as s:
            px = s.execute(select(MarketCandle.close).where(MarketCandle.symbol == sym.replace("_", "/") + ":USDT")
                           .order_by(MarketCandle.time.desc()).limit(1)).scalar()
        with symbol_scope(sym):
            sync_paper_quote(FakeMarket(px))
    midnight = datetime.fromtimestamp(close, timezone.utc)
    assert runner.snapshot_opening_equity("10000", midnight.replace(second=0), "dryrun", tolerance=10**9)
    syms = list(PAIRS.values())
    targets = w.fwd1_targets(syms, close)
    # Each plugin only trades its own scripted pair here; other (plugin, pair) combos have no scripted setup.
    res = {"label": "exploratory/paper_only", "db": os.environ["DATABASE_URL"], "close": close, "targets": len(targets)}
    res["tick_results"] = [r["status"] + (":" + str(r.get("reason")) if r.get("reason") else "")
                           for r in w.tick(targets, now=close + 10)]
    res["tick_again"] = w.tick(targets, now=close + 15)
    with db.Session() as s:
        res["paper_trades"] = [dict(id=t.id, symbol=t.symbol, side=t.side, entry=round(t.entry, 4), stop=round(t.stop, 4),
                                    target=t.target, leverage=t.leverage, origin=t.origin) for t in s.scalars(select(PaperTrade))]
        res["runner_positions"] = [dict(strategy=p.strategy, symbol=p.symbol, status=p.status, risk_pct=round(p.risk / 100, 4),
                                        notional=round(p.notional, 1), target=p.target) for p in s.scalars(select(RunnerPosition))]
    pos, traces, events = fwd1_report.load(close)
    res["report"] = fwd1_report.report(pos, traces, events, start_at=close, now=close + 100, costs_provenance=False)
    # simulated costs in the shared wallet: entry fee/slippage booked on each trade; funding posted by sync_paper_funding
    with db.Session() as s:
        res["wallet_costs"] = {"entry_fees": round(sum(t.entry_fee for t in s.scalars(select(PaperTrade))), 4),
                               "fee_bps": s.execute(text("SELECT fee_bps FROM paper_wallet WHERE id = 1")).scalar(),
                               "slippage_bps": s.execute(text("SELECT slippage_bps FROM paper_wallet WHERE id = 1")).scalar()}
    with db.Session() as s:  # cross margin: gross > wallet cash is fine (margin comes from equity); no liquidation path
        gross = sum(t.entry * t.quantity for t in s.scalars(select(PaperTrade)))
        res["cross_margin"] = {"gross_notional": round(gross, 2), "all_leverage_1": all(t.leverage == 1 for t in s.scalars(select(PaperTrade))),
                               "liquidations": s.execute(text("SELECT count(*) FROM paper_trades WHERE exit_reason = 'liquidation'")).scalar()}
    sol = [p for p in res["runner_positions"] if p["symbol"] == "SOL_USDT" and p["status"] == "open"]
    res["same_pair_plugins"] = sorted(p["strategy"] for p in sol)
    entered = {p["strategy"] for p in res["runner_positions"] if p["status"] == "open"}
    res["entered_plugins"] = sorted(entered)
    res["pass"] = (entered == set(PAIRS) and len(res["paper_trades"]) == 5
                   and all(t["target"] is None or t["target"] > 0 for t in res["paper_trades"])
                   and all(p["risk_pct"] <= 0.5 + 1e-9 for p in res["runner_positions"])
                   and res["tick_again"] == []
                   and res["cross_margin"]["all_leverage_1"] and res["cross_margin"]["liquidations"] == 0
                   and res["cross_margin"]["gross_notional"] <= 2 * 10000
                   and res["same_pair_plugins"] == ["bb_squeeze_breakout", "donchian_ts_momentum"]
                   and res["wallet_costs"]["entry_fees"] > 0 and res["wallet_costs"]["slippage_bps"] > 0
                   and all(t["origin"] == "runner" for t in res["paper_trades"]))
    text_out = json.dumps(res, indent=2, default=str)
    print(text_out)
    if out:
        with open(out, "w") as f:
            f.write(text_out + "\n")
    raise SystemExit(0 if res["pass"] else 1)

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
