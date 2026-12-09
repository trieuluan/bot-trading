"""FX3 0c-bis: fill price vs M1 bid/ask at fill minute. GET market-data only."""
import json, statistics as st, sys
from datetime import datetime, timezone
from pathlib import Path
from scripts import fx3_demo_history as h
from scripts.fx3_demo_analyze import positions, load, T

OUT = Path("/Users/louis/Development/bot-trading-data/research/fx3/analysis/slippage.json")

def m1(api, cache, sym, stamp):
    minute = int(T(stamp).timestamp()) // 60 * 60
    key = (sym, minute)
    if key not in cache:
        rows = api.candles(sym, "M1", minute, minute + 60, now=minute + 10**7)
        cache[key] = rows[0] if rows else None
    return cache[key]

if __name__ == "__main__":
    api = h.connect(h.DEFAULT_ENV); deals, orders = load(); cache = {}; res = []
    byid = {}
    for d in deals: byid.setdefault((d["position_id"], d["type"]), d)
    for r in positions(deals, orders):
        o = byid[(r["pid"], "open")]; c = byid[(r["pid"], "close")]
        for kind, d in (("open", o), ("close", c)):
            bar = m1(api, cache, r["sym"], d["create_time"])
            if not bar: res.append(dict(pid=r["pid"], kind=kind, miss=True)); continue
            px = float(d["price"]); buy = d["direction"] == "buy"
            ref = bar["ask" if buy else "bid"]
            lo, hi = ref["low"], ref["high"]
            # adverse bps vs open-of-minute executable price; inside_range flag
            adverse = (px - ref["open"]) / ref["open"] * 1e4 * (1 if buy else -1)
            spread = (bar["ask"]["open"] - bar["bid"]["open"]) / bar["bid"]["open"] * 1e4
            res.append(dict(pid=r["pid"], sym=r["sym"], kind=kind, adverse_bps=adverse, inside=lo <= px <= hi, spread_bps=spread, out_dist_bps=(0 if lo <= px <= hi else min(abs(px - lo), abs(px - hi)) / px * 1e4)))
    OUT.write_text(json.dumps(res))
    ok = [x for x in res if not x.get("miss")]
    for kind in ("open", "close"):
        a = [x["adverse_bps"] for x in ok if x["kind"] == kind]
        print(kind, "n", len(a), "mean adverse bps", round(st.mean(a), 3), "median", round(st.median(a), 3),
              "inside bar", round(sum(x["inside"] for x in ok if x["kind"] == kind) / len(a), 3),
              "mean spread bps", round(st.mean(x["spread_bps"] for x in ok if x["kind"] == kind), 3))
    print("missing", len(res) - len(ok))
