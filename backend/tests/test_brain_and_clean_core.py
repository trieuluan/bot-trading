from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app import brain, portfolio_research, runner
from backend.app.db import EquitySnapshot, EvaluationTrace, RunnerHeartbeat, RunnerPosition, Session
from backend.app.evaluation_trace import feature_snapshot, persist_evaluation
from backend.app.main import app
from backend.app.market import Candle
from backend.app.portfolio_simulator import Bar
from backend.app.runner_broker import ExnessDemoBroker
from bot import runner_worker as w

H4 = 14400


def _h4_series(start_ts: int, count: int, base: float = 100.0):
    return [Candle(start_ts + i * H4, base, base + 1.0, base - 1.0, base + 0.1 * (i % 3), 10.0) for i in range(count)]


def test_brain_features_physical_gates_and_shadow_counterfactuals():
    # 2026-03-18 18:00 UTC is FOMC release -> 20:00 UTC is inside +/-4h macro window & NY session
    fomc_close = int(datetime(2026, 3, 18, 20, 0, tzinfo=timezone.utc).timestamp())
    h4 = _h4_series(fomc_close - 30 * H4, 30, base=2000.0)
    quote = {"bid": 2000.0, "ask": 2003.0, "time": fomc_close - 10}  # wide spread -> high cost/R

    feats = brain.compute_brain_features(
        venue="exness",
        symbol="EURUSD",
        as_of=fomc_close,
        timeframe=H4,
        eval_candles=h4,
        h4_candles=h4,
        quote=quote,
        fx_h4_by_symbol={
            "EURUSD": h4,
            "USDJPY": _h4_series(fomc_close - 30 * H4, 30, base=150.0),
        },
    )
    snap = feature_snapshot(fomc_close, feats)
    assert snap["macro_safe"]["value"] == 0
    assert snap["atr_regime"]["value"] in ("expansion", "contraction")
    assert snap["utc_session"]["value"] == "ny"
    assert snap["currency_strength"]["missing"] is False

    gates = brain.evaluate_physical_gates(venue="exness", features=feats, max_cost_to_risk=0.05)
    assert "macro_window" in gates
    assert "high_cost_to_risk" in gates

    rollover_ts = int(datetime(2026, 3, 19, 21, 0, tzinfo=timezone.utc).timestamp())
    assert brain.utc_session_name(rollover_ts) == "rollover"
    assert "rollover_window" in brain.evaluate_physical_gates(
        venue="exness", features={"utc_session": {"value": "rollover"}}, max_cost_to_risk=0.08
    )

    with Session.begin() as s:
        # Trace 1: blocked entry with planned TP=2010, SL=1990 (cost_to_risk=0.05) -> TP hit after 2 bars
        persist_evaluation(
            s,
            as_of=fomc_close,
            market="exness",
            mode="demo",
            symbol="XAUUSD",
            strategy="donchian_ts_momentum",
            evaluation={
                "state": "blocked",
                "side": "long",
                "entry": 2000.0,
                "SL": 1990.0,
                "TP": 2020.0,
                "checklist": [],
            },
            features={"cost_to_risk": {"value": 0.05, "as_of": fomc_close, "source": "quote"}},
            would_block=["macro_window"],
            planned={"side": "long", "entry": 2000.0, "stop": 1990.0, "target": 2020.0},
            evaluation_id="shadow-tp-1",
        )
        # Trace 2: executed order must NOT be overwritten by advance_shadow_traces
        persist_evaluation(
            s,
            as_of=fomc_close,
            market="exness",
            mode="demo",
            symbol="XAUUSD",
            strategy="ema_pullback",
            evaluation={"state": "ready", "side": "long", "entry": 2000.0, "SL": 1990.0, "TP": 2020.0, "checklist": []},
            order_id="real-order-1",
            evaluation_id="real-1",
        )

    future = [
        Candle(fomc_close, 2000.0, 2008.0, 1995.0, 2005.0, 1.0),
        Candle(fomc_close + H4, 2005.0, 2022.0, 1989.0, 2015.0, 1.0),  # both SL & TP touched -> SL wins conservatively
    ]
    with Session.begin() as s:
        labeled = brain.advance_shadow_traces(
            s,
            market="exness",
            symbol="XAUUSD",
            candles=future,
            timeframe=H4,
            strategies_filter=("donchian_ts_momentum", "ema_pullback", "bb_squeeze_breakout"),
        )
        assert labeled == 1
        t1 = s.get(EvaluationTrace, "shadow-tp-1")
        assert t1.label["source"] == "shadow_counterfactual"
        assert t1.label["reason"] == "shadow_sl"
        assert t1.label["r_multiple"] == pytest.approx(-1.05)
        assert s.get(EvaluationTrace, "real-1").label is None


def test_forex_regime_selector_uses_own_d1_without_btc():
    # Build 220 days of H4 Forex bars for EURUSD (no BTC_USDT present)
    start = int(datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc).timestamp())
    bars = []
    for d in range(220):
        px = 1.05 + d * 0.001
        for k in range(6):
            ts = start + d * 86400 + k * H4
            bars.append(
                Bar(
                    ts,
                    "EURUSD",
                    (px, px + 0.001, px - 0.001, px + 0.0005),
                    (px + 0.0001, px + 0.0011, px - 0.0009, px + 0.0006),
                    1.0,
                    100000.0,
                    0.01,
                    0.01,
                    100.0,
                    0.000035,
                    0.00005,
                    0.01,
                )
            )
    res = portfolio_research.run_portfolio(
        bars,
        selector="regime",
        bar_seconds=14400,
        cluster="currency",
        grid="events",
        halt_on_missing_mark=False,
    )
    # Must evaluate signals without KeyError('BTC_USDT') or silently returning empty set
    assert res["plugin_audit"]["donchian_ts_momentum"]["ready"] + res["plugin_audit"]["donchian_ts_momentum"]["no_signal"] > 0


def test_prepare_forex_candles_bridges_weekend_and_handles_d1():
    # Build Mon..Fri + next Mon H4 bars for EURUSD around 2026-10-16..2026-10-19
    fri_00 = int(datetime(2026, 10, 16, 0, 0, tzinfo=timezone.utc).timestamp())
    mon_00 = int(datetime(2026, 10, 12, 0, 0, tzinfo=timezone.utc).timestamp())
    next_mon_00 = int(datetime(2026, 10, 19, 0, 0, tzinfo=timezone.utc).timestamp())

    raw = []
    # Mon..Thu full 6 H4 bars/day + Fri 5 H4 bars (stops before 21:00 UTC market close = Fri 16:00 bar closed at 20:00)
    t = mon_00
    while t < next_mon_00 + 2 * H4:
        if (t < fri_00 + 5 * H4) or (t >= next_mon_00 - H4):
            # Exclude Sat & early Sun; keep Sun 20:00..Mon 04:00
            dt = datetime.fromtimestamp(t, timezone.utc)
            if dt.weekday() < 5 or (dt.weekday() == 6 and dt.hour >= 20):
                raw.append(Candle(t, 1.1, 1.105, 1.095, 1.102, 5.0))
        t += H4

    # During Saturday market closure (Sat 04:00 UTC) -> returns None so worker skips cleanly
    sat_04 = fri_00 + 86400 + H4
    assert w.prepare_forex_candles(raw, H4, sat_04, "EURUSD") is None

    # After Monday 04:00 UTC close -> contiguous H4 bars ending at Mon 04:00 with ZERO gaps!
    mon_04 = next_mon_00 + H4
    h4_prepped = w.prepare_forex_candles(raw, H4, mon_04, "EURUSD")
    assert h4_prepped is not None
    assert h4_prepped[-1].time + H4 == mon_04
    assert runner.find_gaps(h4_prepped, H4, mon_04) == []

    # D1 at Saturday 00:00 UTC includes Friday's 5 H4 bars (len >= 3)
    sat_00 = fri_00 + 86400
    d1_prepped = w.prepare_forex_candles(raw, 86400, sat_00, "EURUSD")
    assert d1_prepped is not None
    assert d1_prepped[-1].time + 86400 == sat_00
    assert runner.find_gaps(d1_prepped, 86400, sat_00) == []


def test_exness_demo_broker_net_pnl_includes_commission_and_swap():
    opened_at = 1_700_000_000
    with Session.begin() as s:
        s.add(
            RunnerPosition(
                id="pos-ex-1",
                venue="exness",
                account="demo1",
                symbol="EURUSD",
                strategy="donchian_ts_momentum",
                side="long",
                status="open",
                size=1000.0,
                entry=1.1,
                stop=1.09,
                risk=10.0,
                notional=1100.0,
                order_id="key-multi-day",
                broker_order_id="777",
                opened_at=opened_at,
            )
        )
    deals_payload = [
        {"deal": {"deal_id": "1", "position_id": "777", "type": "open", "instrument": "EURUSD", "direction": "buy", "volume": "0.01", "commission": {"amount": "-0.35"}, "swap": {"amount": "0"}}},
        {"deal": {"deal_id": "2", "position_id": "777", "type": "close", "instrument": "EURUSD", "volume": "0.01", "profit": {"amount": "15.0"}, "commission": {"amount": "-0.35"}, "swap": {"amount": "-1.10"}}},
    ]
    api = SimpleNamespace(account_id="demo1")
    client = SimpleNamespace(api=api, snapshot=lambda: {"positions": [], "orders": [], "account_state": {"equity": "1000"}})
    broker = ExnessDemoBroker(client, lambda *_: None, lambda *_a: iter(deals_payload))
    found = broker.find_order("key-multi-day")
    assert found["broker_order_id"] == "777"
    assert found["closed"] is True
    assert found["net_pnl"] == pytest.approx(13.20)


def test_brain_and_observed_status_apis():
    now = int(datetime.now(timezone.utc).timestamp()) // H4 * H4
    with Session.begin() as s:
        persist_evaluation(
            s,
            as_of=now,
            market="exness",
            mode="demo",
            symbol="XAUUSD",
            strategy="donchian_ts_momentum",
            evaluation={
                "state": "blocked",
                "side": "long",
                "entry": 2650.0,
                "SL": 2630.0,
                "TP": None,
                "size": 1.0,
                "checklist": [{"id": "donchian", "passed": True, "observed": "2650", "expected": ">2640", "reason": "matched", "as_of": now}],
            },
            features={"atr_regime": {"value": "expansion", "as_of": now, "source": "exness_h4"}},
            blocked_reason="C6 not passed",
            would_block=["macro_window"],
            planned={"side": "long", "entry": 2650.0, "stop": 2630.0, "target": None},
            evaluation_id="tr-api-1",
        )
        s.add(RunnerHeartbeat(worker="runner:mexc_paper:BTC_USDT", beat_at=now, last_candle_close=now, lag_seconds=5, stop_capable=True, issues=[]))
        s.add(EquitySnapshot(venue="mexc", account="mexc_paper", utc_day=datetime.fromtimestamp(now, timezone.utc).date().isoformat(), equity="10000", as_of=now, source="mexc_paper_wallet"))

    client = TestClient(app)
    ov = client.get("/api/brain/overview")
    assert ov.status_code == 200
    pairs = ov.json()["pairs"]
    assert len(pairs) == 21
    xau = next(p for p in pairs if p["symbol"] == "XAUUSD")
    assert xau["primary_strategy_id"] == "donchian_ts_momentum"
    ev = xau["evaluations"]["donchian_ts_momentum"]
    assert ev["state"] == "blocked"
    assert ev["entry"] == 2650.0
    assert ev["size"] == pytest.approx(0.01)  # 1 unit of XAUUSD / 100 contract_size -> 0.01 lot
    assert ev["checklist"][0]["observed_raw"] == "2650"
    assert ev["would_block"] == ["macro_window"]
    assert ev["features"]["atr_regime"] == "expansion"

    st = client.get("/api/brain/strategies")
    assert st.status_code == 200
    strat_ids = [s["id"] for s in st.json()["strategies"]]
    assert strat_ids == ["donchian_ts_momentum", "ema_pullback", "bb_squeeze_breakout", "rsi2_mean_reversion"]

    risk = client.get("/api/risk/status").json()
    assert risk["daily_loss"]["status"] == "observed"
    assert risk["halt_latch"]["status"] == "observed"

    run_st = client.get("/api/system/runner").json()
    assert run_st["heartbeat"]["status"] == "observed"
    assert run_st["worker_status"]["value"] in ("online", "stale")


def _h4_run(start, hours, skip=lambda t: False):
    return [Candle(t, 1.0, 1.0, 1.0, 1.0, 1.0) for t in range(start, start + hours * 3600, H4) if not skip(t)]


def test_prepare_forex_candles_requires_broker_verification_for_holiday_gaps():
    from backend.app.db import ForexGapAudit

    base = int(datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc).timestamp())  # Monday
    end = base + 5 * 86400
    start = base + 4 * 3600

    for symbol in ("XAUUSD", "EURUSD"):
        for hole_h in (28, 52, 76):
            raw = _h4_run(base, 120, lambda t, s=start, h=hole_h: s < t < s + h * 3600)
            # Without a broker-verified no_bars_returned audit, every non-regular hole stays fail-closed.
            assert len(w.prepare_forex_candles(raw, H4, end, symbol)) < len(raw)

            gap_end = start + hole_h * 3600
            with Session.begin() as s:
                s.merge(
                    ForexGapAudit(
                        workspace_id="exness_forex",
                        symbol=symbol,
                        after=start,
                        before=gap_end,
                        checked_at=end,
                        retry_at=end + 86400,
                        snapshot={
                            "frame": "4h",
                            "status": "no_bars_returned",
                            "after": start,
                            "before": gap_end,
                            "queried_from": start + H4,
                            "queried_to": gap_end,
                        },
                    )
                )
            assert len(w.prepare_forex_candles(raw, H4, end, symbol)) == len(raw)

    # An unverified 8h hole outside the audited window remains fail-closed.
    short = _h4_run(base, 120, lambda t: base + 4 * 86400 < t <= base + 4 * 86400 + 8 * 3600)
    assert len(w.prepare_forex_candles(short, H4, end, "XAUUSD")) < len(short)


def test_execution_view_preserves_position_without_plan():
    from backend.app.brain_api import _execution_view, _format_execution_badge

    position = SimpleNamespace(execution_plan=None, status="open", stop=2.415, entry=2.716,
                               opened_at=1, id="position-330", broker_order_id="330",
                               order_id="internal", side="short")
    execution = _execution_view(position, {})
    assert execution["position_status"] == "open"
    assert execution["position_id"] == "position-330"
    assert execution["order_ticket"] == "330"
    assert execution["position_side"] == "short"
    assert execution["fill_entry"] == 2.716
    assert _format_execution_badge({"execution": execution}, position) == "ĐANG GIỮ LỆNH"
    assert _execution_view(None, {}) is None
    position.broker_order_id = None
    assert _execution_view(position, {})["order_ticket"] == "internal"
