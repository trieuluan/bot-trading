"""FX3 0c: replay real demo trades (same entry/SL/TP) through the FX1 harness fill/exit mechanics on M15 bid/ask.
Validates harness mechanics (stop-before-target, bid/ask fills), not the signal rules. Local sqlite read-only, no network.
Window after 2026-01-18 is used ONLY to check harness mechanics (plan 0c); never for choosing rules.
"""
import json, sqlite3, statistics as st, collections as C
from pathlib import Path
from backend.app.fx1_research import B, _scan
from scripts.fx3_demo_analyze import load, positions, T

DB = "/Users/louis/Development/bot-trading-data/research/exness-public.sqlite"
OUT = Path("/Users/louis/Development/bot-trading-data/research/fx3/analysis")

def bars(sym, a, b):
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as db:
        q = ("SELECT b.time,b.open,b.high,b.low,b.close,a.open,a.high,a.low,a.close FROM candles b JOIN candles a ON a.symbol=b.symbol "
             "AND a.tf=b.tf AND a.time=b.time AND a.price_type='ask' WHERE b.symbol=? AND b.tf='M15' AND b.price_type='bid' "
             "AND b.time>=? AND b.time<? ORDER BY b.time")
        return [B(r[0], tuple(r[1:5]), tuple(r[5:9])) for r in db.execute(q, (sym, a, b))]

if __name__ == "__main__":
    deals, orders = load(); rows = positions(deals, orders); res = []
    for r in rows:
        t0 = int(T(r["t0"]).timestamp()); t1 = int(T(r["t1"]).timestamp()); side = 1 if r["side"] == "buy" else -1
        bs = bars(r["sym"], t0 // 900 * 900 - 900, t1 + 86400 * 5)
        i0 = next((i for i, b in enumerate(bs) if b.t == t0 // 900 * 900), None)
        if i0 is None or r["sl"] is None or abs(r["entry"] - r["sl"]) == 0: res.append(dict(pid=r["pid"], skip=True)); continue
        px, rt, reason, k = _scan(bs, i0, side, r["sl"], r["tp"], bs[-1].t + 900)
        hx = side * (px - r["entry"]); dx = side * (r["exit"] - r["entry"])
        risk = abs(r["entry"] - r["sl"])
        # demo reason classification (2% of risk tolerance)
        tol = risk * 0.02
        dem = "tp" if r["tp"] and abs(r["exit"] - r["tp"]) <= tol else "sl" if abs(r["exit"] - r["sl"]) <= tol else "other"
        # for 'other' exits: did harness path hit SL/TP BEFORE the real exit time?
        pre = None
        if dem == "other":
            pre = "none"
            for b in bs[i0:]:
                if b.t >= t1: break
                lo, hi = (b.bid[2], b.bid[1]) if side > 0 else (b.ask[2], b.ask[1])
                if (side > 0 and lo <= r["sl"]) or (side < 0 and hi >= r["sl"]): pre = "sl_before_real_exit"; break
                if r["tp"] and ((side > 0 and hi >= r["tp"]) or (side < 0 and lo <= r["tp"])): pre = "tp_before_real_exit"; break
        # harness reason with scan truncated at real exit time (same horizon)
        px2, _, reason2, _ = _scan(bs, i0, side, r["sl"], r["tp"], (t1 // 900 + 1) * 900)
        res.append(dict(pid=r["pid"], sym=r["sym"], demo=dem, harness_full=reason, harness_to_exit=reason2, pre=pre,
                        risk_bps=risk / r["entry"] * 1e4, demo_R=dx / risk, harness_R_to_exit=side * (px2 - r["entry"]) / risk,
                        same_bar_sltp=None))
    ok = [x for x in res if not x.get("skip")]
    out = {"n": len(res), "skipped": len(res) - len(ok), "risk_bps_median": st.median(x["risk_bps"] for x in ok),
           "demo_vs_harness_to_exit": C.Counter((x["demo"], x["harness_to_exit"]) for x in ok).most_common(),
           "other_exits_harness_hit_first": C.Counter(x["pre"] for x in ok if x["demo"] == "other")}
    agree = [x for x in ok if x["demo"] in ("tp", "sl")]
    out["tp_sl_reason_agree"] = sum((x["demo"] == "tp" and x["harness_to_exit"] == "target") or (x["demo"] == "sl" and x["harness_to_exit"] == "stop") for x in agree) / len(agree)
    d = [x["demo_R"] - x["harness_R_to_exit"] for x in agree]
    out["R_diff_demo_minus_harness_mean"] = st.mean(d); out["R_diff_abs_median"] = st.median(abs(v) for v in d)
    out["slip_2bps_rt_in_R_at_median_risk"] = 4.0 / out["risk_bps_median"]
    (OUT / "demo-replay.json").write_text(json.dumps(dict(summary=out, rows=res), default=str))
    print(json.dumps(out, indent=1, default=str))
