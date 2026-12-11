import math
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app import brain
from backend.app.db import EvaluationTrace, Session
from backend.app.evaluation_trace import FEATURES, persist_evaluation
from backend.app.main import app
from backend.app.market import Candle

H4 = 14400
QUALITY_KEYS = ("candle_quality", "structure_quality", "confluence_quality", "setup_quality_q")


def _wave_series(start_ts: int, count: int, base: float = 100.0) -> list[Candle]:
    out = []
    for i in range(count):
        wave = 2.5 * math.sin(i / 4.0) + 0.05 * i
        o = base + wave
        c = o + (0.9 if i % 2 == 0 else -0.6)
        hi = max(o, c) + 0.4 + (0.2 if i % 5 == 0 else 0.0)
        lo = min(o, c) - 0.4 - (0.2 if i % 7 == 0 else 0.0)
        out.append(Candle(start_ts + i * H4, o, hi, lo, c, 100.0 + i))
    return out


def test_setup_quality_prefix_no_lookahead_and_bounds():
    start = int(datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    full = _wave_series(start, 130, base=100.0)
    t_idx = 80
    as_of = full[t_idx - 1].time + H4

    fx_full = {
        "EURUSD": full,
        "USDJPY": _wave_series(start, 130, base=150.0),
    }
    fx_prefix = {k: v[:t_idx] for k, v in fx_full.items()}

    for side in (None, "long", "short"):
        f_prefix = brain.compute_brain_features(
            venue="exness",
            symbol="EURUSD",
            as_of=as_of,
            timeframe=H4,
            eval_candles=full[:t_idx],
            h4_candles=full[:t_idx],
            fx_h4_by_symbol=fx_prefix,
            side=side,
        )
        f_extended = brain.compute_brain_features(
            venue="exness",
            symbol="EURUSD",
            as_of=as_of,
            timeframe=H4,
            eval_candles=full[: t_idx + 50],
            h4_candles=full[: t_idx + 50],
            fx_h4_by_symbol=fx_full,
            side=side,
        )
        for key in QUALITY_KEYS:
            assert key in f_prefix and key in f_extended
            assert f_prefix[key]["as_of"] == as_of
            assert f_prefix[key]["value"] == pytest.approx(f_extended[key]["value"], abs=1e-12)
            assert math.isfinite(f_prefix[key]["value"])
            assert 0.0 <= f_prefix[key]["value"] <= 1.0


def test_setup_quality_penalties_and_cost_to_risk_reduction():
    start = int(datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    series = _wave_series(start, 60, base=100.0)
    as_of = series[-1].time + H4

    # High cost_to_risk > 0.08 reduces setup_quality_q
    f_low_cost = brain.compute_brain_features(
        venue="exness",
        symbol="EURUSD",
        as_of=as_of,
        timeframe=H4,
        eval_candles=series,
        quote={"bid": 100.0, "ask": 100.01, "time": as_of - 5},
        side="long",
    )
    f_high_cost = brain.compute_brain_features(
        venue="exness",
        symbol="EURUSD",
        as_of=as_of,
        timeframe=H4,
        eval_candles=series,
        quote={"bid": 100.0, "ask": 101.0, "time": as_of - 5},
        side="long",
    )
    assert f_high_cost["cost_to_risk"]["value"] > 0.08
    assert f_high_cost["setup_quality_q"]["value"] < f_low_cost["setup_quality_q"]["value"]

    # Tiny (<0.15 ATR) and over-extended (>2.2 ATR) candles get penalized
    atr_val = f_low_cost["atr"]["value"]
    tiny_c = Candle(series[-1].time, 100.0, 100.0 + 0.05 * atr_val, 100.0, 100.0 + 0.05 * atr_val, 1.0)
    huge_c = Candle(series[-1].time, 100.0, 100.0 + 3.5 * atr_val, 100.0, 100.0 + 3.5 * atr_val, 1.0)
    good_c = Candle(series[-1].time, 100.0, 100.0 + 1.0 * atr_val, 100.0, 100.0 + 1.0 * atr_val, 1.0)
    assert brain.compute_candle_quality([good_c], atr_val, side="long") > brain.compute_candle_quality([tiny_c], atr_val, side="long")
    assert brain.compute_candle_quality([good_c], atr_val, side="long") > brain.compute_candle_quality([huge_c], atr_val, side="long")


def test_persist_evaluation_14_features_and_missing_warmup():
    assert len(FEATURES) == 14
    start = int(datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    full = _wave_series(start, 60, base=100.0)
    as_of = full[-1].time + H4

    feats_full = brain.compute_brain_features(
        venue="mexc",
        symbol="BTC_USDT",
        as_of=as_of,
        timeframe=H4,
        eval_candles=full,
        side="long",
    )
    short = full[:10]
    as_of_short = short[-1].time + H4
    feats_short = brain.compute_brain_features(
        venue="mexc",
        symbol="BTC_USDT",
        as_of=as_of_short,
        timeframe=H4,
        eval_candles=short,
    )

    with Session.begin() as s:
        t_full = persist_evaluation(
            s,
            as_of=as_of,
            market="mexc",
            mode="paper",
            symbol="BTC_USDT",
            strategy="donchian_ts_momentum",
            evaluation={"state": "no_signal", "checklist": []},
            features=feats_full,
            evaluation_id="q-full-1",
        )
        t_short = persist_evaluation(
            s,
            as_of=as_of_short,
            market="mexc",
            mode="paper",
            symbol="BTC_USDT",
            strategy="donchian_ts_momentum",
            evaluation={"state": "no_signal", "checklist": []},
            features=feats_short,
            evaluation_id="q-short-1",
        )
        assert set(t_full.snapshot["features"].keys()) == set(FEATURES)
        assert set(t_short.snapshot["features"].keys()) == set(FEATURES)
        for key in QUALITY_KEYS:
            assert t_full.snapshot["features"][key]["missing"] is False
            assert t_short.snapshot["features"][key]["missing"] is True
            assert t_short.snapshot["features"][key]["value"] is None


def test_evaluate_physical_gates_never_blocks_on_setup_quality_q():
    ts = int(datetime(2026, 3, 16, 12, 0, tzinfo=timezone.utc).timestamp())
    feats = {
        "utc_session": {"value": "london", "as_of": ts, "source": "utc_clock"},
        "macro_safe": {"value": 1, "as_of": ts, "source": "macro_calendar"},
        "cost_to_risk": {"value": 0.02, "as_of": ts, "source": "exness_quote"},
        "candle_quality": {"value": 0.0, "as_of": ts, "source": "exness_candles_14400"},
        "structure_quality": {"value": 0.0, "as_of": ts, "source": "exness_candles_14400"},
        "confluence_quality": {"value": 0.0, "as_of": ts, "source": "exness_candles_14400"},
        "setup_quality_q": {"value": 0.0, "as_of": ts, "source": "exness_setup_q"},
    }
    assert brain.evaluate_physical_gates(venue="exness", features=feats) == []
    assert brain.evaluate_physical_gates(venue="mexc", features=feats) == []


def test_brain_api_reads_old_10_and_new_14_feature_traces():
    ts_old = int(datetime(2026, 3, 15, 12, 0, tzinfo=timezone.utc).timestamp())
    ts_new = ts_old + H4
    full = _wave_series(ts_new - 60 * H4, 60, base=100.0)
    feats_new = brain.compute_brain_features(
        venue="exness",
        symbol="EURUSD",
        as_of=ts_new,
        timeframe=H4,
        eval_candles=full,
        side="long",
    )

    with Session.begin() as s:
        s.add(
            EvaluationTrace(
                id="old-10-feat-trace-0001",
                as_of=ts_old,
                market="exness",
                mode="demo",
                symbol="GBPUSD",
                strategy="ema_pullback",
                strategy_version="1.0.0",
                config_hash="abc123",
                snapshot={
                    "version": 1,
                    "state": "no_signal",
                    "checklist": [],
                    "would_block": [],
                    "features": {
                        "atr": {"value": 0.002, "as_of": ts_old, "source": "exness_candles_14400", "missing": False},
                        "atr_regime": {"value": "expansion", "as_of": ts_old, "source": "exness_h4", "missing": False},
                        "utc_session": {"value": "london", "as_of": ts_old, "source": "utc_clock", "missing": False},
                    },
                },
            )
        )
        persist_evaluation(
            s,
            as_of=ts_new,
            market="exness",
            mode="demo",
            symbol="EURUSD",
            strategy="ema_pullback",
            evaluation={"state": "no_signal", "checklist": []},
            features=feats_new,
            evaluation_id="new-14-feat-trace-0002",
        )

    client = TestClient(app)
    ov = client.get("/api/brain/overview")
    assert ov.status_code == 200
    pairs = ov.json()["pairs"]
    gbp = next(p for p in pairs if p["symbol"] == "GBPUSD")
    eur = next(p for p in pairs if p["symbol"] == "EURUSD")
    assert gbp["evaluations"]["ema_pullback"]["features"]["atr_regime"] == "expansion"
    assert "setup_quality_q" in eur["evaluations"]["ema_pullback"]["features"]
    assert 0.0 <= eur["evaluations"]["ema_pullback"]["features"]["setup_quality_q"] <= 1.0

    tr_old = client.get("/api/brain/trace?trace_id=old-10-feat-trace-0001")
    tr_new = client.get("/api/brain/trace?trace_id=new-14-feat-trace-0002")
    assert tr_old.status_code == 200 and tr_old.json()["found"] is True
    assert tr_new.status_code == 200 and tr_new.json()["found"] is True
    assert 0.0 <= tr_new.json()["evaluation"]["features"]["setup_quality_q"] <= 1.0
