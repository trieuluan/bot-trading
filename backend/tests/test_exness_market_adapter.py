from decimal import Decimal as D

from app.exness_market_adapter import ExnessMarketAdapter
from app.market_adapter import SizeRequest


def test_forex_snapshots_and_missing_costs():
    profile = {"instrument": "EURUSD", "observed_at": 10, "contract_size": "100000", "volume_step": "0.01", "volume_min": "0.01", "volume_max": "10", "quote_currency": "USD", "account_currency": "EUR", "commission_account_per_unit": None}
    quote = {"symbol": "EURUSD", "time": 12, "bid": "1.1", "ask": "1.2"}
    conversion = {"from": "USD", "to": "EUR", "time": 14, "rate": "0.9"}
    adapter = ExnessMarketAdapter(profile, quote, conversion)
    assert adapter.specs("EURUSD", 9) is None
    assert adapter.costs("EURUSD", 11) is None
    costs = adapter.costs("EURUSD", 20)
    assert (costs.bid, costs.ask, costs.quote_to_account) == (D("1.1"), D("1.2"), D("0.9"))
    assert costs.commission is None and costs.swap_long is None
    assert adapter.size("EURUSD", SizeRequest(D("2900")), 20) == D("0.02")
    assert not adapter.capabilities("EURUSD", 13)["conversion"].available
    assert adapter.execute(None, "real").status == "unavailable"
