"""Inspect or explicitly approve an unresolved legacy Exness runner position."""
import argparse
import json

from . import db, runner
from .exness import ExnessReadOnly
from .exness_demo_client import ExnessDemoClient
from .exness_execution import history
from .runner_broker import ExnessDemoBroker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("position_id")
    parser.add_argument("--account", required=True)
    parser.add_argument("--approve", metavar="BROKER_POSITION_ID")
    args = parser.parse_args()
    api = ExnessReadOnly.from_env()
    if api.account_id != args.account:
        raise ValueError("Configured broker account does not match --account")
    api.use_access_point()
    broker = ExnessDemoBroker(ExnessDemoClient(api, manage_only=True), None, history)
    if args.approve:
        print(json.dumps(runner.approve_legacy_position(args.position_id, args.approve, broker)))
        return
    with db.Session() as session:
        pos = session.get(db.RunnerPosition, args.position_id)
        if not pos or pos.account != args.account or pos.venue != "exness" or pos.status != "pending":
            raise ValueError("Pending Exness position not found for account")
        legs = (pos.execution_plan or {}).get("exness_legs") or {}
        snapshot = broker.client.snapshot()
        for name, leg in legs.items():
            if "before_ids" not in leg and not leg.get("pid"):
                print(json.dumps({"position_id": pos.id, "account": pos.account, "symbol": pos.symbol,
                                  "side": pos.side, "leg": name, "submitted_at": leg.get("at"),
                                  "candidates": broker.candidates(pos, name, leg, snapshot, legacy=True)}))


if __name__ == "__main__":
    main()
