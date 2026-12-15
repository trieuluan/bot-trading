#!/usr/bin/env python3
"""LBL3 G2: replay must reproduce prod `evaluation_traces.planned` + TRAIN features at the 2026-12-10 closes.

Inputs: CSVs from read-only VPS SELECTs (fx_h4.csv, mx_15m.csv) and prod traces JSON. Builds a temp research store,
runs scripts/replay_labels over it, compares. Usage: replay_parity_check.py CSV_DIR PROD_JSON
"""
import csv
import json
import os
import sqlite3
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay_labels as R  # noqa: E402
from bot.runner_worker import aggregate  # noqa: E402

# room_to_run uses unbroken pivots from commit 52f257f (2026-12-10 05:44 UTC); earlier prod traces ran older logic.
ROOM_FIX_AT = 1796881440


def main():
    csv_dir, prod_json = Path(sys.argv[1]), json.load(open(sys.argv[2]))
    if not isinstance(prod_json, list) or not prod_json:
        print("No production traces to compare", file=sys.stderr)
        sys.exit(1)
    tmp = Path(tempfile.mkdtemp())
    ex = sqlite3.connect(tmp / "exness-public.sqlite")
    ex.execute("create table candles(symbol,tf,price_type,time,open,high,low,close,volume,primary key(symbol,tf,price_type,time))")
    for s, pt, t, o, h, lo, c, v in csv.reader(open(csv_dir / "fx_h4.csv")):
        ex.execute("insert or ignore into candles values(?,?,?,?,?,?,?,?,?)", (s, "H4", pt, int(t), *map(float, (o, h, lo, c)), int(float(v))))
    ex.commit()
    mx = sqlite3.connect(tmp / "mexc-public.sqlite")
    mx.execute("create table candles(symbol,interval,time,open,high,low,close,volume,amount,request_id)")
    by = defaultdict(list)
    for s, t, o, h, lo, c, v in csv.reader(open(csv_dir / "mx_15m.csv")):
        by[s.split("/")[0] + "_USDT"].append(R.Candle(int(t), *map(float, (o, h, lo, c, v))))
    for s, rows in by.items():
        rows.sort(key=lambda c: c.time)
        for iv, tf in (("Hour4", R.H4), ("Day1", R.D1)):
            for b in aggregate(rows, 900, tf):
                mx.execute("insert into candles values(?,?,?,?,?,?,?,?,0,0)", (s, iv, b.time, b.open, b.high, b.low, b.close, b.volume))
    mx.commit()
    os.environ["RESEARCH_DATA_DIR"] = str(tmp)
    out = tmp / "parity.sqlite"
    R.main(["--out", str(out), "--since", "2025-09-01", "--workers", "6"])
    db = sqlite3.connect(out)
    db.row_factory = sqlite3.Row
    bad = 0
    counts = {}
    seen = set()
    for p in prod_json:
        k = (p["market"], p["symbol"], p["strategy"], p["as_of"])
        if k in seen:
            print("DUPLICATE_PROD", k); bad += 1; continue
        seen.add(k)
        rows = db.execute("select * from replay_rows where venue=? and symbol=? and strategy=? and as_of=? limit 2", k).fetchall()
        if len(rows) != 1:
            print("MISSING" if not rows else "DUPLICATE_REPLAY", k); bad += 1; continue
        r = rows[0]
        diffs = [n for n in ("entry", "stop", "target") if (r[n] is None) != (p[n] is None) or (p[n] is not None and abs(r[n] - p[n]) > 1e-9 * max(1, abs(p[n])))]
        if p["as_of"] >= ROOM_FIX_AT:
            pv, rv = p.get("room"), r["room_to_run_r"]
            if (pv is None) != (rv is None) or (pv is not None and abs(rv - pv) > 5e-4):
                diffs.append(f"room {rv} vs {pv}")
        for f, col in (("atr", "f_atr"), ("er_h4", "f_er_h4"), ("bandwidth", "f_bandwidth"), ("atr_regime", "f_atr_regime"),
                       ("utc_session", "f_utc_session"), ("btc_correlation", "f_btc_corr"), ("currency_strength", "f_currency_strength")):
            pv = (p["features"].get(f) or {}).get("value")
            if pv is None:
                continue
            rv = r[col]
            if rv != pv and not (isinstance(pv, float) and rv is not None and abs(rv - pv) <= 1e-9 * max(1, abs(pv))):
                diffs.append(f"{f} {rv} vs {pv}")
        rel = abs(r["entry"] - p["entry"]) / p["entry"]
        price_diff = any(d in ("entry", "stop", "target") for d in diffs)
        room_diff = any(d.startswith("room") for d in diffs)
        if not diffs:
            tag = "OK"
        elif p["market"] == "exness" and price_diff and rel <= 1e-3 and not room_diff:
            tag = "FORMING_BAR"  # live entry = last M15 close (H4 bar still forming at tick); stored broker H4 differs
        elif p["market"] == "exness" and not price_diff and not room_diff:
            tag = "FEATURE_ONLY"  # planned prices exact; only currency_strength differs (cause unverified)
        else:
            tag = "DIFF"
        print(tag, k, f"rel_entry={rel:.2e}", diffs if tag in ("DIFF", "FEATURE_ONLY") else "")
        counts[tag] = counts.get(tag, 0) + 1
    print(f"unique prod traces: {len(seen)} {counts}")
    sys.exit(1 if bad or any(tag != "OK" for tag in counts) else 0)


if __name__ == "__main__":
    main()
