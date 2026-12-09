from decimal import Decimal as D
from types import SimpleNamespace

from app.market_adapter import SizeRequest
from app.mexc_market_adapter import MexcMarketAdapter


def test_mexc_as_of_and_costs():
    data = {"symbol": "BTC_USDT", "settleCoin": "USDT", "futureType": 1, "contractSize": "0.001", "volUnit": "1", "minVol": "1", "maxVol": "100"}
    adapter = MexcMarketAdapter(SimpleNamespace(symbol="BTC_USDT"), specs_snapshot=(10, data), fee_snapshot=(12, 2, 6), funding=[{"time": 15, "rate": "0.001"}, {"time": 30, "rate": "0.5"}])
    assert adapter.specs("BTC_USDT", 9) is None
    assert adapter.size("BTC_USDT", SizeRequest(D("0.0029")), 20) == D("2")
    assert adapter.costs("BTC_USDT", 20).maker_fee == D("0.0002")
    assert adapter.costs("BTC_USDT", 20).funding == D("0.001")
    assert not adapter.capabilities("BTC_USDT", 14)["funding"].available
    assert adapter.execute(None, "live").status == "unavailable"
