from backend.app.research_validation import Decision
from scripts.forward_cluster_count import FORWARD_START, count_forward
import pytest


def test_research_exness_costs_do_not_default_missing_to_zero():
    from scripts.forward_cluster_count import research_exness_pnl
    from backend.app.runner_broker import _net_pnl_from_deals

    deals = [{"type": "open", "commission": {"amount": "-1"}, "swap": {"amount": "0"}},
             {"type": "close", "profit": {"amount": "10"}, "commission": {"amount": "-2"}}]
    assert _net_pnl_from_deals(deals) == 7
    assert research_exness_pnl(deals) is None
    deals[1]["swap"] = {"amount": "0"}
    assert research_exness_pnl(deals) == 7


def test_research_gate_rejects_exness_runtime_pnl():
    from scripts.forward_cluster_count import require_research_costs

    require_research_costs([{"venue": "mexc", "net_pnl": 10}])
    with pytest.raises(ValueError, match="Exness.*cost.*unavailable"):
        require_research_costs([{"venue": "exness", "net_pnl": 10}])


def test_reader_builds_decisions_and_reports_missing_fields():
    from scripts.forward_cluster_count import read_forward

    row = {"plugin": "p", "venue": "mexc", "mode": "paper", "decision_id": "a", "version": "1",
           "symbol": "BTC", "side": "long", "candle_close": FORWARD_START,
           "information_start": FORWARD_START - 10, "closed_at": FORWARD_START + 10,
           "position_linked": True, "status": "closed"}
    other = {**row, "decision_id": "b", "candle_close": FORWARD_START + 5,
             "information_start": FORWARD_START + 1, "closed_at": FORWARD_START + 20}
    results = read_forward([row, other], boundary_verified=True)
    assert results[0]["status"] == "counted" and results[0]["clusters"] == 1
    assert results[0]["cost_complete_closed"] == 0
    missing = read_forward([{**row, "information_start": None}])[0]
    assert missing["status"] == "independence_unverified" and missing["clusters"] is None
    assert "evaluation_traces.snapshot.information_start" in missing["reasons"]

def test_strategy_start_is_diagnostic_not_complete_horizon():
    from scripts.forward_cluster_count import read_forward

    row = {"plugin": "p", "venue": "mexc", "mode": "paper", "decision_id": "a", "version": "1",
           "symbol": "BTC", "side": "long", "candle_close": FORWARD_START,
           "strategy_information_start": FORWARD_START - 10, "closed_at": FORWARD_START + 10,
           "position_linked": True, "status": "closed"}
    result = read_forward([row], boundary_verified=True)[0]
    assert result["strategy_start_available"] == 1
    assert result["status"] == "independence_unverified"

def test_reader_prefers_broker_close_and_reports_observation():
    from scripts.forward_cluster_count import read_forward

    row = {"plugin": "p", "venue": "mexc", "mode": "paper", "decision_id": "a", "version": "1",
           "symbol": "BTC", "side": "long", "candle_close": FORWARD_START,
           "information_start": FORWARD_START - 1, "closed_at": FORWARD_START + 100,
           "broker_closed_at": FORWARD_START + 10, "position_linked": True, "status": "closed"}
    other = {**row, "decision_id": "b", "candle_close": FORWARD_START + 50,
             "information_start": FORWARD_START + 50, "broker_closed_at": None}
    result = read_forward([row, other], boundary_verified=True)[0]
    assert result["clusters"] == 2
    assert result["close_time_sources"] == {"broker": 1, "observed": 1}

def test_reader_rejects_mismatched_evaluation_and_order():
    from scripts.forward_cluster_count import read_forward

    row = {"plugin": "p", "venue": "mexc", "mode": "paper", "decision_id": "a", "version": "1",
           "symbol": "BTC", "side": "long", "candle_close": FORWARD_START,
           "information_start": FORWARD_START - 1, "closed_at": FORWARD_START + 10,
           "evaluation_id": "a", "idempotency_key": "retry-key", "order_id": "other",
           "position_linked": True, "status": "closed"}
    result = read_forward([row], boundary_verified=True)[0]
    assert result["status"] == "independence_unverified"
    assert "evaluation idempotency key / position order_id mismatch" in result["reasons"]


def test_reader_never_uses_runtime_or_trace_pnl_as_full_cost():
    from scripts.forward_cluster_count import read_forward

    row = {"plugin": "p", "venue": "exness", "mode": "demo", "decision_id": "a", "version": "1",
           "symbol": "EURUSD", "side": "long", "candle_close": FORWARD_START,
           "information_start": FORWARD_START - 10, "closed_at": FORWARD_START + 10,
           "position_linked": True, "status": "closed", "r_multiple": 9, "net_pnl": 99,
           "deals": [{"type": "open", "commission": {"amount": "-1"}},
                     {"type": "close", "profit": {"amount": "10"}}]}
    result = read_forward([row], boundary_verified=True)[0]
    assert result["clusters"] == 1 and result["cost_complete_closed"] == 0
    assert result["broker_cost_net_available"] == 0
    assert result["research_cost_status"].startswith("unavailable")


def test_forward_clusters_separate_modes_and_venues():
    def row(identity, start, end, venue="mexc", mode="paper", **kwargs):
        return {"plugin": "p", "venue": venue, "mode": mode, "decision_id": identity,
                "decision": Decision("p", "1", "BTC", 1, start, start, end, r_multiple=1, **kwargs)}

    t = FORWARD_START
    result = count_forward([row("a", t, t + 10), row("b", t + 9, t + 20),
                            row("c", t + 19, t + 30), row("d", t + 31, t + 40, costs_complete=False),
                            row("e", t, t + 10, venue="exness", mode="demo"),
                            row("f", t, t + 10, mode="shadow"), row("old", t - 2, t - 1)])
    assert result[("p", "mexc", "paper")] == {"status": "counted", "clusters": 2, "cost_complete_closed": 1}
    assert result[("p", "exness", "demo")]["clusters"] == 1
    assert result[("p", "mexc", "shadow")]["clusters"] == 1


def test_duplicate_decision_is_unverified():
    decision = Decision("p", "1", "BTC", 1, FORWARD_START, FORWARD_START, FORWARD_START)
    row = {"plugin": "p", "venue": "mexc", "mode": "paper", "decision_id": "a", "decision": decision}
    assert count_forward([row, row])[("p", "mexc", "paper")]["status"] == "independence_unverified"
