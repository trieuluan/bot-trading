from concurrent.futures import ThreadPoolExecutor
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.app.app_auth import COOKIE, auth_token
from backend.app.db import RunnerPosition, Session
from backend.app.main import app


def position(venue="mexc", account="mexc_paper", status="open", plan=None):
    with Session.begin() as session:
        session.add(RunnerPosition(id="manual-position", venue=venue, account=account,
            symbol="BTC_USDT", strategy="test", side="long", status=status, size=1,
            entry=100, stop=90, risk=10, notional=100, order_id="manual-order",
            execution_plan=plan))


def client(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "test-password")
    result = TestClient(app)
    result.cookies.set(COOKIE, auth_token())
    return result


def test_manual_close_auth_and_missing_position(monkeypatch):
    assert TestClient(app).post("/api/orders/runner/missing/close").status_code == 503
    authenticated = client(monkeypatch)
    assert TestClient(app).post("/api/orders/runner/missing/close").status_code == 401
    assert authenticated.post("/api/orders/runner/missing/close").status_code == 404


def test_manual_close_requests_are_serialized_even_during_halt(monkeypatch):
    from backend.app.db import RiskHaltState
    position()
    with Session.begin() as session:
        session.get(RiskHaltState, 1).halted = True
    authenticated = client(monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: authenticated.post("/api/orders/runner/manual-position/close"), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    with Session() as session:
        assert session.get(RunnerPosition, "manual-position").execution_plan["manual_close_request"] == responses[0].json()


def test_manual_close_rejects_live_and_closed(monkeypatch):
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "live")
    position("exness", "live", plan={"entry_environment": "forex_live"})
    authenticated = client(monkeypatch)
    assert authenticated.post("/api/orders/runner/manual-position/close").status_code == 403
    with Session.begin() as session:
        current = session.get(RunnerPosition, "manual-position")
        current.venue, current.account, current.status = "mexc", "mexc_paper", "closed"
    assert authenticated.post("/api/orders/runner/manual-position/close").status_code == 409


def test_manual_close_runner_consumes_request(monkeypatch):
    from backend.app import runner
    position(plan={"manual_close_request": {"requested_at": 100}})
    calls = []
    monkeypatch.setattr(runner, "close_position", lambda *args: calls.append(args) or {"status": "closing"})
    runner.recover("mexc_paper", object(), now=101)
    assert calls and calls[0][:2] == ("manual-position", "manual")

def test_mexc_manual_close_recover_halted_and_notification(monkeypatch):
    from sqlalchemy import select
    from backend.app import notifications, runner, unified_orders
    from backend.app.db import RiskHaltState
    from backend.app.futures_symbols import symbol_scope
    from backend.app.paper import sync_paper_quote
    from backend.app.runner_broker import MexcPaperBroker
    from backend.tests.test_paper import Market
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    monkeypatch.setattr(notifications, "send_alert", lambda message: sent.append(message) or True)
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(100))
    broker = MexcPaperBroker()
    opened = broker.submit("manual-order", "BTC_USDT", "long", 1, 90, 120)
    position(plan={})
    with Session.begin() as session:
        session.get(RunnerPosition, "manual-position").broker_order_id = opened["broker_order_id"]
        session.get(RiskHaltState, 1).halted = True
    assert client(monkeypatch).post("/api/orders/runner/manual-position/close").status_code == 200
    runner.recover("mexc_paper", broker)
    runner.recover("mexc_paper", broker)
    with Session() as session:
        assert session.get(RunnerPosition, "manual-position").status == "closed"
    row = next(row for row in unified_orders.orders() if row["ticket"] == opened["broker_order_id"])
    assert row["reason"] == "manual"
    notifications.deliver(now=time.time() + 1)
    assert len(sent) == 1 and "Đóng tay" in sent[0]


class FakeExness:
    leg_reconciliation = True
    client = SimpleNamespace(is_live=False)

    def __init__(self):
        self.open_ids = {"101"}
        self.sent = []
        self.available = True
        self.not_sent = False

    def find_order(self, key):
        if not self.available:
            raise OSError("offline")
        return {"complete": True, "closed": not self.open_ids, "leg_ids": {"main": "101", "tp1": "102"},
                "open_ids": self.open_ids, "open_volumes": {pid: "0.1" for pid in self.open_ids}, "open_lots": 0.1}

    def close(self, key, symbol, side, size, *, intent, not_sent, outcome, retry=None):
        found = self.find_order(key)
        if retry and found["open_ids"] != set(retry["open_ids"]):
            return {"closed": False, "retry_changed": True}
        for pid in found["open_ids"]:
            if retry and pid not in retry["pending_ids"]:
                continue
            try:
                intent(pid)
                if self.not_sent:
                    not_sent(pid)
                else:
                    self.sent.append((pid, retry["token"] if retry else None))
                    outcome(pid, "unknown")
            except RuntimeError:
                pass
        return {"closed": False}


def test_uncertain_close_requires_fresh_check_and_one_confirmation(monkeypatch):
    from backend.app import runner
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    now = int(time.time())
    position("exness", "demo", plan={"entry_environment": "forex_demo"})
    authenticated = client(monkeypatch)
    broker = FakeExness()
    assert authenticated.post("/api/orders/runner/manual-position/close").status_code == 200
    runner.recover("demo", broker, now=now)
    runner.recover("demo", broker, now=now + 1)
    assert broker.sent == [("101", None)]
    assert authenticated.post("/api/orders/runner/manual-position/retry", json={"token": "fake"}).status_code == 409
    assert authenticated.post("/api/orders/runner/manual-position/recheck").status_code == 200
    broker.available = False
    runner.recover("demo", broker, now=now + 2)
    with Session() as session:
        assert session.get(RunnerPosition, "manual-position").execution_plan["manual_recheck"]["state"] == "unavailable"
    broker.available = True
    authenticated.post("/api/orders/runner/manual-position/recheck")
    runner.recover("demo", broker, now=now + 3)
    with Session() as session:
        check = session.get(RunnerPosition, "manual-position").execution_plan["manual_recheck"]
    assert check["state"] == "open" and check["open_ids"] == ["101"]
    assert authenticated.post("/api/orders/runner/manual-position/retry", json={"token": check["token"]}).status_code == 200
    assert authenticated.post("/api/orders/runner/manual-position/retry", json={"token": check["token"]}).status_code == 409
    runner.recover("demo", broker, now=now + 4)
    runner.recover("demo", broker, now=now + 5)
    assert broker.sent == [("101", None), ("101", check["token"])]
    with Session() as session:
        plan = session.get(RunnerPosition, "manual-position").execution_plan
        assert len(plan["close_attempt_history"]["101"]) == 1


def test_position_closes_after_confirmation_no_resend(monkeypatch):
    from backend.app import runner
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    now = int(time.time())
    position("exness", "demo", status="closing", plan={"entry_environment": "forex_demo",
        "close_requested_ids": ["101"], "close_attempt_tokens": {"101": "first"}})
    authenticated, broker = client(monkeypatch), FakeExness()
    authenticated.post("/api/orders/runner/manual-position/recheck")
    runner.recover("demo", broker, now=now)
    with Session() as session:
        token = session.get(RunnerPosition, "manual-position").execution_plan["manual_recheck"]["token"]
    assert authenticated.post("/api/orders/runner/manual-position/retry", json={"token": token}).status_code == 200
    broker.open_ids = set()
    runner.recover("demo", broker, now=now + 1)
    assert not broker.sent
    with Session() as session:
        assert session.get(RunnerPosition, "manual-position").execution_plan["manual_recheck"]["state"] == "changed"

def test_retry_confirmation_rejects_changed_attempt(monkeypatch):
    from backend.app import runner
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    now = int(time.time())
    position("exness", "demo", status="closing", plan={"entry_environment": "forex_demo",
        "close_requested_ids": ["101"], "close_attempt_tokens": {"101": "first"}})
    authenticated, broker = client(monkeypatch), FakeExness()
    authenticated.post("/api/orders/runner/manual-position/recheck")
    runner.recover("demo", broker, now=now)
    with Session.begin() as session:
        current = session.get(RunnerPosition, "manual-position")
        plan = dict(current.execution_plan)
        token = plan["manual_recheck"]["token"]
        current.execution_plan = {**plan, "close_attempt_tokens": {"101": "changed"}}
    assert authenticated.post("/api/orders/runner/manual-position/retry", json={"token": token}).status_code == 409
    assert not broker.sent

def test_real_exness_adapter_recovers_split_during_halt(monkeypatch):
    from backend.app import runner
    from backend.app.db import RiskHaltState
    from backend.app.runner_broker import ExnessDemoBroker
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    position("exness", "demo", plan={"entry_environment": "forex_demo", "manual_close_request": {"requested_at": 100}})
    with Session.begin() as session:
        session.get(RiskHaltState, 1).halted = True
    sent = []
    def mutate(method, key, **kwargs):
        kwargs["on_submit"]({"submitted_at": time.time()})
        sent.append(kwargs["position_id"])
    broker = ExnessDemoBroker(SimpleNamespace(is_live=False, mutate=mutate), None, None)
    found = {"complete": True, "closed": False, "leg_ids": {"main": "101", "tp1": "102"},
             "open_ids": {"101"}, "open_volumes": {"101": "0.1"}}
    monkeypatch.setattr(broker, "find_order", lambda *args: found)
    monkeypatch.setattr(broker, "_quote_source", lambda symbol: None)
    runner.recover("demo", broker, now=int(time.time()))
    runner.recover("demo", broker, now=int(time.time()) + 1)
    assert sent == ["101"]

def test_real_exness_adapter_retry_changed_and_restart(monkeypatch):
    from backend.app import runner
    from backend.app.runner_broker import ExnessDemoBroker
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    now = int(time.time())
    position("exness", "demo", status="closing", plan={"entry_environment": "forex_demo",
        "close_requested_ids": ["101", "102"], "close_attempt_tokens": {"101": "first", "102": "second"}})
    sent = []
    def mutate(method, key, **kwargs):
        kwargs["on_submit"]({"submitted_at": time.time()})
        sent.append(kwargs["position_id"])
    broker = ExnessDemoBroker(SimpleNamespace(is_live=False, mutate=mutate), None, None)
    found = {"complete": True, "closed": False, "leg_ids": {"main": "101", "tp1": "102"},
             "open_ids": {"101", "102"}, "open_volumes": {"101": "0.1", "102": "0.1"}}
    monkeypatch.setattr(broker, "find_order", lambda *args: found)
    monkeypatch.setattr(broker, "_quote_source", lambda symbol: None)
    authenticated = client(monkeypatch)
    authenticated.post("/api/orders/runner/manual-position/recheck")
    runner.recover("demo", broker, now=now)
    with Session() as session:
        token = session.get(RunnerPosition, "manual-position").execution_plan["manual_recheck"]["token"]
    assert authenticated.post("/api/orders/runner/manual-position/retry", json={"token": token}).status_code == 200
    found["open_ids"] = {"101"}
    found["open_volumes"] = {"101": "0.1"}
    runner.recover("demo", broker, now=now + 1)
    assert sent == []
    authenticated.post("/api/orders/runner/manual-position/recheck")
    runner.recover("demo", broker, now=now + 2)
    with Session() as session:
        token = session.get(RunnerPosition, "manual-position").execution_plan["manual_recheck"]["token"]
    assert authenticated.post("/api/orders/runner/manual-position/retry", json={"token": token}).status_code == 200
    runner.recover("demo", broker, now=now + 3)
    runner.recover("demo", broker, now=now + 4)
    assert sent == ["101"]


def test_not_sent_restores_permission_and_old_attempt(monkeypatch):
    from backend.app import runner
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    now = int(time.time())
    position("exness", "demo", status="closing", plan={"entry_environment": "forex_demo",
        "close_requested_ids": ["101"], "close_attempt_tokens": {"101": "first"},
        "close_attempts": {"101": {"outcome": "unknown"}}})
    authenticated, broker = client(monkeypatch), FakeExness()
    authenticated.post("/api/orders/runner/manual-position/recheck")
    runner.recover("demo", broker, now=now)
    with Session() as session:
        token = session.get(RunnerPosition, "manual-position").execution_plan["manual_recheck"]["token"]
    authenticated.post("/api/orders/runner/manual-position/retry", json={"token": token})
    broker.not_sent = True
    runner.recover("demo", broker, now=now + 1)
    with Session() as session:
        plan = session.get(RunnerPosition, "manual-position").execution_plan
        assert plan["close_attempt_tokens"]["101"] == "first"
        assert plan["close_attempts"]["101"]["outcome"] == "unknown"
        assert plan["manual_retry"]["pending_ids"] == ["101"]
    broker.not_sent = False
    runner.recover("demo", broker, now=now + 2)
    assert broker.sent == [("101", token)]


def test_exness_retry_key_and_open_part_filter(monkeypatch):
    from backend.app.runner_broker import ExnessDemoBroker
    keys = []
    fake_client = SimpleNamespace(mutate=lambda method, key, **kwargs: keys.append((key, kwargs["position_id"])))
    broker = ExnessDemoBroker(fake_client, None, None)
    found = {"complete": True, "closed": False, "leg_ids": {"main": "101", "tp1": "102"},
             "open_ids": {"101"}, "open_volumes": {"101": "0.1"}}
    monkeypatch.setattr(broker, "find_order", lambda key: found)
    monkeypatch.setattr(broker, "_quote_source", lambda symbol: None)
    broker.close("order:close", "EURUSD", "long", 1)
    first = keys.pop()
    retry = {"token": "confirmation", "open_ids": ["101"], "pending_ids": ["101"], "open_volumes": {"101": "0.1"}}
    broker.close("order:close", "EURUSD", "long", 1, retry=retry)
    second = keys.pop()
    broker.close("order:close", "EURUSD", "long", 1, retry=retry)
    assert first[1] == second[1] == "101" and first[0] != second[0] and keys.pop() == second
    found["open_volumes"] = {"101": "0.05"}
    assert broker.close("order:close", "EURUSD", "long", 1, retry=retry)["retry_changed"]
    assert not keys
