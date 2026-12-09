"""FX3 0c: demo moves vs random-entry baseline (same pair/side/hold) in the same window. Descriptive, not a trial for rule search."""
import bisect, json, random, statistics as st
from datetime import datetime, timezone
from pathlib import Path
from scripts import fx3_demo_history as h
from scripts.fx3_demo_analyze import positions, load, T

RAW = Path("/Users/louis/Development/bot-trading-data/research/fx3/analysis")

def candles(api, sym, a, b):
    rows, cur = [], a
    while cur < b:
        nxt = min(b, cur + 900 * 900)
        rows += api.candles(sym, "M15", cur, nxt, now=b + 10**7)
        cur = nxt
    return {int(datetime.fromisoformat(r["time"]).timestamp()): r for r in rows}

def mid_at(c, ts, keys):
    i = bisect.bisect_right(keys, ts) - 1
    r = c[keys[i]]
    return (r["bid"]["open"] + r["ask"]["open"]) / 2

if __name__ == "__main__":
    api = h.connect(h.DEFAULT_ENV); deals, orders = load(); rows = positions(deals, orders)
    a = int(T(min(r["t0"] for r in rows)).timestamp()) - 86400; b = int(T(max(r["t1"] for r in rows)).timestamp()) + 86400
    data = {s: candles(api, s, a, b) for s in {r["sym"] for r in rows}}
    keys = {s: sorted(c) for s, c in data.items()}
    random.seed(7); out = []
    lo, hi = int(T(min(r["t0"] for r in rows)).timestamp()), int(T(max(r["t0"] for r in rows)).timestamp())
    for r in rows:
        s = r["sym"]; side = 1 if r["side"] == "buy" else -1
        t0 = int(T(r["t0"]).timestamp()); hold = int(T(r["t1"]).timestamp()) - t0
        px0 = mid_at(data[s], t0, keys[s]); px1 = mid_at(data[s], t0 + hold, keys[s])
        real = side * (px1 / px0 - 1) * 1e4
        base = []
        for _ in range(300):
            t = random.randint(lo, hi)
            if t + hold > keys[s][-1] or t < keys[s][0]: continue
            p0 = mid_at(data[s], t, keys[s]); p1 = mid_at(data[s], t + hold, keys[s]); base.append(side * (p1 / p0 - 1) * 1e4)
        out.append(dict(sym=s, side=r["side"], real_bps=real, base_mean=st.mean(base), pct=sum(x < real for x in base) / len(base)))
    (RAW / "baseline.json").write_text(json.dumps(out))
    print("positions", len(out))
    print("mean real bps", round(st.mean(x["real_bps"] for x in out), 2), "mean random-entry bps (same pair/side/hold)", round(st.mean(x["base_mean"] for x in out), 2))
    print("mean percentile of real vs own baseline", round(st.mean(x["pct"] for x in out), 3), "(0.5 = no timing skill)")
    by = {}
    for x in out: by.setdefault(x["sym"], []).append(x)
    for s, v in sorted(by.items()): print(s, len(v), "real", round(st.mean(x["real_bps"] for x in v), 2), "base", round(st.mean(x["base_mean"] for x in v), 2), "pct", round(st.mean(x["pct"] for x in v), 2))
