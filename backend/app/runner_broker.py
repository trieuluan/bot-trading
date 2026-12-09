"""Thin runner Broker adapters (find_order/submit/close, idempotent by key).

MexcPaperBroker: Futures MEXC paper wallet. ExnessDemoBroker: Exness via ExnessDemoClient (demo client only;
mutation still needs the EXNESS_* env flags). Neither adds or removes any Live guard.
"""

import uuid
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select

from .db import ExnessDeal, PaperCommand, PaperTrade, RunnerPosition, Session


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
                out.update(closed=True, net_pnl=trade.net_pnl)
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
            tid = trade.id
            s.add(PaperCommand(id=_cmd_id(key), payload=payload, result={"trade_id": tid}))
        return {"status": "accepted", "broker_order_id": str(tid), "stop_attached": True}

    def close(self, key, symbol, side, size):
        import time as _t

        from . import paper
        from .futures_symbols import symbol_scope

        order_key = key.removesuffix(":close")
        with symbol_scope(symbol), Session.begin() as s:
            wallet = paper.lock_wallet(s)
            trade = s.get(PaperTrade, s.get(PaperCommand, _cmd_id(order_key)).result["trade_id"])
            if trade.exit_time is None:
                paper.close_position(s, wallet, trade, "runner", int(self.now or _t.time()))
            return {"net_pnl": trade.net_pnl, "source": "mexc_paper"}


def _ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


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


class ExnessDemoBroker:
    stop_capable = True  # SL is sent with the order (stop_loss_price)

    def __init__(self, client, quote_source, history):
        """client: ExnessDemoClient; quote_source(): fresh quote dict; history(api, kind, start, end): iterator."""
        self.client, self.quote_source, self.history = client, quote_source, history

    def _position_id(self, key, start, end):
        for item in self.history(self.client.api, "orders", start, end):
            o = item["order"]
            if o.get("comment") == key[:32] and o.get("state") == "filled" and o.get("position_id"):
                return str(o["position_id"])
        return None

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
        import time as _t

        now = int(_t.time())
        with Session() as s:
            pos = s.scalar(select(RunnerPosition).where(RunnerPosition.order_id == key).limit(1))
        base_since = int(since or (pos.opened_at if pos and pos.opened_at else None) or now)
        search_start = max(1, base_since - 86400)
        search_end = max(now + 60, base_since + 14 * 86400)

        pid = None
        if pos and pos.broker_order_id and not str(pos.broker_order_id).startswith("pending:"):
            pid = str(pos.broker_order_id)
        if pid is None:
            pid = self._position_id(key, search_start, search_end)
        if pid is None:
            return None

        snap = self.client.snapshot()
        out = {"broker_order_id": pid, "stop_attached": True}
        if pid not in {str(p.get("position_id")) for p in snap["positions"]}:
            deals = self._position_deals(pid, search_start, max(now + 60, search_start + 86400))
            out.update(closed=True, net_pnl=_net_pnl_from_deals(deals))
        return out

    def submit(self, key, symbol, side, size, stop, target):
        cond = self.client.prepare(symbol, require_flat=False)
        step, vmin = Decimal(str(cond["volume_step"])), Decimal(str(cond["volume_min"]))
        lots = (Decimal(str(size)) / Decimal(str(cond["contract_size"])) / step).to_integral_value(ROUND_DOWN) * step
        if lots < vmin or lots > Decimal(str(cond["volume_max"])):
            return {"status": "rejected"}
        tick = Decimal(1).scaleb(-cond["point_digits"])
        body = {
            "instrument": symbol,
            "side": "buy" if side == "long" else "sell",
            "volume": format(lots, "f"),
            "stop_loss_price": format(Decimal(str(stop)).quantize(tick), "f"),
            "comment": key[:32],
        }
        if target is not None:
            body["take_profit_price"] = format(Decimal(str(target)).quantize(tick), "f")
        self.client.mutate("POST", key, body, quote_source=self.quote_source, build=lambda _q: body)
        return {"status": "accepted", "broker_order_id": f"pending:{key[:32]}", "stop_attached": True}

    def close(self, key, symbol, side, size):
        order_key = key.removesuffix(":close")
        found = self.find_order(order_key)
        if found is None:
            raise RuntimeError("position not found; reconcile before close")
        if not found.get("closed"):
            self.client.mutate("DELETE", key, position_id=found["broker_order_id"], quote_source=self.quote_source)
            found = self.find_order(order_key) or found
        return {"net_pnl": found.get("net_pnl"), "source": "exness_demo"}
