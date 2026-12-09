import time
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app.futures_symbols import symbol_scope
from backend.app.main import app
from backend.app.paper import stop_risk_per_unit, sync_paper_quote

client = TestClient(app)


class MockMarket:
    def __init__(self, price=100):
        self.price = price

    def ticker(self):
        return dict(
            lastPrice=self.price,
            bid1=self.price - 0.1,
            ask1=self.price + 0.1,
            fairPrice=self.price,
            time=time.time(),
            received_at=time.time(),
        )

    def contract_info(self):
        return dict(
            contractSize=0.001,
            volUnit=1,
            minVol=1,
            maxVol=100000000,
            priceUnit=0.1,
            minLeverage=1,
            maxLeverage=50,
            maintenanceMarginRate=0.005,
        )


def test_shared_cash_and_cross_margin_between_symbols():
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(MockMarket(100))
    with symbol_scope("ETH_USDT"):
        sync_paper_quote(MockMarket(200))

    r = client.post(
        "/api/paper/orders",
        headers={"X-Futures-Symbol": "BTC_USDT"},
        json={"request_id": str(uuid4()), "side": "long", "notional": 2000, "stop": 90, "target": 120},
    )
    assert r.status_code == 200, r.text
    btc_wallet = client.get("/api/paper/wallet", headers={"X-Futures-Symbol": "BTC_USDT"}).json()
    assert btc_wallet["balance"] < 10000
    btc_free = btc_wallet["available"]

    eth_wallet = client.get("/api/paper/wallet", headers={"X-Futures-Symbol": "ETH_USDT"}).json()
    assert eth_wallet["balance"] == btc_wallet["balance"]
    assert eth_wallet["available"] == btc_free
    assert eth_wallet["used_margin"] == btc_wallet["used_margin"]

    r2 = client.post(
        "/api/paper/orders",
        headers={"X-Futures-Symbol": "ETH_USDT"},
        json={"request_id": str(uuid4()), "side": "short", "notional": 1000, "stop": 220, "target": 160},
    )
    assert r2.status_code == 200, r2.text
    eth_wallet2 = client.get("/api/paper/wallet", headers={"X-Futures-Symbol": "ETH_USDT"}).json()
    assert eth_wallet2["balance"] < btc_wallet["balance"]
    assert eth_wallet2["used_margin"] > btc_wallet["used_margin"]

    trade_id = btc_wallet["position"]["id"]
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(MockMarket(110))
    c = client.post(
        f"/api/paper/positions/{trade_id}/close",
        headers={"X-Futures-Symbol": "BTC_USDT"},
        json={"request_id": str(uuid4())},
    )
    assert c.status_code == 200

    eth_final = client.get("/api/paper/wallet", headers={"X-Futures-Symbol": "ETH_USDT"}).json()
    assert eth_final["balance"] > eth_wallet2["balance"]


def test_stop_risk_per_unit_accounts_for_fees_and_slippage():
    assert stop_risk_per_unit("long", 100, 99, 5, 2) > 1
