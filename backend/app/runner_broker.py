"""Runner Broker adapters (find_order/submit/close + submit_dynamic/partial_close/update_stop, idempotent by key).

MexcPaperBroker: Futures MEXC paper wallet. ExnessDemoBroker: Exness via ExnessDemoClient (demo client only;
mutation still needs the EXNESS_* env flags). Neither adds or removes any Live guard.
"""

import logging
import hashlib
import json
import math
import time
from datetime import datetime
import uuid
from decimal import ROUND_DOWN, Decimal

import httpx
from sqlalchemy import select

from .db import ExnessDeal, PaperCommand, PaperTrade, RunnerPosition, Session
from .exness import ExnessError
from .exness_demo_client import positive_decimal, validate_quote
from .execution_policy import leg_never_opened, take_profits
from .notifications import EXIT_LABELS
from .runner_stop import StopChanges, classify_ack, classify, stop_key


def _cmd_id(key, action="open"):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"runner:{action}:{key}"))


def split_volume(total, step, minimum, fractions):
    total, step, minimum = map(lambda value: Decimal(str(value)), (total, step, minimum))
    fractions = [Decimal(str(value)) for value in fractions]
    if (not all(value.is_finite() and value > 0 for value in (total, step, minimum, *fractions))
            or not fractions or abs(sum(fractions) - 1) > Decimal("0.000000001")):
        raise ValueError("Invalid volume allocation")
    total = (total / step).to_integral_value(ROUND_DOWN) * step
    if total < minimum:
        raise ValueError("Volume below minimum")
    amounts = []
    carry = Decimal(0)
    for fraction in fractions[:-1]:
        desired = total * fraction + carry
        amount = (desired / step).to_integral_value(ROUND_DOWN) * step
        if amount < minimum:
            amount = Decimal(0)
        amounts.append(amount)
        carry = desired - amount
    amounts.append(total - sum(amounts))
    if amounts[-1] < minimum:
        for index in range(len(amounts) - 2, -1, -1):
            amounts[-1] += amounts[index]
            amounts[index] = Decimal(0)
            if amounts[-1] >= minimum:
                break
    return amounts


class MexcPaperBroker:
    stop_capable = True  # paper worker applies SL/TP on every quote (sync_paper_stops)
    supports_close_reason = True

    def __init__(self, now=None):
        self.now = now

    def find_order(self, key):
        with Session() as s:
            cmd = s.get(PaperCommand, _cmd_id(key))
            if cmd is None:
                return None
            trade = s.get(PaperTrade, cmd.result["trade_id"])
            out = {"broker_order_id": str(trade.id), "stop_attached": True, "fill_price": trade.entry,
                   "open_fee": trade.entry_fee}
            if trade.exit_time is not None:
                out.update(closed=True, net_pnl=trade.net_pnl, paper_exit_reason=trade.exit_reason,
                           broker_closed_at=trade.exit_time, exit_price=trade.exit,
                           close_fee=trade.exit_fee, funding=trade.funding_cost)
            return out

    def submit(self, key, symbol, side, size, stop, target):
        from . import paper
        from .futures_symbols import symbol_scope

        with symbol_scope(symbol), Session.begin() as s:
            wallet = paper.lock_wallet(s)
            payload = {"key": key, "symbol": symbol, "side": side, "size": size, "stop": stop, "target": target}
            if paper.replay_command(s, _cmd_id(key), payload):
                return {"status": "accepted", **self.find_order(key)}
            paper.fresh_quote(wallet)
            price = paper.execution_price(wallet, side, opening=True)
            trade = paper.create_position(
                s,
                wallet,
                side,
                size * price,
                stop,
                target,
                origin="runner",
                fill_price=price,
                cross_margin=True,
            )
            mon = dict(trade.monitoring or {})
            mon["risk"] = abs(float(price) - float(stop))
            mon["original_quantity"] = float(trade.quantity)
            trade.monitoring = mon
            tid = trade.id
            open_fee = trade.entry_fee
            s.add(PaperCommand(id=_cmd_id(key), payload=payload, result={"trade_id": tid}))
        return {"status": "accepted", "broker_order_id": str(tid), "stop_attached": True, "fill_price": price,
                "open_fee": open_fee}

    def find_partial(self, key, name="tp1"):
        with Session() as session:
            command = session.get(PaperCommand, _cmd_id(key, name))
            return dict(command.result) if command else None

    def partial_close(self, key, symbol, side, fraction=0.5, *, name="tp1", parts=None):
        """Close a fraction of the open MEXC paper trade idempotently without changing remaining entry_fee/funding."""
        from . import paper
        from .futures_symbols import symbol_scope

        cmd_key = _cmd_id(key, name)
        with symbol_scope(symbol), Session.begin() as s:
            wallet = paper.lock_wallet(s)
            existing = s.get(PaperCommand, cmd_key)
            if existing is not None:
                return dict(existing.result)
            open_cmd = s.get(PaperCommand, _cmd_id(key))
            if open_cmd is None:
                return {"status": "not_found"}
            trade = s.get(PaperTrade, open_cmd.result["trade_id"])
            if trade is None or trade.exit_time is not None:
                return {"status": "already_closed"}

            info = wallet.contract or {}
            if trade.contracts:
                unit = positive_decimal(info.get("volUnit"))
                min_vol = positive_decimal(info.get("minVol"))
                contract_size = positive_decimal(info.get("contractSize"))
                contracts = positive_decimal(trade.contracts)
                if parts:
                    original = positive_decimal((trade.monitoring or {}).get("original_quantity")) / contract_size
                    allocations = split_volume(original, unit, min_vol, [part["fraction"] for part in parts])
                    cut_contracts = allocations[next(index for index, part in enumerate(parts) if part["name"] == name)]
                    if not cut_contracts:
                        return {"status": "skipped", "remaining_size": float(trade.quantity)}
                else:
                    cut_contracts = (contracts * positive_decimal(fraction) / unit).to_integral_value(ROUND_DOWN) * unit
                if cut_contracts < min_vol or contracts - cut_contracts < min_vol:
                    return {
                        "status": "single_leg_fallback",
                        "closed_size": 0.0,
                        "remaining_size": float(trade.quantity),
                    }
                cut_qty = round(float(cut_contracts * contract_size), 8)
                rem_contracts = float(contracts - cut_contracts)
                rem_qty = round(float((contracts - cut_contracts) * contract_size), 8)
            else:
                original = float((trade.monitoring or {}).get("original_quantity") or trade.quantity)
                cut_qty = round((original if parts else float(trade.quantity)) * fraction, 8)
                rem_qty = round(float(trade.quantity) - cut_qty, 8)
                rem_contracts = trade.contracts
                if cut_qty <= 0 or rem_qty <= 0:
                    return {
                        "status": "single_leg_fallback",
                        "closed_size": 0.0,
                        "remaining_size": float(trade.quantity),
                    }

            paper.fresh_quote(wallet)
            price = paper.execution_price(wallet, side, opening=False)
            fee = round(price * cut_qty * wallet.fee_bps / 10000, 8)
            dir_sign = 1 if side == "long" else -1
            gross = dir_sign * cut_qty * (price - trade.entry)
            realized_leg = round(gross - fee, 8)
            cash = paper.master(s)
            cash.balance = round(cash.balance + realized_leg, 8)

            mon = dict(trade.monitoring or {})
            mon["realized_net"] = round(float(mon.get("realized_net", 0.0)) + realized_leg, 8)
            mon[f"{name}_done"] = True
            trade.monitoring = mon
            trade.quantity = rem_qty
            trade.contracts = rem_contracts
            res = {
                "status": "partial_closed",
                "closed_size": cut_qty,
                "remaining_size": rem_qty,
                "realized_net": realized_leg,
                "exit_price": price,
            }
            s.add(PaperCommand(id=cmd_key, payload={"key": key, "fraction": fraction}, result=res))
            return res

    def update_stop(self, key, symbol, side, new_stop):
        """Strictly tighten protective SL on the open MEXC paper trade."""
        from . import paper
        from .futures_symbols import symbol_scope

        with symbol_scope(symbol), Session.begin() as s:
            wallet = paper.lock_wallet(s)
            open_cmd = s.get(PaperCommand, _cmd_id(key))
            if open_cmd is None:
                return {"updated": False, "reason": "not_found"}
            trade = s.get(PaperTrade, open_cmd.result["trade_id"])
            if trade is None or trade.exit_time is not None:
                return {"updated": False, "reason": "already_closed"}
            next_stop = float(new_stop)
            old_stop = float(trade.stop)
            if (side == "long" and next_stop <= old_stop + 1e-9) or (
                side == "short" and next_stop >= old_stop - 1e-9
            ):
                return {"updated": False, "reason": "not_tightened", "stop": old_stop}
            q = wallet.quote or {}
            mkt = q.get("bid1") if side == "long" else q.get("ask1")
            if isinstance(mkt, (int, float)) and mkt > 0:
                if (side == "long" and next_stop >= mkt) or (side == "short" and next_stop <= mkt):
                    return {"updated": False, "reason": "crosses_market", "stop": old_stop}
            trade.stop = next_stop
            return {"updated": True, "stop": next_stop}

    def close(self, key, symbol, side, size, *, reason="runner"):
        from . import paper
        from .futures_symbols import symbol_scope

        order_key = key.removesuffix(":close")
        with symbol_scope(symbol), Session.begin() as s:
            wallet = paper.lock_wallet(s)
            trade = s.get(PaperTrade, s.get(PaperCommand, _cmd_id(order_key)).result["trade_id"])
            if trade.exit_time is None:
                paper.close_position(s, wallet, trade, reason, int(self.now or time.time()))
            return {"net_pnl": trade.net_pnl, "source": "mexc_paper", "paper_exit_reason": trade.exit_reason,
                    "broker_closed_at": trade.exit_time, "exit_price": trade.exit,
                    "close_fee": trade.exit_fee, "funding": trade.funding_cost}


def _deal_amount(raw):
    if isinstance(raw, dict):
        raw = raw.get("amount")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _net_pnl_from_deals(deals):
    closes = [d for d in deals if d.get("type") == "close"]
    if not closes or any(_deal_amount(d.get("profit")) is None for d in closes):
        return None
    vals = [_deal_amount(d.get(k)) for d in deals for k in ("profit", "commission", "swap")]
    if any(v is not None and not math.isfinite(v) for v in vals):
        return None
    return sum(v or 0.0 for v in vals)


def _tp1_at_target(exit_price, leg, side):
    try:
        request = leg.get("request") or {}
        stop_text = request.get("stop_loss_price")
        if not isinstance(stop_text, str) or not stop_text.replace(".", "", 1).isdigit():
            return False
        digits = len(stop_text.partition(".")[2])
        if digits > 10 or side not in ("long", "short"):
            return False
        tick = Decimal(1).scaleb(-digits)
        price = positive_decimal(exit_price)
        target = positive_decimal(request.get("take_profit_price"))
        return price >= target - tick if side == "long" else price <= target + tick
    except (TypeError, ValueError, ArithmeticError):
        return False


def _leg_close_reason(exit_price, leg, plan, pid, name, status=None):
    reason = plan.get("notification_close_reason")
    if status == "closing" and pid in (plan.get("close_requested_ids") or []):
        reason = str(reason or "unknown")
        return f"Runner đóng ({EXIT_LABELS.get(reason, reason)})"
    request = leg.get("request") or {}
    stop_text = request.get("stop_loss_price")
    target = request.get("take_profit_price")
    if target is None:
        target = next((part.get("price") for part in take_profits(plan) if part.get("name") == name),
                      plan.get("tp1" if name == "tp1" else "tp2") if name in ("tp1", "main") else None)
    stop = (plan.get("exness_stop_floors") or {}).get(pid)
    if stop is None:
        stop = leg.get("stop") if leg.get("stop") is not None else stop_text
    if (plan.get("exness_stop_intents") or {}).get(pid):
        return "Khác / chưa xác định"
    try:
        prices = [Decimal(str(value)) for value in (exit_price, target, stop)]
        if not all(value.is_finite() and value > 0 for value in prices):
            return "Khác / chưa xác định"
        # ponytail: So giá trong một tick gửi đi; thiếu độ chính xác dùng 0.000001.
        digits = len(stop_text.split(".")[1]) if isinstance(stop_text, str) and stop_text.count(".") == 1 and stop_text.replace(".", "").isdigit() else 6
        tick = Decimal(1).scaleb(-digits) if 1 <= digits <= 8 else Decimal("0.000001")
        matches_tp = abs(prices[0] - prices[1]) <= tick
        matches_sl = abs(prices[0] - prices[2]) <= tick
        return "Chạm TP leg" if matches_tp and not matches_sl else "Chạm SL" if matches_sl and not matches_tp else "Khác / chưa xác định"
    except (TypeError, ValueError, ArithmeticError):
        return "Khác / chưa xác định"


def _extract_position_id(resp):
    if not isinstance(resp, dict):
        return None
    for candidate in (
        resp.get("position_id"),
        resp["position"].get("position_id") if isinstance(resp.get("position"), dict) else None,
        resp["order"].get("position_id") if isinstance(resp.get("order"), dict) else None,
        resp["data"].get("position_id") if isinstance(resp.get("data"), dict) else None,
    ):
        if candidate is not None and str(candidate).strip():
            return str(candidate).strip()
    return None


class ExnessDemoBroker:
    leg_reconciliation = True
    stop_capable = True  # SL is sent with the order (stop_loss_price)

    def __init__(self, client, quote_source, history):
        """client: ExnessDemoClient; quote_source(): fresh quote dict; history(api, kind, start, end): iterator."""
        self.client, self.quote_source, self.history = client, quote_source, history

    @staticmethod
    def _expected_direction(side):
        if side == "long":
            return "buy"
        if side == "short":
            return "sell"
        return side

    def _position_id_by_comment(self, comment, start, end, *, symbol, direction):
        if self.history is None:
            return None
        ids = set()
        for item in self.history(self.client.api, "orders", start, end):
            order = item["order"]
            if (order.get("comment") == comment and order.get("state") == "filled" and order.get("position_id")
                    and order.get("order_type") != "sltp" and order.get("instrument", symbol) == symbol
                    and (order.get("direction") or order.get("side") or direction) == direction):
                ids.add(str(order["position_id"]))
        return next(iter(ids)) if len(ids) == 1 else None

    @staticmethod
    def _leg_key(key: str, name: str) -> str:
        return key if name == "main" else hashlib.sha256(json.dumps([key, name], separators=(",", ":")).encode()).hexdigest()[:32]

    @staticmethod
    def _leg_comment(key: str, name: str) -> str:
        return key[:32] if name == "main" else f"{key[:28]}:tp1" if name == "tp1" else ExnessDemoBroker._leg_key(key, name)

    def _position_deals(self, pid, start, end, *, refresh=False):
        account = getattr(self.client.api, "account_id", "")
        with Session() as s:
            cached = [
                row.snapshot
                for row in s.scalars(
                    select(ExnessDeal)
                    .where(ExnessDeal.account == account, ExnessDeal.position_id == pid)
                    .order_by(ExnessDeal.event_time, ExnessDeal.deal_id)
                ).all()
            ]
        if not refresh and any(d.get("type") == "close" for d in cached):
            return cached
        try:
            remote = [
                {**item["deal"], "event_time": item.get("event_time") or item["deal"].get("event_time")}
                for item in self.history(self.client.api, "deals", start, end)
                if str(item["deal"].get("position_id")) == pid
            ]
        except Exception:
            if not cached:
                raise
            return cached
        return remote or cached

    def _claimed_leg_pids(self, pos, name, leg):
        position_id = pos["id"] if hasattr(pos, "keys") else pos.id
        plan = (pos["execution_plan"] if hasattr(pos, "keys") else pos.execution_plan) or {}
        with Session() as session:
            others = session.scalars(select(RunnerPosition).where(
                RunnerPosition.account == str(self.client.api.account_id), RunnerPosition.venue == "exness",
                RunnerPosition.id != position_id)).all()
            claimed = {str(pid) for other in others for pid in
                       (other.broker_order_id, (other.execution_plan or {}).get("tp1_broker_order_id")) if pid}
            claimed.update(str(pid) for other in others for item in ((other.execution_plan or {}).get("exness_legs") or {}).values()
                           for pid in (item.get("pid"), item.get("response_pid")) if pid)
        claimed.update(str(pid) for leg_name, item in (plan.get("exness_legs") or {}).items() if leg_name != name
                       for pid in (item.get("pid"), item.get("response_pid")) if pid)
        claimed.update(str(pid) for pid in leg.get("before_ids", []))
        return claimed

    def candidates(self, pos, name, leg, snap, *, legacy=False):
        account = str(self.client.api.account_id)
        if pos.account != account or not isinstance(snap.get("positions"), list) or not isinstance(snap.get("orders"), list):
            raise RuntimeError("Incomplete Exness snapshot")
        if not legacy:
            before_ids = leg.get("before_ids")
            if not isinstance(before_ids, list) or any(not isinstance(pid, str) or not pid.isdigit() for pid in before_ids):
                return []
        before = set(leg.get("before_ids") or [])
        body = leg.get("request") or {}
        if legacy:
            condition = self.client.api.condition(pos.symbol)
            step = positive_decimal(condition["volume_step"])
            volume = (positive_decimal(pos.size) / positive_decimal(condition["contract_size"]) / step).to_integral_value(rounding=ROUND_DOWN) * step
            plan = pos.execution_plan or {}
            body = {"volume": str(volume), "stop_loss_price": leg.get("stop") or pos.stop,
                    "take_profit_price": plan.get("tp1") if name == "tp1" else plan.get("tp2") or pos.target}
        try:
            expected_volume = positive_decimal(body["volume"])
            expected_stop = positive_decimal(body["stop_loss_price"])
            expected_target = positive_decimal(body["take_profit_price"]) if body.get("take_profit_price") is not None else None
            plan = pos.execution_plan or {}
            digits = condition.get("point_digits") if legacy else max(0, -expected_stop.as_tuple().exponent)
            if type(digits) is not int or not 0 <= digits <= 10:
                return []
            tick = Decimal(1).scaleb(-digits)
            if legacy:
                expected_stop = expected_stop.quantize(tick)
                expected_target = expected_target.quantize(tick) if expected_target is not None else None
            plan_stop = plan.get("initial_stop") or plan.get("current_stop")
            plan_target = next((part.get("price") for part in take_profits(plan) if part.get("name") == name),
                               plan.get("tp1" if name == "tp1" else "tp2") if name in ("tp1", "main") else None)
            if plan_stop is not None and positive_decimal(plan_stop).quantize(tick) != expected_stop:
                return []
            if plan_target is not None and (expected_target is None or positive_decimal(plan_target).quantize(tick) != expected_target):
                return []
            started = float(leg["at"])
            if not math.isfinite(started):
                return []
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return []
        claimed = self._claimed_leg_pids(pos, name, leg)
        candidates = []
        for row in snap["positions"]:
            if not isinstance(row, dict) or not str(row.get("position_id") or "").isdigit():
                raise RuntimeError("Incomplete Exness position")
            pid = str(row["position_id"])
            if pid in before or pid in claimed:
                continue
            if not row.get("instrument"):
                raise RuntimeError("Incomplete Exness instrument")
            if row["instrument"] != pos.symbol:
                continue
            if row.get("account_id") is not None and str(row["account_id"]) != account:
                continue
            direction = row.get("direction") or row.get("side")
            if direction not in ("buy", "sell"):
                raise RuntimeError("Incomplete Exness direction")
            if direction != self._expected_direction(pos.side):
                continue
            try:
                timestamp = datetime.fromisoformat(row["create_time"].replace("Z", "+00:00"))
                if timestamp.tzinfo is None:
                    raise ValueError("Missing timezone")
                if not started - 5 <= timestamp.timestamp() <= started + 180:
                    continue
                if positive_decimal(row["volume"]) != expected_volume:
                    continue
                protection = [order for order in snap["orders"] if str(order.get("position_id")) == pid and order.get("order_type") == "sltp"]
                if len(protection) != 1 or not str(protection[0].get("order_id") or "").isdigit():
                    raise ValueError("Missing or ambiguous protection")
                actual_stop = positive_decimal(protection[0].get("stop_loss_price"))
                if (pos.side == "long" and actual_stop < expected_stop) or (pos.side == "short" and actual_stop > expected_stop):
                    continue
                if expected_target is not None and positive_decimal(protection[0].get("take_profit_price")) != expected_target:
                    continue
            except (KeyError, TypeError, ValueError, ArithmeticError, OverflowError) as exc:
                raise RuntimeError("Incomplete Exness candidate evidence") from exc
            candidates.append({"pid": pid, "create_time": row["create_time"], "volume": str(row["volume"]),
                               "stop": str(protection[0]["stop_loss_price"]), "target": protection[0].get("take_profit_price")})
        return candidates

    def probe_unopened(self, pos, leg, now, *, evidence=None, exclusions=None):
        snap = evidence[0] if evidence is not None else self.client.snapshot()
        if not isinstance(snap.get("positions"), list) or not isinstance(snap.get("orders"), list) or self.history is None:
            raise RuntimeError("Incomplete Exness evidence")
        start = int(leg["at"]) - 300
        orders = evidence[1] if evidence is not None else list(self.history(self.client.api, "orders", start, now))
        deals = evidence[2] if evidence is not None else list(self.history(self.client.api, "deals", start, now))
        name = next((name for name, item in ((pos["execution_plan"] or {}).get("exness_legs") or {}).items() if item is leg), None)
        claimed = self._claimed_leg_pids(pos, name, leg)
        ambiguous, incomplete, unidentified, pids = False, False, False, set()
        missing_orders, missing_deals = {}, {}
        rows = [("position", row) for row in snap["positions"]] + [("order", row) for row in snap["orders"]]
        rows += [("order", item.get("order") if isinstance(item, dict) else None) for item in orders]
        rows += [("deal", item.get("deal") if isinstance(item, dict) else None) for item in deals]
        identities = {}
        missing_ids = {(kind, str(row[f"{kind}_id"])) for kind, row in rows
                       if kind in ("order", "deal") and isinstance(row, dict)
                       and row.get(f"{kind}_id") and not row.get("position_id")}
        for kind, row in rows:
            if kind not in ("order", "deal") or not isinstance(row, dict) or not row.get(f"{kind}_id"):
                continue
            key = (kind, str(row[f"{kind}_id"]))
            if key not in missing_ids:
                continue
            identity = (row.get("instrument"), row.get("direction") or row.get("side"), row.get("volume"),
                        row.get("comment"), row.get("position_id"))
            previous = identities.get(key, (None,) * len(identity))
            if any(left not in (None, "") and right not in (None, "") and str(left) != str(right)
                   for left, right in zip(previous, identity)):
                unidentified = True
            identities[key] = tuple(left if left not in (None, "") else right for left, right in zip(previous, identity))
        for kind, row in rows:
            if not isinstance(row, dict):
                ambiguous = True
                incomplete = True
                unidentified = True
                continue
            pid = str(row.get("position_id") or "")
            if not pid and ((kind == "deal" and row.get("type") and row.get("type") not in ("open", "close"))
                            or (kind == "order" and row.get("state") in ("rejected", "cancelled", "canceled", "expired"))):
                continue
            excluded = exclusions or {}
            identifier = str(row.get(f"{kind}_id") or "") if kind in ("order", "deal") else ""
            own_comment = self._leg_comment(pos["order_id"], name)
            if (row.get("comment") != own_comment and (not pid or pid != str(leg.get("response_pid") or ""))
                    and ((pid and pid in excluded.get("pids", []))
                         or (not pid and identifier and identifier in excluded.get(f"{kind}s", [])))):
                continue
            if pid and pid in claimed:
                continue
            symbol, direction = row.get("instrument"), row.get("direction") or row.get("side")
            if row.get("order_type") == "sltp" and pid:
                matches = [item for item in snap["positions"] if isinstance(item, dict) and str(item.get("position_id")) == pid]
                if len(matches) == 1:
                    symbol = symbol or matches[0].get("instrument")
                    direction = direction or matches[0].get("direction") or matches[0].get("side")
            if symbol and symbol != pos["symbol"]:
                continue
            if direction in ("buy", "sell") and direction != self._expected_direction(pos["side"]):
                continue
            ambiguous = True
            if not pid or not symbol or direction not in ("buy", "sell"):
                incomplete = True
            if not pid:
                identifier = str(row.get(f"{kind}_id") or "") if kind in ("order", "deal") else ""
                if identifier:
                    collection = missing_orders if kind == "order" else missing_deals
                    collection[identifier] = {**collection.get(identifier, {}),
                                              **{key: value for key, value in row.items() if value not in (None, "")}}
                else:
                    unidentified = True
            elif not symbol or direction not in ("buy", "sell"):
                unidentified = True
            if pid:
                pids.add(pid)
        return {"clean": not ambiguous, "pids": sorted(pids), "incomplete": incomplete,
                "unidentified": unidentified, "missing_orders": missing_orders, "missing_deals": missing_deals}

    def _strong_late_leg(self, pos, name, leg, snap, start, end, *, snapshot_only=False):
        if (not isinstance(leg.get("before_ids"), list)
                or any(not isinstance(pid, str) or not pid.isdigit() for pid in leg["before_ids"])):
            return None
        comment = self._leg_comment(pos.order_id, name)
        positions = snap["positions"]
        identified = {str(row.get("position_id") or "") for row in positions
                      if isinstance(row, dict) and row.get("comment") == comment}
        response = str(leg.get("response_pid") or "")
        if response:
            identified.add(response)
        deals = []
        if not snapshot_only:
            if self.history is None:
                return None
            orders = [item["order"] for item in self.history(self.client.api, "orders", start, end)]
            identified.update(str(order.get("position_id") or "") for order in orders
                              if order.get("comment") == comment and order.get("state") == "filled"
                              and order.get("order_type") != "sltp")
            deals = [{**item["deal"], "event_time": item.get("event_time") or item["deal"].get("event_time")}
                     for item in self.history(self.client.api, "deals", start, end)]
        if len(identified) != 1:
            return None
        pid = next(iter(identified))
        if not pid.isdigit() or pid in self._claimed_leg_pids(pos, name, leg):
            return None
        rows = [row for row in positions if isinstance(row, dict) and str(row.get("position_id") or "") == pid]
        if len(rows) > 1:
            return None
        if not rows and not snapshot_only:
            rows = [deal for deal in deals if str(deal.get("position_id") or "") == pid and deal.get("type") == "open"]
            if len(rows) != 1 or not self._deals_prove_full_close(deals, account=str(self.client.api.account_id),
                                                                  pid=pid, symbol=pos.symbol,
                                                                  expected_dir=self._expected_direction(pos.side)):
                return None
        if len(rows) != 1:
            return None
        row = rows[0]
        try:
            stamp = datetime.fromisoformat((row.get("create_time") or row["event_time"]).replace("Z", "+00:00"))
            if (stamp.tzinfo is None or stamp.timestamp() < float(leg["at"]) - 5
                    or row.get("instrument") != pos.symbol
                    or (row.get("direction") or row.get("side")) != self._expected_direction(pos.side)
                    or positive_decimal(row["volume"]) != positive_decimal(leg["request"]["volume"])
                    or (row.get("account_id") is not None and str(row["account_id"]) != str(self.client.api.account_id))):
                return None
        except (KeyError, TypeError, ValueError, ArithmeticError, OverflowError):
            return None
        return pid

    def find_unopened_history(self, position_id, name, now):
        with Session() as session:
            pos = session.get(RunnerPosition, position_id)
            if not pos or pos.account != str(self.client.api.account_id):
                raise RuntimeError("Exness runner account mismatch")
            leg = ((pos.execution_plan or {}).get("exness_legs") or {}).get(name)
            if not leg or leg.get("state") != "not_opened":
                return None
            snap = self.client.snapshot()
            if not isinstance(snap.get("positions"), list) or not isinstance(snap.get("orders"), list):
                raise RuntimeError("Incomplete Exness snapshot")
            return self._strong_late_leg(pos, name, leg, snap, max(1, int(leg["at"]) - 300), now)

    def recheck_unopened_before_cancel(self, pos, now):
        with Session() as session:
            current = session.get(RunnerPosition, pos["id"])
            if not current or current.account != str(self.client.api.account_id):
                raise RuntimeError("Exness runner account mismatch")
            snap = self.client.snapshot()
            if not isinstance(snap.get("positions"), list) or not isinstance(snap.get("orders"), list):
                raise RuntimeError("Incomplete Exness snapshot")
            recovered, clean = {}, True
            for name, leg in ((pos.get("execution_plan") or {}).get("exness_legs") or {}).items():
                if leg.get("state") != "not_opened":
                    continue
                if (not isinstance(leg.get("before_ids"), list)
                        or any(not isinstance(pid, str) or not pid.isdigit() for pid in leg["before_ids"])):
                    clean = False
                    continue
                pid = self._strong_late_leg(current, name, leg, snap, max(1, int(leg["at"]) - 300), now)
                if pid:
                    recovered[name] = pid
                else:
                    start = int(leg["at"]) - 300
                    orders = list(self.history(self.client.api, "orders", start, now))
                    deals = list(self.history(self.client.api, "deals", start, now))
                    probe = self.probe_unopened(pos, leg, now, evidence=(snap, orders, deals),
                                                exclusions=leg.get("owner_exclusions"))
                    clean = probe["clean"] and not probe["unidentified"] and clean
            return {"recovered_legs": recovered, "clean": clean}

    def find_order(self, key, since=None, *, approved_pid=None):
        now = int(time.time())
        with Session() as s:
            pos = s.scalar(select(RunnerPosition).where(RunnerPosition.order_id == key))
        if pos is None:
            return None
        account = str(self.client.api.account_id)
        if pos.account != account:
            raise RuntimeError("Exness runner account mismatch")
        plan = pos.execution_plan or {}
        manifest = plan.get("exness_legs")
        legs = dict(manifest or {"main": {"pid": pos.broker_order_id}})
        if not manifest and plan.get("split_legs"):
            legs["tp1"] = {"pid": plan.get("tp1_broker_order_id")}
        if manifest:
            legs = {name: leg for name, leg in legs.items() if not leg_never_opened(leg)}
        if not legs:
            return None
        started = min([int(leg["at"]) for leg in legs.values() if leg.get("at")] or [now])
        base = int(since or pos.opened_at or started)
        start, end = max(1, base - 86400), now + 60
        snap = self.client.snapshot()
        if not isinstance(snap.get("positions"), list) or not isinstance(snap.get("orders"), list):
            raise RuntimeError("Incomplete Exness snapshot")
        recovered_legs = {}
        if manifest and pos.status in ("pending", "open", "closing"):
            for name, leg in manifest.items():
                if leg.get("state") == "not_opened" and "before_ids" in leg:
                    pid = self._strong_late_leg(pos, name, leg, snap, start, end, snapshot_only=True)
                    if pid:
                        recovered_legs[name] = pid
        ids, open_ids, closed_ids, protected_ids = {}, set(), set(), set()
        direction = self._expected_direction(pos.side)
        fills = []
        for name, leg in legs.items():
            pid = str(leg.get("pid") or "")
            if not pid or pid.startswith("pending:"):
                if manifest and (pos.status == "pending" or (pos.status in ("open", "closing") and "before_ids" in leg)):
                    legacy = "before_ids" not in leg
                    try:
                        matches = self.candidates(pos, name, leg, snap, legacy=legacy)
                        if not legacy and not matches and self.history:
                            response_pid = str(leg.get("response_pid") or "")
                            if response_pid:
                                deals = self._position_deals(response_pid, start, end)
                            else:
                                deals = [{**item["deal"], "event_time": item.get("event_time") or item["deal"].get("event_time")}
                                         for item in self.history(self.client.api, "deals", start, end)]
                            pids = {str(deal["position_id"]) for deal in deals if deal.get("position_id")}
                            historical_positions = []
                            for deal_pid in pids:
                                opens = [deal for deal in deals if deal.get("type") == "open" and str(deal.get("position_id")) == deal_pid]
                                if len(opens) == 1 and self._deals_prove_full_close(deals, account=account, pid=deal_pid, symbol=pos.symbol, expected_dir=direction):
                                    historical_positions.append({**opens[0], "create_time": opens[0].get("event_time")})
                            if historical_positions:
                                orders = [item["order"] for item in self.history(self.client.api, "orders", start, end)]
                                matches = self.candidates(pos, name, leg, {"positions": historical_positions, "orders": orders})
                    except Exception:
                        if legacy:
                            continue
                        matches = []
                    if legacy:
                        if matches:
                            logging.getLogger(__name__).warning("exness_legacy_candidates account=%s position_id=%s symbol=%s side=%s leg=%s submitted_at=%s candidates=%s", account, pos.id, pos.symbol, pos.side, name, leg.get("at"), matches)
                        if not approved_pid or len(legs) != 1 or len(matches) != 1 or matches[0]["pid"] != str(approved_pid):
                            continue
                    if len(matches) == 1 and (not leg.get("response_pid") or leg["response_pid"] == matches[0]["pid"]):
                        pid = matches[0]["pid"]
                    elif not legacy:
                        try:
                            pid = self._strong_late_leg(pos, name, leg, snap, start, end) or ""
                        except Exception:
                            pid = ""
                        if not pid:
                            continue
                    else:
                        continue
                else:
                    pid = ""
            if not pid or pid.startswith("pending:"):
                comment = self._leg_comment(key, name)
                matches = {str(row["position_id"]) for row in snap["positions"]
                           if row.get("comment") == comment and row.get("position_id")}
                try:
                    pid = next(iter(matches)) if len(matches) == 1 else self._position_id_by_comment(
                        comment, start, end, symbol=pos.symbol, direction=direction)
                except Exception:
                    continue
            if not pid:
                continue
            ids[name] = pid
            row = next((r for r in snap["positions"] if str(r.get("position_id")) == pid), None)
            if row is None:
                if self._is_leg_confirmed_closed(pid, symbol=pos.symbol, side=pos.side,
                                                 search_start=start, search_end=end):
                    closed_ids.add(pid)
                continue
            if row.get("instrument", pos.symbol) != pos.symbol or (row.get("direction") or row.get("side") or direction) != direction:
                raise RuntimeError("Exness leg identity mismatch")
            open_ids.add(pid)
            try:
                fills.append((float(positive_decimal(row["open_price"])), float(positive_decimal(row["volume"]))))
            except (KeyError, ValueError, TypeError, ArithmeticError):
                pass
            for order in snap["orders"]:
                if (str(order.get("position_id")) != pid or order.get("order_type") != "sltp"
                        or not str(order.get("order_id") or "").isdigit()):
                    continue
                try:
                    actual = positive_decimal(order.get("stop_loss_price"))
                    target = positive_decimal(leg.get("stop") or (plan.get("initial_stop") if leg.get("stop_sync") or not leg.get("pid") else None) or pos.stop)
                except (ValueError, TypeError, ArithmeticError):
                    continue
                if actual >= target if pos.side == "long" else actual <= target:
                    protected_ids.add(pid)
        unresolved = [name for name in legs if name not in ids]
        known_complete = len(set(ids.values())) == len(ids) and len(open_ids | closed_ids) == len(ids)
        complete = not unresolved and known_complete
        closed = complete and not open_ids
        out = {"broker_order_id": ids.get("main"), "tp1_broker_order_id": ids.get("tp1"),
               "leg_ids": ids, "open_ids": open_ids, "closed_ids": closed_ids, "closed": closed, "complete": complete,
               "unresolved": unresolved, "known_complete": known_complete,
               "stop_attached": known_complete and bool(open_ids) and open_ids == protected_ids,
               "unprotected": bool(open_ids - protected_ids),
               "recovered_legs": recovered_legs,
               "split_legs": len(manifest) > 1 if manifest else "tp1" in legs}
        try:
            open_volumes = {str(row["position_id"]): str(positive_decimal(row["volume"]).normalize())
                            for row in snap["positions"] if str(row.get("position_id")) in open_ids}
            if set(open_volumes) == open_ids:
                out["open_volumes"] = open_volumes
        except (KeyError, TypeError, ValueError, ArithmeticError):
            pass
        if ids.get("tp1") and not manifest and not plan.get("tp1_broker_order_id"):
            with Session.begin() as session:
                current = session.get(RunnerPosition, pos.id, with_for_update=True)
                if current and not (current.execution_plan or {}).get("tp1_broker_order_id"):
                    current.execution_plan = {**(current.execution_plan or {}), "tp1_broker_order_id": ids["tp1"]}
        if fills and len(fills) == len(open_ids):
            out["fill_price"] = sum(price * volume for price, volume in fills) / sum(volume for _, volume in fills)
        if open_ids:
            out["stop"] = next((leg["stop"] for leg in legs.values() if leg.get("stop")), pos.stop)
        if manifest and len(manifest) > 1 and closed_ids:
            summaries = {}
            for name, pid in ids.items():
                if pid not in closed_ids:
                    continue
                try:
                    deals = self._position_deals(pid, start, end)
                    if not self._deals_prove_full_close(deals, account=account, pid=pid, symbol=pos.symbol, expected_dir=direction):
                        continue
                    unique = {}
                    for deal in deals:
                        if str(deal.get("position_id")) == pid and deal.get("type") in ("open", "close"):
                            unique.setdefault(str(deal["deal_id"]), deal)
                    deals = list(unique.values())
                    closes = [deal for deal in deals if deal["type"] == "close"]
                    volume = sum(float(positive_decimal(deal["volume"])) for deal in closes)
                    prices = [_deal_amount(deal.get("price")) for deal in closes]
                    close_volume = [positive_decimal(deal["volume"]) for deal in closes]
                    exit_decimal = (sum(Decimal(str(value)) * amount for value, amount in zip(prices, close_volume)) / sum(close_volume)
                                    if all(value is not None and math.isfinite(value) and value > 0 for value in prices) else None)
                    exit_price = float(exit_decimal) if exit_decimal is not None else None
                    missing = sorted({field for deal in deals for field in ("commission", "swap")
                                      if (value := _deal_amount(deal.get(field))) is None or not math.isfinite(value)})
                    stamps = []
                    for deal in closes:
                        stamp = deal.get("event_time")
                        if isinstance(stamp, str):
                            try:
                                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                                stamp = parsed.timestamp() if parsed.tzinfo else None
                            except (ValueError, OverflowError):
                                stamp = None
                        if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp <= 0:
                            stamps = []
                            break
                        stamps.append(stamp)
                    at_target = _tp1_at_target(exit_decimal, legs[name], pos.side)
                    summaries[name] = {"pid": pid, "volume": volume, "price": exit_price,
                                       "pnl": _net_pnl_from_deals(deals), "missing": missing,
                                       "at_target": at_target,
                                       "tp1_at_target": name == "tp1" and at_target,
                                       "reason": _leg_close_reason(exit_decimal, legs[name], plan, pid, name, pos.status),
                                       "closed_at": max(stamps) if stamps else None}
                except Exception:
                    continue
            out["leg_summaries"] = summaries
            open_rows = [row for row in snap["positions"] if str(row.get("position_id")) in open_ids]
            try:
                out["open_lots"] = sum(float(positive_decimal(row["volume"])) for row in open_rows) if len(open_rows) == len(open_ids) else None
            except (KeyError, TypeError, ValueError, ArithmeticError):
                out["open_lots"] = None
            out["open_leg_count"] = len(open_ids) if complete else None
            try:
                out["original_lots"] = sum(float(positive_decimal(leg["request"]["volume"])) for leg in legs.values())
            except (KeyError, TypeError, ValueError, ArithmeticError):
                out["original_lots"] = None
        if closed:
            leg_deals = {pid: (self._position_deals(pid, start, end, refresh=True) if pos.status == "closed"
                               else self._position_deals(pid, start, end)) for pid in closed_ids}
            pnls = [_net_pnl_from_deals(deals) for deals in leg_deals.values()]
            out["net_pnl"] = sum(pnls) if all(p is not None for p in pnls) else None
            close_deals = [deal for deals in leg_deals.values() for deal in deals if deal.get("type") == "close"]
            proven = all(self._deals_prove_full_close(deals, account=account, pid=pid, symbol=pos.symbol,
                                                       expected_dir=direction) for pid, deals in leg_deals.items())
            out["close_deals_complete"] = bool(close_deals and proven)
            out["missing_close_costs"] = (sorted({key for deal in close_deals for key in ("commission", "swap")
                                                   if (value := _deal_amount(deal.get(key))) is None or not math.isfinite(value)})
                                          if close_deals and proven else ["commission", "swap"])
            if proven and close_deals:
                prices = [_deal_amount(deal.get("price")) for deal in close_deals]
                if all(value is not None and math.isfinite(value) and value > 0 for value in prices) and len(set(prices)) == 1:
                    out["exit_price"] = prices[0]
                if len({str(deal.get("deal_id")) for deal in close_deals}) == len(close_deals):
                    for field, output in (("commission", "close_fee"), ("swap", "swap")):
                        values = [_deal_amount(deal.get(field)) for deal in close_deals]
                        if all(value is not None and math.isfinite(value) for value in values):
                            out[output] = sum(values)
            try:
                stops = {str(leg.get("pid")): Decimal(str(leg.get("stop") or pos.stop)) for leg in legs.values()}
                if proven and close_deals and all(Decimal(str(deal["price"])) == stops[str(deal["position_id"])] for deal in close_deals):
                    out["inferred_close_reason"] = "broker_stop_match"
            except (KeyError, ValueError, ArithmeticError):
                pass
            if proven:
                closes = [deal.get("event_time") for deals in leg_deals.values() for deal in deals
                          if deal.get("type") == "close"]
                try:
                    parsed = [datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                              if isinstance(stamp, str) and datetime.fromisoformat(stamp.replace("Z", "+00:00")).tzinfo
                              else stamp for stamp in closes]
                except (ValueError, OverflowError):
                    parsed = []
                if parsed and all(type(stamp) in (int, float) and math.isfinite(stamp) and stamp > 0 for stamp in parsed):
                    index = max(range(len(parsed)), key=parsed.__getitem__)
                    out["broker_closed_at"] = int(parsed[index])
                    out["deal_time"] = closes[index]
        if not manifest and not ids and pos.status == "pending":
            return None
        return out

    def unmatched_positions(self):
        snapshot = self.client.snapshot()
        if not isinstance(snapshot.get("positions"), list) or not isinstance(snapshot.get("orders"), list):
            raise RuntimeError("Incomplete Exness snapshot")
        account = str(self.client.api.account_id)
        with Session() as session:
            rows = session.scalars(select(RunnerPosition).where(RunnerPosition.account == account, RunnerPosition.venue == "exness")).all()
            claimed = {str(pid) for row in rows for pid in (row.broker_order_id, (row.execution_plan or {}).get("tp1_broker_order_id")) if pid}
            for row in rows:
                claimed.update(str(leg["pid"]) for leg in ((row.execution_plan or {}).get("exness_legs") or {}).values() if leg.get("pid"))
        valid = []
        for row in snapshot["positions"]:
            if not isinstance(row, dict) or not row.get("position_id") or not row.get("instrument"):
                logging.getLogger(__name__).warning("Incomplete Exness position")
            elif str(row["position_id"]) not in claimed:
                valid.append(row)
        return valid

    def _quote_source(self, symbol):
        return (lambda: self.quote_source(symbol)) if self.quote_source else None

    def _submit_leg(self, name, key, body, intent, accepted):
        kwargs = {"quote_source": self._quote_source(body["instrument"]), "build": lambda _q: body}
        if intent or getattr(self.client, "is_live", False):
            def on_submit(submission):
                if not intent:
                    return
                started = time.monotonic()
                snapshot = self.client.snapshot()
                if not isinstance(snapshot.get("positions"), list) or not isinstance(snapshot.get("orders"), list):
                    raise RuntimeError("Incomplete pre-submit snapshot")
                if any(not isinstance(row, dict) or not str(row.get("position_id") or "").isdigit() or not row.get("instrument") for row in snapshot["positions"]):
                    raise RuntimeError("Incomplete pre-submit position")
                delay = getattr(self.client.api, "next_request", 0) - time.monotonic()
                if delay > 10:
                    raise RuntimeError("Exness request delay too long")
                if delay > 0:
                    time.sleep(delay)
                if submission.get("quote"):
                    quote_source = self._quote_source(body["instrument"])
                    if quote_source:
                        submission["quote"] = quote_source()
                    validate_quote(submission["quote"])
                before = [str(row["position_id"]) for row in snapshot["positions"] if row["instrument"] == body["instrument"]]
                submitted_at = submission.get("submitted_at")
                if type(submitted_at) in (int, float) and math.isfinite(submitted_at):
                    submitted_at += max(0, time.monotonic() - started)
                intent(name, float(body["stop_loss_price"]), submission.get("quote"),
                       {"before_ids": before, "request": body, "submitted_at": submitted_at})
            kwargs["on_submit"] = on_submit
        response = self.client.mutate("POST", key, body, **kwargs)
        pid = _extract_position_id(response)
        if accepted:
            accepted(name, pid)
        return pid

    def submit(self, key, symbol, side, size, stop, target, *, intent=None, accepted=None):
        cond = self.client.prepare(symbol, require_flat=False)
        step, vmin = Decimal(str(cond["volume_step"])), Decimal(str(cond["volume_min"]))
        lots = (Decimal(str(size)) / Decimal(str(cond["contract_size"])) / step).to_integral_value(ROUND_DOWN) * step
        if lots < vmin or lots > Decimal(str(cond["volume_max"])):
            return {"status": "rejected"}
        tick = Decimal(1).scaleb(-cond["point_digits"])
        fmt_sl = format(Decimal(str(stop)).quantize(tick), "f")
        body = {
            "instrument": symbol,
            "side": "buy" if side == "long" else "sell",
            "volume": format(lots, "f"),
            "stop_loss_price": fmt_sl,
            "comment": key[:32],
        }
        if target is not None:
            body["take_profit_price"] = format(Decimal(str(target)).quantize(tick), "f")
        pid = self._submit_leg("main", key, body, intent, accepted)
        return {
            "status": "accepted",
            "broker_order_id": pid or f"pending:{key[:32]}",
            "stop_attached": False,
            "stop": float(fmt_sl),
        }

    def submit_dynamic(self, key, symbol, side, size, stop, tp1, tp2, split=False, *, intent=None, accepted=None,
                       parts=None, prepare_manifest=None):
        """Submit 2 split legs when volume >= 2 * volume_min; automatically falls back to 1 leg at min lot."""
        cond = self.client.prepare(symbol, require_flat=False)
        step, vmin = Decimal(str(cond["volume_step"])), Decimal(str(cond["volume_min"]))
        lots = (Decimal(str(size)) / Decimal(str(cond["contract_size"])) / step).to_integral_value(ROUND_DOWN) * step
        if lots < vmin or lots > Decimal(str(cond["volume_max"])):
            return {"status": "rejected"}
        if parts:
            allocations = split_volume(lots, step, vmin, [part["fraction"] for part in parts])
            skipped = [part["name"] for part, volume in zip(parts, allocations) if not volume]
            active = [(part, volume) for part, volume in zip(parts, allocations) if volume]
            if len(active) == 1 and active[0][0]["name"] == "main":
                if prepare_manifest:
                    prepare_manifest(None, skipped)
                res = self.submit(key, symbol, side, size, stop, active[0][0].get("price"), intent=intent, accepted=accepted)
                return {**res, "split_legs": False, "single_leg_fallback": True}
            tick = Decimal(1).scaleb(-cond["point_digits"])
            fmt_sl = format(Decimal(str(stop)).quantize(tick), "f")
            bodies = {}
            for part, volume in active:
                name = part["name"]
                body = {"instrument": symbol, "side": "buy" if side == "long" else "sell",
                        "volume": format(volume, "f"), "stop_loss_price": fmt_sl,
                        "comment": self._leg_comment(key, name)}
                if part.get("price") is not None:
                    body["take_profit_price"] = format(Decimal(str(part["price"])).quantize(tick), "f")
                bodies[name] = body
            if prepare_manifest:
                prepare_manifest({name: {"state": "unsent", "request": body} for name, body in bodies.items()}, skipped)
            pids = {}
            for name, body in bodies.items():
                pids[name] = self._submit_leg(name, self._leg_key(key, name), body, intent, accepted)
            out = {"status": "accepted", "broker_order_id": pids.get("main") or f"pending:{key[:32]}",
                   "stop_attached": False, "stop": float(fmt_sl), "split_legs": True,
                   "single_leg_fallback": False}
            if pids.get("tp1"):
                out["tp1_broker_order_id"] = pids["tp1"]
            return out
        if not (split and tp1 is not None and lots >= vmin * 2):
            res = self.submit(key, symbol, side, size, stop, tp2, intent=intent, accepted=accepted)
            return {**res, "split_legs": False, "single_leg_fallback": bool(split and lots < vmin * 2)}

        leg1 = ((lots / Decimal(2)) / step).to_integral_value(ROUND_DOWN) * step
        leg2 = lots - leg1
        if leg1 < vmin or leg2 < vmin:
            res = self.submit(key, symbol, side, size, stop, tp2, intent=intent, accepted=accepted)
            return {**res, "split_legs": False, "single_leg_fallback": True}

        tick = Decimal(1).scaleb(-cond["point_digits"])
        ex_side = "buy" if side == "long" else "sell"
        fmt_sl = format(Decimal(str(stop)).quantize(tick), "f")

        body1 = {
            "instrument": symbol,
            "side": ex_side,
            "volume": format(leg1, "f"),
            "stop_loss_price": fmt_sl,
            "take_profit_price": format(Decimal(str(tp1)).quantize(tick), "f"),
            "comment": self._leg_comment(key, "tp1"),
        }
        body2 = {
            "instrument": symbol,
            "side": ex_side,
            "volume": format(leg2, "f"),
            "stop_loss_price": fmt_sl,
            "comment": key[:32],
        }
        if tp2 is not None:
            body2["take_profit_price"] = format(Decimal(str(tp2)).quantize(tick), "f")

        tp1_pid = self._submit_leg("tp1", self._leg_key(key, "tp1"), body1, intent, accepted)
        pid = self._submit_leg("main", key, body2, intent, accepted)
        out = {
            "status": "accepted",
            "broker_order_id": pid or f"pending:{key[:32]}",
            "stop_attached": False,
            "stop": float(fmt_sl),
            "split_legs": True,
            "single_leg_fallback": False,
        }
        if tp1_pid:
            out["tp1_broker_order_id"] = tp1_pid
        return out

    @staticmethod
    def _deals_prove_full_close(deals, *, account: str, pid: str, symbol: str, expected_dir: str | None) -> bool:
        seen_ids: set[str] = set()
        open_vol = Decimal("0")
        close_vol = Decimal("0")
        open_cnt = 0
        close_cnt = 0
        for d in deals or ():
            if not isinstance(d, dict) or str(d.get("position_id") or "") != str(pid):
                continue
            if d.get("account_id") is not None and account and str(d.get("account_id")) != str(account):
                return False
            dtype = d.get("type")
            if dtype not in ("open", "close"):
                continue
            did = d.get("deal_id")
            if isinstance(did, bool) or did is None or not str(did).strip():
                return False
            did_str = str(did).strip()
            if did_str in seen_ids:
                continue
            seen_ids.add(did_str)
            if d.get("instrument") != symbol:
                return False
            if dtype == "open" and expected_dir:
                deal_dir = d.get("direction") or d.get("side")
                if deal_dir != expected_dir:
                    return False
            try:
                vol = positive_decimal(d.get("volume"))
            except (TypeError, ValueError, ArithmeticError):
                return False
            if dtype == "open":
                open_vol += vol
                open_cnt += 1
            else:
                close_vol += vol
                close_cnt += 1
        return bool(open_cnt > 0 and close_cnt > 0 and open_vol > 0 and close_vol >= open_vol)

    def _is_leg_confirmed_closed(self, pid: str, *, symbol: str, side: str, search_start: int, search_end: int) -> bool:
        account = str(getattr(self.client.api, "account_id", "") or "")
        expected_dir = self._expected_direction(side)
        with Session() as s:
            cached = [
                row.snapshot
                for row in s.scalars(
                    select(ExnessDeal)
                    .where(ExnessDeal.account == account, ExnessDeal.position_id == str(pid))
                    .order_by(ExnessDeal.event_time, ExnessDeal.deal_id)
                ).all()
            ]
        if self._deals_prove_full_close(cached, account=account, pid=str(pid), symbol=symbol, expected_dir=expected_dir):
            return True
        if self.history is None:
            return False
        try:
            remote = [
                item["deal"]
                for item in self.history(self.client.api, "deals", search_start, search_end)
                if isinstance(item, dict)
                and isinstance(item.get("deal"), dict)
                and str(item["deal"].get("position_id") or "") == str(pid)
            ]
        except Exception:
            return False
        combined = [*cached, *remote]
        return self._deals_prove_full_close(
            combined, account=account, pid=str(pid), symbol=symbol, expected_dir=expected_dir
        )

    def update_stop(self, key, symbol, side, new_stop):
        """Tighten open SL/TP orders. Demo also requires terminal operation confirmation."""
        cond = self.client.prepare(symbol, require_flat=False)
        tick = Decimal(1).scaleb(-cond["point_digits"])
        fmt_stop = format(Decimal(str(new_stop)).quantize(tick), "f")
        target_sl = float(fmt_stop)
        if not math.isfinite(target_sl) or target_sl <= 0:
            return {"updated": False, "confirmed": False, "reason": "invalid_stop", "confirmed_patches": []}

        with Session() as s:
            pos = s.scalar(select(RunnerPosition).where(RunnerPosition.order_id == key).limit(1))
            plan = pos.execution_plan if pos and isinstance(pos.execution_plan, dict) else {}
            split = bool(plan.get("split_legs"))
            manifest = plan.get("exness_legs")
            opened_at = pos.opened_at if pos else None

        found = self.find_order(key)
        if found is None or found.get("closed"):
            return {
                "updated": False,
                "confirmed": False,
                "reason": "not_open",
                "requested_stop": target_sl,
                "confirmed_patches": [],
            }

        ids = found.get("leg_ids")
        pids = list(ids.values()) if ids else [str(pid) for pid in (
            found.get("broker_order_id"), found.get("tp1_broker_order_id")
        ) if pid and not str(pid).startswith("pending:")]
        if not pids:
            return {"updated": False, "confirmed": False, "reason": "pending_id",
                    "requested_stop": target_sl, "confirmed_patches": []}
        # A persisted manifest identifies the legs actually authorized, including a lone TP1.
        expected = len([leg for leg in manifest.values() if not leg_never_opened(leg) and leg.get("pid")]) if manifest else (2 if split else 1)
        complete = found.get("known_complete") if manifest else found.get("complete")
        incomplete = len(set(pids)) != len(pids) or len(pids) != expected or complete is False

        expected_dir = self._expected_direction(side)

        def _open_map(snapshot_data):
            mapping = {}
            for row in snapshot_data.get("positions", []):
                pid_val = str(row.get("position_id") or "")
                if pid_val not in pids:
                    continue
                inst = row.get("instrument")
                if inst is not None and inst != symbol:
                    return None
                rdir = row.get("direction") or row.get("side")
                if rdir is not None and expected_dir and rdir != expected_dir:
                    return None
                mapping[pid_val] = row
            return mapping

        fetched_at = time.time()
        try:
            snap = self.client.snapshot()
        except Exception:
            return {"updated": False, "confirmed": False, "reason": "snapshot_unavailable", "confirmed_patches": []}
        if (not isinstance(snap, dict) or not isinstance(snap.get("positions"), list)
                or not isinstance(snap.get("orders"), list)
                or any(not isinstance(row, dict) for row in snap["positions"] + snap["orders"])):
            return {"updated": False, "confirmed": False, "reason": "invalid_snapshot", "confirmed_patches": []}
        open_map = _open_map(snap)
        if open_map is None:
            return {
                "updated": False,
                "confirmed": False,
                "reason": "position_mismatch",
                "requested_stop": target_sl,
                "confirmed_patches": [],
            }

        changes = None
        if not getattr(self.client, "is_live", False):
            changes = StopChanges(pos.id, str(self.client.api.account_id), key, symbol, side)
        held = changes.pending() if changes else {}
        if changes and held:
            try:
                changes.observe(held)
            except Exception:
                logging.getLogger(__name__).warning("runner_stop_observe_failed position_id=%s", pos.id)
        originally_held = set(held)
        if changes and held:
            with Session() as session:
                current = session.get(RunnerPosition, pos.id)
                current_plan = current.execution_plan or {}
            for pid, item in held.items():
                if item.get("operation_id"):
                    continue
                seen = (current_plan.get("exness_stop_seen") or {}).get(pid, {})
                closed = False
                if pid not in open_map:
                    now = int(time.time())
                    base = int(opened_at or now)
                    closed = self._is_leg_confirmed_closed(pid, symbol=symbol, side=side,
                              search_start=max(1, base - 86400), search_end=max(now + 60, base + 14 * 86400))
                branch, evidence = classify(item, snap, fetched_at, pid=pid, symbol=symbol,
                                             side=side, seen=seen, closed=closed)
                if branch == "A":
                    changes.settle(pid, item, item["order"], evidence, allow_better=True)
                elif branch == "C":
                    changes.drop_closed(pid, item)
            held = changes.pending()
        updated_cnt = 0
        patched_old_sl: dict[str, float] = {}
        for pid in pids:
            if pid in held or pid in originally_held or pid not in open_map:
                continue
            sltps = [
                row
                for row in snap.get("orders", [])
                if str(row.get("position_id")) == pid and row.get("order_type") == "sltp"
            ]
            if len(sltps) != 1:
                continue
            sltp = sltps[0]
            if not sltp.get("order_id") or sltp.get("stop_loss_price") is None:
                continue
            try:
                old_sl = float(sltp["stop_loss_price"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(old_sl) or old_sl <= 0:
                continue
            if (side == "long" and target_sl <= old_sl + 1e-9) or (
                side == "short" and target_sl >= old_sl - 1e-9
            ):
                continue
            if changes:
                with Session() as session:
                    latest = session.get(RunnerPosition, pos.id)
                    plan = latest.execution_plan or {}
            release_n = (plan.get("exness_stop_release_n") or {}).get(pid, 0)
            guard = (plan.get("exness_stop_release_guards") or {}).get(pid)
            if guard and (old_sl != guard.get("stop") or target_sl != guard.get("target")):
                continue
            request_key = stop_key(key, pid, fmt_stop, release_n)
            options = {}
            if changes:
                catch_up = any(str(leg.get("pid")) == pid and leg.get("stop_sync")
                               for leg in (plan.get("exness_legs") or {}).values())
                claim, cancel, acknowledge = changes.callbacks(pid, str(sltp["order_id"]), target_sl, request_key, expected_guard=guard, release_n=release_n, catch_up=catch_up)
                options = dict(on_submit=claim, on_not_sent=cancel, expected_position_id=pid)
                if guard:
                    options["expected_prior_stop"] = guard["stop"]
            def record(reason, *, response=None, exc=None):
                if not changes:
                    return
                status_code = (getattr(exc, "status_code", None) or 202) if reason == "ack_error" else (getattr(exc, "status_code", None) if exc else 202)
                keys = sorted(k for k in response if isinstance(k, str)) if isinstance(response, dict) else []
                # Response names and status are untrusted: avoid persisting arbitrary secrets.
                safe_keys = [k for k in keys if k in {"status", "operation_id", "client_request_id"}]
                status = response.get("status") if isinstance(response, dict) else None
                status = status if status in ("accepted", "confirmed", "rejected", "failed", "pending") else None
                try:
                    changes.record_attempt(pid, claim.token, reason, status_code=status_code,
                                           resp_keys=safe_keys, status=status,
                                           exc_type=type(exc).__name__ if exc else None)
                except Exception:
                    logging.getLogger(__name__).warning("runner_stop_attempt_record_failed position_id=%s pid=%s", pos.id, pid)
                logging.getLogger(__name__).info(
                    "runner_stop_attempt position_id=%s pid=%s reason=%s status_code=%s resp_keys=%s",
                    pos.id, pid, reason, status_code, ",".join(safe_keys))

            try:
                response = self.client.mutate(
                    "PATCH", request_key, **options,
                    body={"stop_loss_price": fmt_stop},
                    order_id=str(sltp["order_id"]),
                    quote_source=self._quote_source(symbol),
                )
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                reason = "parse_error" if status_code == 202 else ("http_non_202" if status_code else
                         "transport_unknown" if isinstance(exc, ExnessError) and isinstance(exc.__cause__, httpx.HTTPError) else "mutate_error")
                record(reason, exc=exc)
                continue
            try:
                if changes:
                    acknowledge(response)
                    record(classify_ack(response, request_key), response=response)
            except Exception as exc:
                record("ack_error", response=response, exc=exc)
                continue
            updated_cnt += 1
            patched_old_sl[pid] = old_sl

        active = changes.pending() if changes else {}
        completed = changes.completed(self.client.api, active) if active else {}
        if updated_cnt > 0 or active:
            try:
                snap = self.client.snapshot()
                open_map = _open_map(snap)
            except Exception:
                open_map = None
            if open_map is None:
                return {
                    "updated": False,
                    "confirmed": False,
                    "reason": "position_mismatch",
                    "legs_updated": updated_cnt,
                    "requested_stop": target_sl,
                    "confirmed_patches": [],
                }

        open_legs = set(pids) & set(open_map)
        now = int(time.time())
        base_since = int(opened_at or now)
        search_start = max(1, base_since - 86400)
        search_end = max(now + 60, base_since + 14 * 86400)
        closed_legs = {
            pid
            for pid in set(pids) - open_legs
            if self._is_leg_confirmed_closed(
                pid, symbol=symbol, side=side, search_start=search_start, search_end=search_end
            )
        }

        stops = []
        confirmed_patches = []
        for pid in pids:
            if pid not in open_legs:
                continue
            sltps = [
                row
                for row in snap.get("orders", [])
                if str(row.get("position_id")) == pid and row.get("order_type") == "sltp"
            ]
            if len(sltps) != 1:
                continue
            sltp = sltps[0]
            try:
                stop_val = float(sltp["stop_loss_price"])
            except (TypeError, ValueError, KeyError):
                continue
            if not math.isfinite(stop_val) or stop_val <= 0:
                continue
            if pid in active and (pid not in completed or not changes.settle(
                pid, completed[pid], sltp.get("order_id"), stop_val
            )):
                continue
            if (side == "long" and stop_val < target_sl - 1e-9) or (
                side == "short" and stop_val > target_sl + 1e-9
            ):
                continue
            stops.append(stop_val)
            if pid in patched_old_sl and (
                (side == "long" and stop_val > patched_old_sl[pid] + 1e-9)
                or (side == "short" and stop_val < patched_old_sl[pid] - 1e-9)
            ):
                confirmed_patches.append({"id": pid, "old_stop": patched_old_sl[pid], "stop": stop_val})

        confirmed = (
            not incomplete
            and bool(open_legs)
            and (open_legs | closed_legs) == set(pids)
            and len(stops) == len(open_legs)
        )
        result = {
            "updated": bool(updated_cnt > 0 and confirmed),
            "confirmed": confirmed,
            "legs_updated": updated_cnt,
            "requested_stop": target_sl,
            "confirmed_patches": confirmed_patches if (split and not confirmed) else [],
        }
        if confirmed:
            result["stop"] = min(stops) if side == "long" else max(stops)
        return result

    def close(self, key, symbol, side, size, *, intent=None, not_sent=None, outcome=None, retry=None):
        order_key = key.removesuffix(":close")
        found = self.find_order(order_key)
        if found is None:
            return {"closed": False}
        with Session() as session:
            pos = session.scalar(select(RunnerPosition).where(RunnerPosition.order_id == order_key))
            manifest = (pos.execution_plan or {}).get("exness_legs") if pos else None
            saved_ids = {str(leg["pid"]) for leg in manifest.values() if leg.get("pid")} if manifest else None
        if retry and (not found.get("known_complete", found.get("complete")) or set(found.get("open_ids") or []) != set(retry["open_ids"])
                      or found.get("open_volumes") != retry.get("open_volumes")):
            return {"closed": False, "retry_changed": True}
        for pid in found["leg_ids"].values():
            if (pid in found["open_ids"] and (saved_ids is None or str(pid) in saved_ids)
                    and (not retry or pid in retry["pending_ids"])):
                kwargs = {"on_submit": lambda submission, pid=pid: intent(pid, submission.get("submitted_at"))} if intent else {}
                if not_sent:
                    kwargs["on_not_sent"] = lambda pid=pid: not_sent(pid)
                try:
                    key_parts = [key, str(pid)] + ([retry["token"]] if retry else [])
                    delete_key = hashlib.sha256(json.dumps(key_parts, separators=(",", ":")).encode()).hexdigest()[:32]
                    self.client.mutate("DELETE", delete_key,
                                       position_id=pid, quote_source=self._quote_source(symbol), **kwargs)
                    if outcome:
                        outcome(pid, "accepted", 202)
                except Exception as exc:
                    if outcome:
                        outcome(pid, "unknown", getattr(exc, "status_code", None), getattr(exc, "broker_code", None))
                    # A failed leg must not prevent a protective close attempt on the other leg.
                    continue
        found = self.find_order(order_key) or found
        all_saved = saved_ids is None or set(map(str, found["leg_ids"].values())) <= saved_ids
        return {"closed": found["closed"] and all_saved and not found.get("recovered_legs"), "net_pnl": found.get("net_pnl"), "source": "exness_demo",
                "broker_closed_at": found.get("broker_closed_at"),
                "deal_time": found.get("deal_time"), "missing_close_costs": found.get("missing_close_costs"),
                "close_deals_complete": found.get("close_deals_complete"),
                "inferred_close_reason": found.get("inferred_close_reason"),
                **{field: found[field] for field in ("exit_price", "close_fee", "swap") if field in found}}
