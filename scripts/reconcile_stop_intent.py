"""Owner-only release; an old PATCH may arrive later and broker may not enforce conditional updates.

Dry-run is read-only. Apply releases the intent only; it never submits a broker mutation.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.db import RunnerPosition, Session
from backend.app.exness import ExnessReadOnly
from backend.app.exness_demo_client import ExnessDemoClient
from backend.app.runner_stop import StopChanges, classify, confirm_token


def run(account, position_id, pid, *, apply=False, confirm=None, owner_confirm_age=False, client=None):
    with Session() as session:
        pos = session.get(RunnerPosition, position_id)
        if not pos or pos.account != account or pos.venue != "exness" or pos.status != "open":
            raise ValueError("Position unavailable")
        plan = pos.execution_plan or {}
        item = (plan.get("exness_stop_intents") or {}).get(pid)
        if not isinstance(item, dict) or item.get("operation_id"):
            raise ValueError("Intent unavailable")
        item = dict(item)
        seen = (plan.get("exness_stop_seen") or {}).get(pid, {})
        symbol, side, key = pos.symbol, pos.side, pos.order_id
    if client is None:
        api = ExnessReadOnly.from_env(mode="demo")
        if api.account_id != account:
            raise ValueError("Account mismatch")
        api.use_access_point()
        client = ExnessDemoClient(api)
    fetched_at = time.time()
    snapshot = client.snapshot()
    branch, evidence = classify(item, snapshot, fetched_at, pid=pid, symbol=symbol, side=side, seen=seen)
    print("Residual risk: broker may not enforce conditional SL updates; an old PATCH may arrive late.")
    if branch != "B":
        print(f"classification={branch}")
        return False
    token = confirm_token(account, pid, item, evidence)
    if not apply:
        print(f"classification=B order={item.get('order')} target={item.get('target')} broker_stop={evidence} confirm={token}")
        return True
    StopChanges(position_id, account, key, symbol, side).release(pid, item, confirmation=confirm,
        expected_stop=evidence, owner_age_ok=owner_confirm_age)
    print("released; no PATCH submitted")
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", required=True)
    parser.add_argument("--position-id", required=True)
    parser.add_argument("--pid", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--owner-confirm-age", action="store_true")
    args = parser.parse_args()
    try:
        return 0 if run(args.account, args.position_id, args.pid, apply=args.apply,
                        confirm=args.confirm, owner_confirm_age=args.owner_confirm_age) else 1
    except Exception:
        print("reconcile refused: snapshot, intent, or confirmation invalid")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
