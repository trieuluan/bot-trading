import sys
from contextlib import contextmanager
from decimal import Decimal
from types import ModuleType

import pytest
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


def test_adapters_fail_closed_on_halt_and_keep_shadow(monkeypatch):
    from app.db import Session
    from app.exness_market_adapter import ExnessMarketAdapter
    from app.mexc_market_adapter import MexcMarketAdapter

    @contextmanager
    def transaction():
        yield object()

    def halted(session):
        raise RuntimeError("HALT")

    halt = ModuleType("app.risk_halt")
    halt.require_entries_allowed = halted
    monkeypatch.setitem(sys.modules, "app.risk_halt", halt)
    monkeypatch.setattr(Session, "begin", transaction)
    for adapter in (ExnessMarketAdapter(None), MexcMarketAdapter(None)):
        assert adapter.execute(None, "shadow").status == "shadow"
        with pytest.raises(RuntimeError, match="HALT"):
            adapter.execute(None, "live")
        halt.require_entries_allowed = lambda session: None
        assert adapter.execute(None, "live").status == "unavailable"
        halt.require_entries_allowed = halted
