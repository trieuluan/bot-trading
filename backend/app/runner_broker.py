"""Runner Broker adapters (find_order/submit/close + submit_dynamic/partial_close/update_stop, idempotent by key).

MexcPaperBroker: Futures MEXC paper wallet. ExnessDemoBroker: Exness via ExnessDemoClient (demo client only;
mutation still needs the EXNESS_* env flags). Neither adds or removes any Live guard.
"""

import math
import time
import uuid
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select, update

from .db import ExnessDeal, PaperCommand, PaperTrade, RunnerPosition, Session
from .exness_demo_client import positive_decimal


def _cmd_id(key, action="open"):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"runner:{action}:{key}"))


class MexcPaperBroker:
    stop_capable = True  # paper worker applies SL/TP on every quote (sync_paper_stops)

    def __init__(self, now=None):
        self.now = now

    def find_order(self, key):
        with Session() as s:
            cmd = s.get(PaperCommand, _cmd_id(key))
            if cmd is None:
                return None
            trade = s.get(PaperTrade, cmd.result["trade_id"])
            out = {"broker_order_id": str(trade.id), "stop_attached": True}
            if trade.exit_time is not None:
                out.update(closed=True, net_pnl=trade.net_pnl, paper_exit_reason=trade.exit_reason)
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
            s.add(PaperCommand(id=_cmd_id(key), payload=payload, result={"trade_id": tid}))
        return {"status": "accepted", "broker_order_id": str(tid), "stop_attached": True, "fill_price": price}

    def partial_close(self, key, symbol, side, fraction=0.5):
        """Close a fraction of the open MEXC paper trade idempotently without changing remaining entry_fee/funding."""
        from . import paper
        from .futures_symbols import symbol_scope

        cmd_key = _cmd_id(key, "tp1")
        with symbol_scope(symbol), Session.begin() as s:
            existing = s.get(PaperCommand, cmd_key)
            if existing is not None:
                return dict(existing.result)
            wallet = paper.lock_wallet(s)
            open_cmd = s.get(PaperCommand, _cmd_id(key))
            if open_cmd is None:
                return {"status": "not_found"}
            trade = s.get(PaperTrade, open_cmd.result["trade_id"])
            if trade is None or trade.exit_time is not None:
                return {"status": "already_closed"}

            info = wallet.contract or {}
            c_size = float(info.get("contractSize") or 1.0)
            vol_unit = int(info.get("volUnit") or 1)
            min_vol = int(info.get("minVol") or 1)
            if trade.contracts and c_size > 0:
                cut_contracts = int(trade.contracts * fraction) // vol_unit * vol_unit
                if cut_contracts < min_vol or (trade.contracts - cut_contracts) < min_vol:
                    return {
                        "status": "single_leg_fallback",
                        "closed_size": 0.0,
                        "remaining_size": float(trade.quantity),
                    }
                cut_qty = round(cut_contracts * c_size, 8)
                rem_contracts = trade.contracts - cut_contracts
                rem_qty = round(rem_contracts * c_size, 8)
            else:
                cut_qty = round(float(trade.quantity) * fraction, 8)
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
            mon["tp1_done"] = True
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

    def close(self, key, symbol, side, size):
        from . import paper
        from .futures_symbols import symbol_scope

        order_key = key.removesuffix(":close")
        with symbol_scope(symbol), Session.begin() as s:
            wallet = paper.lock_wallet(s)
            trade = s.get(PaperTrade, s.get(PaperCommand, _cmd_id(order_key)).result["trade_id"])
            if trade.exit_time is None:
                paper.close_position(s, wallet, trade, "runner", int(self.now or time.time()))
            return {"net_pnl": trade.net_pnl, "source": "mexc_paper", "paper_exit_reason": trade.exit_reason}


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
    total = 0.0
    for d in deals:
        total += _deal_amount(d.get("profit")) or 0.0
        total += _deal_amount(d.get("commission")) or 0.0
        total += _deal_amount(d.get("swap")) or 0.0
    return total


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
    stop_capable = True  # SL is sent with the order (stop_loss_price)

    def __init__(self, client, quote_source, history):
        """client: ExnessDemoClient; quote_source(): fresh quote dict; history(api, kind, start, end): iterator."""
        self.client, self.quote_source, self.history = client, quote_source, history

    @staticmethod
    def _parse_ts(raw):
        if raw is None:
            return None
        if isinstance(raw, (int, float)):
            return int(raw)
        try:
            return int(datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp())
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _expected_direction(side):
        if side == "long":
            return "buy"
        if side == "short":
            return "sell"
        return side

    def _position_id_by_comment(
        self,
        comment,
        start,
        end,
        *,
        symbol=None,
        side=None,
        opened_at=None,
        allow_uncommented=True,
        exclude_pids=None,
    ):
        items = list(self.history(self.client.api, "orders", start, end))
        for item in items:
            o = item["order"]
            if o.get("comment") == comment and o.get("state") == "filled" and o.get("position_id"):
                return str(o["position_id"])
        if not allow_uncommented:
            return None

        expected_dir = self._expected_direction(side)
        excluded = exclude_pids or set()
        best_pid = None
        best_score = None
        for item in items:
            o = item["order"]
            pid = o.get("position_id")
            if not pid or o.get("state") != "filled" or o.get("order_type") == "sltp":
                continue
            if o.get("comment"):
                continue
            pid_str = str(pid)
            if pid_str in excluded:
                continue
            if symbol and o.get("instrument") and o.get("instrument") != symbol:
                continue
            order_dir = o.get("direction") or o.get("side")
            if expected_dir and order_dir and order_dir != expected_dir:
                continue
            ts = self._parse_ts(
                item.get("event_time") or o.get("event_time") or o.get("create_time") or o.get("open_time")
            )
            if opened_at is not None and ts is not None:
                delta = abs(ts - int(opened_at))
                if delta > 3600:
                    continue
                score = delta
            else:
                score = 0
            if best_score is None or score < best_score:
                best_score = score
                best_pid = pid_str
        return best_pid

    def _position_id_from_deals(self, start, end, *, symbol=None, side=None, opened_at=None, exclude_pids=None):
        expected_dir = self._expected_direction(side)
        excluded = exclude_pids or set()
        best_pid = None
        best_score = None
        for item in self.history(self.client.api, "deals", start, end):
            d = item["deal"]
            pid = d.get("position_id")
            if not pid or d.get("type") != "open" or d.get("comment"):
                continue
            pid_str = str(pid)
            if pid_str in excluded:
                continue
            if symbol and d.get("instrument") and d.get("instrument") != symbol:
                continue
            deal_dir = d.get("direction") or d.get("side")
            if expected_dir and deal_dir and deal_dir != expected_dir:
                continue
            ts = self._parse_ts(item.get("event_time") or d.get("event_time"))
            if opened_at is not None and ts is not None:
                delta = abs(ts - int(opened_at))
                if delta > 3600:
                    continue
                score = delta
            else:
                score = 0
            if best_score is None or score < best_score:
                best_score = score
                best_pid = pid_str
        return best_pid

    def _position_id(self, key, start, end, **kw):
        return self._position_id_by_comment(key[:32], start, end, **kw)

    @staticmethod
    def _tp1_comment(key: str) -> str:
        return f"{key[:28]}:tp1"

    def _position_deals(self, pid, start, end):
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
        if any(d.get("type") == "close" for d in cached):
            return cached
        remote = [
            item["deal"]
            for item in self.history(self.client.api, "deals", start, end)
            if str(item["deal"].get("position_id")) == pid
        ]
        return remote or cached

    def find_order(self, key, since=None):
        now = int(time.time())
        with Session() as s:
            pos = s.scalar(select(RunnerPosition).where(RunnerPosition.order_id == key).limit(1))
            taken_pids = set()
            is_split = False
            cached_tp1 = None
            if pos is not None:
                is_split = bool(isinstance(pos.execution_plan, dict) and pos.execution_plan.get("split_legs"))
                if is_split:
                    raw_tp1 = pos.execution_plan.get("tp1_broker_order_id")
                    if raw_tp1 and not str(raw_tp1).startswith("pending:"):
                        cached_tp1 = str(raw_tp1)
                other_rows = s.execute(
                    select(RunnerPosition.broker_order_id, RunnerPosition.execution_plan).where(
                        RunnerPosition.account == pos.account,
                        RunnerPosition.id != pos.id,
                    )
                ).all()
                for b_id, ex_plan in other_rows:
                    if b_id and not str(b_id).startswith("pending:"):
                        taken_pids.add(str(b_id))
                    if isinstance(ex_plan, dict):
                        tp1_other = ex_plan.get("tp1_broker_order_id")
                        if tp1_other and not str(tp1_other).startswith("pending:"):
                            taken_pids.add(str(tp1_other))
        base_since = int(since or (pos.opened_at if pos and pos.opened_at else None) or now)
        search_start = max(1, base_since - 86400)
        search_end = max(now + 60, base_since + 14 * 86400)

        pid = None
        if pos and pos.broker_order_id and not str(pos.broker_order_id).startswith("pending:"):
            pid = str(pos.broker_order_id)
        allow_uncommented = (
            (pos is None)
            or (pos.status != "pending")
            or (pos.opened_at is not None)
            or str(pos.broker_order_id or "").startswith("pending:")
        )
        if pid is None:
            pid = self._position_id(
                key,
                search_start,
                search_end,
                symbol=pos.symbol if pos else None,
                side=pos.side if pos else None,
                opened_at=pos.opened_at if pos else None,
                allow_uncommented=allow_uncommented,
                exclude_pids=taken_pids,
            )
        if pid is None and allow_uncommented:
            pid = self._position_id_from_deals(
                search_start,
                search_end,
                symbol=pos.symbol if pos else None,
                side=pos.side if pos else None,
                opened_at=pos.opened_at if pos else None,
                exclude_pids=taken_pids,
            )
        if pid is None:
            return None

        if pos is not None and (not pos.broker_order_id or str(pos.broker_order_id).startswith("pending:")):
            with Session.begin() as s:
                s.execute(
                    update(RunnerPosition)
                    .where(RunnerPosition.id == pos.id)
                    .values(broker_order_id=pid)
                )

        tp1_pid = cached_tp1
        if is_split and not tp1_pid:
            tp1_pid = self._position_id_by_comment(
                self._tp1_comment(key),
                search_start,
                search_end,
                allow_uncommented=False,
            )
            if tp1_pid and pos is not None:
                with Session.begin() as s:
                    cur_pos = s.get(RunnerPosition, pos.id)
                    if cur_pos is not None and isinstance(cur_pos.execution_plan, dict):
                        cur_plan = dict(cur_pos.execution_plan)
                        if cur_plan.get("tp1_broker_order_id") != tp1_pid:
                            cur_plan["tp1_broker_order_id"] = tp1_pid
                            cur_pos.execution_plan = cur_plan

        snap = self.client.snapshot()
        open_pids = {str(p.get("position_id")) for p in snap["positions"]}
        out = {"broker_order_id": pid, "stop_attached": True}
        if tp1_pid:
            out["tp1_broker_order_id"] = tp1_pid
        still_open = (pid in open_pids) or (tp1_pid is not None and tp1_pid in open_pids)
        if not still_open:
            deals_main = self._position_deals(pid, search_start, max(now + 60, search_start + 86400))
            pnl_main = _net_pnl_from_deals(deals_main)
            if tp1_pid:
                deals_tp1 = self._position_deals(tp1_pid, search_start, max(now + 60, search_start + 86400))
                pnl_tp1 = _net_pnl_from_deals(deals_tp1)
                net = (pnl_main + pnl_tp1) if (pnl_main is not None and pnl_tp1 is not None) else None
            else:
                net = pnl_main
            out.update(closed=True, net_pnl=net)
        return out

    def submit(self, key, symbol, side, size, stop, target):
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
        kwargs = {"quote_source": self.quote_source, "build": lambda _q: body}
        if getattr(self.client, "is_live", False):
            kwargs["on_submit"] = lambda _s: None
        resp = self.client.mutate("POST", key, body, **kwargs)
        pid = _extract_position_id(resp)
        return {
            "status": "accepted",
            "broker_order_id": pid or f"pending:{key[:32]}",
            "stop_attached": True,
            "stop": float(fmt_sl),
        }

    def submit_dynamic(self, key, symbol, side, size, stop, tp1, tp2, split=False):
        """Submit 2 split legs when volume >= 2 * volume_min; automatically falls back to 1 leg at min lot."""
        cond = self.client.prepare(symbol, require_flat=False)
        step, vmin = Decimal(str(cond["volume_step"])), Decimal(str(cond["volume_min"]))
        lots = (Decimal(str(size)) / Decimal(str(cond["contract_size"])) / step).to_integral_value(ROUND_DOWN) * step
        if lots < vmin or lots > Decimal(str(cond["volume_max"])):
            return {"status": "rejected"}
        if not (split and tp1 is not None and lots >= vmin * 2):
            res = self.submit(key, symbol, side, size, stop, tp2)
            return {**res, "split_legs": False, "single_leg_fallback": bool(split and lots < vmin * 2)}

        leg1 = ((lots / Decimal(2)) / step).to_integral_value(ROUND_DOWN) * step
        leg2 = lots - leg1
        if leg1 < vmin or leg2 < vmin:
            res = self.submit(key, symbol, side, size, stop, tp2)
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
            "comment": self._tp1_comment(key),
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

        on_sub = {"on_submit": lambda _s: None} if getattr(self.client, "is_live", False) else {}
        resp1 = self.client.mutate("POST", f"{key}:tp1", body1, quote_source=self.quote_source, build=lambda _q: body1, **on_sub)
        resp2 = self.client.mutate("POST", key, body2, quote_source=self.quote_source, build=lambda _q: body2, **on_sub)
        pid = _extract_position_id(resp2)
        tp1_pid = _extract_position_id(resp1)
        out = {
            "status": "accepted",
            "broker_order_id": pid or f"pending:{key[:32]}",
            "stop_attached": True,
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
        """Strictly tighten protective SL on Exness open SL/TP order(s) and confirm via post-PATCH snapshot."""
        cond = self.client.prepare(symbol, require_flat=False)
        tick = Decimal(1).scaleb(-cond["point_digits"])
        fmt_stop = format(Decimal(str(new_stop)).quantize(tick), "f")
        target_sl = float(fmt_stop)
        if not math.isfinite(target_sl) or target_sl <= 0:
            return {"updated": False, "confirmed": False, "reason": "invalid_stop", "confirmed_patches": []}

        with Session() as s:
            pos = s.scalar(select(RunnerPosition).where(RunnerPosition.order_id == key).limit(1))
            split = bool(pos and isinstance(pos.execution_plan, dict) and pos.execution_plan.get("split_legs"))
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

        main_pid = str(found.get("broker_order_id") or "")
        if not main_pid or main_pid.startswith("pending:"):
            return {
                "updated": False,
                "confirmed": False,
                "reason": "pending_id",
                "requested_stop": target_sl,
                "confirmed_patches": [],
            }

        pids = [main_pid]
        tp1_pid = found.get("tp1_broker_order_id")
        if tp1_pid and not str(tp1_pid).startswith("pending:"):
            pids.append(str(tp1_pid))
        incomplete = split and (len(pids) != 2 or pids[0] == pids[1])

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

        snap = self.client.snapshot()
        open_map = _open_map(snap)
        if open_map is None:
            return {
                "updated": False,
                "confirmed": False,
                "reason": "position_mismatch",
                "requested_stop": target_sl,
                "confirmed_patches": [],
            }

        updated_cnt = 0
        patched_old_sl: dict[str, float] = {}
        for pid in pids:
            if pid not in open_map:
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
            try:
                self.client.mutate(
                    "PATCH",
                    f"{key}:{pid}:sl:{fmt_stop}",
                    body={"stop_loss_price": fmt_stop},
                    order_id=str(sltp["order_id"]),
                    quote_source=self.quote_source,
                )
            except Exception:
                continue
            updated_cnt += 1
            patched_old_sl[pid] = old_sl

        if updated_cnt > 0:
            snap = self.client.snapshot()
            open_map = _open_map(snap)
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

    def close(self, key, symbol, side, size):
        order_key = key.removesuffix(":close")
        found = self.find_order(order_key)
        if found is None:
            raise RuntimeError("position not found; reconcile before close")
        if not found.get("closed"):
            snap = self.client.snapshot()
            open_pids = {str(p.get("position_id")) for p in snap["positions"]}
            if str(found["broker_order_id"]) in open_pids:
                self.client.mutate("DELETE", key, position_id=found["broker_order_id"], quote_source=self.quote_source)
            tp1_pid = found.get("tp1_broker_order_id")
            if tp1_pid and str(tp1_pid) in open_pids:
                self.client.mutate("DELETE", f"{key}:tp1", position_id=str(tp1_pid), quote_source=self.quote_source)
            found = self.find_order(order_key) or found
        return {"net_pnl": found.get("net_pnl"), "source": "exness_demo"}
