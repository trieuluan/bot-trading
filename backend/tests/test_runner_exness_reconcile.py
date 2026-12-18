from datetime import datetime, timezone
from copy import deepcopy
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.app import db, runner
from backend.app.db import PaperNotification, RunnerPosition
from backend.app.runner_broker import ExnessDemoBroker

AT = 1800000000
ACCOUNT = "12345"


def position(pid="101", delta=10, volume="0.01", **changes):
    return {"position_id": pid, "instrument": "XAUUSD", "direction": "sell", "volume": volume,
            "create_time": datetime.fromtimestamp(AT + delta, timezone.utc).isoformat(), **changes}


def protection(pid="101", stop="3753.238", target="3575.402"):
    return {"position_id": pid, "order_id": "7", "order_type": "sltp",
            "stop_loss_price": stop, "take_profit_price": target}


class Client:
    def __init__(self):
        self.api = SimpleNamespace(account_id=ACCOUNT, condition=lambda symbol: self.prepare(symbol))
        self.positions = []
        self.orders = []
        self.response = {}
        self.calls = 0
        self.error = False

    def prepare(self, symbol, require_flat=False):
        return {"volume_step": "0.01", "volume_min": "0.01", "volume_max": "50",
                "contract_size": "100", "point_digits": 3}

    def snapshot(self):
        if self.error:
            raise RuntimeError("snapshot failed")
        return {"positions": list(self.positions), "orders": list(self.orders)}

    def mutate(self, method, key, body, **kwargs):
        kwargs["on_submit"]({"submitted_at": AT})
        self.calls += 1
        return self.response


def make_row(*, legacy=False, response=None):
    leg = {"state": "accepted", "at": AT, "stop": 3753.238}
    if not legacy:
        leg.update(before_ids=[], request={"volume": "0.01", "stop_loss_price": "3753.238",
                                           "take_profit_price": "3575.402"}, response_pid=response)
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="pending", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                                   strategy="test", side="short", status="pending", size=1,
                                   entry=3700, stop=3753.238, target=3575.402, risk=53.238,
                                   notional=3700, order_id="key", execution_plan={"tp2": 3575.402,
                                   "exness_legs": {"main": leg}}))


def state():
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        return row.status, row.broker_order_id, row.execution_plan


def notifications():
    with db.Session() as session:
        return [item.id for item in session.scalars(select(PaperNotification)).all()]


def broker_for(client, history=None):
    return ExnessDemoBroker(client, None, history or (lambda *_: iter(())))


def test_close_records_deal_time_and_incomplete_costs():
    make_row()
    with db.Session.begin() as session:
        session.get(RunnerPosition, "pending").status = "closing"
    with db.Session() as session:
        pos = session.execute(select(runner.POS).where(runner.POS.c.id == "pending")).mappings().one()
    stamp = "2027-01-15T08:00:05.497Z"
    runner._finalize(pos, 70.4, "exness_demo", AT + 10, "broker_exit",
                     broker_closed_at=AT + 5, deal_time=stamp, missing_close_costs=["commission", "swap"])
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.closed_at == AT + 5
        assert row.net_pnl == 70.4
        assert row.execution_plan["deal_time"] == stamp
        assert row.execution_plan["close_reconciled_at"] == AT + 10
        assert row.execution_plan["net_pnl_incomplete"] is True


def test_unknown_close_alert_once_and_resolved_without_resend():
    make_row()
    with db.Session.begin() as session:
        session.get(RunnerPosition, "pending").status = "open"

    class Broker:
        leg_reconciliation = True
        calls = 0
        closed = False

        def close(self, key, symbol, side, size, *, intent, not_sent, outcome):
            if self.closed:
                return {"closed": True, "broker_closed_at": AT + 2000, "missing_close_costs": ["swap"]}
            try:
                intent("101", AT)
            except RuntimeError:
                return {"closed": False}
            self.calls += 1
            outcome("101", "unknown")
            return {"closed": False}

    broker = Broker()
    runner.close_position("pending", "channel_exit", broker, AT)
    runner.recover(ACCOUNT, broker, AT + 899)
    assert "runner:close-unknown:pending" not in notifications()
    runner.recover(ACCOUNT, broker, AT + 900)
    runner.recover(ACCOUNT, broker, AT + 1800)
    assert notifications().count("runner:close-unknown:pending") == 1
    assert broker.calls == 1
    broker.closed = True
    runner.recover(ACCOUNT, broker, AT + 2001)
    assert notifications().count("runner:close-resolved:pending") == 1
    assert state()[2]["inferred_close_reason"] == "runner_channel_exit"


def test_late_fee_evidence_flags_without_changing_pnl():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status, row.net_pnl = "closed", 70.4
        row.execution_plan = {**row.execution_plan, "net_pnl_incomplete": True, "missing_close_costs": ["swap"]}
    broker = SimpleNamespace(find_order=lambda key: {"closed": True, "missing_close_costs": [], "net_pnl": 69.0})
    runner.recover(ACCOUNT, broker, AT + 2000)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.net_pnl == 70.4
        assert row.execution_plan["fee_data_available"] is True
        assert row.execution_plan["net_pnl_requires_reconciliation"] is True


def test_broker_deal_missing_costs_and_stop_match():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "open"
        row.broker_order_id = "101"
        row.execution_plan = {"exness_legs": {"main": {"pid": "101", "state": "accepted", "stop": 3753.238}}}
    opened = {**position(), "type": "open", "deal_id": "1", "account_id": ACCOUNT, "commission": "-0.55"}
    closed = {**position(), "type": "close", "deal_id": "2", "account_id": ACCOUNT,
              "profit": "70.95", "price": "3753.238", "event_time": "2027-01-15T08:00:05.497Z"}
    def history(api, kind, start, end):
        return iter([{"deal": opened}, {"deal": closed}]) if kind == "deals" else iter(())
    found = broker_for(Client(), history).find_order("key")
    assert found["missing_close_costs"] == ["commission", "swap"]
    assert found["net_pnl"] == pytest.approx(70.4)
    assert found["deal_time"] == closed["event_time"]
    assert found["inferred_close_reason"] == "broker_stop_match"


@pytest.mark.parametrize("response", [None, "101"])
def test_one_new_position_adopted_once_after_restart(response):
    make_row(response=response)
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 20)
    runner.recover(ACCOUNT, broker_for(client), AT + 30)
    status, pid, plan = state()
    assert (status, pid, plan["exness_legs"]["main"]["pid"]) == ("open", "101", "101")
    assert notifications().count("runner:pending:open") == 1
    assert client.calls == 0


@pytest.mark.parametrize("scenario", ["none", "two", "claimed", "volume", "time_early", "time_late", "sl", "tp", "response", "error"])
def test_ambiguous_or_incomplete_evidence_stays_pending(scenario):
    make_row(response="102" if scenario == "response" else None)
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    if scenario == "none":
        client.positions = []
    if scenario == "two":
        client.positions.append(position("102"))
        client.orders.append(protection("102"))
    if scenario == "claimed":
        with db.Session.begin() as session:
            session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="other",
                                       side="short", status="closed", size=1, entry=3700, stop=3753,
                                       risk=53, notional=3700, order_id="other", broker_order_id="101"))
    if scenario == "volume":
        client.positions[0]["volume"] = "0.02"
    if scenario == "time_early":
        client.positions = [position(delta=-6)]
    if scenario == "time_late":
        client.positions = [position(delta=181)]
    if scenario == "sl":
        client.orders = [protection(stop="3753.239")]
    if scenario == "tp":
        client.orders = [protection(target="3575.401")]
    client.error = scenario == "error"
    runner.recover(ACCOUNT, broker_for(client), AT + 400)
    runner.recover(ACCOUNT, broker_for(client), AT + 500)
    assert state()[0] == "pending"
    assert "runner:pending:open" not in notifications()
    assert notifications().count("runner:pending-alert:pending") == 1
    assert client.calls == 0


@pytest.mark.parametrize("delta", [-5, 180])
def test_inclusive_time_boundaries(delta):
    make_row()
    client = Client()
    client.positions, client.orders = [position(delta=delta)], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 200)
    assert state()[0] == "open"


def test_old_pending_exposes_candidates_but_requires_fresh_owner_approval(caplog):
    make_row(legacy=True)
    client = Client()
    client.positions, client.orders = [position(delta=62)], [protection()]
    broker = broker_for(client)
    runner.recover(ACCOUNT, broker, AT + 400)
    assert state()[0] == "pending"
    assert "exness_legacy_candidates" in caplog.text and "101" in caplog.text
    client.orders = [protection(stop="3753.239")]
    with pytest.raises(ValueError):
        runner.approve_legacy_position("pending", "101", broker, AT + 401)
    client.orders = [protection()]
    client.positions.append(position("102", delta=62))
    client.orders.append(protection("102"))
    with pytest.raises(ValueError):
        runner.approve_legacy_position("pending", "101", broker, AT + 402)
    client.positions.pop()
    client.orders.pop()
    assert runner.approve_legacy_position("pending", "101", broker, AT + 403)["status"] == "opened"
    assert state()[1] == "101"
    assert notifications().count("runner:pending:open") == 1


@pytest.mark.parametrize("target,expected", [("3575.402", ["28952267"]), ("3575.403", [])])
def test_legacy_candidate_quantizes_execution_plan_prices(target, expected):
    make_row(legacy=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.size = 1.0121418403187474
        row.stop = 3753.238142857143
        plan = deepcopy(row.execution_plan)
        plan.update(initial_stop=3753.238142857143, tp2=3575.402085714286)
        plan["exness_legs"]["main"].update(at=1797556502, stop=3753.238142857143)
        row.execution_plan = plan
    client = Client()
    client.positions = [position("28952267")]
    client.positions[0]["create_time"] = "2026-12-18T01:16:04.829Z"
    client.orders = [protection("28952267", target=target)]
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        found = broker_for(client).candidates(row, "main", row.execution_plan["exness_legs"]["main"],
                                               client.snapshot(), legacy=True)
    assert [candidate["pid"] for candidate in found] == expected


@pytest.mark.parametrize("approve", [False, True])
def test_approval_cli_uses_access_point_before_read_or_approval(monkeypatch, approve):
    import sys
    from backend.app import runner_approval

    make_row(legacy=True)
    client = Client()
    calls = []
    client.api.use_access_point = lambda: calls.append("access_point")
    client.snapshot = lambda: calls.append("snapshot") or {"positions": [], "orders": []}
    monkeypatch.setattr(runner_approval.ExnessReadOnly, "from_env", lambda: client.api)
    monkeypatch.setattr(runner_approval, "ExnessDemoClient", lambda api, manage_only: client)
    monkeypatch.setattr(runner_approval.runner, "approve_legacy_position",
                        lambda *args: calls.append("approve") or {})
    args = ["runner_approval", "pending", "--account", ACCOUNT]
    if approve:
        args += ["--approve", "28952267"]
    monkeypatch.setattr(sys, "argv", args)
    runner_approval.main()
    assert calls == ["access_point", "approve" if approve else "snapshot"]
    assert client.calls == 0


def test_unmatched_position_alert_dedupes_without_claiming_bot_origin():
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 10)
    runner.recover(ACCOUNT, broker_for(client), AT + 20)
    with db.Session() as session:
        alerts = session.scalars(select(PaperNotification)).all()
        assert len(alerts) == 1
        assert "chưa xác định nguồn" in alerts[0].message
        assert "MỞ LỆNH" not in alerts[0].message


def test_pre_post_snapshot_and_unknown_response_no_resubmit():
    client = Client()
    client.positions = [position("100", delta=-100)]
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="pending", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                    side="short", status="pending", size=1, entry=3700, stop=3753.238, target=3575.402,
                    risk=53.238, notional=3700, order_id="key", execution_plan={}))
    event = {"id": None, "position_id": "pending", "candle_close": AT - 10, "timeframe": 14400}
    broker = broker_for(client)
    assert runner._submit(event, broker, AT)["status"] == "retry"
    assert client.calls == 1
    assert state()[2]["exness_legs"]["main"]["before_ids"] == ["100"]
    client.positions.append(position())
    client.orders.append(protection())
    assert runner._submit(event, broker_for(client), AT + 20)["status"] == "opened"
    assert client.calls == 1


def test_snapshot_error_before_post_never_sends():
    client = Client()
    client.error = True
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="pending", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                    side="short", status="pending", size=1, entry=3700, stop=3753.238, target=3575.402,
                    risk=53.238, notional=3700, order_id="key", execution_plan={}))
    event = {"id": None, "position_id": "pending", "candle_close": AT - 10, "timeframe": 14400}
    assert runner._submit(event, broker_for(client), AT)["status"] == "retry"
    assert client.calls == 0
    assert state()[0] == "pending"


def test_preexisting_pid_not_candidate():
    make_row()
    with db.Session.begin() as session:
        pos = session.get(RunnerPosition, "pending")
        plan = deepcopy(pos.execution_plan)
        plan["exness_legs"]["main"]["before_ids"] = ["101"]
        pos.execution_plan = plan
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 20)
    assert state()[0] == "pending"


@pytest.mark.parametrize("response", [None, "101"])
def test_closed_response_pid_requires_complete_deals_and_never_emits_open(response):
    make_row(response=response)
    client = Client()
    opened = {**position(), "type": "open", "deal_id": "1", "event_time": position()["create_time"],
              "account_id": ACCOUNT}
    closed = {**position(), "type": "close", "deal_id": "2", "event_time": position(delta=20)["create_time"],
              "account_id": ACCOUNT, "profit": "2", "commission": "0", "swap": "0"}
    def history(api, kind, start, end):
        if kind == "deals":
            return iter([{"deal": opened, "event_time": opened["event_time"]},
                         {"deal": closed, "event_time": closed["event_time"]}])
        return iter([{"order": protection()}])
    broker = broker_for(client, history)
    runner.recover(ACCOUNT, broker, AT + 30)
    runner.recover(ACCOUNT, broker_for(client, history), AT + 40)
    assert state()[0] == "closed"
    assert "runner:pending:open" not in notifications()
    assert notifications().count("runner:pending:close") == 1


def test_legacy_approval_refuses_closed_or_claimed_candidate():
    make_row(legacy=True)
    client = Client()
    broker = broker_for(client)
    with pytest.raises(ValueError):
        runner.approve_legacy_position("pending", "101", broker, AT + 400)
    client.positions, client.orders = [position(delta=62)], [protection()]
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="other",
                                   side="short", status="closed", size=1, entry=3700, stop=3753,
                                   risk=53, notional=3700, order_id="other", execution_plan={"exness_legs": {"main": {"pid": "101"}}}))
    with pytest.raises(ValueError):
        runner.approve_legacy_position("pending", "101", broker, AT + 400)
    assert state()[0] == "pending"


def test_incomplete_second_candidate_prevents_adoption():
    make_row()
    client = Client()
    client.positions, client.orders = [position(), position("102")], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 20)
    assert state()[0] == "pending"


def test_unconfirmed_response_pid_claimed_by_other_row_prevents_adoption():
    make_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="other",
                                   side="short", status="pending", size=1, entry=3700, stop=3753,
                                   risk=53, notional=3700, order_id="other", execution_plan={"exness_legs":
                                   {"main": {"state": "accepted", "at": AT, "response_pid": "101"}}}))
    runner.recover(ACCOUNT, broker_for(client), AT + 20)
    assert state()[0] == "pending"


def test_closed_without_complete_deals_never_emits_open_or_close():
    make_row(response="101")
    client = Client()
    opened = {**position(), "type": "open", "deal_id": "1", "event_time": position()["create_time"]}
    def history(api, kind, start, end):
        return iter([{"deal": opened, "event_time": opened["event_time"]}]) if kind == "deals" else iter([{"order": protection()}])
    runner.recover(ACCOUNT, broker_for(client, history), AT + 30)
    assert state()[0] == "pending"
    assert "runner:pending:open" not in notifications()
    assert "runner:pending:close" not in notifications()


@pytest.mark.parametrize("field,value", [("current_stop", 3753.239), ("tp2", 3575.401)])
def test_execution_plan_changed_blocks_adoption(field, value):
    make_row()
    with db.Session.begin() as session:
        pos = session.get(RunnerPosition, "pending")
        pos.execution_plan = {**pos.execution_plan, field: value}
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 20)
    assert state()[0] == "pending"


def test_post_timeout_then_restart_reconciles_without_second_post():
    client = Client()
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="pending", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                    side="short", status="pending", size=1, entry=3700, stop=3753.238, target=3575.402,
                    risk=53.238, notional=3700, order_id="key", execution_plan={}))
    def lost_response(method, key, body, **kwargs):
        kwargs["on_submit"]({"submitted_at": AT})
        client.calls += 1
        client.positions, client.orders = [position()], [protection()]
        raise TimeoutError("unknown")
    client.mutate = lost_response
    event = {"id": None, "position_id": "pending", "candle_close": AT - 10, "timeframe": 14400}
    assert runner._submit(event, broker_for(client), AT)["status"] == "retry"
    assert state()[0] == "pending"
    assert runner._submit(event, broker_for(client), AT + 20)["status"] == "opened"
    assert client.calls == 1
    assert notifications().count("runner:pending:open") == 1


def test_claim_race_is_rechecked_under_account_lock():
    make_row()
    client = Client()
    client.positions, client.orders = [position(volume="0.01000")], [protection()]
    broker = broker_for(client)
    found = broker.find_order("key")
    assert found["complete"]
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="other",
                                   side="short", status="open", size=1, entry=3700, stop=3753,
                                   risk=53, notional=3700, order_id="other", broker_order_id="101"))
    with db.Session() as session:
        pos = session.execute(select(runner.POS).where(runner.POS.c.id == "pending")).mappings().one()
    assert runner._adopt({"id": None}, pos, found, AT + 20)["status"] == "retry"
    assert state()[0] == "pending"
    assert "runner:pending:open" not in notifications()


def test_volume_is_floored_to_contract_step_before_matching():
    client = Client()
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="pending", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                    side="short", status="pending", size=1.99, entry=3700, stop=3753.238, target=3575.402,
                    risk=100, notional=7400, order_id="key", execution_plan={}))
    event = {"id": None, "position_id": "pending", "candle_close": AT - 10, "timeframe": 14400}
    assert runner._submit(event, broker_for(client), AT)["status"] == "retry"
    assert state()[2]["exness_legs"]["main"]["request"]["volume"] == "0.01"
    client.positions, client.orders = [position(volume="0.010")], [protection()]
    assert runner._submit(event, broker_for(client), AT + 20)["status"] == "opened"
    assert client.calls == 1


def test_post_then_snapshot_error_never_resubmits():
    client = Client()
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="pending", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                    side="short", status="pending", size=1, entry=3700, stop=3753.238, target=3575.402,
                    risk=53.238, notional=3700, order_id="key", execution_plan={}))
    def sent_then_snapshot_failure(method, key, body, **kwargs):
        kwargs["on_submit"]({"submitted_at": AT})
        client.calls += 1
        client.error = True
        return {"position_id": "101"}
    client.mutate = sent_then_snapshot_failure
    event = {"id": None, "position_id": "pending", "candle_close": AT - 10, "timeframe": 14400}
    assert runner._submit(event, broker_for(client), AT)["status"] == "retry"
    assert runner._submit(event, broker_for(client), AT + 30)["status"] == "retry"
    assert client.calls == 1 and state()[0] == "pending"
