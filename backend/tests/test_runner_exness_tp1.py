import json
import socket
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest
import httpx
from sqlalchemy import select

from backend.app import db, runner
from backend.app.db import PaperNotification, RunnerPosition
from backend.app.exness import ExnessError
from backend.app.exness_demo_client import ExnessDemoClient
from backend.app.runner_broker import ExnessDemoBroker


NOW = 1800000000
ACCOUNT = "12345"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network forbidden")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


class Client:
    def __init__(self, side, stop, price, *, close_volume="0.01"):
        self.side = side
        self.stop = stop
        self.price = price
        self.close_volume = close_volume
        self.main_open = True
        self.market = 105 if side == "long" else 95
        self.patches = []
        self.mode = "success"
        self.api = SimpleNamespace(account_id=ACCOUNT, get=lambda path: {
            "operation_id": path.split("/")[-1], "status": "confirmed",
        })

    def prepare(self, symbol, require_flat=False):
        return {"point_digits": 2}

    def snapshot(self):
        if not self.main_open:
            return {"positions": [], "orders": []}
        return {"positions": [{"position_id": "101", "instrument": "XAUUSD",
                               "direction": "buy" if self.side == "long" else "sell"}],
                "orders": [{"position_id": "101", "order_id": "201", "order_type": "sltp",
                            "stop_loss_price": str(self.stop)}]}

    def mutate(self, method, key, **kwargs):
        assert method == "PATCH" and kwargs["order_id"] == "201"
        target = float(kwargs["body"]["stop_loss_price"])
        if self.mode == "unsent" or (target >= self.market if self.side == "long" else target <= self.market):
            raise ValueError("not sent")
        kwargs["on_submit"]({"key": key})
        self.patches.append((method, key, kwargs["order_id"], target))
        if self.mode == "unknown":
            raise TimeoutError("unknown")
        if self.mode == "http_error":
            raise ExnessError("HTTP error", status_code=400)
        if self.mode != "stale":
            self.stop = target
        return {"status": "accepted", "operation_id": "301", "client_request_id": key}

    def history(self, api, kind, start, end):
        if kind != "deals":
            return
        common = {"position_id": "102", "instrument": "XAUUSD", "volume": "0.01"}
        yield {"deal": {**common, "deal_id": "1", "type": "open",
                        "direction": "buy" if self.side == "long" else "sell"}}
        if self.close_volume is not None:
            yield {"deal": {**common, "deal_id": "2", "type": "close", "volume": self.close_volume,
                            "price": self.price, "profit": 10, "commission": 0, "swap": 0}}


def setup_position(side="long", price=None, *, stop=None, close_volume="0.01", plan_changes=None):
    initial = 90 if side == "long" else 110
    target = 110 if side == "long" else 90
    stop = initial if stop is None else stop
    legs = {
        "main": {"pid": "101", "state": "accepted", "at": NOW,
                 "request": {"volume": "0.01", "stop_loss_price": f"{initial:.2f}",
                             "take_profit_price": "120.00" if side == "long" else "80.00"}},
        "tp1": {"pid": "102", "state": "accepted", "at": NOW,
                "request": {"volume": "0.01", "stop_loss_price": f"{initial:.2f}",
                            "take_profit_price": f"{target:.2f}"}},
    }
    plan = {"split_legs": True, "exness_legs": legs, "risk_dist": 10, "initial_stop": initial,
            "current_stop": stop, "tp1": target, **(plan_changes or {})}
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="tp1-test", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                                   strategy="test", side=side, status="open", size=2, entry=100,
                                   stop=stop, risk=10, notional=200, order_id="tp1-key",
                                   broker_order_id="101", opened_at=NOW, stop_on_broker=True,
                                   execution_plan=plan))
    client = Client(side, stop, target if price is None else price, close_volume=close_volume)
    return client, ExnessDemoBroker(client, None, client.history)


def state():
    with db.Session() as session:
        position = session.get(RunnerPosition, "tp1-test")
        messages = list(session.scalars(select(PaperNotification)).all())
        return position.stop, dict(position.execution_plan), messages


@pytest.mark.parametrize("side,price,expected", [
    ("long", "109.99", 101), ("long", "110.00", 101), ("long", "111.00", 101),
    ("short", "90.01", 99), ("short", "90.00", 99), ("short", "89.00", 99),
])
def test_tp1_proven_prices_patch_main_once(side, price, expected):
    client, broker = setup_position(side, price)
    runner.recover(ACCOUNT, broker, NOW + 1)
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 2)
    stop, plan, messages = state()
    assert stop == expected and plan["tp1_done"]
    assert [(patch[0], patch[2], patch[3]) for patch in client.patches] == [("PATCH", "201", expected)]
    assert sum(":leg:tp1:close" in message.id for message in messages) == 1
    assert sum("DỜI SL" in message.message for message in messages) == 1


@pytest.mark.parametrize("side,price", [("long", "109.98"), ("short", "90.02"),
                                        ("long", "90.00"), ("short", "110.00"),
                                        ("long", "NaN"), ("short", "NaN")])
def test_bad_or_missing_exit_price_never_patches(side, price):
    client, broker = setup_position(side, price)
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches and not state()[1].get("tp1_done")


def test_missing_exit_price_never_patches():
    client, broker = setup_position()
    client.price = None
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches and not state()[1].get("tp1_done")


@pytest.mark.parametrize("case", ["missing", "partial", "requested", "main_closed", "missing_target"])
def test_incomplete_or_bot_close_never_patches(case):
    changes = {"close_requested_ids": ["102"]} if case == "requested" else None
    client, broker = setup_position(close_volume=None if case == "missing" else "0.005" if case == "partial" else "0.01",
                                    plan_changes=changes)
    if case == "main_closed":
        client.main_open = False
    if case == "missing_target":
        with db.Session.begin() as session:
            row = session.get(RunnerPosition, "tp1-test")
            plan = deepcopy(row.execution_plan)
            plan["exness_legs"]["tp1"]["request"].pop("take_profit_price")
            row.execution_plan = plan
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches and not state()[1].get("tp1_done")


@pytest.mark.parametrize("side,stop", [("long", 102), ("short", 98)])
def test_better_stop_is_never_loosened(side, stop):
    client, broker = setup_position(side, stop=stop)
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches and state()[0] == stop and state()[1]["tp1_done"]


@pytest.mark.parametrize("side", ["long", "short"])
def test_crossed_market_or_unsent_retries_after_restart(side):
    client, broker = setup_position(side)
    client.market = 100
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches and state()[1]["tp1_done"]
    client.market = 105 if side == "long" else 95
    client.mode = "unsent"
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 2)
    assert not client.patches
    client.mode = "success"
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 3)
    assert len(client.patches) == 1 and state()[0] == (101 if side == "long" else 99)


@pytest.mark.parametrize("side", ["long", "short"])
def test_actual_demo_client_rejects_crossed_market_before_transport(side, monkeypatch):
    transport, _ = setup_position(side)
    sent = []

    def request(method, url, *, content, headers, follow_redirects):
        sent.append((method, url, json.loads(content)))
        transport.stop = float(json.loads(content)["stop_loss_price"])
        return httpx.Response(202, json={"status": "accepted", "operation_id": "301",
                                        "client_request_id": headers["test-key"]})

    api = SimpleNamespace(account_id=ACCOUNT, base_url="https://example.invalid", next_request=0,
                          request_interval=0, client=SimpleNamespace(request=request), get=transport.api.get)
    client = ExnessDemoClient(api, manage_only=True)
    monkeypatch.setattr(client, "prepare", transport.prepare)
    monkeypatch.setattr(client, "snapshot", transport.snapshot)
    monkeypatch.setattr(client, "verify_account", lambda: None)
    monkeypatch.setattr("backend.app.exness_demo_client.signed_mutation_headers",
                        lambda api, method, path, body, key: {"test-key": key})
    quote_price = [100.0]

    def quote(_symbol):
        stamp = time.time()
        return {"bid": quote_price[0], "ask": quote_price[0] + 0.1,
                "time": stamp, "received_at": stamp}

    broker = ExnessDemoBroker(client, quote, transport.history)
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not sent and not state()[1].get("exness_stop_intents")
    quote_price[0] = 105 if side == "long" else 95
    runner.recover(ACCOUNT, broker, NOW + 2)
    assert len(sent) == 1 and sent[0][2] == {"stop_loss_price": "101.00" if side == "long" else "99.00"}
    assert state()[0] == (101 if side == "long" else 99)


@pytest.mark.parametrize("mode", ["unknown", "stale", "http_error"])
def test_pending_patch_is_never_resent_after_restart(mode):
    client, broker = setup_position()
    client.mode = mode
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert len(client.patches) == 1 and state()[0] == 90
    assert state()[1]["exness_stop_intents"]
    client.mode = "success"
    for now in (NOW + 2, NOW + 3):
        runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), now)
    assert len(client.patches) == 1 and state()[0] == 90


def test_pending_patch_confirms_after_restart_without_duplicate():
    client, broker = setup_position()
    client.mode = "stale"
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert state()[0] == 90 and len(client.patches) == 1
    client.stop = 101
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 2)
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 3)
    stop, plan, messages = state()
    assert stop == 101 and not plan.get("exness_stop_intents") and len(client.patches) == 1
    assert sum("DỜI SL" in message.message for message in messages) == 1


def test_restart_before_first_recover_finds_existing_manifest():
    client, _ = setup_position()
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 1)
    assert len(client.patches) == 1 and state()[0] == 101


def test_restart_after_tp1_persisted_before_patch(monkeypatch):
    client, broker = setup_position()
    real_apply = runner._apply_trailing_stop

    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(runner, "_apply_trailing_stop", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        runner.recover(ACCOUNT, broker, NOW + 1)
    assert state()[1]["tp1_done"] and not client.patches
    monkeypatch.setattr(runner, "_apply_trailing_stop", real_apply)
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 2)
    assert len(client.patches) == 1 and state()[0] == 101


def test_position_closing_does_not_patch(monkeypatch):
    client, broker = setup_position()
    with db.Session.begin() as session:
        session.get(RunnerPosition, "tp1-test").status = "closing"
    monkeypatch.setattr(runner, "close_position", lambda *args, **kwargs: {"status": "closing"})
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches and not state()[1].get("tp1_done")
