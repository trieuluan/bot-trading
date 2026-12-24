"""Durable single-flight Exness Demo stop changes. Never hold a DB lock across HTTP."""

from contextlib import contextmanager
import hashlib
import hmac
import json
import math
import time
from uuid import uuid4

from sqlalchemy import select, update

from .db import RunnerPosition, Session

POS = RunnerPosition.__table__
INTENTS = "exness_stop_intents"
STOP_INTENT_NO_OPID_ALERT_S = 900
TRAIL_STALL_H4_BARS = 1


def age_ref(item, seen):
    return item.get("claimed_at") or seen.get("first_seen_at")


def classify(item, snap, fetched_at, *, pid, symbol, side, seen, closed=False, now=None):
    """Classify without mutation; broker may apply an older PATCH after any observation."""
    now = time.time() if now is None else now
    ref = age_ref(item, seen)
    if not item.get("claimed_at") and seen.get("token_hash") != hashlib.sha256(str(item.get("token", "")).encode()).hexdigest():
        return "D", "missing_age"
    if item.get("operation_id") or not isinstance(ref, (int, float)) or isinstance(ref, bool) or not math.isfinite(ref) or ref <= 0:
        return "D", "missing_age"
    if side not in ("long", "short") or not isinstance(snap, dict) or not isinstance(snap.get("positions"), list) or not isinstance(snap.get("orders"), list):
        return "D", "invalid_snapshot"
    if not isinstance(fetched_at, (int, float)) or not math.isfinite(fetched_at) or fetched_at <= ref:
        return "D", "stale_snapshot"
    if snap.get("timestamp") is not None:
        stamp = snap["timestamp"]
        if not isinstance(stamp, (int, float)) or isinstance(stamp, bool) or not math.isfinite(stamp) or stamp <= ref:
            return "D", "stale_snapshot"
    if any(not isinstance(row, dict) for row in snap["positions"] + snap["orders"]):
        return "D", "invalid_snapshot"
    positions = [row for row in snap["positions"] if str(row.get("position_id")) == str(pid)]
    if not positions:
        return ("C", "closed") if closed else ("D", "unproven_close")
    if len(positions) != 1 or positions[0].get("instrument") != symbol or positions[0].get("direction") != ("buy" if side == "long" else "sell"):
        return "D", "position_mismatch"
    orders = [row for row in snap["orders"] if isinstance(row, dict) and str(row.get("position_id")) == str(pid) and row.get("order_type") == "sltp"]
    if len(orders) != 1 or str(orders[0].get("order_id")) != str(item.get("order")):
        return "D", "order_mismatch"
    try:
        stop, target = float(orders[0]["stop_loss_price"]), float(item["target"])
    except (ValueError, TypeError, KeyError):
        return "D", "invalid_stop"
    if not all(math.isfinite(v) and v > 0 for v in (stop, target)):
        return "D", "invalid_stop"
    better = stop >= target if side == "long" else stop <= target
    if better:
        return ("A", stop) if now - ref >= STOP_INTENT_NO_OPID_ALERT_S else ("D", "too_young")
    return "B", stop


def stop_key(key, pid, stop, release_n):
    payload = [key, str(pid), stop, int(release_n)]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()[:32]


def confirm_token(account, pid, item, stop):
    payload = [account, pid, item.get("key"), item.get("token"), item.get("target"), stop]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()).hexdigest()[:10]


def classify_ack(response, key):
    if not isinstance(response, dict):
        return "no_json"
    if response.get("status") != "accepted":
        return "status_not_accepted"
    if response.get("client_request_id", key) != key:
        return "key_mismatch"
    oid = response.get("operation_id")
    if not isinstance(oid, str) or not oid.isascii() or not oid.isdigit() or len(oid) > 20:
        return "oid_invalid"
    return "ok"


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

    def observe(self, pid_items, now=None):
        now = int(time.time() if now is None else now)
        with self.edit() as (plan, _):
            seen = plan.setdefault("exness_stop_seen", {})
            for pid, item in pid_items.items():
                if plan.get(INTENTS, {}).get(pid) != item or item.get("claimed_at"):
                    continue
                token_hash = hashlib.sha256(str(item.get("token", "")).encode()).hexdigest()
                if seen.get(pid, {}).get("token_hash") != token_hash:
                    seen[pid] = {"token_hash": token_hash, "first_seen_at": now}

    def record_attempt(self, pid, token, reason, *, status_code=None, resp_keys=(), status=None, exc_type=None):
        with self.edit() as (plan, _):
            if plan.get(INTENTS, {}).get(pid, {}).get("token") != token:
                return
            plan.setdefault("exness_stop_last_attempt", {})[pid] = {
                "at": int(time.time()), "reason": reason, "status_code": status_code,
                "resp_keys": sorted(k for k in resp_keys if isinstance(k, str)),
                "status": status[:32] if isinstance(status, str) else None,
                "exc_type": exc_type,
            }

    def _drop(self, plan, pid, item, prior=None):
        if plan.get(INTENTS, {}).get(pid) != item:
            return False
        del plan[INTENTS][pid]
        for name in ("exness_stop_seen", "exness_stop_last_attempt", "exness_stop_alerts"):
            plan.get(name, {}).pop(pid, None)
        if plan.get("pending_stop") == item.get("target"):
            remaining = [v["target"] for v in plan[INTENTS].values()]
            if prior is None:
                prior = item.get("prior_pending")
            if prior is not None:
                remaining.append(prior)
            if remaining:
                plan["pending_stop"] = (max if self.side == "long" else min)(remaining)
            else:
                plan.pop("pending_stop", None)
        return True

    def release(self, pid, item, *, confirmation, expected_stop, owner_age_ok=False, now=None):
        now = int(time.time() if now is None else now)
        if isinstance(expected_stop, bool) or not isinstance(expected_stop, (int, float)) or not math.isfinite(expected_stop) or expected_stop <= 0:
            raise ValueError("Invalid broker stop")
        target = float(item["target"])
        if not math.isfinite(target) or target <= 0 or (expected_stop >= target if self.side == "long" else expected_stop <= target):
            raise ValueError("Release requires branch B")
        with self.edit() as (plan, _):
            active = plan.get(INTENTS, {}).get(pid)
            if active != item or item.get("operation_id"):
                raise ValueError("Intent changed")
            seen = plan.get("exness_stop_seen", {}).get(pid, {})
            digest = hashlib.sha256(str(item.get("token", "")).encode()).hexdigest()
            ref = age_ref(item, seen)
            if isinstance(ref, bool) or not isinstance(ref, (int, float)) or not math.isfinite(ref) or ref <= 0 or ref > now:
                ref = None
            if not item.get("claimed_at") and seen.get("token_hash") != digest:
                ref = None
            if ref is None or now - ref < STOP_INTENT_NO_OPID_ALERT_S:
                if not owner_age_ok or item.get("claimed_at"):
                    raise ValueError("Intent age not confirmed")
            expected = confirm_token(self.account, pid, item, expected_stop)
            if not isinstance(confirmation, str) or not hmac.compare_digest(confirmation, expected):
                raise ValueError("Confirmation mismatch")
            self._drop(plan, pid, item)
            releases = plan.setdefault("exness_stop_release_n", {})
            releases[pid] = int(releases.get(pid, 0)) + 1
            plan.setdefault("exness_stop_release_guards", {})[pid] = {"stop": expected_stop, "target": item["target"]}
            plan.setdefault("exness_stop_released", []).append({"pid": pid, "key": item["key"], "target": item["target"],
                "token_hash": digest, "at": now, "age_s": now - ref if ref is not None else None,
                "by": "owner-script", "basis": "age" if ref is not None and now - ref >= STOP_INTENT_NO_OPID_ALERT_S else "owner"})
        return True

    def drop_closed(self, pid, item):
        with self.edit() as (plan, _):
            if not self._drop(plan, pid, item):
                return False
            plan.setdefault("exness_stop_closed", []).append({"pid": pid, "at": int(time.time())})
        return True

    def callbacks(self, pid, order, target, key, expected_guard=None, release_n=0, catch_up=False):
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
                if catch_up:
                    matches = any(str(leg.get("pid")) == str(pid) and leg.get("stop_sync")
                                  for leg in (plan.get("exness_legs") or {}).values())
                    own_floor = (plan.get("exness_stop_floors") or {}).get(pid)
                    if (not matches or pid in active or tighter(current, target) != target
                            or (own_floor is not None and tighter(own_floor, target) == own_floor)):
                        raise ValueError("Concurrent or obsolete stop change")
                elif pid in active or tighter(limit, target) == limit:
                    raise ValueError("Concurrent or obsolete stop change")
                release_guard = plan.get("exness_stop_release_guards", {}).get(pid)
                current_release_n = plan.get("exness_stop_release_n", {}).get(pid, 0)
                if current_release_n != release_n or submission.get("key") != key:
                    raise ValueError("Owner release changed")
                if release_guard != expected_guard:
                    raise ValueError("Owner release guard changed")
                if release_guard and float(target) != float(release_guard["target"]):
                    raise ValueError("Owner release target changed")
                prior = plan.get("pending_stop")
                active[pid] = dict(token=token, order=order, target=target, key=key, claimed_at=int(time.time()))
                if prior is not None:
                    active[pid]["prior_pending"] = prior
                plan["pending_stop"] = tighter(plan.get("pending_stop", target), target)

        def not_sent():
            # Only signing failure proves that transport was never invoked.
            with self.edit() as (plan, _):
                item = plan[INTENTS].get(pid, {})
                if item.get("token") == token:
                    self._drop(plan, pid, item, prior)

        def acknowledge(response):
            if classify_ack(response, key) != "ok":
                return  # Unknown outcome, keep blocked even after restart.
            oid = response["operation_id"]
            with self.edit() as (plan, _):
                item = plan[INTENTS].get(pid, {})
                if item.get("token") == token:
                    item["operation_id"] = oid

        claim.token = token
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

    def settle(self, pid, item, order, stop, allow_better=False):
        valid = (stop >= item["target"] if self.side == "long" else stop <= item["target"]) if allow_better else abs(stop - item["target"]) <= 1e-9
        if str(order) != str(item["order"]) or not math.isfinite(stop) or not valid:
            return False
        with self.edit() as (plan, _):
            if plan[INTENTS].get(pid) != item:
                return False
            del plan[INTENTS][pid]
            plan.get("exness_stop_seen", {}).pop(pid, None)
            plan.get("exness_stop_last_attempt", {}).pop(pid, None)
            plan.get("exness_stop_alerts", {}).pop(pid, None)
            plan.get("exness_stop_release_guards", {}).pop(pid, None)
            # Fence stale snapshots even before runner commits the aggregate stop.
            plan.setdefault("exness_stop_floors", {})[pid] = stop
        return True
