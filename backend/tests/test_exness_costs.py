from copy import deepcopy
from pathlib import Path

import pytest

from backend.app.exness_costs import deal_cost_audit
from backend.app.runner_broker import _net_pnl_from_deals
from scripts.forward_cluster_count import research_exness_pnl


def deals():
    return [{"type": "open", "commission": "-1", "swap": "0"},
            {"type": "close", "profit": "10", "commission": "-2", "swap": "0"}]


def test_complete_and_runtime_golden():
    rows = deals()
    original = deepcopy(rows)
    assert deal_cost_audit(rows) == {"cost_complete": True, "cost_missing": [], "net_pnl_strict": 7.0}
    assert research_exness_pnl(rows) == _net_pnl_from_deals(rows) == 7.0
    assert rows == original
    del rows[0]["swap"]
    assert _net_pnl_from_deals(rows) == 7.0
    assert research_exness_pnl(rows) is None
    assert _net_pnl_from_deals(rows[:1]) is None
    del rows[1]["profit"]
    assert _net_pnl_from_deals(rows) is None


@pytest.mark.parametrize("index,field", [(0, "commission"), (0, "swap"), (1, "commission"), (1, "swap"), (1, "profit")])
def test_missing_fields(index, field):
    rows = deals()
    del rows[index][field]
    audit = deal_cost_audit(rows)
    assert audit == {"cost_complete": False, "cost_missing": [f"{rows[index]['type']}.{field}:missing"], "net_pnl_strict": None}
    assert research_exness_pnl(rows) is None


@pytest.mark.parametrize("value,state", [(None, "missing"), ({}, "missing"), ({"amount": None}, "missing"),
                                        (True, "invalid"), (False, "invalid"), ("abc", "invalid"),
                                        ("", "invalid"), ("NaN", "invalid"), ("inf", "invalid"),
                                        ({"amount": "-inf"}, "invalid"), ([], "invalid")])
def test_invalid_and_missing_values(value, state):
    rows = deals()
    rows[0]["commission"] = value
    assert deal_cost_audit(rows)["cost_missing"] == [f"open.commission:{state}"]
    assert research_exness_pnl(rows) is None


@pytest.mark.parametrize("zero", ["0", 0, "0.0", {"amount": "0"}])
def test_real_zero(zero):
    rows = [{"type": "open", "commission": zero, "swap": zero},
            {"type": "close", "commission": zero, "swap": zero, "profit": zero}]
    assert deal_cost_audit(rows) == {"cost_complete": True, "cost_missing": [], "net_pnl_strict": 0.0}


def test_missing_deals_and_optional_open_profit():
    rows = deals()
    assert deal_cost_audit(None)["cost_missing"] == ["close_deal", "open_deal"]
    assert deal_cost_audit(rows[:1])["cost_missing"] == ["close_deal"]
    assert deal_cost_audit(rows[1:])["cost_missing"] == ["open_deal"]
    rows[0]["profit"] = None
    assert deal_cost_audit(rows)["cost_complete"] is True
    rows[0]["profit"] = "x"
    assert deal_cost_audit(rows)["cost_missing"] == ["open.profit:invalid"]
    rows.append({"type": "balance"})
    assert "balance.type:unsupported" in deal_cost_audit(rows)["cost_missing"]


def test_missing_cost_not_equal_zero_cost():
    zero = deals()
    missing = deepcopy(zero)
    del missing[0]["swap"]
    assert deal_cost_audit(missing)["cost_complete"] is False
    assert deal_cost_audit(missing)["net_pnl_strict"] is None
    assert deal_cost_audit(zero)["cost_complete"] is True
    assert deal_cost_audit(zero)["net_pnl_strict"] == 7.0
    assert _net_pnl_from_deals(missing) == _net_pnl_from_deals(zero) == 7.0


@pytest.mark.parametrize("value", [None, {}, {"amount": None}, True, False, "abc", "", "NaN",
                                   "inf", [], 0, "0", {"amount": "0"}, "-1", "1.5"])
def test_research_equals_audit(value):
    rows = deals()
    rows[0]["swap"] = value
    audit = deal_cost_audit(rows)
    assert research_exness_pnl(rows) == audit["net_pnl_strict"]
    if audit["cost_complete"]:
        assert audit["net_pnl_strict"] == _net_pnl_from_deals(rows)


@pytest.mark.parametrize("module", ["daily_loss", "risk_halt", "risk_caps", "status_api", "exness_mode"])
def test_risk_modules_do_not_read_net_pnl(module):
    source = (Path(__file__).resolve().parents[1] / "app" / f"{module}.py").read_text()
    assert all(term not in source for term in ("net_pnl", "realized_pnl", "cost_complete", "exness_costs"))
