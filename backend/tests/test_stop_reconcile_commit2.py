import re

import pytest

from backend.app import runner
from backend.app.runner_stop import classify, classify_ack, stop_key
from backend.tests.test_sl_confirmation import _position, _state, _exness


def snapshot(stop=97):
    return {"positions": [{"position_id": "p1", "instrument": "XAUUSD", "direction": "buy"}],
            "orders": [{"position_id": "p1", "order_id": "ord-p1", "order_type": "sltp", "stop_loss_price": stop}]}


def item():
    return {"token": "secret", "order": "ord-p1", "target": 95, "key": "old-key", "claimed_at": 1000}


def test_stop_key_and_ack():
    key = stop_key("position", "p1", "95.00", 0)
    assert re.fullmatch(r"[0-9a-f]{32}", key)
    assert key == stop_key("position", "p1", "95.00", 0)
    for args in [("other", "p1", "95.00", 0), ("position", "p2", "95.00", 0),
                 ("position", "p1", "96.00", 0), ("position", "p1", "95.00", 1)]:
        assert key != stop_key(*args)
    response = {"status": "accepted", "operation_id": "123", "client_request_id": key}
    assert classify_ack(response, key) == "ok"
    assert classify_ack(response, stop_key("position", "p1", "95.00", 1)) == "key_mismatch"


def test_classification_age_snapshot_and_closure():
    args = dict(pid="p1", symbol="XAUUSD", side="long", seen={})
    assert classify(item(), snapshot(), 1901, now=1901, **args) == ("A", 97)
    assert classify(item(), snapshot(), 1899, now=1899, **args)[0] == "D"
    assert classify(item(), snapshot(90), 1901, now=1901, **args)[0] == "B"
    assert classify(item(), {}, 1901, now=1901, **args)[0] == "D"
    assert classify(item(), {"orders": [], "positions": []}, 1901, now=1901, closed=True, **args)[0] == "C"
    assert classify(item(), {"orders": [], "positions": []}, 1901, now=1901, closed=False, **args)[0] == "D"


def test_legacy_intent_without_operation_id_stays_held(monkeypatch):
    legacy = {**item(), "key": "position:p1:sl:95.00"}
    _position(plan={"pending_stop": 95, "exness_stop_intents": {"p1": legacy}})
    broker, transport = _exness({"p1": 90})
    monkeypatch.setattr("backend.app.runner_broker.time.time", lambda: 2000)
    broker.update_stop("sl-test", "XAUUSD", "long", 95)
    assert _state()[1]["exness_stop_intents"]["p1"] == legacy
    assert not transport.patches


def test_better_stop_settles_without_patch(monkeypatch):
    pos = _position(plan={"pending_stop": 95, "exness_stop_intents": {"p1": item()}})
    broker, transport = _exness({"p1": 97})
    monkeypatch.setattr("backend.app.runner_broker.time.time", lambda: 2000)
    assert runner._apply_trailing_stop(pos, 95, broker, now=2000)
    stop, plan, _ = _state()
    assert stop == 97 and plan["exness_stop_floors"]["p1"] == 97
    assert not plan["exness_stop_intents"] and transport.patches == []


@pytest.mark.parametrize("closed", [True, False])
def test_closed_requires_deal_proof(monkeypatch, closed):
    from backend.app.runner_stop import StopChanges
    _position(plan={"pending_stop": 95, "exness_stop_intents": {"p1": item()}})
    broker, transport = _exness({"p1": 97})
    monkeypatch.setattr("backend.app.runner_broker.time.time", lambda: 2000)
    transport.missing_positions.add("p1")
    broker.find_order = lambda key: {"broker_order_id": "p1"}
    monkeypatch.setattr(broker, "_is_leg_confirmed_closed", lambda *args, **kw: closed)
    broker.update_stop("sl-test", "XAUUSD", "long", 95)
    assert bool(_state()[1]["exness_stop_intents"]) is not closed
    assert not transport.patches


def test_split_leg_aggregate_uses_weakest_stop(monkeypatch):
    pos = _position(plan={"split_legs": True, "pending_stop": 95, "exness_stop_intents": {"p1": item()}})
    broker, transport = _exness({"p1": 97, "p2": 96}, tp1_pid="p2")
    monkeypatch.setattr("backend.app.runner_broker.time.time", lambda: 2000)
    assert runner._apply_trailing_stop(pos, 95, broker, now=2000)
    assert _state()[0] == 96
    assert _state()[1]["exness_stop_floors"]["p1"] == 97
    assert not transport.patches


def test_drop_preserves_prior_and_other_leg():
    from backend.app.runner_stop import StopChanges
    changes = StopChanges("sl-test", "acc-ex", "sl-test", "XAUUSD", "long")
    old = {"token": "one", "target": 95, "prior_pending": 93}
    plan = {"pending_stop": 95, "exness_stop_intents": {"p1": old, "p2": {"target": 94}}}
    assert changes._drop(plan, "p1", old)
    assert plan["pending_stop"] == 94


def test_claim_rejects_changed_release_or_submission_key():
    from backend.app.runner_stop import StopChanges
    _position(plan={"exness_stop_release_n": {"p1": 1}})
    changes = StopChanges("sl-test", "acc-ex", "sl-test", "XAUUSD", "long")
    key = stop_key("sl-test", "p1", "95.00", 0)
    claim, _, _ = changes.callbacks("p1", "ord-p1", 95, key, release_n=0)
    with pytest.raises(ValueError, match="Owner release changed"):
        claim({"key": key})
    claim, _, _ = changes.callbacks("p1", "ord-p1", 95, key, release_n=1)
    with pytest.raises(ValueError, match="Owner release changed"):
        claim({"key": "wrong"})
    assert not _state()[1].get("exness_stop_intents")


@pytest.mark.parametrize("case", ["missing", "wrong_pid", "looser", "intent", "wrong_key", "floor", "normal_equal"])
@pytest.mark.parametrize("side", ["long", "short"])
def test_catch_up_claim_fails_closed(case, side):
    from backend.app.runner_stop import StopChanges
    plan = {"exness_legs": {"main": {"pid": "p1", "stop_sync": case != "missing"}}}
    if case == "wrong_pid":
        plan["exness_legs"]["main"]["pid"] = "p2"
    if case == "intent":
        plan["exness_stop_intents"] = {"p1": item()}
    if case == "floor":
        plan["exness_stop_floors"] = {"p1": 100}
    _position(stop=100, plan=plan, side=side)
    changes = StopChanges("sl-test", "acc-ex", "sl-test", "XAUUSD", side)
    claim, _, _ = changes.callbacks("p1", "ord-p1", (99 if side == "long" else 101) if case == "looser" else 100,
                                    "key", catch_up=case != "normal_equal")
    with pytest.raises(ValueError):
        claim({"key": "wrong" if case == "wrong_key" else "key"})


@pytest.mark.parametrize("side", ["long", "short"])
def test_catch_up_claim_accepts_current_stop(side):
    from backend.app.runner_stop import StopChanges
    _position(stop=100, plan={"exness_legs": {"main": {"pid": "p1", "stop_sync": True}}}, side=side)
    changes = StopChanges("sl-test", "acc-ex", "sl-test", "XAUUSD", side)
    claim, _, _ = changes.callbacks("p1", "ord-p1", 100, "key", catch_up=True)
    claim({"key": "key"})
    assert _state()[1]["exness_stop_intents"]["p1"]["target"] == 100


def test_release_audit_and_new_key(monkeypatch, capsys):
    from scripts.reconcile_stop_intent import run
    _position(plan={"pending_stop": 95, "exness_stop_intents": {"p1": item()}})
    broker, transport = _exness({"p1": 90})
    monkeypatch.setattr("scripts.reconcile_stop_intent.time.time", lambda: 2000)
    assert run("acc-ex", "sl-test", "p1", client=transport)
    token = capsys.readouterr().out.split("confirm=")[1].split()[0]
    assert run("acc-ex", "sl-test", "p1", client=transport, apply=True, confirm=token)
    assert not transport.patches
    plan = _state()[1]
    assert plan["exness_stop_release_n"]["p1"] == 1
    assert "secret" not in str(plan["exness_stop_released"])
    original = transport.mutate
    def mutate(method, key, **kwargs):
        claim = kwargs["on_submit"]
        kwargs["on_submit"] = lambda _: claim({"key": key})
        return original(method, key, **kwargs)
    monkeypatch.setattr(transport, "mutate", mutate)
    broker.update_stop("sl-test", "XAUUSD", "long", 95)
    request_key = transport.patches[0][1]
    assert re.fullmatch(r"[0-9a-f]{32}", request_key)
    assert request_key == stop_key("sl-test", "p1", "95.00", 1)
    assert request_key != stop_key("sl-test", "p1", "95.00", 0)


def test_release_aborts_when_snapshot_changes(monkeypatch, capsys):
    from scripts.reconcile_stop_intent import run
    from backend.app.db import Session, RunnerPosition
    _position(plan={"pending_stop": 95, "exness_stop_intents": {"p1": item()}})
    class Client:
        def __init__(self):
            self.stop = 90
        def snapshot(self):
            return snapshot(self.stop)
        def mutate(self, *args, **kwargs):
            raise AssertionError("must not mutate")
    client = Client()
    monkeypatch.setattr("scripts.reconcile_stop_intent.time.time", lambda: 2000)
    assert run("acc-ex", "sl-test", "p1", client=client)
    token = capsys.readouterr().out.split("confirm=")[1].split()[0]
    client.stop = 91
    with pytest.raises(ValueError):
        run("acc-ex", "sl-test", "p1", client=client, apply=True, confirm=token)
    with Session() as session:
        assert session.get(RunnerPosition, "sl-test").execution_plan["exness_stop_intents"]


def test_young_intent_stays_blocked(monkeypatch):
    pos = _position(plan={"pending_stop": 95, "exness_stop_intents": {"p1": item()}})
    broker, transport = _exness({"p1": 97})
    monkeypatch.setattr("backend.app.runner_broker.time.time", lambda: 1899)
    assert not runner._apply_trailing_stop(pos, 95, broker, now=1899)
    assert _state()[1]["exness_stop_intents"] and not transport.patches
