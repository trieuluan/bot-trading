from fastapi.testclient import TestClient

from backend.app.db import EvaluationTrace, PaperTrade, RunnerPosition, Session
from backend.app.main import app

client = TestClient(app)


def _seed_traces():
    with Session.begin() as session:
        session.add_all(
            [
                EvaluationTrace(
                    id="e0d3792e-aaaa-4bbb-cccc-000000000001",
                    as_of=1796875200,
                    market="exness",
                    mode="shadow",
                    symbol="EURGBP",
                    strategy="ema_pullback",
                    strategy_version="1.0.0",
                    config_hash="58cb7a902575",
                    order_id=None,
                    snapshot={
                        "state": "blocked",
                        "side": "short",
                        "entry": 0.83458,
                        "stop": 0.83656,
                        "target": 0.83062,
                        "size": 24000,
                        "blocked_reason": "room_to_run:0.76R<1.20R",
                        "would_block": ["high_cost_to_risk"],
                        "features": {"cost_to_risk": {"value": 0.177, "missing": False}},
                        "checklist": [
                            {
                                "id": "pullback",
                                "passed": True,
                                "observed": 0.83458,
                                "expected": "touch ema50",
                                "reason": "matched",
                                "as_of": 1796875200,
                            }
                        ],
                        "planned": {
                            "side": "short",
                            "entry": 0.83458,
                            "stop": 0.83656,
                            "target": 0.83062,
                            "execution_plan": {
                                "nearest_obstacle": 0.83306,
                                "room_to_run_r": 0.76,
                                "tp_source": "fallback_2r",
                            },
                        },
                    },
                ),
                EvaluationTrace(
                    id="93828a95-bbbb-4ccc-dddd-000000000002",
                    as_of=1796889600,
                    market="exness",
                    mode="shadow",
                    symbol="EURGBP",
                    strategy="ema_pullback",
                    strategy_version="1.0.0",
                    config_hash="58cb7a902575",
                    order_id=None,
                    snapshot={
                        "state": "blocked",
                        "side": "short",
                        "entry": 0.83418,
                        "stop": 0.83617,
                        "target": 0.83021,
                        "size": 24000,
                        "blocked_reason": "room_to_run:0.56R<1.20R",
                        "planned": {
                            "side": "short",
                            "entry": 0.83418,
                            "stop": 0.83617,
                            "target": 0.83021,
                            "execution_plan": {
                                "nearest_obstacle": 0.83307,
                                "room_to_run_r": 0.56,
                                "tp_source": "fallback_2r",
                            },
                        },
                    },
                ),
                EvaluationTrace(
                    id="88210000-cccc-4ddd-eeee-000000000003",
                    as_of=1796846400,
                    market="exness",
                    mode="demo",
                    symbol="EURGBP",
                    strategy="bb_squeeze_breakout",
                    strategy_version="1.0.0",
                    config_hash="bb1234567890",
                    order_id="ord-demo-8821",
                    snapshot={
                        "state": "ready",
                        "side": "long",
                        "entry": 0.83260,
                        "stop": 0.83140,
                        "target": 0.83520,
                        "planned": {
                            "side": "long",
                            "entry": 0.83260,
                            "stop": 0.83140,
                            "target": 0.83520,
                            "execution_plan": {
                                "nearest_obstacle": 0.83530,
                                "room_to_run_r": 2.25,
                                "tp_source": "structure",
                            },
                        },
                    },
                ),
                RunnerPosition(
                    id="rp-demo-8821",
                    venue="exness",
                    account="30000149831",
                    symbol="EURGBP",
                    strategy="bb_squeeze_breakout",
                    side="long",
                    status="open",
                    size=32000,
                    entry=0.83260,
                    stop=0.83260,
                    target=0.83520,
                    risk=38.4,
                    notional=26643.2,
                    order_id="ord-demo-8821",
                    broker_order_id="8821",
                    trace_id="88210000-cccc-4ddd-eeee-000000000003",
                    opened_at=1796846400,
                    execution_plan={"trail_activated": True, "tp1": 0.83440},
                ),
                RunnerPosition(
                    id="rp-demo-8790-closed",
                    venue="exness",
                    account="30000149831",
                    symbol="EURGBP",
                    strategy="donchian_ts_momentum",
                    side="short",
                    status="closed",
                    size=25000,
                    entry=0.83440,
                    stop=0.83600,
                    target=0.83120,
                    risk=62.5,
                    notional=20860.0,
                    order_id="ord-demo-8790",
                    broker_order_id="8790",
                    opened_at=1796600000,
                    closed_at=1796680000,
                    net_pnl=-62.5,
                ),
                PaperTrade(
                    id=501,
                    symbol="BTC_USDT",
                    side="long",
                    entry_time=1796800000,
                    entry=95000.0,
                    quantity=0.05,
                    contracts=0.05,
                    stop=94000.0,
                    target=97000.0,
                    entry_fee=1.0,
                    exit_fee=0.0,
                    funding_cost=0.0,
                ),
            ]
        )


def test_brain_trace_by_id_and_prefix_preserves_historical_snapshot():
    _seed_traces()
    # Full UUID for older 04:00 UTC trace should NOT be overwritten by newer 08:00 UTC trace
    res = client.get("/api/brain/trace", params={"trace_id": "e0d3792e-aaaa-4bbb-cccc-000000000001"})
    assert res.status_code == 200
    body = res.json()
    assert body["found"] is True
    assert body["trace_id"] == "e0d3792e-aaaa-4bbb-cccc-000000000001"
    assert body["strategy_id"] == "ema_pullback"
    assert body["evaluation"]["entry"] == 0.83458
    assert body["evaluation"]["stop"] == 0.83656
    assert body["evaluation"]["target"] == 0.83062
    assert body["evaluation"]["execution"]["room_to_run_r"] == 0.76
    assert body["evaluation"]["execution"]["nearest_obstacle"] == 0.83306
    assert body["evaluation"]["features"]["cost_to_risk"] == 0.177
    assert len(body["evaluation"]["checklist"]) == 1

    # 12-char evaluation_id prefix lookup
    res_prefix = client.get("/api/brain/trace", params={"trace_id": "e0d3792e-aaa"})
    assert res_prefix.status_code == 200
    assert res_prefix.json()["found"] is True
    assert res_prefix.json()["evaluation"]["entry"] == 0.83458


def test_brain_trace_by_order_id_for_shadow_and_runner_and_missing():
    _seed_traces()
    # Shadow order lookup via brain_shadow:<trace_id>
    res_shadow = client.get(
        "/api/brain/trace",
        params={"order_id": "brain_shadow:e0d3792e-aaaa-4bbb-cccc-000000000001"},
    )
    assert res_shadow.status_code == 200
    shadow_body = res_shadow.json()
    assert shadow_body["found"] is True
    assert shadow_body["evaluation"]["entry"] == 0.83458
    assert shadow_body["evaluation"]["execution"]["room_to_run_r"] == 0.76

    # Runner-backed demo order uses active RunnerPosition stop & execution_plan
    res_demo = client.get("/api/brain/trace", params={"order_id": "forex_demo_runner:rp-demo-8821"})
    assert res_demo.status_code == 200
    demo_body = res_demo.json()
    assert demo_body["found"] is True
    assert demo_body["strategy_id"] == "bb_squeeze_breakout"
    assert demo_body["evaluation"]["stop"] == 0.83260
    assert demo_body["evaluation"]["execution"]["trail_activated"] is True

    # Manual / missing trade returns 200 with found=False cleanly
    res_missing = client.get("/api/brain/trace", params={"order_id": "futures_paper:999999"})
    assert res_missing.status_code == 200
    assert res_missing.json() == {
        "found": False,
        "trace_id": None,
        "order_id": "futures_paper:999999",
        "evaluation": None,
    }


def test_unified_orders_and_overview_expose_trace_ids():
    _seed_traces()
    orders_res = client.get("/api/orders/unified", params={"symbol": "EURGBP"})
    assert orders_res.status_code == 200
    items = orders_res.json()["items"]
    by_id = {row["id"]: row for row in items}
    assert by_id["brain_shadow:e0d3792e-aaaa-4bbb-cccc-000000000001"]["trace_id"] == "e0d3792e-aaaa-4bbb-cccc-000000000001"
    assert by_id["forex_demo_runner:rp-demo-8821"]["trace_id"] == "88210000-cccc-4ddd-eeee-000000000003"

    ov = client.get("/api/brain/overview").json()
    eurgbp = next(p for p in ov["pairs"] if p["symbol"] == "EURGBP")
    traces = eurgbp["evaluations"]["ema_pullback"]["traces"]
    assert len(traces) >= 2
    assert traces[0]["trace_id"] == "93828a95-bbbb-4ccc-dddd-000000000002"
    assert traces[0]["as_of_ts"] == 1796889600
