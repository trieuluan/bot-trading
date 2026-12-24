"""Private, read-only Telegram commands."""

import asyncio
import html
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError
from urllib.parse import unquote
from urllib.request import Request, urlopen

from sqlalchemy import select

from . import alerts, portfolio_analytics, status_api, unified_orders
from .db import (
    BotState,
    ExnessExecutionState,
    PaperTrade,
    PaperWallet,
    RiskHaltState,
    RunnerPosition,
    Session,
)
from .execution_policy import take_profits
from .exness_mode import demo_account_id, live_account_id
from .futures_symbols import SYMBOLS as FUTURES_SYMBOLS
from .notifications import price

LOG = logging.getLogger(__name__)
POLL_TIMEOUT = 5
STALE_SECONDS = 90
HELP = ("<b>📖 LỆNH CHỈ XEM</b>\n/balance - Số dư\n/orders - Lệnh đang mở hoặc đang đóng"
        "\n/status - Trạng thái\n/help - Danh sách lệnh")
MENU = [
    {"command": "balance", "description": "Xem số dư"},
    {"command": "orders", "description": "Xem lệnh đang mở"},
    {"command": "status", "description": "Xem trạng thái"},
    {"command": "help", "description": "Danh sách lệnh"},
]


def value(item):
    if item is None or isinstance(item, bool) or (isinstance(item, float) and not math.isfinite(item)):
        return "chưa có dữ liệu"
    return html.escape(" ".join(str(item).splitlines()))


def number(item, kind="price"):
    try:
        if isinstance(item, bool):
            raise ValueError
        item = float(item)
        if not math.isfinite(item):
            raise ValueError
        if kind == "price":
            return price(item)
        rendered = format(item, "+,.2f" if kind == "pnl" else ",.2f")
        return "0.00" if rendered in ("+0.00", "-0.00") else rendered
    except (TypeError, ValueError, OverflowError):
        return "chưa có dữ liệu"


def age_text(seconds):
    seconds = max(0, int(seconds))
    for unit, size in (("ngày", 86400), ("giờ", 3600), ("phút", 60)):
        if seconds >= size:
            return f"{seconds // size} {unit}"
    return f"{seconds} giây"


def stale(item):
    age = age_seconds(item)
    return age is None or age > STALE_SECONDS


def timestamp(item):
    try:
        if isinstance(item, str):
            try:
                item = float(item)
            except ValueError:
                parsed = datetime.fromisoformat(item.replace("Z", "+00:00"))
                item = parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).timestamp()
        if isinstance(item, datetime):
            item = item.replace(tzinfo=item.tzinfo or timezone.utc).timestamp()
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise ValueError
        if item > 100_000_000_000:
            item /= 1000
        datetime.fromtimestamp(item, timezone.utc)
        return item
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def age_seconds(item):
    parsed = timestamp(item)
    return max(0, int(time.time() - parsed)) if parsed is not None else None


def reply_time():
    return datetime.fromtimestamp(time.time(), timezone(timedelta(hours=7))).strftime("%H:%M")


def pnl_icon(item):
    rendered = number(item, "pnl")
    return "⚪" if rendered in ("0.00", "chưa có dữ liệu") else "🔴" if rendered.startswith("-") else "🟢"


def decimal_value(item):
    try:
        if isinstance(item, bool):
            return None
        result = Decimal(str(item))
        return result if result.is_finite() and abs(result.adjusted()) <= 100 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def order_prices(items, symbol, forex):
    values = [decimal_value(item) for item in items]
    def decimals(item):
        if forex:
            return 3 if "JPY" in symbol or symbol == "XAUUSD" else 5
        magnitude = abs(item)
        return 2 if magnitude >= 100 else 4 if magnitude >= 1 else 5 if magnitude >= Decimal("0.01") else max(0, 3 - item.adjusted()) if item else 5
    digits = [decimals(item) if item is not None else 0 for item in values]
    extra = 0
    while extra < 110:
        rendered = [format(item, f".{digits[index] + extra}f") if item is not None else None
                    for index, item in enumerate(values)]
        valid = [(item, text) for item, text in zip(values, rendered) if item is not None]
        if len({item for item, _ in valid}) == len({Decimal(text) for _, text in valid}):
            break
        extra += 1
    return [(text if forex or abs(values[index]) >= 100 else text.rstrip("0").rstrip("."))
            if text is not None else None for index, text in enumerate(rendered)]


def order_size(item, unit):
    amount = decimal_value(item)
    if amount is None:
        return "chưa rõ"
    if unit == "lot":
        return value(item)
    magnitude = abs(amount)
    digits = 0 if magnitude >= 100 else 2 if magnitude >= 1 else max(0, 3 - amount.adjusted()) if amount else 0
    text = format(amount, f".{digits}f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def mark_time(row, forex):
    mark = timestamp(row.get("mark_updated_at"))
    if mark is not None and forex and row.get("mark_source") == "candle_15m" and mark + 900 <= time.time():
        mark += 900
    return mark


def paper_mark_times():
    try:
        with Session() as session:
            trades = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_(None))).all()
            wallets = session.scalars(select(PaperWallet)).all()
            quotes = {FUTURES_SYMBOLS[wallet.id - 1]: wallet.quote for wallet in wallets
                      if 1 <= wallet.id <= len(FUTURES_SYMBOLS)}
            stamps = [(trade.symbol, (quotes.get(trade.symbol) or {}).get("time")) for trade in trades]
        warnings = []
        for symbol, item in stamps:
            age = age_seconds(item)
            name = value(symbol.removesuffix("_USDT") if isinstance(symbol, str) else symbol)
            if age is None:
                warnings.append(f"⚠️ Giá {name} chưa rõ giờ")
            elif age > STALE_SECONDS:
                warnings.append(f"⚠️ Giá {name} cũ {age_text(age)}")
        return list(dict.fromkeys(warnings))
    except Exception:
        return ["⚠️ Giá lệnh đang mở: không đọc được"]


def paper_open_costs():
    try:
        with Session() as session:
            trades = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_(None))).all()
            cost = sum(float(trade.entry_fee or 0) + float(trade.funding_cost or 0) for trade in trades)
        if not math.isfinite(cost):
            raise ValueError
        if cost == 0:
            return None
        if cost < 0:
            return f"Funding nhận ròng {number(-cost, 'money')} đã cộng vào số dư"
        return f"Phí {number(cost, 'money')} đã trừ vào số dư"
    except Exception:
        return "Phí các lệnh đang mở: không đọc được"


def balance():
    accounts = {}
    for source in ("forex_demo", "forex_live", "futures_paper"):
        try:
            with Session() as session:
                accounts.update(portfolio_analytics.read_account_capitals(session, environment=source))
        except Exception:
            LOG.warning("Không đọc được số dư nguồn %s", source)
            accounts[source] = None
    blocks = [f"<b>💰 SỐ DƯ · {reply_time()}</b>"]
    for key, label in (("forex_demo", "Exness Demo"), ("forex_live", "Exness Live"),
                       ("futures_paper", "MEXC paper")):
        try:
            account = accounts.get(key)
            if not isinstance(account, dict):
                blocks.append(f"<blockquote><b>{label}</b>\nKhông đọc được dữ liệu.</blockquote>")
                continue
            if key == "forex_live" and not any(account.get(field) is not None for field in ("balance", "equity", "synced_at", "unrealized_pnl")):
                continue
            currency = account.get("currency")
            unmarked = account.get("equity_provenance") == "wallet_balance_unmarked_positions"
            equity = "chưa tính được" if unmarked else number(account.get("equity"), "money")
            pnl = "chưa tính được lãi/lỗ đang mở" if unmarked else number(account.get("unrealized_pnl"), "pnl")
            age = age_seconds(account.get("synced_at"))
            warning = "\n⚠️ Chưa rõ giờ cập nhật" if age is None else f"\n⚠️ Số liệu cũ {age_text(age)}" if age > STALE_SECONDS else ""
            icon = pnl_icon(None if unmarked else account.get("unrealized_pnl"))
            pnl_display = f"<b>{pnl}</b>" if icon != "⚪" else pnl
            block = (
                f"<blockquote><b>{label}</b>{warning}\nEquity: <b>{equity} {value(currency)}</b>"
                f"\n{icon} Đang mở: {pnl_display}"
            )
            if key == "futures_paper":
                block += " <i>(theo giá)</i>"
            block += f"\nSố dư: {number(account.get('balance'), 'money')}"
            if key == "futures_paper":
                costs = paper_open_costs()
                if costs:
                    block += f"\n<i>{costs}</i>"
                block += "".join(f"\n{line}" for line in paper_mark_times())
            blocks.append(block + "</blockquote>")
        except Exception:
            LOG.warning("Không đọc được dữ liệu %s", label)
            blocks.append(f"<blockquote><b>{label}</b>\nKhông đọc được dữ liệu.</blockquote>")
    return blocks


def orders():
    prefix = []
    try:
        rows = [row for row in unified_orders.orders()
                if isinstance(row, dict) and row.get("environment") in ("paper", "demo", "live")
                and row.get("status") in ("open", "closing")]
    except Exception:
        LOG.warning("Không đọc được danh sách lệnh")
        prefix = ["⚠️ Không đọc được lệnh Exness; MEXC paper đọc dự phòng."]
        try:
            with Session() as session:
                trades = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_(None))).all()
                rows = [{"symbol": trade.symbol, "side": trade.side, "environment": "paper",
                         "status": "open", "unverified": True, "entry": trade.entry, "stop": trade.stop,
                         "target": trade.target, "size": trade.quantity, "size_unit": "coin"}
                        for trade in trades]
        except Exception:
            rows = []
            prefix.append("⚠️ Không đọc được lệnh MEXC paper.")
    if not prefix:
        try:
            with Session() as session:
                states = session.scalars(select(ExnessExecutionState)).all()
                live_id = live_account_id()
                state = next((item for item in states if live_id and item.account == live_id), None)
                if state is None:
                    state = next((item for item in states if isinstance(item.snapshot, dict)
                                  and item.snapshot.get("account_mode") == "real"
                                  and item.snapshot.get("verified_at")), None)
                snapshot = state.snapshot if state and isinstance(state.snapshot, dict) else {}
                broker = snapshot.get("broker") or {}
                broker_positions = broker.get("positions") or []
                broker_orders = broker.get("orders") or []
                seen = {str(row.get("ticket")) for row in rows if row.get("environment") == "live"}
                seen.update(str(part.get("ticket")) for row in rows if row.get("environment") == "live"
                            for part in row.get("split_parts") or [] if part.get("ticket"))
                for position in broker_positions:
                    pid = str(position.get("position_id") or "")
                    state_value = position.get("state")
                    if (not pid or pid in seen or
                            (state_value is not None and str(state_value).lower() != "open")):
                        continue
                    protections = [item for item in broker_orders if str(item.get("position_id")) == pid
                                   and item.get("order_type") == "sltp"]
                    stop = next((item.get("stop_loss_price") for item in protections
                                 if item.get("stop_loss_price") is not None), None)
                    targets = [item.get("take_profit_price") for item in protections
                               if item.get("take_profit_price") is not None]
                    rows.append({"symbol": position.get("instrument"),
                                 "side": {"buy": "long", "sell": "short"}.get(position.get("direction")),
                                 "environment": "live", "status": "open", "market": "forex",
                                 "entry": position.get("open_price"), "stop": stop,
                                 "targets": targets, "size": position.get("volume"),
                                 "size_unit": "lot", "snapshot_at": snapshot.get("verified_at")})
        except Exception:
            LOG.warning("Không đọc được snapshot lệnh Exness Live")
            prefix.append("Không đọc được snapshot lệnh Exness Live.")
    plans = {}
    snapshot_times = {}
    runner_accounts = {}
    plans_failed = False
    try:
        ids = [row.get("runner_position_id") for row in rows if row.get("runner_position_id")]
        with Session() as session:
            if ids:
                positions = session.scalars(select(RunnerPosition).where(RunnerPosition.id.in_(ids))).all()
                plans = {pos.id: pos.execution_plan for pos in positions if isinstance(pos.execution_plan, dict)}
                runner_accounts = {pos.id: pos.account for pos in positions}
            for state in session.scalars(select(ExnessExecutionState)).all():
                snapshot = state.snapshot if isinstance(state.snapshot, dict) else {}
                snapshot_times[state.account] = snapshot.get("verified_at") or snapshot.get("heartbeat")
    except Exception:
        LOG.warning("Không đọc được các mức TP runner")
        plans_failed = True
    demo_time = snapshot_times.get(demo_account_id())
    grouped = {"demo": [], "live": [], "paper": []}
    for row in rows:
        try:
            environment = row["environment"]
            account = runner_accounts.get(row.get("runner_position_id"))
            if not account and row.get("source") == "forex_broker":
                identity = row.get("id", "")
                account = unquote(identity.split(":", 2)[1]) if ":" in identity else None
            account = account or (demo_account_id() if environment == "demo" else live_account_id())
            snapshot_at = row.get("snapshot_at")
            if snapshot_at is None:
                snapshot_at = snapshot_times.get(account)
            unverified = bool(row.get("unverified")) or (environment != "paper" and stale(snapshot_at))
            grouped[environment].append((row, snapshot_at, unverified))
        except Exception:
            prefix.append("⚠️ Không đọc được dữ liệu một lệnh.")
    verified_count = sum(not item[2] for group in grouped.values() for item in group)
    unverified_count = sum(item[2] for group in grouped.values() for item in group)
    heading = f"<b>📋 LỆNH ĐANG MỞ: {verified_count} · {reply_time()}</b>"
    if unverified_count:
        heading += f"\n⚠️ Chưa xác minh: {unverified_count} lệnh"
    blocks = [heading] + prefix
    if not grouped["demo"] and stale(demo_time):
        age = age_seconds(demo_time)
        warning = f"số cũ {age_text(age)}" if age is not None else "chưa rõ giờ cập nhật"
        blocks.append(f"<blockquote><b>Exness Demo</b>\n⚠️ {warning}; chưa xác minh lệnh.</blockquote>")
    if not rows and not prefix and not stale(demo_time):
        blocks.append("Không có lệnh đang mở.")
    for environment, label in (("demo", "Exness Demo"), ("live", "Exness Live"), ("paper", "MEXC paper")):
        group = grouped[environment]
        if not group:
            continue
        forex = environment != "paper"
        uncertain = sum(item[2] for item in group)
        title = f"<blockquote><b>{label} · {len(group)} lệnh</b>"
        if forex and uncertain:
            ages = [age_seconds(item[1]) for item in group if item[2]]
            warning = "chưa rõ giờ cập nhật" if None in ages else f"số cũ {age_text(max(ages))}"
            title += f"\n⚠️ {warning}"
        if uncertain:
            title += f"\n⚠️ {uncertain} lệnh chưa xác minh còn mở"
            if len(group) != uncertain:
                title += f" · {len(group) - uncertain} lệnh đã xác minh"
        else:
            pnls = [decimal_value(item[0].get("floating_pnl")) for item in group]
            if any(item is None for item in pnls):
                total = "<b>chưa đủ dữ liệu</b>"
                fee_label = ""
            else:
                amount = format(sum(pnls), "+,.2f")
                amount = "0.00" if amount in ("+0.00", "-0.00") else amount
                total = f"<b>{amount} {'USD' if forex else 'USDT'}</b>"
                fee_included = all((not forex and row.get("source") == "futures_paper") or
                                   (forex and row.get("commission") is not None and row.get("swap") is not None)
                                   for row, _, _ in group)
                fee_label = f" <i>{'sau phí' if fee_included else 'chưa gồm đủ phí'}</i>"
            icon = pnl_icon(None if any(item is None for item in pnls) else amount)
            title += f"\n{icon} {total}{fee_label}"
        if forex:
            marks = [mark_time(row, True) for row, _, _ in group]
            marks = [mark for mark in marks if mark is not None and age_seconds(mark) <= 1800]
            if marks:
                zone = timezone(timedelta(hours=7))
                observed = datetime.fromtimestamp(min(marks), zone)
                today = datetime.fromtimestamp(time.time(), zone).date()
                title += "\nGiá tính đến " + observed.strftime("%H:%M" if observed.date() == today else "%H:%M %d/%m")
        blocks.append(title + "</blockquote>")
        for row, _, unverified in group:
            try:
                plan_available = row.get("runner_position_id") in plans and not plans_failed
                try:
                    parts = take_profits(plans.get(row.get("runner_position_id"), {})) if plan_available else []
                    targets = [part.get("price") for part in parts if isinstance(part, dict) and part.get("price") is not None]
                except Exception:
                    targets, plan_available = [], False
                if not targets:
                    targets = [target for target in (row.get("targets") or [row.get("target")])
                               if target is not None and target != ""]
                symbol = row.get("symbol") if isinstance(row.get("symbol"), str) else "chưa rõ"
                if not forex:
                    symbol = symbol.removesuffix("_USDT")
                prices = order_prices([row.get("entry"), row.get("stop"), *targets], symbol, forex)
                entry, stop, *formatted_targets = prices
                side = {"long": "Mua", "short": "Bán"}.get(row.get("side"), value(row.get("side")))
                pnl = row.get("floating_pnl") if not unverified else None
                pnl_text = number(pnl, "pnl")
                if pnl_text == "chưa có dữ liệu":
                    pnl_text = "chưa rõ lãi/lỗ"
                state = " · đang đóng" if row.get("status") == "closing" else ""
                if unverified:
                    state += " · chưa xác minh còn mở"
                line = f"{pnl_icon(pnl)} <b>{value(symbol)}</b> · {side} · <b>{pnl_text}</b>{state}"
                mark = mark_time(row, forex)
                age = age_seconds(mark)
                if age is None and (not forex or row.get("current_price") is not None):
                    line += "\n⚠️ Giá chưa rõ giờ"
                elif age is not None and age > (1800 if forex else STALE_SECONDS):
                    line += f"\n⚠️ Giá cũ {age_text(age)}"
                line += f"\nVào {entry or 'chưa rõ'} · SL {stop or 'chưa rõ'}"
                unit = row.get("size_unit")
                label_unit = "đơn vị" if unit == "units" else value(unit)
                size = f"{order_size(row.get('size'), unit)} {label_unit}"
                if len(formatted_targets) == 1:
                    line += f"\nTP {formatted_targets[0] or 'chưa rõ'} · {size}"
                elif formatted_targets:
                    targets_text = [f"TP{index} {target or 'chưa rõ'}" for index, target in enumerate(formatted_targets, 1)]
                    lines = [" · ".join(targets_text[index:index + 2]) for index in range(0, len(targets_text), 2)]
                    lines[-1] += f" · {size}"
                    line += "\n" + "\n".join(lines)
                else:
                    known = plan_available or "targets" in row or (not forex and "target" in row)
                    line += f"\n<i>{'TP không đặt' if known else 'TP chưa rõ'}</i> · {size}"
                blocks.append(line)
            except Exception:
                LOG.warning("Không đọc được dữ liệu một lệnh")
                blocks.append("⚠️ Không đọc được dữ liệu một lệnh.")
    return blocks


def status():
    lines = {}
    healthy = True
    try:
        down = alerts.worker_down()
        with Session() as session:
            worker = session.get(BotState, 1)
            beat = worker.heartbeat if worker else None
        age = age_seconds(beat)
        if down is not False or age is None:
            healthy = False
            last = f" {age_text(age)}" if age is not None else ""
            lines["Worker"] = f"<b>Mất tín hiệu{last}</b>"
        else:
            lines["Worker"] = f"{age_text(age)} trước"
    except Exception:
        healthy = False
        lines["Worker"] = "<b>Không đọc được</b>"
    try:
        result = status_api.runner_status()
        beat = result.get("heartbeat", {}).get("value")
        state = result.get("worker_status", {}).get("value")
        age = age_seconds(beat)
        if state != "online" or age is None:
            healthy = False
            last = f" {age_text(age)}" if age is not None else ""
            lines["Runner"] = f"<b>Mất tín hiệu{last}</b>"
        else:
            lines["Runner"] = f"{age_text(age)} trước"
    except Exception:
        healthy = False
        lines["Runner"] = "<b>Không đọc được</b>"
    try:
        with Session() as session:
            halt = session.get(RiskHaltState, 1)
            if halt is None or halt.halted is None:
                healthy = False
                lines["HALT"] = "<b>Chưa có dữ liệu</b>"
            elif halt.halted:
                healthy = False
                lines["HALT"] = "<b>ĐANG BẬT</b>"
            else:
                lines["HALT"] = "<b>Tắt</b>"
    except Exception:
        healthy = False
        lines["HALT"] = "<b>Không đọc được</b>"
    title = "✅ HỆ THỐNG ỔN ĐỊNH" if healthy else "⚠️ CẢNH BÁO HỆ THỐNG"
    body = "\n".join(f"{key}: {lines[key]}" for key in ("HALT", "Runner", "Worker"))
    return [f"<b>{title} · {reply_time()}</b>\n\n<blockquote>{body}</blockquote>"]


def chunks(blocks):
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate.encode()) <= 4096:
            current = candidate
            continue
        if current:
            yield current
            current = ""
        if len(block.encode()) <= 4096:
            current = block
            continue
        stack = []
        parts = []
        size = 0
        pattern = r"</?(?:b|i|blockquote)>|&(?:#[0-9]+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);|[^<&]+|[<&]"
        for match in re.finditer(pattern, block):
            token = match.group()
            if token.startswith("<") and token.endswith(">"):
                closing = token.startswith("</")
                next_stack = stack[:-1] if closing else stack + [token[1:-1]]
                tail = "".join(f"</{tag}>" for tag in reversed(next_stack))
                if size + len(token.encode()) + len(tail.encode()) > 4096:
                    yield "".join(parts) + "".join(f"</{tag}>" for tag in reversed(stack))
                    parts = [f"<{tag}>" for tag in stack]
                    size = sum(len(part.encode()) for part in parts)
                parts.append(token)
                size += len(token.encode())
                stack = next_stack
                continue
            atoms = [token] if token.startswith("&") and token.endswith(";") else token
            for atom in atoms:
                atom_size = len(atom.encode())
                tail = "".join(f"</{tag}>" for tag in reversed(stack))
                if size + atom_size + len(tail.encode()) > 4096:
                    yield "".join(parts) + tail
                    parts = [f"<{tag}>" for tag in stack]
                    size = sum(len(part.encode()) for part in parts)
                parts.append(atom)
                size += atom_size
        current = "".join(parts)
    if current:
        yield current


def response(text):
    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text.strip() else ""
    if command in ("/help", "/start"):
        return [HELP.replace("</b>", f" · {reply_time()}</b>", 1)]
    if command == "/balance":
        return balance()
    if command == "/orders":
        return orders()
    if command == "/status":
        return status()
    return ["<b>Không nhận diện được lệnh.</b> Xem /help."]


def authorized(update, chat_id, now=None):
    if not isinstance(update, dict):
        return False
    message = update.get("message")
    if not isinstance(message, dict):
        return False
    chat, sender, date, text = message.get("chat"), message.get("from"), message.get("date"), message.get("text")
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return False
    return (chat.get("type") == "private" and type(chat.get("id")) is int and chat["id"] == chat_id
            and type(sender.get("id")) is int and sender["id"] == chat_id
            and type(date) is int and -60 <= (time.time() if now is None else now) - date <= 300
            and isinstance(text, str))


class TelegramRequestError(Exception):
    def __init__(self, code=None, retry_after=None):
        super().__init__("Telegram request failed")
        self.code = code
        self.retry_after = retry_after


def telegram_request(token, method, payload, timeout):
    failure = None
    try:
        request = Request(f"https://api.telegram.org/bot{token}/{method}",
                          data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=timeout) as result:
            data = json.load(result)
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise ValueError("Telegram response invalid")
        return data.get("result")
    except HTTPError as error:
        delay = None
        if error.code == 429:
            try:
                delay = json.load(error).get("parameters", {}).get("retry_after")
            except (ValueError, OSError, AttributeError):
                pass
        failure = TelegramRequestError(error.code, delay)
    except Exception:
        failure = TelegramRequestError()
    raise failure


def retry_delay(error, backoff):
    if isinstance(error, TelegramRequestError):
        if error.code == 409:
            LOG.warning("Telegram 409: webhook đang bật hoặc tiến trình khác đang poll")
            return 60
        if error.code == 429 and type(error.retry_after) is int and error.retry_after > 0:
            return error.retry_after
    LOG.warning("Không nhận được cập nhật Telegram; sẽ thử lại")
    return backoff


async def telegram_commands_loop():
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    try:
        chat_id = int(chat)
    except ValueError:
        LOG.warning("TELEGRAM_CHAT_ID không hợp lệ")
        return
    try:
        await asyncio.to_thread(telegram_request, token, "setMyCommands",
                                {"commands": MENU, "scope": {"type": "chat", "chat_id": chat_id}}, 5)
    except Exception:
        LOG.warning("Không đăng ký được menu Telegram")
    offset, backoff = 0, 1
    while True:
        try:
            updates = await asyncio.to_thread(telegram_request, token, "getUpdates", {
                "offset": offset, "timeout": POLL_TIMEOUT, "allowed_updates": ["message"]
            }, POLL_TIMEOUT + 3)
            if not isinstance(updates, list):
                raise ValueError("Telegram updates invalid")
            backoff = 1
            for update in updates:
                if not isinstance(update, dict) or type(update.get("update_id")) is not int:
                    continue
                offset = max(offset, update["update_id"] + 1)
                if not authorized(update, chat_id):
                    continue
                try:
                    blocks = await asyncio.to_thread(response, update["message"]["text"])
                    for message in chunks(blocks):
                        result = await asyncio.to_thread(alerts.send_alert, message)
                        if not result:
                            break
                except Exception:
                    LOG.warning("Không xử lý được lệnh Telegram")
        except asyncio.CancelledError:
            raise
        except Exception as error:
            delay = retry_delay(error, backoff)
            backoff = min(backoff * 2, 60)
            await asyncio.sleep(delay)
