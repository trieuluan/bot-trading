"""Durable single-flight Exness Demo stop changes. Never hold a DB lock across HTTP."""

from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import select, update

from .db import RunnerPosition, Session

POS = RunnerPosition.__table__
INTENTS = "exness_stop_intents"


class StopChanges:
    def __init__(self, pos_id, account, key, symbol, side):
        self.account = account
        self.side = side
        self.match = (
            POS.c.id == pos_id, POS.c.account == account, POS.c.order_id == key,
            POS.c.venue == "exness", POS.c.symbol == symbol, POS.c.side == side,
            POS.c.status == "open",
        )

    @contextmanager
    def edit(self):
        from .runner import _locked
        with _locked(self.account) as conn:
            row = conn.execute(select(POS).where(*self.match).with_for_update()).mappings().one()
            plan = dict(row["execution_plan"] or {})
            yield plan, float(row["stop"])
            conn.execute(update(POS).where(*self.match).values(execution_plan=plan))

    def pending(self):
        with Session() as session:
            plan = session.execute(select(POS.c.execution_plan).where(*self.match)).scalar_one() or {}
        if INTENTS not in plan and plan.get("pending_stop") is not None:
            raise ValueError("Legacy pending stop requires manual reconciliation")
        return plan.get(INTENTS, {})

    def callbacks(self, pid, order, target, key):
        token = uuid4().hex
        prior = None

        def claim(submission):
            nonlocal prior
            with self.edit() as (plan, current):
                if INTENTS not in plan and plan.get("pending_stop") is not None:
                    raise ValueError("Untracked pending stop")
                active = plan.setdefault(INTENTS, {})
                floor = plan.get("exness_stop_floors", {}).get(pid, current)
                tighter = max if self.side == "long" else min
                limit = tighter(current, floor)
                if pid in active or tighter(limit, target) == limit:
                    raise ValueError("Concurrent or obsolete stop change")
                prior = plan.get("pending_stop")
                active[pid] = dict(token=token, order=order, target=target, key=key)
                plan["pending_stop"] = tighter(plan.get("pending_stop", target), target)

        def not_sent():
            # Only signing failure proves that transport was never invoked.
            with self.edit() as (plan, _):
                active = plan[INTENTS]
                if active.get(pid, {}).get("token") == token:
                    del active[pid]
                    if plan.get("pending_stop") == target:
                        remaining = [v["target"] for v in active.values()]
                        if prior is not None:
                            remaining.append(prior)
                        if remaining:
                            plan["pending_stop"] = (max if self.side == "long" else min)(remaining)
                        else:
                            plan.pop("pending_stop")

        def acknowledge(response):
            oid = response.get("operation_id")
            if (response.get("status") != "accepted" or response.get("client_request_id", key) != key
                    or not isinstance(oid, str) or not oid.isascii() or not oid.isdigit() or len(oid) > 20):
                return  # Unknown outcome, keep blocked even after restart.
            with self.edit() as (plan, _):
                item = plan[INTENTS].get(pid, {})
                if item.get("token") == token:
                    item["operation_id"] = oid

        return claim, not_sent, acknowledge

    def completed(self, api, active):
        done = {}
        for pid, item in active.items():
            oid = item.get("operation_id")
            if not oid:
                continue
            try:
                status = api.get(f"/v1/trading/accounts/{self.account}/operations/{oid}")
            except Exception:
                continue
            if (isinstance(status, dict) and status.get("operation_id") == oid
                    and status.get("status") == "confirmed"
                    and status.get("client_request_id", item["key"]) == item["key"]
                    and status.get("operation_type", "modify_order") == "modify_order"):
                done[pid] = item
        return done

    def settle(self, pid, item, order, stop):
        if str(order) != item["order"] or abs(stop - item["target"]) > 1e-9:
            return False
        with self.edit() as (plan, _):
            if plan[INTENTS].get(pid) != item:
                return False
            del plan[INTENTS][pid]
            # Fence stale snapshots even before runner commits the aggregate stop.
            plan.setdefault("exness_stop_floors", {})[pid] = stop
        return True
