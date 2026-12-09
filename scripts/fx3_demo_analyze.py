"""FX3 0b/0b-bis: descriptive analysis of raw demo history (read local files only, no network)."""
import collections as C, json, random, statistics as st, sys
from datetime import datetime
from pathlib import Path
RAW = Path("/Users/louis/Development/bot-trading-data/research/fx3/demo-history")
T = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
amt = lambda p: float(p["amount"] if isinstance(p, dict) else p)

def load():
    deals = [json.loads(l)["deal"] for l in (RAW / "deals.jsonl").read_text().splitlines()]
    orders = [json.loads(l)["order"] for l in (RAW / "orders.jsonl").read_text().splitlines()]
    return deals, orders

def positions(deals, orders):
    by = C.defaultdict(list)
    for d in deals: by[d["position_id"]].append(d)
    sltp = {}
    for o in orders:
        if o["order_type"] == "sltp" and o["state"] == "filled" or o["order_type"] == "sltp":
            sltp.setdefault(o["position_id"], []).append(o)
    rows = []
    for pid, v in by.items():
        op = next((x for x in v if x["type"] == "open"), None); cl = [x for x in v if x["type"] == "close"]
        if not op or not cl: continue
        entry = float(op["price"]); exit_ = float(cl[-1]["price"])
        so = sorted(sltp.get(pid, []), key=lambda o: o["update_time"])
        sl = float(so[0]["stop_loss_price"]) if so and so[0].get("stop_loss_price") else None
        tp = float(so[0]["take_profit_price"]) if so and so[0].get("take_profit_price") else None
        sl_last = float(so[-1]["stop_loss_price"]) if so and so[-1].get("stop_loss_price") else None
        side = 1 if op["direction"] == "buy" else -1
        risk_px = abs(entry - sl) if sl else None
        move = side * (exit_ - entry)
        rows.append(dict(pid=pid, sym=op["instrument"], side=op["direction"], vol=float(op["volume"]), entry=entry, exit=exit_,
            sl=sl, tp=tp, sl_last=sl_last, n_sltp=len(so), gross=sum(amt(x["profit"]) for x in v),
            comm=sum(float(x.get("commission", 0)) for x in v), t0=op["create_time"], t1=cl[-1]["create_time"],
            R=(move / risk_px if risk_px else None), rr=(abs(tp - entry) / risk_px if (tp and risk_px) else None)))
    return sorted(rows, key=lambda r: r["t0"])

if __name__ == "__main__":
    deals, orders = load(); rows = positions(deals, orders)
    out = {"n": len(rows)}
    Rs = [r["R"] for r in rows if r["R"] is not None]
    out["R_n"] = len(Rs); out["R_mean"] = st.mean(Rs); out["R_median"] = st.median(Rs)
    out["win_R"] = sum(x > 0 for x in Rs) / len(Rs)
    out["rr_median"] = st.median([r["rr"] for r in rows if r["rr"]]); out["sl_moved"] = sum(1 for r in rows if r["n_sltp"] > 1)
    # clusters: positions opened within 120s of each other = same setup (tree duplicates / legs)
    cl, cur = [], []
    for r in rows:
        if cur and (T(r["t0"]) - T(cur[-1]["t0"])).total_seconds() > 120: cl.append(cur); cur = []
        cur.append(r)
    cl.append(cur)
    out["clusters"] = len(cl); out["cluster_sizes"] = C.Counter(len(c) for c in cl).most_common(8)
    # same sym+side+clustered hour
    key = C.defaultdict(list)
    for r in rows: key[(r["sym"], r["side"], r["t0"][:13])].append(r)
    out["setups_sym_side_hour"] = len(key)
    cpnl = [sum(x["gross"] + x["comm"] for x in v) for v in key.values()]
    out["setup_pnl_win"] = sum(p > 0 for p in cpnl) / len(cpnl); out["top3_setup_share"] = sum(sorted(cpnl)[-3:]) / sum(cpnl)
    # bootstrap by day
    days = C.defaultdict(float)
    for r in rows: days[r["t1"][:10]] += r["gross"] + r["comm"]
    vals = list(days.values()); random.seed(1)
    boots = sorted(sum(random.choice(vals) for _ in vals) for _ in range(5000))
    out["day_pnl"] = dict(sorted(days.items())); out["boot_total_ci95"] = [boots[125], boots[4875]]
    out["pnl_ex_top2_pairs"] = sum(r["gross"] + r["comm"] for r in rows if r["sym"] not in ("AUDUSD", "EURJPY"))
    # directional concentration: net USD exposure by day (sell AUDUSD = long USD etc.)
    out["sell_share"] = sum(r["side"] == "sell" for r in rows) / len(rows)
    # sizing
    out["vol_by_sym"] = {s: [min(r["vol"] for r in rows if r["sym"] == s), max(r["vol"] for r in rows if r["sym"] == s)] for s in {r["sym"] for r in rows}}
    out["comm_per_lot_side"] = st.median([abs(r["comm"]) / r["vol"] / 2 for r in rows if r["vol"]])
    out["slippage_open_vs_sl_unknown"] = True
    Path("/Users/louis/Development/bot-trading-data/research/fx3/analysis/demo-summary.json").write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps(out, indent=1, default=str))
