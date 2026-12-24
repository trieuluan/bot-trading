from dataclasses import replace

import pytest

from backend.app.execution_policy import (
    DEFAULT_POLICIES,
    ExecutionPolicy,
    TakeProfit,
    build_execution_plan,
    take_profits,
)


@pytest.mark.parametrize("strategy", ["ema_pullback", "bb_squeeze_breakout"])
@pytest.mark.parametrize("side,direction", [("long", 1), ("short", -1)])
def test_existing_split_policy(strategy, side, direction):
    plan = build_execution_plan(
        strategy=strategy, side=side, entry=100, stop=100 - direction * 10,
        target=None, as_of=1, candles_htf=[],
    )
    assert plan["tp1"] == pytest.approx(100 + direction * 15)
    assert plan["tp2"] == pytest.approx(100 + direction * 20)
    assert plan["partial_fraction"] == 0.5
    assert plan["partial_enabled"] is True


@pytest.mark.parametrize("strategy", ["donchian_ts_momentum", "rsi2_mean_reversion"])
@pytest.mark.parametrize("side,direction", [("long", 1), ("short", -1)])
def test_existing_unsplit_policy(strategy, side, direction):
    plan = build_execution_plan(
        strategy=strategy, side=side, entry=100, stop=100 - direction * 10,
        target=None, as_of=1, candles_htf=[],
    )
    assert plan["tp1"] is None
    assert plan["tp2"] is None
    assert plan["partial_enabled"] is False
    assert DEFAULT_POLICIES[strategy].partial_tp_enabled is False


@pytest.mark.parametrize("side,direction", [("long", 1), ("short", -1)])
@pytest.mark.parametrize("target_r,expected", [(1.25, False), (1.55, False), (2.0, True)])
def test_existing_directional_final_target_guard(side, direction, target_r, expected):
    policy = DEFAULT_POLICIES["ema_pullback"]
    plan = build_execution_plan(
        strategy="ema_pullback", side=side, entry=100, stop=100 - direction * 10,
        target=100 + direction * 10 * target_r, as_of=1, candles_htf=[],
        policy=replace(policy, structure_tp_enabled=False),
    )
    assert (plan["tp1"] is not None) is expected


@pytest.mark.parametrize("side,direction", [("long", 1), ("short", -1)])
def test_three_take_profits_are_declared_in_order(side, direction):
    policy = ExecutionPolicy(structure_tp_enabled=False, take_profits=(
        TakeProfit(0.4, 1.0, 0.1), TakeProfit(0.3, 2.0, 0.5), TakeProfit(0.3, 3.0),
    ))
    plan = build_execution_plan(strategy="test", side=side, entry=100,
                                stop=100 - direction * 10, target=None,
                                as_of=1, candles_htf=[], policy=policy)
    assert [part["name"] for part in plan["take_profits"]] == ["tp1", "tp2", "main"]
    assert [part["price"] for part in plan["take_profits"]] == [
        100 + direction * 10, 100 + direction * 20, 100 + direction * 30,
    ]
    assert plan["tp2"] == 100 + direction * 30


@pytest.mark.parametrize("parts", [
    (TakeProfit(0.4, 1), TakeProfit(0.4)),
    (TakeProfit(0.5, 2), TakeProfit(0.5, 1)),
    (TakeProfit(0.5, 1, 1), TakeProfit(0.5)),
    (TakeProfit(0.5), TakeProfit(0.5)),
])
def test_invalid_take_profit_policies_rejected(parts):
    with pytest.raises(ValueError):
        ExecutionPolicy(take_profits=parts)


def test_read_legacy_take_profits():
    assert take_profits({"tp1": 115, "tp2": 120, "partial_enabled": True,
                         "partial_fraction": 0.5}) == [
        {"name": "tp1", "price": 115, "fraction": 0.5, "stop_r": 0.1},
        {"name": "main", "price": 120, "fraction": 0.5, "stop_r": None},
    ]


@pytest.mark.parametrize("target", [None, 120.0])
def test_unsplit_native_target_matches_legacy(target):
    plan = build_execution_plan(strategy="rsi2_mean_reversion", side="long", entry=100,
                                stop=90, target=target, as_of=1, candles_htf=[])
    assert take_profits(plan) == take_profits({"tp2": target, "partial_enabled": False})


@pytest.mark.parametrize("plan,expected", [
    ({"tp1": 115, "tp2": 120, "partial_enabled": True},
     [("tp1", 0.5), ("main", 0.5)]),
    ({"tp1": 115, "partial_enabled": True}, [("tp1", 0.5)]),
    ({"tp1": 115, "tp2": 120, "partial_enabled": False}, [("main", 1.0)]),
])
def test_legacy_optional_fields(plan, expected):
    assert [(item["name"], item["fraction"]) for item in take_profits(plan)] == expected


def test_partial_enabled_when_first_leg_is_merged_by_volume():
    from backend.app.runner_broker import split_volume

    policy = ExecutionPolicy(take_profits=(TakeProfit(0.4, 1, 0.1), TakeProfit(0.3, 2, 0.5), TakeProfit(0.3, 3)))
    plan = build_execution_plan(strategy="test", side="long", entry=100, stop=90,
                                target=None, as_of=1, candles_htf=[], policy=policy)
    assert plan["partial_enabled"]
    allocations = split_volume("0.02", "0.01", "0.01", [part["fraction"] for part in plan["take_profits"]])
    assert allocations[0] == 0 and allocations[1] > 0
