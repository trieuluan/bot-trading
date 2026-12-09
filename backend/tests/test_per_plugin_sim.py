import pytest

from backend.app.portfolio_research import selected
from backend.app.portfolio_simulator import Bar, Signal, simulate_portfolio


def bar(t, symbol="A", **kw):
    return Bar(t, symbol, (100, 101, 99, 100), (100, 101, 99, 100), 1, 1, 1, 1, 1000, 0.0, 0, 0.1, **kw)

def run(signals, symbols=("A",), **kw):
    bars = [bar(t, s) for t in (10, 20, 30) for s in symbols]
    return simulate_portfolio(bars, signals, **kw)

def test_legacy_one_position_per_symbol_still_rejects_second_strategy():
    r = run([Signal(10, "A", 1, 90, strategy="x"), Signal(10, "A", 1, 90, strategy="y")])
    assert len(r["positions"]) == 1 and any(why == "overlap_or_stale_equity" for _, _, why in r["rejected"])

def test_per_plugin_two_strategies_hold_same_symbol_even_opposite_sides():
    r = run([Signal(10, "A", 1, 90, strategy="x"), Signal(10, "A", -1, 110, strategy="y")], per_plugin=True)
    assert sorted(k for k in r["positions"]) == [("A", "x"), ("A", "y")]
    assert {p["side"] for p in r["positions"].values()} == {1, -1}

def test_per_plugin_same_strategy_cannot_double_up_and_caps_count_all_positions():
    r = run([Signal(10, "A", 1, 90, strategy="x"), Signal(10, "A", 1, 90, strategy="x")], per_plugin=True)
    assert len(r["positions"]) == 1
    # risk cap 4%: each position risks 0.5% of equity; 9 distinct plugins on one symbol -> only 8 fit under 4%
    sigs = [Signal(10, "A", 1, 90, strategy=f"p{i}") for i in range(9)]
    r = run(sigs, per_plugin=True, beta_limit=3, notional_limit=3)
    assert len(r["positions"]) <= 3  # BTC-beta direction limit counts every same-pair position (3 max)
    assert any("BTC-beta direction limit" in why for _, _, why in r["rejected"])

def test_rejected_detail_carries_strategy_for_per_plugin_attribution():
    sigs = [Signal(10, "A", 1, 90, strategy=f"p{i}") for i in range(5)]
    r = run(sigs, per_plugin=True)
    blocked = [d for d in r["rejected_detail"] if "BTC-beta direction limit" in d[3]]
    assert blocked and all(d[2].startswith("p") for d in blocked)
    assert len(r["rejected_detail"]) == len(r["rejected"])
    assert "rejected_detail" not in run(sigs)  # legacy mode: result shape unchanged

def test_only_selector_and_unknown_plugin():
    assert selected("only:donchian_ts_momentum", 0, []) == frozenset(("donchian_ts_momentum",))
    with pytest.raises(ValueError):
        selected("only:nope", 0, [])
