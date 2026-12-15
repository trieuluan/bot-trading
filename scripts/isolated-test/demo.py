"""Run inside the disposable network namespace. Only the host can sign or send."""
import json
import os
import secrets
import sys
import time
from types import SimpleNamespace

os.environ.update(APP_PASSWORD=secrets.token_hex(32), EXNESS_ENVIRONMENT="demo",
                  EXNESS_ACCOUNT_ID="1", EXNESS_DEMO_EXECUTION_ENABLED="true",
                  EXNESS_DEMO_ORDERS_ENABLED="true", TRADING_MODE="paper")
from backend.app import db, risk_halt, runtime_controls as controls
from backend.app.exness_demo_client import ExnessDemoClient
from backend.app.exness_mode import opening_configured
from backend.app.runner_stop import StopChanges


def emit(**message):
    print(json.dumps(message), flush=True)


def read():
    return json.loads(sys.stdin.readline(4096))


def require(value):
    if not value:
        raise RuntimeError("Unexpected probe state")


emit(ready=True)
mode = read()
with db.Session() as session:
    latch = session.get(db.RiskHaltState, 1)
    require(latch.halted and latch.version == 0)
    require(all(not session.get(db.RuntimeControl, e).enabled for e in controls.ENVIRONMENTS))
require(mode == {"reconciled": True})
token = risk_halt.rearm(risk_halt.RiskAction())["confirmation_token"]
risk_halt.rearm(risk_halt.RiskAction(confirmation_token=token, reconciled=True))
request = SimpleNamespace(cookies={})
token = controls.start("forex_demo", controls.ControlAction(), request)["confirmation_token"]
controls.start("forex_demo", controls.ControlAction(confirmation_token=token,
               idempotency_key=secrets.token_hex(16)), request)
with db.Session.begin() as session:
    risk_halt.require_entries_allowed(session, "forex_demo")
    require(opening_configured() and not controls.entries_open("forex_live", session))
emit(armed=True)
data = read()
pid, oid, key = data["position"], data["order"], data["key"]
old, target = float(data["old"]), float(data["stop"])
with db.Session.begin() as session:
    session.add(db.RunnerPosition(id="probe", venue="exness", account="1", symbol="XAUUSD",
                strategy="donchian_ts_momentum", side="long", status="open", size=1,
                entry=old+5, stop=old, risk=5, notional=old+5, stop_on_broker=True,
                order_id="probe", broker_order_id=pid, opened_at=int(time.time()),
                execution_plan={"current_stop": old}))
changes = StopChanges("probe", "1", "probe", "XAUUSD", "long")
claim, cancel, ack = changes.callbacks(pid, oid, target, key)


class Relay:
    """Pinned client validates the intent. The host independently checks every field."""
    account_id = "1"
    next_request = 0
    request_interval = 1.05
    base_url = ""
    api_key = "unused"
    key = SimpleNamespace(sign=lambda _: b"")

    def account(self):
        return {"is_demo": True, "account_id": "1", "settings": {"currency": "USD"}}

    def get(self, path):
        if path.endswith("/snapshot"):
            return {"positions": [{"position_id": pid, "direction": "buy"}],
                    "orders": [{"order_id": oid, "order_type": "sltp", "position_id": pid,
                                "stop_loss_price": data["old"]}], "account_state": {}}
        return read()

    def request(self, method, path, content, **kwargs):
        require(method == "PATCH" and path == "/v1/trading/accounts/1/orders/" + oid)
        emit(patch=json.loads(content), order=oid)
        return SimpleNamespace(status_code=202, json=read)


api = Relay()
api.client = api
result = ExnessDemoClient(api).mutate(
    "PATCH", key, order_id=oid, expected_position_id=pid,
    body={"stop_loss_price": data["stop"]}, quote=data["quote"],
    on_submit=claim, on_not_sent=cancel)
ack(result)
completed = changes.completed(api, changes.pending())
require(pid in completed)
snapshot = read()
require(snapshot["position"] == pid and snapshot["order"] == oid)
changes.settle(pid, completed[pid], oid, float(snapshot["stop"]))
require(not changes.pending())
emit(settled=True)
