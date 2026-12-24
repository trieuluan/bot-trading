from datetime import datetime, timezone
from copy import deepcopy
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.app import db, runner
from backend.app.db import PaperNotification, RunnerPosition
from backend.app.runner_broker import ExnessDemoBroker, _leg_close_reason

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


def unopened_row(*, pending=False):
    make_row()
    request = {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3575.402"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "pending" if pending else "open"
        row.broker_order_id = None if pending else "101"
        row.execution_plan = {"initial_stop": row.stop, "exness_legs": {
            "tp1": {"state": "accepted", "at": AT, "before_ids": [], "request": request} if pending
                   else {"state": "accepted", "pid": "101", "at": AT, "request": request},
            "main": {"state": "submitting", "at": AT, "before_ids": [], "request": request},
        }}


def test_unopened_probe_timing_restart_and_risk():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    for now, expected in [(AT + 899, 0), (AT + 900, 1), (AT + 1199, 1), (AT + 1200, 2), (AT + 1500, 3)]:
        runner.recover(ACCOUNT, broker_for(client), now)
        leg = state()[2]["exness_legs"]["main"]
        assert leg.get("clean_reads", 0) == expected
    assert leg["state"] == "not_opened"
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.size == pytest.approx(0.5)
        assert row.risk == pytest.approx(53.238 / 2)
        assert row.notional == pytest.approx(1850)
    runner.recover(ACCOUNT, broker_for(client), AT + 1800)
    with db.Session() as session:
        assert session.get(RunnerPosition, "pending").size == pytest.approx(0.5)


def test_unopened_ambiguous_reset_and_deduplicated_alert():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 900)
    client.positions.append(position("999", delta=400))
    for now in (AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, broker_for(client), now)
        assert state()[2]["exness_legs"]["main"]["clean_reads"] == 0
    assert notifications().count("runner:unopened:pending:main") == 1


def test_unopened_pending_cancels_without_submission():
    unopened_row(pending=True)
    client = Client()
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, broker_for(client), now)
    assert state()[0] == "cancelled"
    assert client.calls == 0
    runner._submit({"id": "missing", "position_id": "pending"}, broker_for(client), AT + 1800)
    assert client.calls == 0


def test_unopened_restart_between_settlement_and_cancel():
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["state"] = "not_opened"
        plan["exness_legs"]["tp1"]["state"] = "unsent"
        row.execution_plan = plan
    client = Client()
    runner.recover(ACCOUNT, broker_for(client), AT + 1501)
    assert state()[0] == "cancelled" and client.calls == 0


@pytest.mark.parametrize("evidence", ["comment", "response", "none", "volume", "direction", "before", "two", "conflict", "claimed"])
def test_late_unresolved_leg_requires_strong_identity(evidence):
    unopened_row()
    client = Client()
    late = position("102", delta=181, comment="key" if evidence != "none" else "")
    if evidence == "volume":
        late["volume"] = "0.02"
    if evidence == "direction":
        late["direction"] = "buy"
    if evidence == "response":
        late["comment"] = ""
    client.positions, client.orders = [position(), late], [protection(), protection("102")]
    if evidence in ("response", "before", "conflict"):
        with db.Session.begin() as session:
            row = session.get(RunnerPosition, "pending")
            plan = deepcopy(row.execution_plan)
            leg = plan["exness_legs"]["main"]
            if evidence == "before":
                leg["before_ids"] = ["102"]
            else:
                leg["response_pid"] = "103" if evidence == "conflict" else "102"
            row.execution_plan = plan
    if evidence == "two":
        client.positions.append(position("103", delta=182, comment="key"))
    if evidence == "claimed":
        with db.Session.begin() as session:
            session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                                      strategy="test", side="short", status="closed", size=1, entry=3700,
                                      stop=3753.238, target=3575.402, risk=1, notional=1,
                                      order_id="other-key", broker_order_id="102", execution_plan={}))
    runner.recover(ACCOUNT, broker_for(client), AT + 200)
    leg = state()[2]["exness_legs"]["main"]
    assert leg.get("pid") == ("102" if evidence in ("comment", "response") else None)


@pytest.mark.parametrize("closed", [False, True])
def test_late_filled_order_comment_requires_matching_position(closed):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    late = position("102", delta=181)
    if not closed:
        client.positions.append(late)
        client.orders.append(protection("102"))
    order = {"position_id": "102", "comment": "key", "state": "filled", "order_type": "market"}
    opened = {**late, "type": "open", "deal_id": "1", "event_time": late["create_time"]}
    exited = {**late, "type": "close", "deal_id": "2", "profit": "12", "price": "3500"}
    def history(api, kind, start, end):
        if kind == "orders":
            return iter([{"order": order}])
        return iter([{"deal": opened}, {"deal": exited}]) if closed else iter(())
    runner.recover(ACCOUNT, broker_for(client, history), AT + 200)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


def test_late_response_pid_conflicts_with_historical_comment():
    unopened_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["response_pid"] = "102"
        row.execution_plan = plan
    client = Client()
    client.positions = [position(), position("102", delta=181)]
    client.orders = [protection(), protection("102")]
    order = {"position_id": "103", "comment": "key", "state": "filled", "order_type": "market"}
    def history(api, kind, start, end):
        return iter([{"order": order}]) if kind == "orders" else iter(())
    runner.recover(ACCOUNT, broker_for(client, history), AT + 200)
    assert not state()[2]["exness_legs"]["main"].get("pid")


def test_late_leg_after_two_clean_probes_is_adopted():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 900)
    runner.recover(ACCOUNT, broker_for(client), AT + 1200)
    client.positions.append(position("102", delta=181, comment="key"))
    client.orders.append(protection("102"))
    runner.recover(ACCOUNT, broker_for(client), AT + 1500)
    leg = state()[2]["exness_legs"]["main"]
    assert leg["pid"] == "102" and leg["state"] != "not_opened"


@pytest.mark.parametrize("initially_pending", [False, True])
def test_late_not_opened_restores_exact_exposure(initially_pending):
    unopened_row(pending=initially_pending)
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    if initially_pending:
        with db.Session.begin() as session:
            row = session.get(RunnerPosition, "pending")
            plan = deepcopy(row.execution_plan)
            plan["exness_legs"]["tp1"]["pid"] = "101"
            plan["exness_legs"]["main"].update(state="not_opened", not_opened_at=AT + 1500)
            row.execution_plan = plan
        runner.recover(ACCOUNT, broker_for(client), AT + 1501)
    else:
        for now in (AT + 900, AT + 1200, AT + 1500):
            runner.recover(ACCOUNT, broker_for(client), now)
    assert state()[0] == "open"
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.size == pytest.approx(0.5)
        assert row.execution_plan["exness_legs"]["main"]["unopened_reduction"]["risk"] == pytest.approx(53.238 / 2)
    client.positions.append(position("102", delta=181, comment="key"))
    client.orders.append(protection("102"))
    for now in (AT + 1600, AT + 1601, AT + 1602):
        runner.recover(ACCOUNT, broker_for(client), now)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "open"
        assert (row.size, row.risk, row.notional) == pytest.approx((1, 53.238, 3700))
        leg = row.execution_plan["exness_legs"]["main"]
        assert leg["pid"] == "102" and leg["state"] == "accepted"
        assert "unopened_reduction" not in leg
    assert notifications().count("runner:restored:pending:main") == 1


def test_late_legacy_not_opened_without_reduction_fails_closed():
    unopened_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].update(state="not_opened", not_opened_at=AT + 1500)
        row.execution_plan = plan
        row.size, row.risk, row.notional = 0.5, 26.619, 1850
    client = Client()
    client.positions = [position(), position("102", delta=181, comment="key")]
    client.orders = [protection(), protection("102")]
    runner.recover(ACCOUNT, broker_for(client), AT + 1600)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert (row.size, row.risk, row.notional) == pytest.approx((0.5, 26.619, 1850))
        assert row.execution_plan["exness_legs"]["main"]["state"] == "not_opened"
    assert len([key for key in notifications() if "unknown" in key]) == 1


def test_not_opened_restores_position_created_in_first_180_seconds():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, broker_for(client), now)
    client.positions.append(position("102", delta=10, comment="key"))
    client.orders.append(protection("102"))
    runner.recover(ACCOUNT, broker_for(client), AT + 1600)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


def test_not_opened_historical_only_comment_after_throttle():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, broker_for(client), now)
    client.positions.append(position("102", delta=181))
    client.orders.append(protection("102"))
    order = {"position_id": "102", "comment": "key", "state": "filled", "order_type": "market"}
    calls = []
    def history(api, kind, start, end):
        if start == AT - 300:
            calls.append((kind, end))
        return iter([{"order": order}]) if kind == "orders" and end >= AT + 1900 else iter(())
    for now in (AT + 1600, AT + 1899, AT + 1900):
        runner.recover(ACCOUNT, broker_for(client, history), now)
    assert calls == [("orders", AT + 1600), ("deals", AT + 1600),
                     ("orders", AT + 1900), ("deals", AT + 1900)]
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


@pytest.mark.parametrize("status", ["closed", "cancelled"])
def test_late_leg_terminal_position_is_unknown(status):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = status
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["state"] = "not_opened"
        row.execution_plan = plan
    client = Client()
    client.positions = [position("102", delta=181, comment="key")]
    for now in (AT + 1500, AT + 1501):
        runner.recover(ACCOUNT, broker_for(client), now)
    assert state()[0] == status and client.calls == 0
    assert len([key for key in notifications() if "unknown" in key]) == 1


def test_unopened_probe_error_resets_count():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    error = False
    def history(api, kind, start, end):
        if error and start == AT - 300:
            raise RuntimeError("history failed")
        return iter(())
    broker = broker_for(client, history)
    runner.recover(ACCOUNT, broker, AT + 900)
    runner.recover(ACCOUNT, broker, AT + 1200)
    error = True
    runner.recover(ACCOUNT, broker, AT + 1500)
    assert state()[2]["exness_legs"]["main"]["clean_reads"] == 0


@pytest.mark.parametrize("kind", ["orders", "deals"])
def test_unopened_incomplete_history_is_ambiguous(kind):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    def history(api, actual, start, end):
        return iter([{kind[:-1]: {"position_id": "999"}}]) if actual == kind else iter(())
    runner.recover(ACCOUNT, broker_for(client, history), AT + 900)
    assert state()[2]["exness_legs"]["main"]["clean_reads"] == 0
    assert "runner:unopened:pending:main" in notifications()


@pytest.mark.parametrize("kind", ["orders", "deals"])
def test_unopened_same_direction_history_is_ambiguous(kind):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    def history(api, actual, start, end):
        row = {"instrument": "XAUUSD", "direction": "sell", "position_id": "999", "volume": "99"}
        return iter([{kind[:-1]: row}]) if actual == kind else iter(())
    runner.recover(ACCOUNT, broker_for(client, history), AT + 900)
    assert state()[2]["exness_legs"]["main"]["clean_reads"] == 0
    assert "runner:unopened:pending:main" in notifications()


def test_unopened_claimed_and_before_ids_are_clean():
    unopened_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["before_ids"] = ["998"]
        row.execution_plan = plan
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                                  strategy="test", side="short", status="closed", size=1, entry=3700,
                                  stop=3753.238, target=3575.402, risk=1, notional=1,
                                  order_id="other-key", broker_order_id="999", execution_plan={}))
    client = Client()
    client.positions = [position(), position("998", delta=400), position("999", delta=400)]
    client.orders = [protection()]
    runner.recover(ACCOUNT, broker_for(client), AT + 900)
    assert state()[2]["exness_legs"]["main"]["clean_reads"] == 1


def test_unopened_late_id_during_probe_discards_evidence(monkeypatch):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    broker = broker_for(client)
    runner.recover(ACCOUNT, broker, AT + 900)
    runner.recover(ACCOUNT, broker, AT + 1200)
    probe = broker.probe_unopened
    def race(pos, leg, now):
        result = probe(pos, leg, now)
        with db.Session.begin() as session:
            row = session.get(RunnerPosition, "pending")
            plan = deepcopy(row.execution_plan)
            plan["exness_legs"]["main"]["pid"] = "999"
            row.execution_plan = plan
        return result
    monkeypatch.setattr(broker, "probe_unopened", race)
    runner.recover(ACCOUNT, broker, AT + 1500)
    leg = state()[2]["exness_legs"]["main"]
    assert leg["pid"] == "999" and leg["clean_reads"] == 2 and leg["state"] == "submitting"


def test_unopened_single_leg_never_probes(monkeypatch):
    make_row()
    broker = broker_for(Client())
    def fail(*args):
        pytest.fail("single leg must not be probed")
    monkeypatch.setattr(broker, "probe_unopened", fail)
    runner.recover(ACCOUNT, broker, AT + 900)


def test_unopened_closed_other_leg_finalizes_real_pnl():
    unopened_row()
    client = Client()
    common = {**position(), "account_id": ACCOUNT, "commission": "0", "swap": "0"}
    opened = {**common, "deal_id": "1", "type": "open"}
    closed = {**common, "deal_id": "2", "type": "close", "profit": "12", "price": "3500"}
    def history(api, kind, start, end):
        return iter([{"deal": opened}, {"deal": closed}]) if kind == "deals" else iter(())
    for now in (AT + 900, AT + 1200, AT + 1500, AT + 1501):
        runner.recover(ACCOUNT, broker_for(client, history), now)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed"
        assert row.net_pnl == pytest.approx(12)

@pytest.mark.parametrize("initial_status", ["open", "closing"])
@pytest.mark.parametrize("proven", [True, False])
def test_close_position_reports_deal_coverage(initial_status, proven, monkeypatch):
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = initial_status
        row.broker_order_id = "101"
        row.execution_plan = {"exness_legs": {"main": {"pid": "101", "state": "accepted"}}}

    opened = {**position(), "type": "open", "deal_id": "1", "account_id": ACCOUNT}
    closed = {**position(), "type": "close", "deal_id": "2", "account_id": ACCOUNT, "profit": "10"}
    client = Client()
    client.positions = [position()] if initial_status == "open" else []
    def mutate(method, key, **kwargs):
        kwargs["on_submit"]({"submitted_at": AT})
        client.positions = []
        client.calls += 1
        return {}
    client.mutate = mutate
    def history(api, kind, start, end):
        return iter([{"deal": opened}, {"deal": closed}]) if kind == "deals" else iter(())
    broker = broker_for(client, history)
    if not proven:
        monkeypatch.setattr(broker, "_position_deals", lambda *args, **kwargs: [opened])
    assert runner.close_position("pending", "channel_exit", broker, AT + 20)["status"] == "closed"
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        message = session.get(PaperNotification, "runner:pending:close").message
        assert row.execution_plan["close_deals_complete"] is proven
        assert message.startswith("ℹ️ Không phải lỗi" if proven else "⚠️ Cần kiểm tra")
        assert row.execution_plan["missing_close_costs"] == ["commission", "swap"]
    assert client.calls == (1 if initial_status == "open" else 0)


def test_close_records_deal_time_and_incomplete_costs():
    make_row()
    with db.Session.begin() as session:
        session.get(RunnerPosition, "pending").status = "closing"
    with db.Session() as session:
        pos = session.execute(select(runner.POS).where(runner.POS.c.id == "pending")).mappings().one()
    stamp = "2027-01-15T08:00:05.497Z"
    runner._finalize(pos, 70.4, "exness_demo", AT + 10, "broker_exit",
                     broker_closed_at=AT + 5, deal_time=stamp, missing_close_costs=["commission", "swap"],
                     notification_details={"close_deals_complete": True})
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.closed_at == AT + 5
        assert row.net_pnl == 70.4
        assert row.execution_plan["deal_time"] == stamp
        assert row.execution_plan["close_reconciled_at"] == AT + 10
        assert row.execution_plan["net_pnl_incomplete"] is True
        assert row.execution_plan["close_deals_complete"] is True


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
    assert found["close_deals_complete"] is True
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
        assert "chưa biết vị thế Exness" in alerts[0].message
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


@pytest.mark.parametrize("names,first", [
    (("main", "tp1"), "tp1"),
    (("main", "tp1"), "main"),
    (("main", "tp1", "leg <3>"), "leg <3>"),
    (("main",), "main"),
])
@pytest.mark.parametrize("deal_reason", [None, "tp", "sl", "take_profit", "stop_loss"])
@pytest.mark.parametrize("price_case", ["match", "off", "missing"])
def test_exness_leg_notification_reconcile(names, first, deal_reason, price_case):
    make_row()
    client = Client()
    legs = {name: {"pid": str(101 + index), "state": "accepted", "at": AT,
                   "request": {"volume": "0.01", "stop_loss_price": "3753.238",
                               "take_profit_price": "3575.402" if name == "tp1" else "3500.000"}, "stop": 3753.238}
            for index, name in enumerate(names)}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "open"
        row.broker_order_id = "101"
        row.opened_at = AT
        row.execution_plan = {"exness_legs": legs, "split_legs": len(names) > 1}
    closed = set()
    proven = False

    def history(api, kind, start, end):
        for name in closed:
            pid = legs[name]["pid"]
            common = {"position_id": pid, "instrument": "XAUUSD", "volume": "0.01"}
            yield {"deal": {**common, "deal_id": pid + "1", "type": "open", "direction": "sell",
                            "commission": 0, "swap": 0}}
            if proven:
                exit_price = (None if price_case == "missing" else "3600.000" if price_case == "off" or name not in ("tp1", "main")
                              else "3575.402" if name == "tp1" else "3753.238")
                yield {"deal": {**common, "deal_id": pid + "2", "type": "close", "price": exit_price,
                                "profit": 10, "reason": deal_reason, "swap": 0}}

    broker = broker_for(client, history)
    def reconcile():
        client.positions = [position(leg["pid"]) for name, leg in legs.items() if name not in closed]
        client.orders = [protection(leg["pid"]) for name, leg in legs.items() if name not in closed]
        runner.recover(ACCOUNT, broker, now=AT + 20)

    closed.add(first)
    reconcile()
    assert notifications() == []
    proven = True
    reconcile()
    reconcile()
    with db.Session() as session:
        messages = {item.id: item.message for item in session.scalars(select(PaperNotification)).all()}
    if len(names) == 1:
        assert set(messages) == {"runner:pending:close"}
        return
    key = f"runner:pending:leg:{first}:close"
    assert set(messages) == {key}
    assert f"#{legs[first]['pid']}" in messages[key]
    assert "thiếu phí đóng" in messages[key]
    reason = ("Chạm TP phần lệnh" if first == "tp1" else "Chạm SL" if first == "main" else "Khác / chưa xác định") if price_case == "match" else "Khác / chưa xác định"
    assert reason in messages[key]
    assert f"Còn giữ {len(names) - 1} phần / {(len(names) - 1) * .01:.2f} lot" in messages[key]
    assert "leg" not in messages[key].lower()
    if first == "main":
        assert "Phần chính" in messages[key]
    if first == "tp1" and price_case == "match":
        assert messages[key] == (
            "📉 <b>ĐÓNG MỘT PHẦN</b> · <code>XAUUSD</code> · #102 · <b>[DEMO · EXNESS]</b>\n"
            "📌 Phần lệnh <code>TP1</code> · Lý do: <code>Chạm TP phần lệnh</code>\n"
            "🎯 Giá chốt <code>3,575.402</code>\n"
            "📦 Đã đóng <code>0.01 lot</code>\n"
            "💵 PnL <code>+10.00 USD (+0.38R) (thiếu phí đóng)</code>\n"
            "Còn giữ 1 phần / 0.01 lot\n"
            "🕒 15/01/2027 15:00:20 UTC+7\n"
            "Mã lệnh: <code>pending</code>"
        )
    if first == "leg <3>":
        assert "phần &lt;3&gt;" in messages[key]
    assert len(messages[key]) < 4000
    if len(names) == 3:
        second = next(name for name in names if name != first)
        closed.add(second)
        reconcile()
        reconcile()
        with db.Session() as session:
            keys = {item.id for item in session.scalars(select(PaperNotification)).all()}
        assert keys == {key, f"runner:pending:leg:{second}:close"}
    closed.update(names)
    reconcile()
    reconcile()
    with db.Session() as session:
        messages = {item.id: item.message for item in session.scalars(select(PaperNotification)).all()}
    assert set(messages) == ({key, "runner:pending:close"} |
                             ({f"runner:pending:leg:{second}:close"} if len(names) == 3 else set()))
    assert "PnL từng phần" in messages["runner:pending:close"]
    assert "<code>Phần chính</code>" in messages["runner:pending:close"]
    assert len(messages["runner:pending:close"]) < 4000


@pytest.mark.parametrize("exit_price,target,stop,plan,expected", [
    ("3575.403", "3575.402", "3753.238", {}, "Chạm TP leg"),
    ("3575.404", "3575.402", "3753.238", {}, "Khác / chưa xác định"),
    ("3750.001", "3575.402", "3753.238", {"exness_stop_floors": {"102": 3750}}, "Chạm SL"),
    ("3753.238", "3753.239", "3753.238", {}, "Khác / chưa xác định"),
    (None, "3575.402", "3753.238", {}, "Khác / chưa xác định"),
    ("3575.402", None, "3753.238", {}, "Khác / chưa xác định"),
    ("3575.402", "3575.402", None, {}, "Khác / chưa xác định"),
    ("3575.402", "3575.402", "3753.238", {"exness_stop_intents": {"102": {"pending": True}}}, "Khác / chưa xác định"),
    ("3753.238", "3575.402", "3753.238", {"close_requested_ids": ["102"], "notification_close_reason": "channel_exit"}, "Chạm SL"),
    ("3753.238", "3575.402", "3753.238", {"notification_close_reason": "channel_exit"}, "Chạm SL"),
    ("3753.238", "3575.402", "3753.238", {"close_requested_ids": ["101"]}, "Chạm SL"),
    ("3753.238", "3575.402", "3753.238", {"close_requested_ids": ["102"]}, "Chạm SL"),
    ("3753.238", "3575.402", "3753.238", {"notification_close_reason": "initial_sl_unconfirmed"}, "Chạm SL"),
    ("3753.238", "3575.402", "3753.238", {"notification_close_reason": "unexpected<code>"}, "Chạm SL"),
])
def test_exness_leg_price_reason(exit_price, target, stop, plan, expected):
    leg = {"request": {"take_profit_price": target, "stop_loss_price": stop}}
    assert _leg_close_reason(exit_price, leg, plan, "102", "tp1") == expected


def test_exness_leg_runner_close_snapshot(monkeypatch):
    from backend.app import notifications as alerts

    messages = {}
    monkeypatch.setattr(alerts, "queue", lambda session, key, message: messages.update({key: message}))
    pos = {"id": "pending", "venue": "exness", "account": ACCOUNT, "symbol": "XAUUSD", "risk": 53.238}
    request = {"take_profit_price": "3575.402", "stop_loss_price": "3753.238"}
    found = {"original_lots": 0.02, "open_lots": 0.01, "open_leg_count": 1}
    for reason in ("channel_exit", "unexpected<code>"):
        plan = {"notification_close_reason": reason, "close_requested_ids": ["102"]}
        leg = {"pid": "102", "volume": 0.01, "price": 3753.238, "pnl": 10, "missing": ["commission"],
               "reason": _leg_close_reason("3753.238", {"request": request}, plan, "102", "tp1", "closing")}
        alerts.notify_runner_leg_close(None, pos, "tp1", leg, found, AT + 20)
        message = messages["runner:pending:leg:tp1:close"]
        if reason == "channel_exit":
            assert message == (
                "📉 <b>ĐÓNG MỘT PHẦN</b> · <code>XAUUSD</code> · #102 · <b>[DEMO · EXNESS]</b>\n"
                "📌 Phần lệnh <code>TP1</code> · Lý do: <code>Runner đóng (Thoát kênh)</code>\n"
                "🎯 Giá chốt <code>3,753.238</code>\n"
                "📦 Đã đóng <code>0.01 lot</code>\n"
                "💵 PnL <code>+10.00 USD (+0.38R) (thiếu phí đóng)</code>\n"
                "Còn giữ 1 phần / 0.01 lot\n"
                "🕒 15/01/2027 15:00:20 UTC+7\n"
                "Mã lệnh: <code>pending</code>"
            )
            assert "Chạm SL" not in message
        else:
            assert "Runner đóng (unexpected&lt;code&gt;)" in message
        assert len(message) < 4000
    assert _leg_close_reason("3753.238", {"request": request}, {}, "102", "tp1", "closing") == "Chạm SL"


@pytest.mark.parametrize("status,ids,reason,price,expected", [
    ("closing", ["102"], "channel_exit", "3753.238", "Runner đóng (Thoát kênh)"),
    ("open", ["102"], "channel_exit", "3753.238", "Chạm SL"),
    ("closing", ["101"], None, "3753.238", "Chạm SL"),
    ("closing", ["101"], "channel_exit", "3575.402", "Chạm TP leg"),
    ("closing", ["102"], "initial_sl_unconfirmed", "3753.238", "Runner đóng (SL ban đầu chưa xác nhận)"),
    ("closing", ["102"], None, "3753.238", "Runner đóng (Chưa rõ)"),
    ("closing", ["102"], "unexpected<code>", "3753.238", "Runner đóng (unexpected<code>)"),
])
def test_exness_leg_runner_guard(status, ids, reason, price, expected):
    plan = {"close_requested_ids": ids, "notification_close_reason": reason}
    leg = {"request": {"take_profit_price": "3575.402", "stop_loss_price": "3753.238"}}
    assert _leg_close_reason(price, leg, plan, "102", "tp1", status) == expected


def test_exness_leg_runner_guard_skips_price():
    class UnreadablePrice:
        def __str__(self):
            raise AssertionError("price comparison must not run")

    plan = {"close_requested_ids": ["102"], "notification_close_reason": "channel_exit"}
    assert _leg_close_reason(UnreadablePrice(), {}, plan, "102", "tp1", "closing") == "Runner đóng (Thoát kênh)"


def test_exness_runner_leg_close_reconciles_guard():
    make_row()
    client = Client()
    client.positions = [position("101")]
    client.orders = [protection("101")]
    request = {"volume": "0.01", "take_profit_price": "3575.402", "stop_loss_price": "3753.238"}
    legs = {"main": {"pid": "101", "at": AT, "request": request},
            "tp1": {"pid": "102", "at": AT, "request": request}}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "closing"
        row.broker_order_id = "101"
        row.opened_at = AT
        row.execution_plan = {"exness_legs": legs, "split_legs": True,
                              "close_requested_ids": ["102"], "notification_close_reason": "channel_exit"}

    def history(api, kind, start, end):
        common = {"position_id": "102", "instrument": "XAUUSD", "volume": "0.01"}
        yield {"deal": {**common, "deal_id": "1", "type": "open", "direction": "sell"}}
        yield {"deal": {**common, "deal_id": "2", "type": "close", "price": "3753.238", "profit": 10}}

    broker = broker_for(client, history)
    found = broker.find_order("key")
    assert found["leg_summaries"]["tp1"]["reason"] == "Runner đóng (Thoát kênh)"


def test_exness_leg_notification_recovers_multiple_closes():
    make_row()
    client = Client()
    legs = {name: {"pid": pid, "state": "accepted", "at": AT, "request": {"volume": "0.01"}}
            for name, pid in (("tp1", "102"), ("main", "101"))}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "open"
        row.broker_order_id = "101"
        row.opened_at = AT
        row.execution_plan = {"exness_legs": legs, "split_legs": True}

    def history(api, kind, start, end):
        for name, leg in legs.items():
            pid = leg["pid"]
            common = {"position_id": pid, "instrument": "XAUUSD", "volume": "0.01", "swap": 0, "commission": 0}
            yield {"deal": {**common, "deal_id": pid + "1", "type": "open", "direction": "sell"}}
            yield {"deal": {**common, "deal_id": pid + "2", "type": "close", "price": "3575.402",
                            "profit": 10, "event_time": AT + (1 if name == "tp1" else 2)}}

    broker = broker_for(client, history)
    runner.recover(ACCOUNT, broker, now=AT + 20)
    runner.recover(ACCOUNT, broker, now=AT + 20)
    with db.Session() as session:
        messages = {item.id: item.message for item in session.scalars(select(PaperNotification)).all()}
    assert set(messages) == {"runner:pending:leg:tp1:close", "runner:pending:close"}
    assert "Còn giữ chưa xác định phần / thiếu dữ liệu lot" in messages["runner:pending:leg:tp1:close"]


def test_candidate_uses_named_tp_and_original_stop():
    make_row()
    leg = {"state": "accepted", "at": AT, "before_ids": [],
           "request": {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3600.000"}}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"initial_stop": 3753.238, "current_stop": 3690,
                              "tp2": 3575.402, "take_profits": [
                                  {"name": "tp2", "price": 3600, "fraction": 0.3},
                                  {"name": "main", "price": 3575.402, "fraction": 0.7}],
                              "exness_legs": {"tp2": leg}}
    client = Client()
    client.positions = [position()]
    client.orders = [protection(target="3600.000")]
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert [item["pid"] for item in broker_for(client).candidates(row, "tp2", leg, client.snapshot())] == ["101"]
    assert _leg_close_reason("3600.000", {"request": {"stop_loss_price": "3753.238"}},
                             {"take_profits": [{"name": "tp2", "price": 3600}]}, "101", "tp2") == "Chạm TP leg"


def test_find_order_three_legs_unresolved_and_unsent():
    make_row()
    leg = {"state": "accepted", "at": AT, "before_ids": [],
           "request": {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3575.402"}}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"initial_stop": 3753.238, "take_profits": [
            {"name": "tp1", "price": 3575.402, "fraction": 0.3},
            {"name": "tp2", "price": 3500, "fraction": 0.3},
            {"name": "main", "price": 3400, "fraction": 0.4}],
            "exness_legs": {"tp1": {**leg, "pid": "101"},
                            "tp2": {**leg, "request": {**leg["request"], "take_profit_price": "3500.000"}},
                            "main": {"state": "unsent"}}}
    client = Client()
    client.positions = [position()]
    client.orders = [protection()]
    result = broker_for(client).find_order("key")
    assert result["unresolved"] == ["tp2"]
    assert result["known_complete"] and not result["complete"] and not result["closed"]
    assert result["split_legs"] and result["stop_attached"]
    with db.Session.begin() as session:
        session.get(RunnerPosition, "pending").status = "open"
    client.positions.append(position("102"))
    client.orders.append(protection("102", target="3500.000"))
    result = broker_for(client).find_order("key")
    assert result["leg_ids"] == {"tp1": "101", "tp2": "102"}
    assert result["known_complete"] and result["complete"]


def test_recover_partial_three_legs_once_without_resubmit():
    make_row()
    request = {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3575.402"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.size, row.risk, row.notional = 3, 90, 9000
        row.execution_plan = {"initial_stop": 3753.238, "partial_enabled": True,
            "take_profits": [{"name": "tp1", "price": 3575.402, "fraction": 1 / 3},
                             {"name": "tp2", "price": 3500, "fraction": 1 / 3},
                             {"name": "main", "price": 3400, "fraction": 1 / 3}],
            "exness_legs": {"tp1": {"state": "accepted", "at": AT, "pid": "101", "before_ids": [], "request": request},
                            "tp2": {"state": "submitting", "at": AT, "before_ids": [],
                                    "request": {**request, "take_profit_price": "3500.000"}},
                            "main": {"state": "unsent", "request": {**request, "take_profit_price": "3400.000"}}}}
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    broker = broker_for(client)
    runner.recover(ACCOUNT, broker, AT + 29)
    assert state()[0] == "pending"
    runner.recover(ACCOUNT, broker, AT + 30)
    runner.recover(ACCOUNT, broker, AT + 31)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "open" and row.broker_order_id == "101" and row.stop_on_broker
        assert row.size == pytest.approx(2) and row.risk == pytest.approx(60)
        message = session.get(PaperNotification, "runner:partial-submission:pending").message
        assert "tp2" in message and "main" in message
    assert client.calls == 0
    assert notifications().count("runner:partial-submission:pending") == 1
    client.positions.append(position("102"))
    client.orders.append(protection("102", target="3500.000"))
    runner.recover(ACCOUNT, broker, AT + 32)
    assert state()[2]["exness_legs"]["tp2"]["pid"] == "102"
    assert client.calls == 0


def test_recover_late_main_ignores_claimed_position():
    make_row()
    request = {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3575.402"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"initial_stop": 3753.238, "exness_legs": {
            "tp1": {"state": "accepted", "at": AT, "pid": "101", "before_ids": [], "request": request},
            "tp2": {"state": "accepted", "at": AT, "pid": "102", "before_ids": [], "request": request},
            "main": {"state": "submitting", "at": AT, "before_ids": [], "request": request}}}
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="other",
                                   side="short", status="closed", size=1, entry=3700, stop=3753,
                                   risk=53, notional=3700, order_id="other", broker_order_id="103"))
    client = Client()
    client.positions = [position(pid) for pid in ("101", "102", "103")]
    client.orders = [protection(pid) for pid in ("101", "102", "103")]
    broker = broker_for(client)
    runner.recover(ACCOUNT, broker, AT + 31)
    assert state()[0] == "open" and state()[1] == "101"
    client.positions.append(position("104"))
    client.orders.append(protection("104"))
    runner.recover(ACCOUNT, broker, AT + 32)
    assert state()[1] == "104" and state()[2]["exness_legs"]["main"]["pid"] == "104"
    assert client.calls == 0


def test_recover_known_closed_does_not_close_with_unresolved(monkeypatch):
    make_row()
    request = {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3575.402"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status, row.broker_order_id, row.stop_on_broker = "open", "101", True
        row.execution_plan = {"initial_stop": 3753.238, "exness_legs": {
            "tp1": {"state": "accepted", "at": AT, "pid": "101", "before_ids": [], "request": request},
            "tp2": {"state": "submitting", "at": AT, "before_ids": [], "request": request},
            "main": {"state": "unsent", "request": request}}}
    client = Client()
    broker = broker_for(client)
    monkeypatch.setattr(broker, "_is_leg_confirmed_closed", lambda *args, **kwargs: True)
    found = broker.find_order("key")
    assert found["known_complete"] and found["unresolved"] == ["tp2"] and not found["closed"]
    runner.recover(ACCOUNT, broker, AT + 40)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "open" and row.stop_on_broker
    assert client.calls == 0


def test_cancel_unsent_manifest_but_not_submitting():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"exness_legs": {"tp1": {"state": "unsent"}, "main": {"state": "unsent"}}}
    with db.Session() as session:
        pos = session.execute(select(runner.POS).where(runner.POS.c.id == "pending")).mappings().one()
    assert runner._cancel({"id": None}, pos, "test")["status"] == "cancelled"
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "pending"
        row.execution_plan = {"exness_legs": {"tp1": {"state": "submitting"}, "main": {"state": "unsent"}}}
    assert runner._cancel({"id": None}, pos, "test")["status"] == "retry"


def test_recover_three_confirmed_legs():
    make_row()
    request = {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3575.402"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"initial_stop": 3753.238, "exness_legs": {
            name: {"state": "accepted", "at": AT, "pid": pid, "before_ids": [], "request": request}
            for name, pid in (("tp1", "101"), ("tp2", "102"), ("main", "103"))}}
    client = Client()
    client.positions = [position(pid) for pid in ("101", "102", "103")]
    client.orders = [protection(pid) for pid in ("101", "102", "103")]
    broker = broker_for(client)
    found = broker.find_order("key")
    assert found["complete"] and found["known_complete"] and not found["unresolved"]
    runner.recover(ACCOUNT, broker, AT + 1)
    runner.recover(ACCOUNT, broker, AT + 2)
    assert state()[0:2] == ("open", "103")
    assert client.calls == 0


def test_recover_closed_sent_leg_with_unsent_main():
    make_row()
    request = {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3575.402"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.size, row.risk, row.notional = 2, 100, 7400
        row.execution_plan = {"initial_stop": 3753.238, "exness_legs": {
            "tp1": {"state": "accepted", "at": AT, "pid": "101", "before_ids": [], "request": request},
            "main": {"state": "unsent", "request": request}}}
    client = Client()
    opened = {**position(), "type": "open", "deal_id": "1", "event_time": position()["create_time"],
              "account_id": ACCOUNT, "profit": "0", "commission": "0", "swap": "0"}
    closed = {**position(), "type": "close", "deal_id": "2", "event_time": position(delta=20)["create_time"],
              "account_id": ACCOUNT, "profit": "2", "commission": "0", "swap": "0"}
    def history(api, kind, start, end):
        return iter([{"deal": opened}, {"deal": closed}]) if kind == "deals" else iter(())
    runner.recover(ACCOUNT, broker_for(client, history), AT + 30)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed" and row.net_pnl == pytest.approx(2)
        assert row.size == pytest.approx(1) and row.risk == pytest.approx(50)
    assert client.calls == 0


class DynamicClient(Client):
    def __init__(self, fail_index=None, failure=None, no_id=None, pre_error=False):
        super().__init__()
        self.sent = []
        self.fail_index, self.failure, self.no_id = fail_index, failure, no_id
        self.pre_error = pre_error
        self.first_manifest = None

    def mutate(self, method, key, body, **kwargs):
        if self.pre_error:
            self.pre_error = False
            raise RuntimeError("temporary before POST")
        if not self.sent:
            self.first_manifest = deepcopy(state()[2].get("exness_legs"))
        kwargs["on_submit"]({"submitted_at": AT})
        index = len(self.sent)
        self.sent.append((key, deepcopy(body)))
        pid = str(101 + index)
        if index != self.fail_index or self.failure == "timeout_open":
            self.positions.append(position(pid, delta=0, volume=body["volume"]))
            self.orders.append(protection(pid, stop=body["stop_loss_price"], target=body.get("take_profit_price")))
        if index == self.fail_index:
            if self.failure == "rejected":
                raise ValueError("rejected")
            raise TimeoutError()
        return {} if index == self.no_id else {"position_id": pid}


def dynamic_row(parts=3, size=6):
    prices = [3575.402, 3500.0, 3400.0] if parts == 3 else [3575.402, 3400.0]
    names = ["tp1", "tp2", "main"] if parts == 3 else ["tp1", "main"]
    plan = {"partial_enabled": True, "tp1": prices[0], "tp2": prices[-1], "entry_environment": "forex_demo",
            "take_profits": [{"name": name, "price": price, "fraction": 1 / parts} for name, price in zip(names, prices)]}
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="pending", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                    side="short", status="pending", size=size, entry=3700, stop=3753.238, target=prices[-1],
                    risk=53.238 * size, notional=3700 * size, order_id="key", execution_plan=plan))
    return {"id": None, "position_id": "pending", "candle_close": AT - 10, "timeframe": 14400}


def test_dynamic_submit_three_parts_manifest_and_bodies():
    event = dynamic_row()
    client = DynamicClient()
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    assert list(client.first_manifest) == ["tp1", "tp2", "main"]
    assert all(leg["state"] == "unsent" and leg["request"] for leg in client.first_manifest.values())
    assert [key for key, body in client.sent] == [broker._leg_key("key", name) for name in ("tp1", "tp2", "main")]
    assert [body["comment"] for key, body in client.sent] == [broker._leg_comment("key", name) for name in ("tp1", "tp2", "main")]
    assert [body["take_profit_price"] for key, body in client.sent] == ["3575.402", "3500.000", "3400.000"]
    assert sum(float(body["volume"]) for key, body in client.sent) == pytest.approx(0.06)
    runner.recover(ACCOUNT, broker, AT + 1)
    assert state()[0] == "open" and len(client.sent) == 3


@pytest.mark.parametrize("parts", [2, 3])
def test_dynamic_submit_missing_response_id_continues(parts):
    event = dynamic_row(parts)
    client = DynamicClient(no_id=0)
    runner._submit(event, broker_for(client), AT)
    runner.recover(ACCOUNT, broker_for(client), AT + 30)
    assert len(client.sent) == parts and state()[0] == "open"


@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("failure", ["rejected", "timeout_open", "timeout_empty"])
def test_dynamic_submit_failure_recovery(index, failure, monkeypatch):
    monkeypatch.setattr("backend.app.runner_broker.time.monotonic", lambda: 100.0)
    event = dynamic_row()
    client = DynamicClient(index, failure)
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    assert len(client.sent) == index + 1
    assert [key for key, body in client.sent] == [broker._leg_key("key", name) for name in ("tp1", "tp2", "main")[:index + 1]]
    legs = state()[2]["exness_legs"]
    assert [leg["state"] for leg in legs.values()] == ["accepted"] * index + ["submitting"] + ["unsent"] * (2 - index)
    runner.recover(ACCOUNT, broker, AT + 29)
    expected_at_29 = "open" if failure == "timeout_open" else "pending"
    assert state()[0] == expected_at_29
    runner.recover(ACCOUNT, broker, AT + 30)
    expected_at_30 = "open" if index or failure == "timeout_open" else "pending"
    assert state()[0] == expected_at_30, broker.find_order("key")
    assert len(client.sent) == index + 1


@pytest.mark.parametrize("parts", [2, 3])
def test_dynamic_submit_temporary_before_post_can_retry(parts):
    event = dynamic_row(parts)
    client = DynamicClient(pre_error=True)
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    assert not client.sent and all(leg["state"] == "unsent" for leg in state()[2]["exness_legs"].values())
    runner._submit(event, broker, AT + 1)
    runner.recover(ACCOUNT, broker, AT + 31)
    assert len(client.sent) == parts and state()[0] == "open"


@pytest.mark.parametrize("size,names", [(3, ["tp2", "main"]), (1, ["main"])])
def test_dynamic_submit_small_lot(size, names):
    event = dynamic_row(size=size)
    client = DynamicClient()
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    runner.recover(ACCOUNT, broker, AT + 31)
    assert [key for key, body in client.sent] == [broker._leg_key("key", name) for name in names]
    assert state()[2]["tp1_skipped"] is True
    assert state()[0] == "open"
    if len(names) == 1:
        assert state()[2]["single_leg_fallback"] is True


@pytest.mark.parametrize("parts", [2, 3])
def test_dynamic_submit_expired_all_unsent_cancels(parts):
    event = dynamic_row(parts)
    client = DynamicClient(pre_error=True)
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    event["phase"] = "submitting"
    runner._submit(event, broker, AT + 14400)
    assert state()[0] == "cancelled" and not client.sent


def test_dynamic_submit_halted_before_post_cancels():
    event = dynamic_row()
    client = DynamicClient()
    from backend.app.db import RuntimeControl
    with db.Session.begin() as session:
        session.get(RuntimeControl, "forex_demo").enabled = False
    runner._submit(event, broker_for(client), AT)
    assert state()[0] == "cancelled" and not client.sent


@pytest.mark.parametrize("response_id", [False, True])
def test_dynamic_restart_never_resends_sent_leg(response_id):
    event = dynamic_row()
    client = DynamicClient(None if response_id else 0, None if response_id else "timeout_open")
    if response_id:
        original = client.mutate
        def stop_after_accept(method, key, body, **kwargs):
            result = original(method, key, body, **kwargs)
            client.pre_error = True
            return result
        client.mutate = stop_after_accept
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    runner.recover(ACCOUNT, broker, AT + 31)
    runner.recover(ACCOUNT, broker, AT + 32)
    assert len(client.sent) == 1 and state()[0] == "open", (state(), broker.find_order("key"))


def unsent_reader_row():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status, row.broker_order_id = "open", "101"
        row.execution_plan = {"initial_stop": 3753.238, "risk_dist": 53.238, "exness_legs": {
            "tp1": {"state": "accepted", "pid": "101", "at": AT}, "main": {"state": "unsent"}}}


def test_unsent_update_stop_ignores_unopened_leg():
    unsent_reader_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    result = broker_for(client).update_stop("key", "XAUUSD", "short", 3753.238)
    assert result["confirmed"] is True
    assert client.calls == 0


def test_unsent_unmatched_positions_does_not_claim_other_pid():
    unsent_reader_row()
    client = Client()
    client.positions = [position("101"), position("102")]
    assert [item["position_id"] for item in broker_for(client).unmatched_positions()] == ["102"]


def test_unsent_runner_close_fields_omits_unsent():
    from backend.app.unified_orders import _runner_close_fields
    unsent_reader_row()
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        fields = _runner_close_fields(row, {(ACCOUNT, "101"): {"volume": "0.01"}})
    assert [(part["name"], part["status"]) for part in fields["split_parts"]] == [("tp1", "open")]


def test_unsent_approval_does_not_search_unsent(monkeypatch, capsys):
    import sys

    from backend.app import runner_approval
    make_row(legacy=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        row.execution_plan = plan
    client = Client()
    client.api.use_access_point = lambda: None
    monkeypatch.setattr(runner_approval.ExnessReadOnly, "from_env", lambda: client.api)
    monkeypatch.setattr(runner_approval, "ExnessDemoClient", lambda api, manage_only: client)
    monkeypatch.setattr(runner_approval.ExnessDemoBroker, "candidates", lambda *args, **kwargs: [])
    monkeypatch.setattr(sys, "argv", ["runner_approval", "pending", "--account", ACCOUNT])
    runner_approval.main()
    output = capsys.readouterr().out
    assert '"leg": "main"' in output and '"leg": "tp1"' not in output


def test_unsent_notification_does_not_count_unopened_leg(monkeypatch):
    from backend.app import notifications as notice
    messages = []
    monkeypatch.setattr(notice, "queue", lambda session, key, message: messages.append(message))
    pos = {"id": "test", "venue": "exness", "account": ACCOUNT, "symbol": "XAUUSD", "side": "short",
           "strategy": "test", "size": 1, "risk": 1, "entry": 3700,
           "execution_plan": {"exness_legs": {"tp1": {"state": "accepted"}, "main": {"state": "unsent"}}},
           "leg_summaries": {"tp1": {"pnl": 1}}}
    notice.notify_runner_close(None, pos, 1, "broker_exit", AT)
    assert "PnL từng phần" not in messages[0]


def test_unsent_recover_tp1_ignores_unopened_third_leg(monkeypatch):
    unsent_reader_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"] = {"state": "accepted", "pid": "102"}
        plan["exness_legs"]["tp2"] = {"state": "unsent"}
        row.execution_plan = plan
    calls = []
    monkeypatch.setattr(runner, "_apply_trailing_stop", lambda *args, **kwargs: calls.append(args[1]))
    with db.Session() as session:
        pos = dict(session.execute(select(runner.POS).where(runner.POS.c.id == "pending")).mappings().one())
    found = {"complete": True, "closed": False, "leg_ids": {"tp1": "101", "main": "102"},
             "open_ids": {"102"}, "leg_summaries": {"tp1": {"pid": "101", "tp1_at_target": True}}}
    runner._recover_exness_tp1(pos, found, broker_for(Client()), AT)
    assert len(calls) == 1 and state()[2]["tp1_done"] is True


@pytest.mark.parametrize("parts", [2, 3])
@pytest.mark.parametrize("expired", [False, True])
def test_dynamic_recover_all_unsent_retries_or_cancels(parts, expired, monkeypatch):
    from backend.app.db import RunnerEvaluation
    event = dynamic_row(parts)
    event["id"] = "event"
    with db.Session.begin() as session:
        session.add(RunnerEvaluation(id="event", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                    strategy="test", strategy_version="v1", timeframe=14400, candle_close=AT - 10,
                    idempotency_key="evaluation-key", status="working", phase="start", lease_until=0,
                    position_id="pending"))
    client = DynamicClient(pre_error=True)
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    assert not client.sent and all(leg["state"] == "unsent" for leg in state()[2]["exness_legs"].values())
    with db.Session() as session:
        assert session.get(RunnerEvaluation, "event").phase == "start"
    calls = []
    def context(pos, ev):
        calls.append(pos["id"])
        return {"conversion": 1.0}
    monkeypatch.setattr(runner, "_check_entry_exposure", lambda *args: None)
    runner.recover(ACCOUNT, broker, AT + (14400 if expired else 1), entry_context=context)
    assert state()[0] == ("cancelled" if expired else "open")
    assert len(client.sent) == (0 if expired else parts)
    assert calls == ([] if expired else ["pending"])
    runner.recover(ACCOUNT, broker, AT + 14431)
    assert len(client.sent) == (0 if expired else parts)


@pytest.mark.parametrize("rejected", [False, True])
def test_recover_unsent_requires_risk_context(rejected):
    from backend.app.db import RunnerEvaluation
    event = dynamic_row()
    event["id"] = "event"
    with db.Session.begin() as session:
        session.add(RunnerEvaluation(id="event", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                    strategy="test", strategy_version="v1", timeframe=14400, candle_close=AT - 10,
                    idempotency_key="evaluation-key", status="working", phase="start", lease_until=0,
                    position_id="pending"))
    client = DynamicClient(pre_error=True)
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    runner.recover(ACCOUNT, broker, AT + 1)
    assert state()[0] == "pending" and not client.sent
    if rejected:
        def reject(pos, ev):
            raise runner.AdmissionRejected("risk rejected")
        runner.recover(ACCOUNT, broker, AT + 2, entry_context=reject)
        assert state()[0] == "cancelled" and not client.sent


def test_unsent_legacy_approval_uses_only_sent_leg(monkeypatch):
    make_row(legacy=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        row.execution_plan = plan
    broker = broker_for(Client())
    monkeypatch.setattr(broker, "find_order", lambda *args, **kwargs: {
        "complete": True, "closed": False, "open_ids": {"101"}})
    monkeypatch.setattr(runner, "_adopt", lambda *args: {"status": "opened"})
    assert runner.approve_legacy_position("pending", "101", broker, AT)["status"] == "opened"
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"exness_legs": {"main": {"state": "unsent"}}}
    with pytest.raises(ValueError, match="Not an unresolved"):
        runner.approve_legacy_position("pending", "101", broker, AT)


def test_unsent_retry_replaces_manifest_and_clears_skipped():
    event = dynamic_row(size=3)
    client = DynamicClient(pre_error=True)
    broker = broker_for(client)
    runner._submit(event, broker, AT)
    assert state()[2]["tp1_skipped"] is True
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.size = 6
    event["phase"] = "submitting"
    runner._submit(event, broker, AT + 1)
    assert len(client.sent) == 3 and "tp1_skipped" not in state()[2]
    assert state()[0] == "open"


def test_adopt_waits_when_known_sent_leg_is_not_resolved():
    make_row()
    with db.Session() as session:
        pos = dict(session.execute(select(runner.POS).where(runner.POS.c.id == "pending")).mappings().one())
    found = {"unresolved": [], "known_complete": False, "complete": False,
             "closed": False, "open_ids": {"101"}, "leg_ids": {"main": "101"}}
    assert runner._adopt({"id": None}, pos, found, AT + 31)["status"] == "retry"


def test_exness_unresolved_leg_retains_risk():
    pos = {"status": "open", "side": "long", "entry": 100, "stop": 101, "stop_on_broker": True,
           "execution_plan": {"exness_legs": {"tp1": {"state": "accepted", "pid": "101"},
                                                "main": {"state": "submitting"}}}}
    assert runner._is_be_locked(pos) is False
    pos["execution_plan"]["exness_legs"]["main"]["state"] = "unsent"
    assert runner._is_be_locked(pos) is True


@pytest.mark.parametrize("side,target", [("short", "3500.000"), ("long", "3800.000")])
def test_closed_tp2_at_target_notifies_while_main_unresolved(side, target):
    make_row()
    request = {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": target}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status, row.broker_order_id, row.opened_at = "open", "102", AT
        row.side = side
        row.execution_plan = {"exness_legs": {"tp2": {"state": "accepted", "pid": "102", "at": AT,
                                                         "request": request},
            "main": {"state": "submitting", "at": AT, "before_ids": [], "request": request}}}
    def history(api, kind, start, end):
        if kind != "deals":
            return iter(())
        common = {"position_id": "102", "instrument": "XAUUSD", "volume": "0.01", "swap": 0, "commission": 0}
        return iter([{"deal": {**common, "deal_id": "1", "type": "open", "direction": "sell" if side == "short" else "buy"}},
                     {"deal": {**common, "deal_id": "2", "type": "close", "price": target,
                               "profit": 10, "event_time": AT + 10}}])
    client = Client()
    broker = broker_for(client, history)
    found = broker.find_order("key")
    assert found["unresolved"] == ["main"] and found["leg_summaries"]["tp2"]["at_target"] is True
    assert found["leg_summaries"]["tp2"]["tp1_at_target"] is False
    runner.recover(ACCOUNT, broker, AT + 20)
    runner.recover(ACCOUNT, broker, AT + 21)
    assert state()[0] == "open"
    assert notifications().count("runner:pending:leg:tp2:close") == 1


def test_exness_three_closed_legs_pnl_and_notifications_once():
    make_row()
    legs = {name: {"pid": pid, "state": "accepted", "at": AT,
                   "request": {"volume": "0.01", "stop_loss_price": "3753.238", "take_profit_price": "3500.000"}}
            for name, pid in (("tp1", "101"), ("tp2", "102"), ("main", "103"))}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status, row.broker_order_id, row.opened_at = "open", "103", AT
        row.execution_plan = {"exness_legs": legs, "split_legs": True}
    def history(api, kind, start, end):
        if kind != "deals":
            return
        for index, (name, leg) in enumerate(legs.items(), 1):
            pid = leg["pid"]
            common = {"position_id": pid, "instrument": "XAUUSD", "volume": "0.01", "swap": 0, "commission": 0}
            yield {"deal": {**common, "deal_id": pid + "1", "type": "open", "direction": "sell"}}
            yield {"deal": {**common, "deal_id": pid + "2", "type": "close", "price": "3500.000",
                            "profit": 10 * index, "event_time": AT + index}}
    broker = broker_for(Client(), history)
    runner.recover(ACCOUNT, broker, AT + 20)
    runner.recover(ACCOUNT, broker, AT + 21)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed" and row.net_pnl == pytest.approx(60)
        keys = [item.id for item in session.scalars(select(PaperNotification)).all()]
    assert sorted(keys) == sorted(["runner:pending:leg:tp1:close", "runner:pending:leg:tp2:close", "runner:pending:close"])


class ClosingClient(Client):
    def __init__(self):
        super().__init__()
        self.is_live = False
        self.positions = [position("101"), position("103")]
        self.orders = [protection("101"), protection("103")]
        self.deleted = []
        self.opened = {"101", "103"}
        self.closed = set()
        self.timeout = False

    def mutate(self, method, key, **kwargs):
        assert method == "DELETE"
        pid = kwargs["position_id"]
        kwargs["on_submit"]({"submitted_at": AT})
        self.deleted.append(pid)
        if self.timeout:
            raise TimeoutError("unknown")
        self.closed.add(pid)
        self.positions = [row for row in self.positions if row["position_id"] != pid]
        self.orders = [row for row in self.orders if row["position_id"] != pid]
        return {"status": "accepted"}

    def history(self, api, kind, start, end):
        if kind != "deals":
            return iter(())
        rows = []
        for pid in self.opened:
            common = {"position_id": pid, "instrument": "XAUUSD", "volume": "0.01"}
            rows.append({"deal": {**common, "deal_id": pid + "1", "type": "open", "direction": "sell"}})
            if pid in self.closed:
                rows.append({"deal": {**common, "deal_id": pid + "2", "type": "close", "price": "3575.402",
                                      "profit": 10, "commission": 0, "swap": 0}})
        return iter(rows)

    def show_main(self):
        self.opened.add("102")
        self.positions.append(position("102", delta=181, comment="key"))
        self.orders.append(protection("102"))


def closing_three_legs():
    unopened_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["before_ids"] = ["101", "103"]
        plan["exness_legs"]["tp2"] = {**plan["exness_legs"]["tp1"], "pid": "103"}
        row.execution_plan = plan
    return ClosingClient()


def closing_broker(client):
    return ExnessDemoBroker(client, None, client.history)


def test_closing_unresolved_leg_appears_then_closes_with_pnl():
    client = closing_three_legs()
    runner.close_position("pending", "manual", closing_broker(client), AT)
    assert set(client.deleted) == {"101", "103"}
    assert state()[0] == "closing"
    client.show_main()
    for now in (AT + 200, AT + 201):
        runner.recover(ACCOUNT, closing_broker(client), now)
    assert client.deleted.count("102") == 1
    assert sorted(client.deleted) == ["101", "102", "103"]
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed"
        assert row.net_pnl == pytest.approx(30)


def test_closing_unresolved_leg_never_opens():
    client = closing_three_legs()
    runner.close_position("pending", "manual", closing_broker(client), AT)
    for now in (AT + 900, AT + 1200, AT + 1500, AT + 1501):
        runner.recover(ACCOUNT, closing_broker(client), now)
    assert sorted(client.deleted) == ["101", "103"]
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed"
        assert row.execution_plan["exness_legs"]["main"]["state"] == "not_opened"
        assert row.net_pnl == pytest.approx(20)


def test_closing_restart_before_and_after_unknown_delete():
    client = closing_three_legs()
    runner.close_position("pending", "manual", closing_broker(client), AT)
    client.show_main()
    broker = closing_broker(client)
    original_close = broker.close
    broker.close = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("restart before DELETE"))
    runner.recover(ACCOUNT, broker, AT + 200)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    assert "102" not in client.deleted
    broker.close = original_close
    client.timeout = True
    runner.recover(ACCOUNT, closing_broker(client), AT + 201)
    runner.recover(ACCOUNT, closing_broker(client), AT + 202)
    assert sorted(client.deleted) == ["101", "102", "103"]
    assert state()[0] == "closing"


def test_closing_restores_not_opened_then_deletes_once():
    client = closing_three_legs()
    client.timeout = True
    runner.close_position("pending", "manual", closing_broker(client), AT)
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, closing_broker(client), now)
    assert state()[2]["exness_legs"]["main"]["state"] == "not_opened"
    client.show_main()
    client.timeout = False
    runner.recover(ACCOUNT, closing_broker(client), AT + 1600)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1601)
    assert client.deleted.count("102") == 1
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    client.closed.update(("101", "103"))
    client.positions.clear()
    client.orders.clear()
    runner.recover(ACCOUNT, closing_broker(client), AT + 1602)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed"
        assert row.net_pnl == pytest.approx(30)


def test_closing_does_not_claim_or_delete_other_position():
    client = closing_three_legs()
    runner.close_position("pending", "manual", closing_broker(client), AT)
    client.show_main()
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                                   strategy="other", side="short", status="closed", size=1,
                                   entry=3700, stop=3753.238, target=3575.402, risk=53.238,
                                   notional=3700, order_id="other", broker_order_id="102", execution_plan={}))
    runner.recover(ACCOUNT, closing_broker(client), AT + 200)
    assert not state()[2]["exness_legs"]["main"].get("pid")
    assert "102" not in client.deleted


def test_closing_target_hit_never_patches_or_marks_tp():
    client = closing_three_legs()
    client.closed.add("101")
    client.positions = [row for row in client.positions if row["position_id"] != "101"]
    client.orders = [row for row in client.orders if row["position_id"] != "101"]
    with db.Session.begin() as session:
        session.get(RunnerPosition, "pending").status = "closing"
    runner.recover(ACCOUNT, closing_broker(client), AT + 200)
    assert not state()[2].get("tp1_done")
    assert client.deleted == ["103"]


@pytest.mark.parametrize("manifest", [False, True])
def test_closing_single_and_legacy_do_not_add_reconcile_reads(manifest):
    client = closing_three_legs()
    client.timeout = True
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"exness_legs": {"main": {"pid": "101", "state": "accepted"}}} if manifest else {}
        row.broker_order_id = "101"
    counts = {"snapshot": 0, "history": 0}
    original_snapshot, original_history = client.snapshot, client.history
    def snapshot():
        counts["snapshot"] += 1
        return original_snapshot()
    def history(*args):
        counts["history"] += 1
        return original_history(*args)
    client.snapshot = snapshot
    broker = ExnessDemoBroker(client, None, history)
    broker.unmatched_positions = lambda: []
    runner.close_position("pending", "manual", broker, AT)
    expected = dict(counts)
    counts.update(snapshot=0, history=0)
    runner.recover(ACCOUNT, broker, AT + 1)
    assert counts == expected
    assert client.deleted == ["101"]


def test_closing_save_conflict_still_closes_known_legs(monkeypatch):
    client = closing_three_legs()
    client.show_main()
    with db.Session.begin() as session:
        session.get(RunnerPosition, "pending").status = "closing"
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                                   strategy="other", side="short", status="closed", size=1, entry=3700,
                                   stop=3753.238, target=3575.402, risk=53.238, notional=3700,
                                   order_id="other", broker_order_id="102", execution_plan={}))
    broker = closing_broker(client)
    original = broker.find_order
    first = True
    def find_order(key):
        nonlocal first
        found = original(key)
        if first:
            first = False
            found["leg_ids"]["main"] = "102"
        return found
    broker.find_order = find_order
    runner.recover(ACCOUNT, broker, AT + 200)
    assert sorted(client.deleted) == ["101", "103"]
    assert not state()[2]["exness_legs"]["main"].get("pid")


def test_closing_single_unsaved_leg_is_found_and_deleted():
    client = closing_three_legs()
    client.positions = [position("102", delta=181, comment="key")]
    client.orders = [protection("102")]
    client.opened = {"102"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "closing"
        row.broker_order_id = None
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"] = {"main": plan["exness_legs"]["main"]}
        plan["exness_legs"]["main"]["before_ids"] = []
        row.execution_plan = plan
    runner.recover(ACCOUNT, closing_broker(client), AT + 200)
    assert client.deleted == ["102"]
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


def manual_retry_setup(monkeypatch):
    from backend.app import manual_close
    monkeypatch.setenv("APP_PASSWORD", "test")
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setattr(manual_close.time, "time", lambda: AT + 200)
    client = closing_three_legs()
    client.timeout = True
    runner.close_position("pending", "manual", closing_broker(client), AT)
    manual_close.request_recheck("pending")
    runner.recover(ACCOUNT, closing_broker(client), AT + 200)
    return client, manual_close


def test_unresolved_manual_recheck_and_retry(monkeypatch):
    from backend.app.unified_orders import _runner_close_fields
    client, manual_close = manual_retry_setup(monkeypatch)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        check = row.execution_plan["manual_recheck"]
        assert check["state"] == "open" and check["open_ids"] == ["101", "103"]
        assert check["unresolved"] == ["main"]
        assert _runner_close_fields(row, {})["manual_close"]["recheck"]["unresolved"] == ["main"]
        token = check["token"]
    manual_close.confirm_retry("pending", manual_close.RetryConfirmation(token=token))
    runner.recover(ACCOUNT, closing_broker(client), AT + 201)
    runner.recover(ACCOUNT, closing_broker(client), AT + 202)
    assert client.deleted.count("101") == client.deleted.count("103") == 2


def test_unresolved_retry_changed_when_main_appears(monkeypatch):
    client, manual_close = manual_retry_setup(monkeypatch)
    token = state()[2]["manual_recheck"]["token"]
    manual_close.confirm_retry("pending", manual_close.RetryConfirmation(token=token))
    client.show_main()
    runner.recover(ACCOUNT, closing_broker(client), AT + 201)
    assert state()[2]["manual_recheck"]["state"] == "changed"
    assert sorted(client.deleted) == ["101", "103"]
    runner.recover(ACCOUNT, closing_broker(client), AT + 202)
    runner.recover(ACCOUNT, closing_broker(client), AT + 203)
    assert sorted(client.deleted) == ["101", "102", "103"]


def test_unresolved_recheck_with_no_known_open_is_unavailable(monkeypatch):
    from backend.app import manual_close
    monkeypatch.setenv("APP_PASSWORD", "test")
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", ACCOUNT)
    client = closing_three_legs()
    runner.close_position("pending", "manual", closing_broker(client), AT)
    manual_close.request_recheck("pending")
    runner.recover(ACCOUNT, closing_broker(client), AT + 200)
    check = state()[2]["manual_recheck"]
    assert check["state"] == "unavailable" and check["unresolved"] == ["main"]


def test_recheck_excludes_unstored_discovered_pid(monkeypatch):
    from backend.app import manual_close
    monkeypatch.setenv("APP_PASSWORD", "test")
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", ACCOUNT)
    client = closing_three_legs()
    client.timeout = True
    runner.close_position("pending", "manual", closing_broker(client), AT)
    client.show_main()
    manual_close.request_recheck("pending")
    runner.recover(ACCOUNT, closing_broker(client), AT + 200)
    check = state()[2]["manual_recheck"]
    assert check["state"] == "open" and check["open_ids"] == ["101", "103"]
    assert set(check["open_volumes"]) == {"101", "103"}


def approval_command(monkeypatch, client, *arguments, history=None, now=AT + 1600):
    import sys

    from backend.app import runner_approval
    client.api.use_access_point = lambda: None
    monkeypatch.setattr(runner_approval.ExnessReadOnly, "from_env", lambda: client.api)
    monkeypatch.setattr(runner_approval, "ExnessDemoClient", lambda api, manage_only: client)
    monkeypatch.setattr(runner_approval, "history", history or (lambda *_: iter(())))
    monkeypatch.setattr(runner_approval.time, "time", lambda: now)
    monkeypatch.setattr(client, "mutate", lambda *args, **kwargs: pytest.fail("approval must not mutate"))
    monkeypatch.setattr(sys, "argv", ["runner_approval", "pending", "--account", ACCOUNT, "--leg", "main", *arguments])
    return runner_approval.main()


def test_leg_approval_via_main_accepts_different_protection(monkeypatch):
    unopened_row()
    client = Client()
    client.positions = [position(), position("102", delta=181)]
    client.orders = [protection(), protection("102", stop="3800", target="3400")]
    approval_command(monkeypatch, client, "--approve", "102")
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


@pytest.mark.parametrize("case", ["volume", "direction", "symbol", "before", "response", "claimed"])
def test_leg_approval_rejects_wrong_identity(monkeypatch, case):
    unopened_row()
    client = Client()
    changes = {"volume": "0.02"} if case == "volume" else {"direction": "buy"} if case == "direction" else {"instrument": "EURUSD"} if case == "symbol" else {}
    client.positions = [position(), position("102", delta=181, **changes)]
    client.orders = [protection()]
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        if case == "before":
            plan["exness_legs"]["main"]["before_ids"] = ["102"]
        if case == "response":
            plan["exness_legs"]["main"]["response_pid"] = "999"
        row.execution_plan = plan
        if case == "claimed":
            session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="other",
                                       side="short", status="closed", size=1, entry=3700, stop=3753, target=3500,
                                       risk=1, notional=1, order_id="other", broker_order_id="102", execution_plan={}))
    before = deepcopy(state()[2])
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--approve", "102")
    assert state()[2] == before


@pytest.mark.parametrize("status", ["pending", "open", "closing"])
def test_leg_not_opened_via_main(monkeypatch, status):
    unopened_row(pending=status == "pending")
    client = Client()
    if status != "pending":
        client.positions, client.orders = [position()], [protection()]
    with db.Session.begin() as session:
        session.get(RunnerPosition, "pending").status = status
    approval_command(monkeypatch, client, "--not-opened")
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.execution_plan["exness_legs"]["main"]["state"] == "not_opened"
        assert row.size == pytest.approx(1 if status == "pending" else 0.5)


def test_leg_not_opened_excludes_only_complete_evidence(monkeypatch):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position(), position("999", delta=400)], [protection()]
    before = deepcopy(state()[2])
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--not-opened")
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--not-opened", "--exclude", "999", "--exclude", "888")
    assert state()[2] == before
    approval_command(monkeypatch, client, "--not-opened", "--exclude", "999")
    assert state()[2]["exness_legs"]["main"]["state"] == "not_opened"


def test_leg_not_opened_rejects_early_and_own_comment(monkeypatch):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position(), position("999", delta=400, comment="key")], [protection()]
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--not-opened", "--exclude", "999", now=AT + 899)
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--not-opened", "--exclude", "999")
    assert state()[2]["exness_legs"]["main"]["state"] == "submitting"


def test_leg_approve_restores_exposure_once(monkeypatch):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, broker_for(client), now)
    client.positions.append(position("102", delta=181))
    approval_command(monkeypatch, client, "--approve", "102")
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--approve", "102")
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert (row.size, row.risk, row.notional) == pytest.approx((1, 53.238, 3700))


def test_leg_approve_closing_then_deletes_once(monkeypatch):
    client = closing_three_legs()
    runner.close_position("pending", "manual", closing_broker(client), AT)
    client.show_main()
    mutate = client.mutate
    approval_command(monkeypatch, client, "--approve", "102")
    monkeypatch.setattr(client, "mutate", mutate)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1601)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1602)
    assert client.deleted.count("102") == 1


def test_leg_approval_rejects_read_error_and_race(monkeypatch):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position(), position("102", delta=181)], [protection()]
    before = deepcopy(state()[2])
    def failed(*args):
        raise OSError("offline")
    with pytest.raises(OSError):
        approval_command(monkeypatch, client, "--not-opened", history=failed)
    assert state()[2] == before
    changed = False
    def race(api, kind, start, end):
        nonlocal changed
        if not changed:
            changed = True
            with db.Session.begin() as session:
                row = session.get(RunnerPosition, "pending")
                plan = deepcopy(row.execution_plan)
                plan["exness_legs"]["main"]["clean_reads"] = 2
                row.execution_plan = plan
        return iter(())
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--approve", "102", history=race)
    assert not state()[2]["exness_legs"]["main"].get("pid")


def test_historical_restored_closed_leg_is_in_final_pnl():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, broker_for(client), now)
    closed_known = False
    def history(api, kind, start, end):
        if kind == "orders":
            return iter([{"order": {"position_id": "102", "comment": "key", "state": "filled", "order_type": "market"}}])
        stamp = datetime.fromtimestamp(AT + 10, timezone.utc).isoformat()
        rows = []
        for pid, closed in (("101", closed_known), ("102", True)):
            common = {"position_id": pid, "instrument": "XAUUSD", "volume": "0.01"}
            rows.append({"event_time": stamp, "deal": {**common, "deal_id": pid + "1", "type": "open", "direction": "sell"}})
            if closed:
                rows.append({"event_time": stamp, "deal": {**common, "deal_id": pid + "2", "type": "close", "price": "3500", "profit": 10, "commission": 0, "swap": 0}})
        return iter(rows)
    runner.recover(ACCOUNT, broker_for(client, history), AT + 1600)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    closed_known = True
    client.positions, client.orders = [], []
    runner.recover(ACCOUNT, broker_for(client, history), AT + 1601)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed" and row.net_pnl == pytest.approx(20)


def test_leg_inspection_does_not_write(monkeypatch, capsys):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position(), position("999", delta=400)], [protection()]
    before = deepcopy(state()[2])
    approval_command(monkeypatch, client)
    assert '"999"' in capsys.readouterr().out and state()[2] == before


def test_leg_not_opened_rejects_incomplete_and_response_pid(monkeypatch):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position(), {"position_id": "999", "instrument": "XAUUSD"}], [protection()]
    with pytest.raises(ValueError, match="thiếu trường"):
        approval_command(monkeypatch, client, "--not-opened", "--exclude", "999")
    client.positions = [position()]
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["response_pid"] = "999"
        row.execution_plan = plan
    with pytest.raises(ValueError, match="bằng chứng mạnh"):
        approval_command(monkeypatch, client, "--not-opened")
    assert state()[2]["exness_legs"]["main"]["state"] == "submitting"


def test_leg_not_opened_rejects_race(monkeypatch):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    changed = False
    def history(api, kind, start, end):
        nonlocal changed
        if not changed:
            changed = True
            with db.Session.begin() as session:
                row = session.get(RunnerPosition, "pending")
                plan = deepcopy(row.execution_plan)
                plan["exness_legs"]["main"]["pid"] = "102"
                row.execution_plan = plan
        return iter(())
    with pytest.raises(ValueError, match="thay đổi"):
        approval_command(monkeypatch, client, "--not-opened", history=history)
    assert state()[2]["exness_legs"]["main"]["state"] == "submitting"


def test_leg_approval_restores_pending_not_opened_without_reduction(monkeypatch):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].update(state="not_opened", not_opened_at=AT + 1500)
        row.execution_plan = plan
    client = Client()
    client.positions = [position("102", delta=181)]
    approval_command(monkeypatch, client, "--approve", "102")
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "pending" and row.size == pytest.approx(1)
        assert row.execution_plan["exness_legs"]["main"]["pid"] == "102"


def test_closing_restores_historical_comment_and_deletes_once():
    client = closing_three_legs()
    client.timeout = True
    runner.close_position("pending", "manual", closing_broker(client), AT)
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, closing_broker(client), now)
    client.show_main()
    client.positions[-1].pop("comment")
    client.timeout = False
    def history(api, kind, start, end):
        if kind == "orders":
            return iter([{"order": {"position_id": "102", "comment": "key", "state": "filled", "order_type": "market"}}])
        return client.history(api, kind, start, end)
    for now in (AT + 1600, AT + 1601):
        runner.recover(ACCOUNT, ExnessDemoBroker(client, None, history), now)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    assert client.deleted.count("102") == 1
    assert "last_history_at" not in state()[2]["exness_legs"]["main"]


def test_history_probe_runs_when_no_active_manifest_legs():
    unopened_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.broker_order_id = None
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        plan["exness_legs"]["main"].update(state="not_opened", not_opened_at=AT + 1500,
                                             unopened_reduction={"size": 0.5, "risk": 26.619, "notional": 1850})
        row.execution_plan = plan
        row.size, row.risk, row.notional = 0.5, 26.619, 1850
    client = Client()
    client.positions = [position("102", delta=181)]
    def history(api, kind, start, end):
        if kind == "orders":
            return iter([{"order": {"position_id": "102", "comment": "key", "state": "filled", "order_type": "market"}}])
        return iter(())
    runner.recover(ACCOUNT, broker_for(client, history), AT + 1600)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


def test_regression_strong_identity_survives_unprotected_candidate():
    make_row(response="102")
    client = Client()
    broker = broker_for(client)
    client.positions = [position("101"), position("102", comment=broker._leg_comment("key", "main"))]
    found = broker.find_order("key")
    assert found["leg_ids"] == {"main": "102"}
    assert found["unprotected"] is True


def test_regression_unopened_nonposition_deposit_is_ignored():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    broker = broker_for(client, lambda api, kind, start, end: iter([{"deal": {"type": "balance"}}]) if kind == "deals" else iter(()))
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        data = {column.name: getattr(row, column.name) for column in RunnerPosition.__table__.columns}
    assert broker.probe_unopened(data, data["execution_plan"]["exness_legs"]["main"], AT + 900)["clean"]


def test_regression_close_does_not_finalize_recovered_leg(monkeypatch):
    make_row()
    broker = broker_for(Client())
    monkeypatch.setattr(broker, "find_order", lambda *args: {"closed": True, "leg_ids": {}, "open_ids": set(), "recovered_legs": {"main": "102"}})
    assert not broker.close("key:close", "XAUUSD", "short", 1)["closed"]


def test_regression_unknown_known_pid_does_not_lock_risk():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "open"
        row.execution_plan = {"exness_legs": {"tp1": {"pid": "101"}, "main": {"pid": "102"}}}
    client = Client()
    client.positions, client.orders = [position("101")], [protection("101")]
    assert broker_for(client).find_order("key")["stop_attached"] is False


def test_regression_mark_closing_preserves_new_pid():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "open"
    with db.Session() as session:
        stale = session.execute(select(runner.POS).where(runner.POS.c.id == "pending")).mappings().first()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["pid"] = "102"
        row.execution_plan = plan
    with runner._locked(ACCOUNT) as conn:
        runner._mark_closing(conn, stale, "manual", AT)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


def test_regression_reserve_counts_unresolved_leg_risk(monkeypatch):
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "open"
        row.stop_on_broker = True
        row.stop = row.entry
    class Captured(Exception):
        pass
    def capture(engine, account, candidate, read, write, **kwargs):
        with engine.connect() as conn:
            exposures = read(conn)[1]
        assert exposures[0].risk == pytest.approx(53.238)
        raise Captured
    monkeypatch.setattr(runner, "admit", capture)
    event = {"account": ACCOUNT, "symbol": "EURUSD", "idempotency_key": "new", "candle_close": AT, "timeframe": 60}
    with pytest.raises(Captured):
        runner._reserve(event, {"side": "long", "entry": 1.1, "SL": 1.0, "size": 1}, "demo", {}, 1000, 1, {}, None, AT)


@pytest.mark.parametrize("kind,value", [("deals", {"type": "deposit"}), ("deals", {"type": "withdrawal"}),
                                        *[("orders", {"state": state}) for state in ("rejected", "cancelled", "canceled", "expired")]])
def test_unopened_ignores_nonposition_terminal_rows(kind, value):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    broker = broker_for(client, lambda api, actual, start, end: iter([{kind[:-1]: value}]) if actual == kind else iter(()))
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        data = {column.name: getattr(row, column.name) for column in RunnerPosition.__table__.columns}
    assert broker.probe_unopened(data, data["execution_plan"]["exness_legs"]["main"], AT + 900)["clean"]


@pytest.mark.parametrize("flags,accepted", [([], False), (["--exclude-order", "9"], False),
    (["--exclude-deal", "8"], False),
    (["--exclude-order", "9", "--exclude-deal", "8"], True),
    (["--exclude-order", "9", "--exclude-deal", "8", "--exclude-order", "7"], False),
    (["--exclude-order", "9", "--exclude-deal", "8", "--exclude-deal", "7"], False)])
def test_unopened_approval_excludes_unidentified_history(monkeypatch, flags, accepted):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    def history(api, kind, start, end):
        return iter([{"order": {"order_id": "9", "state": "unknown"}}] if kind == "orders" else [{"deal": {"deal_id": "8", "type": "open"}}])
    if accepted:
        approval_command(monkeypatch, client, "--not-opened", *flags, history=history)
        assert state()[2]["exness_legs"]["main"]["state"] == "not_opened"
    else:
        with pytest.raises(ValueError):
            approval_command(monkeypatch, client, "--not-opened", *flags, history=history)
        assert state()[2]["exness_legs"]["main"]["state"] != "not_opened"

@pytest.mark.parametrize("row,flags,accepted", [
    ({"order_id": "9", "state": "unknown", "comment": "own"}, ["--exclude-order", "9"], False),
    ({"order_id": "9", "state": "cancelled", "comment": "own"}, [], True),
    ({"state": "unknown"}, [], False),
])
def test_unopened_approval_snapshot_evidence(monkeypatch, row, flags, accepted):
    unopened_row()
    client = Client()
    broker = broker_for(client)
    row = {**row, "comment": broker._leg_comment("key", "main")} if row.get("comment") == "own" else row
    client.positions, client.orders = [position()], [protection(), row]
    if accepted:
        approval_command(monkeypatch, client, "--not-opened", *flags)
        assert state()[2]["exness_legs"]["main"]["state"] == "not_opened"
    else:
        with pytest.raises(ValueError):
            approval_command(monkeypatch, client, "--not-opened", *flags)

@pytest.mark.parametrize("status", ["open", "closing"])
def test_recover_unprotected_strong_identity_ignores_user_position(status):
    client = closing_three_legs()
    broker = closing_broker(client)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = status
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["response_pid"] = "102"
        row.execution_plan = plan
    client.opened.add("102")
    client.positions.extend([position("999"), position("102", comment=broker._leg_comment("key", "main"))])
    runner.recover(ACCOUNT, broker, AT + 200)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    assert "999" not in client.deleted
    if status == "open":
        assert state()[2]["notification_close_reason"] == "initial_sl_unconfirmed"
    assert "102" in client.deleted

@pytest.mark.parametrize("reason", ["manual", "channel_exit"])
def test_close_recovered_leg_appearing_before_close(reason):
    client = closing_three_legs()
    for now in (AT + 900, AT + 1200, AT + 1500):
        runner.recover(ACCOUNT, closing_broker(client), now)
    assert state()[2]["exness_legs"]["main"]["state"] == "not_opened"
    client.show_main()
    assert runner.close_position("pending", reason, closing_broker(client), AT + 1600)["status"] == "closing"
    for now in (AT + 1601, AT + 1602):
        runner.recover(ACCOUNT, closing_broker(client), now)
    assert sorted(client.deleted) == ["101", "102", "103"]
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed"
        assert row.net_pnl == pytest.approx(30)

@pytest.mark.parametrize("status", ["open", "closing"])
def test_excluded_history_allows_close_with_pnl(monkeypatch, status):
    client = closing_three_legs()
    if status == "closing":
        runner.close_position("pending", "manual", closing_broker(client), AT)
    def history(api, kind, start, end):
        if kind == "orders":
            return iter([{"order": {"order_id": "9", "state": "unknown"}}])
        return iter([{"deal": {"deal_id": "8", "type": "open"}}])
    mutate = client.mutate
    approval_command(monkeypatch, client, "--not-opened", "--exclude-order", "9", "--exclude-deal", "8", history=history)
    monkeypatch.setattr(client, "mutate", mutate)
    if status == "open":
        runner.close_position("pending", "manual", closing_broker(client), AT + 1601)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1602)
    assert sorted(client.deleted) == ["101", "103"]
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed"
        assert row.net_pnl == pytest.approx(20)

@pytest.mark.parametrize("manifest", [False, True])
def test_missing_known_leg_keeps_risk_for_legacy_and_manifest(manifest):
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status, row.broker_order_id, row.stop = "open", "101", row.entry
        row.execution_plan = ({"exness_legs": {"main": {"pid": "101"}, "tp1": {"pid": "102"}}}
                              if manifest else {"split_legs": True, "tp1_broker_order_id": "102"})
    client = Client()
    client.positions, client.orders = [position("101")], [protection("101", stop="3700")]
    found = broker_for(client).find_order("key")
    assert found["stop_attached"] is False
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        data = {column.name: getattr(row, column.name) for column in RunnerPosition.__table__.columns}
    data["stop_on_broker"] = found["stop_attached"]
    assert not runner._is_be_locked(data)
    assert data["risk"] == pytest.approx(53.238)

def test_unresolved_leg_does_not_hide_known_protection():
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    found = broker_for(client).find_order("key")
    assert found["unresolved"] == ["main"]
    assert found["known_complete"] and found["stop_attached"]

def test_inspection_prints_missing_order_and_deal(monkeypatch, capsys):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    def history(api, kind, start, end):
        return iter([{"order": {"order_id": "9", "state": "unknown"}}] if kind == "orders"
                    else [{"deal": {"deal_id": "8", "type": "open"}}])
    approval_command(monkeypatch, client, history=history)
    output = capsys.readouterr().out
    assert '"order_id": "9"' in output
    assert '"deal_id": "8"' in output


@pytest.mark.parametrize("identity", ["pid", "response_pid", "legacy", "missing_at"])
def test_pending_unprotected_eventually_managed(identity):
    make_row(response="102" if identity == "response_pid" else None)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        if identity == "legacy":
            row.execution_plan, row.broker_order_id = {}, "102"
        else:
            if identity != "response_pid":
                plan["exness_legs"]["main"]["pid"] = "102"
            if identity == "missing_at":
                plan["exness_legs"]["main"].pop("at")
            row.execution_plan = plan
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102", comment="key")], [], {"102"}
    for elapsed in (59, 60, 61, 1100, 1101):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
        if elapsed == 59:
            assert state()[0] == ("pending" if identity in ("pid", "response_pid") else "open")
        if elapsed == 60 and identity in ("pid", "response_pid"):
            assert state()[0] == "open"
    assert client.deleted.count("102") == (0 if identity in ("legacy", "missing_at") else 1)
    assert state()[0] == ("open" if identity in ("legacy", "missing_at") else "closed")


def test_pending_unprotected_sl_attaches_at_45():
    make_row(response="102")
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102", comment="key")], [], {"102"}
    runner.recover(ACCOUNT, closing_broker(client), AT + 30)
    assert state()[0] == "pending"
    client.orders = [protection("102")]
    runner.recover(ACCOUNT, closing_broker(client), AT + 45)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1100)
    assert state()[0] == "open" and client.deleted == []


@pytest.mark.parametrize("count", [2, 3])
def test_pending_multiple_legs_with_missing_sl_are_managed(count):
    make_row()
    client = ClosingClient()
    client.positions = [position(str(101 + index)) for index in range(count)]
    client.orders = [protection(str(101 + index)) for index in range(count - 1)]
    client.opened = {str(101 + index) for index in range(count)}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        leg = row.execution_plan["exness_legs"]["main"]
        row.execution_plan = {"exness_legs": {f"tp{index + 1}": {**leg, "pid": str(101 + index)}
                                                for index in range(count)}}
    runner.recover(ACCOUNT, closing_broker(client), AT + 60)
    assert state()[0] == "open"
    runner.recover(ACCOUNT, closing_broker(client), AT + 61)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1100)
    assert sorted(client.deleted) == sorted(client.opened)


def test_pending_claimed_pid_alerts_once_without_delete():
    make_row(response="102")
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="other", venue="exness", account=ACCOUNT, symbol="XAUUSD",
                                   strategy="other", side="short", status="closed", size=1,
                                   entry=3700, stop=3753.238, risk=53.238, notional=3700,
                                   order_id="other", broker_order_id="102"))
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102", comment="key")], [], {"102"}
    for elapsed in (299, 300, 1100):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert state()[0] == "pending" and client.deleted == []
    assert notifications().count("runner:pending-alert:pending") == 1


@pytest.mark.parametrize("reason", ["position changed during reconciliation", "recovered broker legs require reconciliation", "broker position already claimed"])
def test_pending_adopt_retry_alerts_once(monkeypatch, reason):
    make_row(response="102")
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102", comment="key")], [protection("102")], {"102"}
    monkeypatch.setattr(runner, "_adopt", lambda *args: {"status": "retry", "reason": reason})
    for elapsed in (299, 300, 1100):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
        if elapsed == 299:
            assert "runner:pending-alert:pending" not in notifications()
    assert state()[0] == "pending" and not client.deleted
    assert notifications().count("runner:pending-alert:pending") == 1


def test_pending_restores_not_opened_leg_before_adoption():
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["state"] = "not_opened"
        plan["exness_legs"]["main"]["not_opened_at"] = AT + 900
        plan["exness_legs"]["tp1"]["pid"] = "101"
        row.execution_plan = plan
    client = ClosingClient()
    client.positions = [position("101"), position("102", comment="key")]
    client.orders = [protection("101"), protection("102")]
    client.opened = {"101", "102"}
    for elapsed in (1000, 1001, 1002):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert state()[0] == "open"
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    assert not client.deleted


@pytest.mark.parametrize("identity", ["legacy", "missing_at"])
def test_pending_retry_without_leg_time_alerts_once(monkeypatch, identity):
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].pop("at")
        row.execution_plan = {} if identity == "legacy" else plan
        row.broker_order_id = "102"
        session.add(db.RunnerEvaluation(id="ev", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                                        strategy_version="1", timeframe=60, candle_close=AT, idempotency_key="key",
                                        status="working", position_id="pending"))
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102", comment="key")], [], {"102"}
    monkeypatch.setattr(runner, "_adopt", lambda *args: {"status": "retry", "reason": "broker position already claimed"})
    for elapsed in (299, 300, 1100):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
        if elapsed == 299:
            assert "runner:pending-alert:pending" not in notifications()
    assert state()[0] == "pending" and not client.deleted
    assert notifications().count("runner:pending-alert:pending") == 1


def test_pending_open_unprotected_leg_with_unresolved_sibling_is_closed():
    unopened_row(pending=True)
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("101", comment="key")], [], {"101"}
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"]["pid"] = "101"
        row.execution_plan = plan
    for elapsed in (29, 30, 31, 1100):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert state()[0] != "pending"
    assert client.deleted == ["101"]


def test_regression_pending_unopened_late_position_not_cancelled():
    make_row(response="102")
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["state"] = "not_opened"
        row.execution_plan = plan
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102", comment="key")], [], {"102"}
    runner.recover(ACCOUNT, closing_broker(client), AT + 1100)
    assert state()[0] == "pending"
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


def test_regression_unsent_does_not_send_pending_alert():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"exness_legs": {"main": {"state": "unsent"}}}
        session.add(db.RunnerEvaluation(id="ev", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                                        strategy_version="1", timeframe=60, candle_close=AT, idempotency_key="key",
                                        status="working", position_id="pending", phase="start", lease_until=AT + 5000))
    client = Client()
    client.error = True
    runner.recover(ACCOUNT, broker_for(client), AT + 1100)
    assert "runner:pending-alert:pending" not in notifications()


def test_regression_pending_closed_leg_does_not_hide_recovered_leg():
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"]["pid"] = "101"
        plan["exness_legs"]["main"].update(state="not_opened", response_pid="102")
        row.execution_plan = plan
    client = ClosingClient()
    client.opened, client.closed = {"101", "102"}, {"101"}
    client.positions, client.orders = [position("102", comment="key")], [protection("102")]
    runner.recover(ACCOUNT, closing_broker(client), AT + 1100)
    assert state()[0] == "pending"
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"


def test_regression_malformed_position_keeps_unmatched_alert(caplog):
    client = Client()
    client.positions = [{"instrument": "XAUUSD"}, position("102")]
    runner.recover(ACCOUNT, broker_for(client), AT + 10)
    with db.Session() as session:
        assert any("chưa biết vị thế Exness" in item.message for item in session.scalars(select(PaperNotification)))
    assert "Incomplete Exness position" in caplog.text


@pytest.mark.parametrize("case", ["error", "ambiguous", "clean"])
def test_pending_unopened_cancel_recheck(case):
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["state"] = "not_opened"
        row.execution_plan = plan
    client = Client()
    client.error = case == "error"
    if case == "ambiguous":
        client.positions = [position("999")]
    runner.recover(ACCOUNT, broker_for(client), AT + 1100)
    assert state()[0] == ("cancelled" if case == "clean" else "pending")
    if case != "clean":
        assert notifications().count("runner:pending-alert:pending") == 1


def test_pending_late_leg_without_sl_is_closed_once():
    make_row(response="102")
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"]["state"] = "not_opened"
        row.execution_plan = plan
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102", comment="key")], [], {"102"}
    for elapsed in (1100, 1101, 1102, 1103):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert client.deleted == ["102"]
    assert state()[0] == "closed"


def test_late_position_arrives_after_settlement(monkeypatch):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        plan["exness_legs"]["main"].update(clean_reads=2, last_probe_at=AT + 1200, response_pid="102")
        row.execution_plan = plan
    client = ClosingClient()
    client.positions, client.orders, client.opened = [], [], set()
    broker = closing_broker(client)
    original = broker.probe_unopened
    def probe(pos, leg, now, **kwargs):
        result = original(pos, leg, now, **kwargs)
        if not kwargs:
            client.positions = [position("102", comment="key")]
            client.opened = {"102"}
        return result
    monkeypatch.setattr(broker, "probe_unopened", probe)
    runner.recover(ACCOUNT, broker, AT + 1500)
    assert state()[0] == "pending"
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    assert client.deleted == []


@pytest.mark.parametrize("manifest", [True, False])
def test_no_post_alert_waits_for_actual_submission(manifest):
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"exness_legs": {"main": {"state": "unsent"}}} if manifest else {}
        session.add(db.RunnerEvaluation(id="ev", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                                        strategy_version="1", timeframe=60, candle_close=AT, idempotency_key="key",
                                        status="working", position_id="pending", phase="start", lease_until=AT + 5000))
    client = Client()
    client.error = True
    for elapsed in (299, 300, 1100):
        runner.recover(ACCOUNT, broker_for(client), AT + elapsed)
    assert "runner:pending-alert:pending" not in notifications()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {"exness_legs": {"main": {"state": "submitting", "at": AT + 1100}}}
    for elapsed in (1399, 1400, 1700):
        runner.recover(ACCOUNT, broker_for(client), AT + elapsed)
        if elapsed == 1399:
            assert "runner:pending-alert:pending" not in notifications()
    assert notifications().count("runner:pending-alert:pending") == 1


def test_pending_recovered_leg_closed_pnl_includes_closed_sibling():
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"]["pid"] = "101"
        plan["exness_legs"]["main"].update(state="not_opened", response_pid="102")
        row.execution_plan = plan
    client = ClosingClient()
    client.opened, client.closed = {"101", "102"}, {"101"}
    client.positions, client.orders = [position("102", comment="key")], [protection("102")]
    for elapsed in (1100, 1101, 1102):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert state()[0] == "open"
    runner.close_position("pending", "manual", closing_broker(client), AT + 1103)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1104)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed" and row.net_pnl == pytest.approx(20)
    assert client.deleted == ["102"]


def test_staging_without_post_does_not_consume_alert():
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.status = "staging"
        row.execution_plan = {"expires_at": AT + 5000}
        session.add(db.RunnerEvaluation(id="ev", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                                        strategy_version="1", timeframe=60, candle_close=AT, idempotency_key="key",
                                        status="working", position_id="pending", phase="start", lease_until=AT + 5000))
    client = Client()
    for elapsed in (299, 300, 1100):
        runner.recover(ACCOUNT, broker_for(client), AT + elapsed)
    assert "runner:pending-alert:pending" not in notifications()
    assert client.calls == 0


def test_pending_late_recovery_never_deletes_user_position():
    make_row(response="102")
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["main"].update(state="not_opened", before_ids=["999"])
        row.execution_plan = plan
    client = ClosingClient()
    client.positions = [position("102", comment="key"), position("999")]
    client.orders, client.opened = [], {"102", "999"}
    for elapsed in (1100, 1101, 1102, 1103):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert client.deleted == ["102"]
    assert client.calls == 0
    assert any(row["position_id"] == "999" for row in client.positions)


def test_old_signal_then_real_submit_timeout_alerts_once(monkeypatch):
    make_row()
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        row.execution_plan = {}
        session.add(db.RunnerEvaluation(id="ev", venue="exness", account=ACCOUNT, symbol="XAUUSD", strategy="test",
                                        strategy_version="1", timeframe=14400, candle_close=AT, idempotency_key="key",
                                        status="working", position_id="pending", phase="start", lease_until=AT + 5000))
    client = Client()
    client.error = True
    for elapsed in (299, 300, 1100):
        runner.recover(ACCOUNT, broker_for(client), AT + elapsed)
    assert "runner:pending-alert:pending" not in notifications()
    client.error = False
    def timeout(method, key, body, **kwargs):
        kwargs["on_submit"]({"submitted_at": AT + 1100})
        client.calls += 1
        raise TimeoutError("unknown")
    monkeypatch.setattr(client, "mutate", timeout)
    event = {"id": "ev", "position_id": "pending", "candle_close": AT, "timeframe": 14400}
    assert runner._submit(event, broker_for(client), AT + 1100)["status"] == "retry"
    for elapsed in (1399, 1400, 1700):
        runner.recover(ACCOUNT, broker_for(client), AT + elapsed)
        if elapsed == 1399:
            assert "runner:pending-alert:pending" not in notifications()
    assert notifications().count("runner:pending-alert:pending") == 1
    assert client.calls == 1


def test_pending_not_opened_approval_then_late_position(monkeypatch):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent", "request": plan["exness_legs"]["main"]["request"]}
        row.execution_plan = plan
    client = ClosingClient()
    client.positions, client.orders, client.opened = [], [], set()
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened")
    assert state()[2]["exness_legs"]["main"]["state"] == "not_opened"
    client.positions = [position("102", comment="key")]
    client.opened = {"102"}
    for elapsed in (1601, 1602, 1603, 1604):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert state()[0] == "closed"
    assert client.deleted == ["102"]
    assert client.calls == 0


def test_g_owner_exclusion_survives_pending_recheck(monkeypatch):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        row.execution_plan = plan
    client = Client()
    client.positions = [position("999")]
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened", "--exclude", "999")
    runner.recover(ACCOUNT, broker_for(client), AT + 1601)
    assert state()[0] == "cancelled"
    assert client.calls == 0 and client.positions[0]["position_id"] == "999"


@pytest.mark.parametrize("value", [None, ""])
def test_d_missing_deal_type_is_ambiguous(value):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    broker = broker_for(client, lambda api, kind, start, end: iter([{"deal": {"deal_id": "8", "type": value}}]) if kind == "deals" else iter(()))
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        data = {column.name: getattr(row, column.name) for column in RunnerPosition.__table__.columns}
    assert not broker.probe_unopened(data, data["execution_plan"]["exness_legs"]["main"], AT + 900)["clean"]


@pytest.mark.parametrize("kind", ["order", "deal"])
def test_e_same_id_partial_rows_can_be_excluded(monkeypatch, kind):
    unopened_row()
    client = Client()
    client.positions, client.orders = [position()], [protection()]
    row = {f"{kind}_id": "9", "instrument": "XAUUSD", "direction": "sell"}
    if kind == "deal":
        row["type"] = "open"
    if kind == "order":
        client.orders.append(row)
    def history(api, actual, start, end):
        if actual != f"{kind}s":
            return iter(())
        return iter([{kind: {**row, "state": "unknown", **({"type": "open"} if kind == "deal" else {})}},
                     *([{kind: row}] if kind == "deal" else [])])
    approval_command(monkeypatch, client, "--not-opened", f"--exclude-{kind}", "9", history=history)
    assert state()[2]["exness_legs"]["main"]["state"] == "not_opened"


def test_f_adopt_closed_uses_reduced_risk(monkeypatch):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"]["pid"] = "101"
        plan["exness_legs"]["main"]["state"] = "unsent"
        row.execution_plan = plan
    client = ClosingClient()
    client.opened, client.closed = {"101"}, {"101"}
    client.positions, client.orders = [], []
    captured = []
    original = runner._finalize
    def finalize(pos, *args, **kwargs):
        captured.append(pos["risk"])
        return original(pos, *args, **kwargs)
    monkeypatch.setattr(runner, "_finalize", finalize)
    runner.recover(ACCOUNT, closing_broker(client), AT + 1100)
    assert state()[0] == "closed"
    assert captured == [pytest.approx(53.238 / 2)]


@pytest.mark.parametrize("kind", ["order", "deal"])
def test_g_excluded_unidentified_history_allows_cancel(monkeypatch, kind):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        row.execution_plan = plan
    client = Client()
    def history(api, actual, start, end):
        row = {f"{kind}_id": "9", "instrument": "XAUUSD", "direction": "sell"}
        row.update({"state": "unknown"} if kind == "order" else {"type": "open"})
        return iter([{kind: row}]) if actual == f"{kind}s" else iter(())
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened", f"--exclude-{kind}", "9", history=history)
    runner.recover(ACCOUNT, broker_for(client, history), AT + 1601)
    assert state()[0] == "cancelled" and client.calls == 0


def test_g_new_user_position_can_be_excluded_on_second_approval(monkeypatch, capsys):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        row.execution_plan = plan
        amounts = (row.size, row.risk, row.notional)
    client = Client()
    client.positions = [position("999")]
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened", "--exclude", "999")
    client.positions.append(position("998"))
    for elapsed in (1601, 1700, 90000):
        runner.recover(ACCOUNT, broker_for(client), AT + elapsed)
    assert state()[0] == "pending"
    assert notifications().count("runner:pending-alert:pending") == 1
    with monkeypatch.context() as patch:
        approval_command(patch, client)
    assert '"998"' in capsys.readouterr().out
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened", "--exclude", "998", "--exclude", "999")
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert (row.size, row.risk, row.notional) == amounts
    runner.recover(ACCOUNT, broker_for(client), AT + 90001)
    assert state()[0] == "cancelled" and client.calls == 0
    assert {row["position_id"] for row in client.positions} == {"998", "999"}


@pytest.mark.parametrize("identity", ["comment", "response_pid"])
def test_g_excluded_pid_with_new_bot_comment_restores(monkeypatch, identity):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent", "request": plan["exness_legs"]["main"]["request"]}
        row.execution_plan = plan
    client = ClosingClient()
    client.positions, client.orders, client.opened = [position("102")], [], {"102"}
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened", "--exclude", "102")
    if identity == "comment":
        client.positions[0]["comment"] = "key"
    else:
        with db.Session.begin() as session:
            row = session.get(RunnerPosition, "pending")
            plan = deepcopy(row.execution_plan)
            plan["exness_legs"]["main"]["response_pid"] = "102"
            row.execution_plan = plan
    runner.recover(ACCOUNT, closing_broker(client), AT + 1601)
    assert state()[2]["exness_legs"]["main"]["pid"] == "102"
    assert "owner_exclusions" not in state()[2]["exness_legs"]["main"]
    for elapsed in (1602, 1603, 1604):
        runner.recover(ACCOUNT, closing_broker(client), AT + elapsed)
    assert state()[0] == "closed" and client.deleted == ["102"] and client.calls == 0


@pytest.mark.parametrize("kind", ["order", "deal"])
@pytest.mark.parametrize("field", ["instrument", "direction", "volume", "comment", "position_id"])
def test_e_conflicting_identity_rejected(monkeypatch, kind, field):
    unopened_row()
    client = Client()
    row = {f"{kind}_id": "9", "instrument": "XAUUSD", "direction": "sell", "volume": "0.01", "comment": "other"}
    if kind == "deal":
        row["type"] = "open"
    other = {**row, field: {"instrument": "EURUSD", "direction": "buy", "volume": "0.02", "comment": "changed", "position_id": "123"}[field]}
    def history(api, actual, start, end):
        return iter([{kind: row}, {kind: other}]) if actual == f"{kind}s" else iter(())
    with pytest.raises(ValueError):
        approval_command(monkeypatch, client, "--not-opened", f"--exclude-{kind}", "9", history=history)


@pytest.mark.parametrize("unsent", [False, True])
def test_f_closed_label_matches_persisted_risk(monkeypatch, unsent):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"]["pid"] = "101"
        if unsent:
            plan["exness_legs"]["main"]["state"] = "unsent"
        else:
            plan["exness_legs"]["main"]["pid"] = "102"
        row.execution_plan, row.trace_id = plan, "trace"
        session.add(db.EvaluationTrace(id="trace", as_of=AT, market="forex", mode="demo", symbol="XAUUSD", snapshot={}))
    client = ClosingClient()
    client.opened = {"101"} if unsent else {"101", "102"}
    client.closed, client.positions, client.orders = set(client.opened), [], []
    captured = []
    monkeypatch.setattr(runner, "label_closed_order", lambda trace, **kwargs: captured.append(kwargs["initial_risk"]))
    runner.recover(ACCOUNT, closing_broker(client), AT + 1100)
    with db.Session() as session:
        row = session.get(RunnerPosition, "pending")
        assert row.status == "closed"
        assert captured == [pytest.approx(row.risk)]
        assert row.risk == pytest.approx(53.238 / (2 if unsent else 1))


def test_g_new_unidentified_order_requires_new_exclusion(monkeypatch, capsys):
    unopened_row(pending=True)
    with db.Session.begin() as session:
        row = session.get(RunnerPosition, "pending")
        plan = deepcopy(row.execution_plan)
        plan["exness_legs"]["tp1"] = {"state": "unsent"}
        row.execution_plan = plan
    client = Client()
    client.orders = [{"order_id": "9", "state": "unknown"}]
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened", "--exclude-order", "9")
    client.orders.append({"order_id": "10", "state": "unknown"})
    runner.recover(ACCOUNT, broker_for(client), AT + 1601)
    assert state()[0] == "pending"
    with monkeypatch.context() as patch:
        approval_command(patch, client)
    assert '"10"' in capsys.readouterr().out
    with monkeypatch.context() as patch:
        approval_command(patch, client, "--not-opened", "--exclude-order", "9", "--exclude-order", "10")
    runner.recover(ACCOUNT, broker_for(client), AT + 1602)
    assert state()[0] == "cancelled" and client.calls == 0
