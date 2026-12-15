"""LBL3 self-check: replay is strictly as-of, isolated, and labels match the live shadow simulator."""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import replay_labels as R  # noqa: E402
import replay_parity_check as P  # noqa: E402
from app.market import Candle  # noqa: E402

CFG = R.FWD1_CONFIGS["donchian_ts_momentum"]


def series(n, f):
    out, px = [], 100.0
    for i in range(n):
        o = px
        px = f(i, px)
        out.append(Candle(i * 14400, o, max(o, px) + 0.3, min(o, px) - 0.3, px, 1.0))
    return out


def zigzag(i, px):
    return px + (1.5 if i % 40 < 25 else -1.0)  # trends then pulls back -> donchian breakouts


def evaluate_at(rows, k):
    ctx = {"as_of": rows[k].time + 14400, "interval": 14400, "position": "flat", "size": 1.0, "bars_held": 0,
           "config": CFG}
    return R.strategies.evaluate(rows[: k + 1], ctx)


def test_exness_label_uses_exit_side_gap_and_complete_horizon(monkeypatch):
    monkeypatch.setattr(R, "_closed_bucket", lambda *_: False)
    def candle(t, o, h, low, close):
        return Candle(t, o, h, low, close, 1)

    bid = [candle(i * R.H4, 100, 101, 99, 100) for i in range(30)]
    ask = [candle(i * R.H4, 101, 102, 100, 101) for i in range(30)]
    long = {"side": "long", "entry": 101, "stop": 98, "target": 104}
    short = {"side": "short", "entry": 100, "stop": 103, "target": 96}
    ask[0] = candle(0, 104, 105, 103, 104)
    assert R.exness_label(short, bid, ask, 0, R.H4, 0)[:2] == (pytest.approx(-4 / 3), "shadow_sl")
    assert R.exness_label(long, bid, ask, 0, R.H4, 0)[1] == "horizon_close"
    bid[0] = candle(0, 97, 98, 96, 97)
    assert R.exness_label(long, bid, ask, 0, R.H4, 0)[:2] == (pytest.approx(-4 / 3), "shadow_sl")
    assert R.exness_label(long, bid, ask[:-1], 0, R.H4, 0) is None
    shifted = list(ask)
    shifted[-1] = candle(30 * R.H4, 101, 102, 100, 101)
    assert R.exness_label(long, bid, shifted, 0, R.H4, 0) is None


def test_exness_replay_entry_and_censored_gate(monkeypatch):
    monkeypatch.setattr(R, "_closed_bucket", lambda *_: False)
    bars = [Candle(i * R.H4, 100, 100.2, 99.8, 100, 1) for i in range(32)]
    asks = [Candle(c.time, 101, 101.2, 100.8, 101, 1) for c in bars]
    monkeypatch.setattr(R, "load_exness", lambda *_: {("EURUSD", "bid"): bars, ("EURUSD", "ask"): asks})
    monkeypatch.setattr(R, "FWD1_CONFIGS", {"test": {}})
    monkeypatch.setattr(R, "FWD1_TIMEFRAMES", {"test": (R.H4,)})
    monkeypatch.setattr(R, "MIN_BARS", {"test": 1})
    monkeypatch.setattr(R, "prepare_forex_candles", lambda rows, *_args, **_kwargs: rows)
    monkeypatch.setattr(R.strategies, "evaluate", lambda *_: {"state": "ready", "side": "long", "entry": 100,
                                                               "SL": 98, "TP": 105})
    monkeypatch.setattr(R, "build_execution_plan", lambda **_: {})
    monkeypatch.setattr(R.brain, "compute_brain_features", lambda **_: {"cost_to_risk": {"value": 10}})
    result, coverage = R.run_exness(("unused", "EURUSD", 0, "r"))
    rows = [dict(zip(R.ROW_COLS, row)) for row in result]
    # 101 ask entry, 100 bid exit. Only commission/slippage deducted; feature spread ignored.
    assert rows[0]["execution_entry"] == 101
    assert rows[0]["label_r"] == pytest.approx((-1 - 0.00007 - 0.02) / 3)
    assert rows[1]["label_r"] == pytest.approx(rows[0]["label_r"])
    assert rows[2]["label_r"] is None
    assert coverage[("exness", "EURUSD", "test", R.H4)]["ready"] == 32
    stats = R.assign_clusters(rows)[("exness", "test")]
    assert stats["excluded"] > 0
    original = rows[0]["execution_entry"]
    asks[0] = Candle(asks[0].time, 102, 103, 101, 102, 1)
    unchanged, _ = R.run_exness(("unused", "EURUSD", 0, "r"))
    assert dict(zip(R.ROW_COLS, unchanged[0]))["execution_entry"] == original
    asks.pop(10)
    censored, coverage = R.run_exness(("unused", "EURUSD", 0, "r"))
    assert dict(zip(R.ROW_COLS, censored[0]))["label_r"] is None
    assert coverage[("exness", "EURUSD", "test", R.H4)]["missing_entry_quote"] >= 1
    asks[0] = Candle(asks[0].time, 106, 107, 105, 106, 1)
    asks[1] = Candle(asks[1].time, 106, 107, 105, 106, 1)
    rejected, coverage = R.run_exness(("unused", "EURUSD", 0, "r"))
    assert dict(zip(R.ROW_COLS, rejected[0]))["execution_entry"] is None
    assert coverage[("exness", "EURUSD", "test", R.H4)]["invalid_entry"] >= 1


def test_exness_short_next_open_and_missing_conversion(monkeypatch):
    monkeypatch.setattr(R, "_closed_bucket", lambda *_: False)
    bars = [Candle(i * R.H4, 100, 100.2, 99.8, 100, 1) for i in range(32)]
    asks = [Candle(c.time, 101, 101.2, 100.8, 101, 1) for c in bars]
    bars[1] = Candle(R.H4, 99, 100.2, 98.8, 100, 1)
    monkeypatch.setattr(R, "load_exness", lambda *_: {("EURJPY", "bid"): bars, ("EURJPY", "ask"): asks})
    monkeypatch.setattr(R, "FWD1_CONFIGS", {"test": {}})
    monkeypatch.setattr(R, "FWD1_TIMEFRAMES", {"test": (R.H4,)})
    monkeypatch.setattr(R, "MIN_BARS", {"test": 1})
    monkeypatch.setattr(R, "prepare_forex_candles", lambda rows, *_args, **_kwargs: rows)
    monkeypatch.setattr(R.strategies, "evaluate", lambda *_: {"state": "ready", "side": "short", "entry": 100, "SL": 104, "TP": 95})
    monkeypatch.setattr(R, "build_execution_plan", lambda **_: {})
    monkeypatch.setattr(R.brain, "compute_brain_features", lambda **_: {})
    rows, coverage = R.run_exness(("unused", "EURJPY", 0, "r"))
    assert dict(zip(R.ROW_COLS, rows[0]))["label_r"] is None
    assert coverage[("exness", "EURJPY", "test", R.H4)]["missing_conversion"] > 0
    monkeypatch.setattr(R, "q2a_for", lambda *_: 1.0)
    rows, _ = R.run_exness(("unused", "EURJPY", 0, "r"))
    assert dict(zip(R.ROW_COLS, rows[0]))["execution_entry"] == 99


def test_exness_weekend_horizon_and_unexpected_gap(monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setitem(R.HORIZON, R.H4, 2)
    start = int(datetime(2025, 1, 3, 20, tzinfo=timezone.utc).timestamp())
    stamps = [start, start + 172800]
    bid = [Candle(t, 100, 101, 99, 100, 1) for t in stamps]
    ask = [Candle(t, 101, 102, 100, 101, 1) for t in stamps]
    plan = {"side": "long", "entry": 101, "stop": 98, "target": 105}
    assert R.exness_label(plan, bid, ask, start, R.H4, 0, "EURUSD")[1] == "horizon_close"
    assert R.exness_label(plan, bid, ask[:1], start, R.H4, 0, "EURUSD") is None


def test_evaluate_is_as_of_strict():
    rows = series(300, zigzag)
    for k in range(60, 300, 7):
        full = evaluate_at(rows, k)
        # same decision when every later bar is garbage: future data cannot leak into the close at k
        poisoned = rows[: k + 1] + [Candle(r.time, 1e6, 1e6, 1e-3 + 1, 1e6, 1.0) for r in rows[k + 1:]]
        assert evaluate_at(poisoned, k) == full


def test_label_matches_runner_simulator_and_is_censored_without_future():
    planned = {"side": "long", "entry": 100.0, "stop": 98.0, "target": 104.0}
    up = [Candle(i * 14400, 100, 105, 99, 104.5, 1) for i in range(3)]
    r, reason, closed_at, bars = R.label(planned, up, R.H4, 0.1)
    assert reason == "shadow_tp" and bars == 1 and closed_at == 14400 and abs(r - (2.0 - 0.1)) < 1e-9
    flat = [Candle(i * 14400, 100, 100.5, 99.5, 100, 1) for i in range(40)]
    r, reason, _c, bars = R.label(planned, flat, R.H4, 0.0)
    assert reason == "horizon_close" and bars == 30 and r == 0.0
    assert R.label(planned, flat[:5], R.H4, 0.0) is None  # not enough future: censored, never guessed
    sl_first = [Candle(0, 100, 105, 97, 100, 1)]  # both SL and TP touched: SL wins, same as live
    assert R.label(planned, sl_first, R.H4, 0.0)[1] == "shadow_sl"


def test_horizon_matches_runner():
    assert R.HORIZON == {14400: 30, 86400: 5}
    assert R.FWD1_TIMEFRAMES["rsi2_mean_reversion"] == (86400,)


def test_isolation_and_source_check(tmp_path):
    assert os.environ["DATABASE_URL"] == "sqlite://" or "sqlite" in os.environ["DATABASE_URL"]
    db = sqlite3.connect(tmp_path / "x.sqlite")
    db.executescript(R.SCHEMA)
    cols = {r[1] for r in db.execute("pragma table_info(replay_rows)")}
    assert not cols & {"order_id", "account", "epoch_id", "label"}  # cannot be mistaken for evaluation_traces
    base = dict.fromkeys(R.ROW_COLS)
    base.update(run_id="r", venue="mexc", symbol="X", strategy="s", timeframe=14400, as_of=1,
                label_cost_calibrated=0)
    for src, ok in (("replay_historical", True), ("shadow_counterfactual", False)):
        base["source"] = src
        sql = f"insert into replay_rows({','.join(R.ROW_COLS)}) values ({','.join('?' * len(R.ROW_COLS))})"
        if ok:
            db.execute(sql, [base[c] for c in R.ROW_COLS])
        else:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, [base[c] for c in R.ROW_COLS])


@pytest.mark.parametrize("case,expected", [("empty", 1), ("missing", 1), ("match", 0),
                                           ("price", 1), ("forming_bar", 1), ("feature", 1),
                                           ("duplicate_prod", 1), ("duplicate_replay", 1),
                                           ("room_prod_null", 1), ("room_replay_null", 1), ("room_match", 0)])
def test_parity_fail_closed_offline(tmp_path, monkeypatch, case, expected):
    for name in ("fx_h4.csv", "mx_15m.csv"):
        (tmp_path / name).write_text("")
    trace = dict(market="exness", symbol="X", strategy="s", as_of=1, entry=100.0, stop=95.0,
                 target=110.0, features={"atr": {"value": 2.0}})
    if case.startswith("room_"):
        trace.update(as_of=P.ROOM_FIX_AT, room=None if case == "room_prod_null" else 2.0)
    prod = tmp_path / "prod.json"
    traces = [] if case == "empty" else [trace]
    if case == "duplicate_prod":
        traces.append({**trace, "entry": 101.0})
    prod.write_text(json.dumps(traces))

    def replay(argv):
        db = sqlite3.connect(argv[1])
        db.executescript(R.SCHEMA)
        if case not in ("empty", "missing"):
            row = dict.fromkeys(R.ROW_COLS)
            row.update(run_id="r", source=R.SOURCE, venue="exness", symbol="X", strategy="s", timeframe=R.H4,
                       as_of=trace["as_of"], entry=100.05 if case == "forming_bar" else 101.0 if case == "price" else 100.0,
                       stop=95.0, target=110.0, f_atr=3.0 if case == "feature" else 2.0, label_cost_calibrated=0,
                       room_to_run_r=2.0 if case in ("room_prod_null", "room_match") else None)
            sql = f"insert into replay_rows({','.join(R.ROW_COLS)}) values ({','.join('?' * len(R.ROW_COLS))})"
            db.execute(sql, [row[c] for c in R.ROW_COLS])
            if case == "duplicate_replay":
                row.update(run_id="another", entry=101.0)
                db.execute(sql, [row[c] for c in R.ROW_COLS])
        db.commit()
        db.close()

    monkeypatch.setattr(P.R, "main", replay)
    monkeypatch.setattr(sys, "argv", ["replay_parity_check.py", str(tmp_path), str(prod)])
    with pytest.raises(SystemExit) as exc:
        P.main()
    assert exc.value.code == expected


def test_refuses_overwrite(tmp_path):
    p = tmp_path / "o.sqlite"
    p.write_bytes(b"")
    os.environ["RESEARCH_DATA_DIR"] = str(tmp_path)
    with pytest.raises(SystemExit):
        R.main(["--out", str(p)])
