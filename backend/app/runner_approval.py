"""Inspect or explicitly approve an unresolved legacy Exness runner position."""
import argparse
import json
import time
from datetime import datetime

from sqlalchemy import select, update

from . import db, runner
from .execution_policy import leg_never_opened
from .exness import ExnessReadOnly
from .exness_demo_client import ExnessDemoClient
from .exness_execution import history
from .runner_broker import ExnessDemoBroker, positive_decimal


def _inspect_leg(position_id, account, name, broker, action, pid, excluded, now, excluded_orders=(), excluded_deals=()):
    with db.Session() as session:
        pos = session.execute(select(runner.POS).where(runner.POS.c.id == position_id)).mappings().first()
    if not pos or pos["account"] != account or pos["venue"] != "exness" or pos["status"] not in ("pending", "open", "closing"):
        raise ValueError("Không tìm thấy vị thế Exness đang hoạt động cho tài khoản")
    legs = (pos["execution_plan"] or {}).get("exness_legs") or {}
    leg = legs.get(name)
    if (not isinstance(leg, dict) or leg.get("pid") or leg.get("state") == "unsent"
            or not isinstance(leg.get("before_ids"), list)
            or any(not isinstance(item, str) or not item.isdigit() for item in leg["before_ids"])):
        raise ValueError("Phần không đủ điều kiện xác nhận")
    snap = broker.client.snapshot()
    if not isinstance(snap.get("positions"), list) or not isinstance(snap.get("orders"), list) or broker.history is None:
        raise ValueError("Snapshot không đầy đủ")
    start = int(leg["at"]) - 300
    orders = list(broker.history(broker.client.api, "orders", start, now))
    deals = list(broker.history(broker.client.api, "deals", start, now))
    evidence = broker.probe_unopened(pos, leg, now, evidence=(snap, orders, deals))
    candidates = evidence["pids"]
    if not action:
        positions = [item for item in snap["positions"] if isinstance(item, dict) and str(item.get("position_id")) in candidates]
        print(json.dumps({"position_id": position_id, "leg": name, "leg_info": leg,
                          "candidates": positions, "candidate_pids": candidates,
                          "incomplete": evidence.get("incomplete", False),
                          "missing_orders": evidence["missing_orders"], "missing_deals": evidence["missing_deals"]}, ensure_ascii=False))
        return
    if evidence.get("unidentified") or (action == "approve" and evidence.get("incomplete")):
        raise ValueError("Dữ liệu sàn thiếu trường cần thiết")
    if action == "approve":
        pid = str(pid)
        matches = [item for item in snap["positions"] if isinstance(item, dict) and str(item.get("position_id")) == pid]
        if len(matches) != 1 or pid in broker._claimed_leg_pids(pos, name, leg):
            raise ValueError("PID không mở, trùng hoặc đã có chủ")
        item = matches[0]
        try:
            stamp = datetime.fromisoformat(item["create_time"].replace("Z", "+00:00"))
            valid = (pid.isdigit() and stamp.tzinfo is not None and stamp.timestamp() >= float(leg["at"]) - 5
                     and item["instrument"] == pos["symbol"]
                     and (item.get("direction") or item.get("side")) == broker._expected_direction(pos["side"])
                     and positive_decimal(item["volume"]) == positive_decimal(leg["request"]["volume"])
                     and (not leg.get("response_pid") or str(leg["response_pid"]) == pid)
                     and (item.get("account_id") is None or str(item["account_id"]) == account))
        except (KeyError, TypeError, ValueError, ArithmeticError, OverflowError):
            valid = False
        if not valid:
            raise ValueError("PID không khớp thông tin phần lệnh")
        found = {"recovered_legs": {name: pid}}
        if leg.get("state") == "not_opened":
            saved = runner._restore_unopened(pos, found, expected=leg)
        else:
            saved = runner._save_late_leg_ids(pos, {"leg_ids": {name: pid}}, expected=leg)
        if not saved:
            raise ValueError("Phần đã thay đổi hoặc PID đã có chủ")
        print(f"Đã nhận PID {pid} cho phần {name} của vị thế {position_id}.")
        return
    if now < float(leg["at"]) + 900:
        raise ValueError("Chưa đủ 900 giây để kết luận")
    missing = set(candidates) - set(excluded)
    if set(candidates) != set(excluded):
        raise ValueError(f"Danh sách loại trừ không khớp; PID chưa nêu: {', '.join(sorted(missing)) or 'không có'}")
    if set(evidence["missing_orders"]) != set(excluded_orders) or set(evidence["missing_deals"]) != set(excluded_deals):
        raise ValueError("Danh sách loại trừ order/deal không khớp")
    comment = broker._leg_comment(pos["order_id"], name)
    order_rows = snap["orders"] + [entry.get("order") for entry in orders if isinstance(entry, dict)]
    rows = snap["positions"] + [item for item in order_rows if not (isinstance(item, dict)
                              and not item.get("position_id") and item.get("state") in
                              ("rejected", "cancelled", "canceled", "expired"))]
    rows += [entry.get("deal") for entry in deals if isinstance(entry, dict) and isinstance(entry.get("deal"), dict)
             and (entry["deal"].get("position_id") or entry["deal"].get("type") in ("open", "close"))]
    missing_rows = list(evidence["missing_orders"].values()) + list(evidence["missing_deals"].values())
    if leg.get("response_pid") or any(isinstance(item, dict) and item.get("comment") == comment for item in rows + missing_rows):
        raise ValueError("Có bằng chứng mạnh phần lệnh đã mở")
    with runner._locked(account) as conn:
        current = conn.execute(select(runner.POS).where(runner.POS.c.id == position_id, runner.POS.c.status == pos["status"])).mappings().first()
        plan = dict(current["execution_plan"] or {}) if current else {}
        manifest = {key: dict(value) for key, value in (plan.get("exness_legs") or {}).items()}
        if not current or manifest.get(name) != leg:
            raise ValueError("Phần đã thay đổi trong lúc đọc sàn")
        if leg.get("state") == "not_opened" and current["status"] != "pending":
            raise ValueError("Phần đã được kết luận không mở")
        values = {} if leg.get("state") == "not_opened" else runner._not_opened_values(current, manifest, manifest[name], now)
        manifest[name]["owner_exclusions"] = {"pids": sorted(set(excluded)), "orders": sorted(set(excluded_orders)),
                                               "deals": sorted(set(excluded_deals))}
        plan["exness_legs"] = manifest
        conn.execute(update(runner.POS).where(runner.POS.c.id == position_id).values(execution_plan=plan, **values))
    print(f"Đã kết luận phần {name} của vị thế {position_id} không mở.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("position_id")
    parser.add_argument("--account", required=True)
    parser.add_argument("--leg")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--approve", metavar="BROKER_POSITION_ID")
    actions.add_argument("--not-opened", action="store_true")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--exclude-order", action="append", default=[])
    parser.add_argument("--exclude-deal", action="append", default=[])
    args = parser.parse_args()
    if (args.not_opened and not args.leg) or ((args.exclude or args.exclude_order or args.exclude_deal) and not args.not_opened):
        parser.error("--not-opened cần --leg; --exclude cần --not-opened")
    api = ExnessReadOnly.from_env()
    if api.account_id != args.account:
        raise ValueError("Configured broker account does not match --account")
    api.use_access_point()
    broker = ExnessDemoBroker(ExnessDemoClient(api, manage_only=True), None, history)
    if args.leg:
        action = "approve" if args.approve else "not-opened" if args.not_opened else None
        return _inspect_leg(args.position_id, args.account, args.leg, broker, action, args.approve, args.exclude, int(time.time()), args.exclude_order, args.exclude_deal)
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
            if not leg_never_opened(leg) and "before_ids" not in leg and not leg.get("pid"):
                print(json.dumps({"position_id": pos.id, "account": pos.account, "symbol": pos.symbol,
                                  "side": pos.side, "leg": name, "submitted_at": leg.get("at"),
                                  "candidates": broker.candidates(pos, name, leg, snapshot, legacy=True)}))


if __name__ == "__main__":
    main()
