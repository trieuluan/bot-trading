import json
import socket
import time
from copy import deepcopy
from datetime import datetime, timezone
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


@pytest.mark.parametrize("side,name,stop_r,expected", [
    ("long", "tp1", 0.1, 101), ("short", "tp1", 0.1, 99),
    ("long", "tp2", 0.5, 105), ("short", "tp2", 0.5, 95),
])
def test_dynamic_tp_recovery_uses_its_own_stop(side, name, stop_r, expected):
    client, broker = setup_position(side)
    client.market = 120 if side == "long" else 80
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        if name != "tp1":
            plan["exness_legs"][name] = plan["exness_legs"].pop("tp1")
        plan["take_profits"] = [{"name": name, "stop_r": stop_r}, {"name": "main", "stop_r": None}]
        row.execution_plan = plan
    runner.recover(ACCOUNT, broker, NOW + 1)
    stop, plan, _ = state()
    assert plan[f"{name}_done"] and stop == expected
    assert len(client.patches) == 1


class LateClient(Client):
    def __init__(self, side, *, tp2_open=True, main_stop=None):
        initial = 90 if side == "long" else 110
        super().__init__(side, initial, "110" if side == "long" else "90")
        self.main_open = False
        self.tp2_open = tp2_open
        self.stops = {"101": initial if main_stop is None else main_stop,
                      "103": 101 if side == "long" else 99}
        self.pending = {}
        self.confirmed = False
        self.api.get = lambda path: {"operation_id": path.split("/")[-1],
                                     "status": "confirmed" if self.confirmed else "pending"}

    def snapshot(self):
        positions, orders = [], []
        for pid, opened in (("101", self.main_open), ("103", self.tp2_open)):
            if not opened:
                continue
            positions.append({"position_id": pid, "instrument": "XAUUSD", "volume": "0.01",
                              "direction": "buy" if self.side == "long" else "sell",
                              "create_time": datetime.fromtimestamp(NOW, timezone.utc).isoformat()})
            target = ("120.00" if self.side == "long" else "80.00") if pid == "101" else ("115.00" if self.side == "long" else "85.00")
            orders.append({"position_id": pid, "order_id": "2" + pid, "order_type": "sltp",
                           "stop_loss_price": f"{self.stops[pid]:.2f}", "take_profit_price": target})
        return {"positions": positions, "orders": orders}

    def mutate(self, method, key, **kwargs):
        assert method == "PATCH"
        kwargs["on_submit"]({"key": key})
        pid = kwargs["order_id"][1:]
        target = float(kwargs["body"]["stop_loss_price"])
        self.patches.append((pid, target))
        self.pending[pid] = target
        return {"status": "accepted", "operation_id": "3" + pid, "client_request_id": key}

    def confirm(self):
        self.stops.update(self.pending)
        self.pending.clear()
        self.confirmed = True

    def history(self, api, kind, start, end):
        if kind != "deals":
            return
        for pid, closed, price in (("102", True, 110 if self.side == "long" else 90),
                                   ("103", not self.tp2_open, 115 if self.side == "long" else 85)):
            common = {"position_id": pid, "instrument": "XAUUSD", "volume": "0.01"}
            yield {"deal": {**common, "deal_id": pid + "1", "type": "open",
                            "direction": "buy" if self.side == "long" else "sell"}}
            if closed:
                yield {"deal": {**common, "deal_id": pid + "2", "type": "close",
                                "price": str(price), "profit": 10, "commission": 0, "swap": 0}}


def late_position(side, *, tp2_open=True, main_stop=None, tp1_done=True):
    confirmed_stop = 101 if side == "long" else 99
    initial = 90 if side == "long" else 110
    setup_position(side, stop=confirmed_stop if tp1_done else initial)
    client = LateClient(side, tp2_open=tp2_open, main_stop=main_stop)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        plan["tp1_done"] = tp1_done
        plan["exness_legs"]["main"].update(pid=None, state="submitting", before_ids=["102", "103"], stop=initial)
        plan["exness_legs"]["tp2"] = {"pid": "103" if tp2_open else None, "state": "accepted" if tp2_open else "unsent", "at": NOW,
                                      "stop": initial, "request": {"volume": "0.01", "stop_loss_price": f"{initial:.2f}",
                                      "take_profit_price": "115.00" if side == "long" else "85.00"}}
        plan["take_profits"] = [{"name": "tp1", "stop_r": 0.1}, {"name": "tp2", "stop_r": 0.5},
                                {"name": "main", "stop_r": None}]
        row.broker_order_id = "103" if tp2_open else "102"
        row.execution_plan = plan
    return client, ExnessDemoBroker(client, None, client.history)


class ThreeLegClient(LateClient):
    def __init__(self, side):
        super().__init__(side)
        self.main_open = True
        self.tp1_open = True
        self.stops.update({"101": 90 if side == "long" else 110,
                           "102": 90 if side == "long" else 110,
                           "103": 90 if side == "long" else 110})
        self.confirmed = True
        self.exit_prices = {}

    def snapshot(self):
        result = super().snapshot()
        if self.tp1_open:
            result["positions"].append({"position_id": "102", "instrument": "XAUUSD", "volume": "0.01",
                                        "direction": "buy" if self.side == "long" else "sell"})
            result["orders"].append({"position_id": "102", "order_id": "2102", "order_type": "sltp",
                                     "stop_loss_price": str(self.stops["102"])})
        return result

    def mutate(self, method, key, **kwargs):
        result = super().mutate(method, key, **kwargs)
        self.stops.update(self.pending)
        self.pending.clear()
        return result

    def history(self, api, kind, start, end):
        if kind != "deals":
            return
        for pid, opened, target in (("102", self.tp1_open, 110 if self.side == "long" else 90),
                                    ("103", self.tp2_open, 115 if self.side == "long" else 85)):
            common = {"position_id": pid, "instrument": "XAUUSD", "volume": "0.01"}
            yield {"deal": {**common, "deal_id": pid + "1", "type": "open",
                            "direction": "buy" if self.side == "long" else "sell"}}
            if not opened:
                yield {"deal": {**common, "deal_id": pid + "2", "type": "close",
                                "price": str(self.exit_prices.get(pid, target)), "profit": 10,
                                "commission": 0, "swap": 0}}


def three_leg_position(side, *, skipped=False, requested=False):
    setup_position(side)
    client = ThreeLegClient(side)
    initial = 90 if side == "long" else 110
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        plan["take_profits"] = [{"name": "tp1", "stop_r": 0.1}, {"name": "tp2", "stop_r": 0.5},
                                {"name": "main", "stop_r": None}]
        plan["exness_legs"]["tp2"] = {"pid": "103", "state": "accepted", "at": NOW,
                                      "request": {"volume": "0.01", "stop_loss_price": str(initial),
                                                  "take_profit_price": "115" if side == "long" else "85"}}
        if skipped:
            plan["exness_legs"].pop("tp1")
            plan["tp1_skipped"] = True
            client.tp1_open = False
        if requested:
            plan["close_requested_ids"] = ["102"]
        row.execution_plan = plan
    return client, ExnessDemoBroker(client, None, client.history)


@pytest.mark.parametrize("side", ["long", "short"])
def test_three_leg_simultaneous_targets_tighten_once(side):
    client, broker = three_leg_position(side)
    runner.recover(ACCOUNT, broker, NOW + 1)
    client.tp1_open = client.tp2_open = False
    runner.recover(ACCOUNT, broker, NOW + 2)
    stop, plan, _ = state()
    assert plan["tp1_done"] and plan["tp2_done"]
    assert stop == (105 if side == "long" else 95)
    assert client.patches == [("101", stop)]


@pytest.mark.parametrize("side", ["long", "short"])
def test_three_leg_tp2_before_tp1_never_loosens(side):
    client, broker = three_leg_position(side)
    client.tp2_open = False
    runner.recover(ACCOUNT, broker, NOW + 1)
    before = list(client.patches)
    assert state()[1]["tp2_done"]
    client.tp1_open = False
    runner.recover(ACCOUNT, broker, NOW + 2)
    stop, plan, _ = state()
    assert plan["tp1_done"] and stop == (105 if side == "long" else 95)
    assert client.patches == before


@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("reason", ["stop", "requested"])
def test_three_leg_non_target_close_does_not_move_stop(side, reason):
    client, broker = three_leg_position(side, requested=reason == "requested")
    client.tp1_open = False
    if reason == "stop":
        client.exit_prices["102"] = 90 if side == "long" else 110
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not state()[1].get("tp1_done") and not client.patches


@pytest.mark.parametrize("side", ["long", "short"])
def test_three_leg_skipped_tp1_uses_tp2_stop(side):
    client, broker = three_leg_position(side, skipped=True)
    client.tp2_open = False
    runner.recover(ACCOUNT, broker, NOW + 1)
    stop, plan, _ = state()
    assert plan["tp2_done"] and stop == (105 if side == "long" else 95)
    assert client.patches == [("101", stop)]


@pytest.mark.parametrize("side", ["long", "short"])
def test_late_stop_sync_waits_across_restart_and_allows_next_tp(side):
    client, broker = late_position(side)
    client.main_open = True
    runner.recover(ACCOUNT, broker, NOW + 1)
    stop, plan, _ = state()
    assert len(client.patches) == 1 and client.patches[0][0] == "101"
    assert plan["exness_legs"]["main"]["stop_sync"]
    with db.engine.connect() as conn:
        row = dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "tp1-test")).mappings().one())
    assert row["status"] == "open" and not runner._is_be_locked(row)
    for offset in (2, 3):
        runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + offset)
    assert len(client.patches) == 1
    client.confirm()
    runner.recover(ACCOUNT, broker, NOW + 4)
    stop, plan, _ = state()
    assert "stop_sync" not in plan["exness_legs"]["main"] and "pending_stop" not in plan
    with db.engine.connect() as conn:
        row = dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "tp1-test")).mappings().one())
    assert runner._is_be_locked(row)
    client.tp2_open = False
    calls = []
    update_stop = broker.update_stop
    def counted_update(*args):
        calls.append(args)
        return update_stop(*args)
    broker.update_stop = counted_update
    runner.recover(ACCOUNT, broker, NOW + 5)
    assert len(calls) == 1
    assert client.patches[-1] == ("101", 105 if side == "long" else 95)


@pytest.mark.parametrize("side", ["long", "short"])
def test_restored_not_opened_leg_catches_up_stop_once(side):
    client, broker = late_position(side)
    for offset in (900, 1200, 1500):
        runner.recover(ACCOUNT, broker, NOW + offset)
    with db.Session() as session:
        row = session.get(RunnerPosition, "tp1-test")
        assert row.execution_plan["exness_legs"]["main"]["state"] == "not_opened"
        amounts = (row.size, row.risk, row.notional)
    client.main_open = True
    snapshot = client.snapshot
    def late_snapshot():
        data = snapshot()
        for row in data["positions"]:
            if row["position_id"] == "101":
                row["create_time"] = datetime.fromtimestamp(NOW + 181, timezone.utc).isoformat()
                row["comment"] = "tp1-key"
        return data
    client.snapshot = late_snapshot
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, client.history), NOW + 1600)
    with db.Session() as session:
        row = session.get(RunnerPosition, "tp1-test")
        assert row.execution_plan["exness_legs"]["main"]["stop_sync"]
        assert row.size > amounts[0] and row.risk > amounts[1] and row.notional > amounts[2]
    runner.recover(ACCOUNT, broker, NOW + 1601)
    runner.recover(ACCOUNT, broker, NOW + 1602)
    assert client.patches == [("101", 101 if side == "long" else 99)]
    client.confirm()
    runner.recover(ACCOUNT, broker, NOW + 1603)
    assert state()[2] and len(client.patches) == 1


@pytest.mark.parametrize("side", ["long", "short"])
def test_next_tp_during_catch_up_waits_for_first_confirmation(side):
    client, broker = late_position(side)
    client.main_open = True
    runner.recover(ACCOUNT, broker, NOW + 1)
    client.tp2_open = False
    runner.recover(ACCOUNT, broker, NOW + 2)
    assert state()[1]["tp2_done"] and len(client.patches) == 1
    client.confirm()
    runner.recover(ACCOUNT, broker, NOW + 3)
    assert len(client.patches) == 1 and state()[1]["exness_legs"]["main"]["stop_sync"]
    runner.recover(ACCOUNT, broker, NOW + 4)
    assert client.patches[-1] == ("101", 105 if side == "long" else 95)


@pytest.mark.parametrize("side", ["long", "short"])
def test_late_main_after_all_known_legs_close(side):
    client, broker = late_position(side, tp2_open=False, tp1_done=False)
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert state()[1]["tp1_be_stop"] == (101 if side == "long" else 99)
    assert not client.patches
    client.main_open = True
    runner.recover(ACCOUNT, broker, NOW + 2)
    assert client.patches == [("101", 101 if side == "long" else 99)]
    client.confirm()
    runner.recover(ACCOUNT, broker, NOW + 3)
    stop, plan, _ = state()
    assert stop == (101 if side == "long" else 99), plan
    assert not plan["exness_legs"]["main"].get("stop_sync")


@pytest.mark.parametrize("side,stop", [("long", 101), ("long", 102), ("short", 99), ("short", 98)])
def test_late_main_already_tight_needs_no_patch(side, stop):
    client, broker = late_position(side, main_stop=stop)
    client.main_open = True
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches
    assert state()[1]["exness_legs"]["main"]["pid"] == "101"
    assert not state()[1]["exness_legs"]["main"].get("stop_sync")


@pytest.mark.parametrize("missing_stop", [False, True])
def test_late_main_original_stop_remains_protected(monkeypatch, missing_stop):
    client, broker = late_position("long")
    client.main_open = True
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].update(pid="101", stop_sync=True)
        row.execution_plan = plan
    snapshot = client.snapshot
    if missing_stop:
        def without_stop():
            result = snapshot()
            next(order for order in result["orders"] if order["position_id"] == "101").pop("stop_loss_price")
            return result
        client.snapshot = without_stop
    closed = []
    monkeypatch.setattr(runner, "close_position", lambda *args: closed.append(args))
    runner.recover(ACCOUNT, broker, NOW + 100)
    assert bool(closed) is missing_stop
    with db.engine.connect() as conn:
        row = dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "tp1-test")).mappings().one())
    assert row["stop_on_broker"] is not missing_stop
    if not missing_stop:
        assert runner.on_quote(account=ACCOUNT, symbol="XAUUSD", bid=100, ask=100,
                               quote_at=NOW + 100, broker=broker, now=NOW + 100) == []


@pytest.mark.parametrize("side", ["long", "short"])
def test_late_main_uses_initial_stop_when_leg_stop_missing(side, monkeypatch):
    client, broker = late_position(side)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].pop("stop")
        row.execution_plan = plan
    client.main_open = True
    closed = []
    monkeypatch.setattr(runner, "close_position", lambda *args: closed.append(args))
    runner.recover(ACCOUNT, broker, NOW + 100)
    assert not closed and state()[1]["exness_legs"]["main"]["stop_sync"]
    with db.engine.connect() as conn:
        row = dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "tp1-test")).mappings().one())
    assert row["stop_on_broker"]


def test_equal_pending_stop_is_reconciled_without_sync():
    client, broker = setup_position(stop=101, plan_changes={"tp1_done": True, "pending_stop": 101,
                                                            "exness_stop_intents": {}})
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not client.patches and "pending_stop" not in state()[1]


@pytest.mark.parametrize("tp2_open", [True, False])
def test_closed_late_leg_clears_sync(tp2_open):
    client, broker = late_position("long", tp2_open=tp2_open)
    original_history = client.history
    def history(api, kind, start, end):
        yield from original_history(api, kind, start, end)
        if kind == "deals":
            common = {"position_id": "101", "instrument": "XAUUSD", "volume": "0.01"}
            yield {"deal": {**common, "deal_id": "1011", "type": "open", "direction": "buy"}}
            yield {"deal": {**common, "deal_id": "1012", "type": "close", "price": "90", "profit": -10,
                            "commission": 0, "swap": 0}}
    broker.history = history
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].update(pid="101", stop_sync=True)
        row.execution_plan = plan
    runner.recover(ACCOUNT, broker, NOW + 1)
    assert not state()[1]["exness_legs"]["main"].get("stop_sync")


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


def test_failed_restore_does_not_block_tp1_stop():
    client, broker = three_leg_position("long")
    client.tp1_open = False
    original_snapshot = client.snapshot
    def snapshot():
        result = original_snapshot()
        next(row for row in result["positions"] if row["position_id"] == "101")["comment"] = "tp1-key"
        return result
    client.snapshot = snapshot
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].update(state="not_opened", pid=None, before_ids=[], not_opened_at=NOW)
        row.execution_plan = plan
    runner.recover(ACCOUNT, broker, NOW + 200)
    assert client.patches
    assert state()[1]["tp1_done"] is True


def test_history_read_error_does_not_block_tp1_stop():
    client, _ = three_leg_position("long")
    client.main_open = client.tp1_open = False
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "tp1-test")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].update(state="not_opened", pid=None, before_ids=[], not_opened_at=NOW)
        row.execution_plan = plan
    def history(api, kind, start, end):
        if start == NOW - 300:
            raise OSError("history unavailable")
        return client.history(api, kind, start, end)
    runner.recover(ACCOUNT, ExnessDemoBroker(client, None, history), NOW + 200)
    assert client.patches and state()[1]["tp1_done"] is True
    assert state()[1]["exness_legs"]["main"]["last_history_at"] == NOW + 200
