"""LBL3 self-check: replay is strictly as-of, isolated, and labels match the live shadow simulator."""
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import replay_labels as R  # noqa: E402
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


def test_refuses_overwrite(tmp_path):
    p = tmp_path / "o.sqlite"
    p.write_bytes(b"")
    os.environ["RESEARCH_DATA_DIR"] = str(tmp_path)
    with pytest.raises(SystemExit):
        R.main(["--out", str(p)])
