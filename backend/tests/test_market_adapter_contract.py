from decimal import Decimal

from app.market_adapter import Capability, MarketCosts, MarketSpecs


def test_missing_costs_are_not_zero():
    costs = MarketCosts(as_of=100, source="test")
    assert costs.funding is None
    assert costs.commission is None
    assert not Capability(False, None, "test", "missing").available


def test_specs_preserve_precision_and_timestamp():
    specs = MarketSpecs("EURUSD", Decimal("100000"), Decimal("0.01"), Decimal("0.01"), Decimal("100"), "USD", 100, "test")
    assert specs.size_step == Decimal("0.01")
    assert specs.as_of == 100
