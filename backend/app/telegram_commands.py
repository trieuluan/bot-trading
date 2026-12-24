"""Private, read-only Telegram commands."""

import asyncio
import html
import json
import logging
import math
import os
import time
from datetime import datetime, timezone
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
from .notifications import price, when

LOG = logging.getLogger(__name__)
POLL_TIMEOUT = 5
STALE_SECONDS = 90
HELP = ("<b>Lệnh chỉ xem</b>\n/balance - Số dư\n/orders - Lệnh đang mở hoặc đang đóng"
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
        return price(item) if kind == "price" else format(item, "+,.2f" if kind == "pnl" else ",.2f")
    except (TypeError, ValueError, OverflowError):
        return "chưa có dữ liệu"


def age_text(seconds):
    seconds = max(0, int(seconds))
    for unit, size in (("ngày", 86400), ("giờ", 3600), ("phút", 60)):
        if seconds >= size:
            return f"{seconds // size} {unit}"
    return f"{seconds} giây"


def stale(item):
    rendered = stamp(item)
    return rendered == "chưa có dữ liệu" or ", cũ " in rendered


def stamp(item):
    try:
        if isinstance(item, str):
            try:
                item = float(item)
            except ValueError:
                parsed = datetime.fromisoformat(item.replace("Z", "+00:00"))
                item = parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).timestamp()
        if isinstance(item, datetime):
            item = item.replace(tzinfo=item.tzinfo or timezone.utc).timestamp()
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError
        if item > 100_000_000_000:
            item /= 1000
        age = max(0, int(time.time() - item))
        suffix = f", cũ {age_text(age)}" if age > STALE_SECONDS else f", {age_text(age)} trước"
        return when(item) + suffix
    except (ValueError, TypeError, OverflowError, OSError):
        return "chưa có dữ liệu"


def paper_mark_times():
    try:
        with Session() as session:
            trades = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_(None))).all()
            wallets = session.scalars(select(PaperWallet)).all()
            quotes = {FUTURES_SYMBOLS[wallet.id - 1]: wallet.quote for wallet in wallets
                      if 1 <= wallet.id <= len(FUTURES_SYMBOLS)}
            stamps = [(trade.symbol, (quotes.get(trade.symbol) or {}).get("time")) for trade in trades]
        return [f"Giờ giá {value(symbol)}: {stamp(item)}" for symbol, item in stamps]
    except Exception:
        return ["Giờ giá lệnh mở: không đọc được dữ liệu"]


def balance():
    accounts = {}
    for source in ("forex_demo", "forex_live", "futures_paper"):
        try:
            with Session() as session:
                accounts.update(portfolio_analytics.read_account_capitals(session, environment=source))
        except Exception:
            LOG.warning("Không đọc được số dư nguồn %s", source)
            accounts[source] = None
    blocks = []
    for key, label in (("forex_demo", "Exness Demo"), ("forex_live", "Exness Live"),
                       ("futures_paper", "MEXC paper")):
        try:
            account = accounts.get(key)
            if not isinstance(account, dict):
                blocks.append(f"<b>{label}</b>\nKhông đọc được dữ liệu.")
                continue
            if key == "forex_live" and not any(account.get(field) is not None for field in ("balance", "equity", "synced_at", "unrealized_pnl")):
                continue
            currency = account.get("currency")
            if key.startswith("forex_"):
                currency = None
                try:
                    with Session() as session:
                        state = session.get(ExnessExecutionState, account.get("account_id")) if account.get("account_id") else None
                        snapshot = state.snapshot if state and isinstance(state.snapshot, dict) else {}
                        broker = snapshot.get("broker") or {}
                        currency = (broker.get("account_state") or {}).get("currency")
                except Exception:
                    LOG.warning("Không đọc được đơn vị tiền %s", label)
            unmarked = account.get("equity_provenance") == "wallet_balance_unmarked_positions"
            equity = "chưa tính được" if unmarked else number(account.get("equity"), "money")
            pnl = "chưa tính được lãi/lỗ đang mở" if unmarked else number(account.get("unrealized_pnl"), "pnl")
            warning = f"\nCảnh báo: dữ liệu cũ hoặc thiếu giờ ({stamp(account.get('synced_at'))})." if stale(account.get("synced_at")) else ""
            block = (
                f"<b>{label}</b>{warning}\nSố dư: {number(account.get('balance'), 'money')}"
                f"\nEquity: {equity}\nLãi/lỗ đang mở: {pnl}"
                f"\nĐơn vị: {value(currency)}\nCập nhật: {stamp(account.get('synced_at'))}"
            )
            if key == "futures_paper":
                block += "".join(f"\n{line}" for line in paper_mark_times())
            blocks.append(block)
        except Exception:
            LOG.warning("Không đọc được dữ liệu %s", label)
            blocks.append(f"<b>{label}</b>\nKhông đọc được dữ liệu.")
    return blocks


def orders():
    prefix = []
    try:
        rows = [row for row in unified_orders.orders()
                if row.get("environment") in ("paper", "demo", "live")
                and row.get("status") in ("open", "closing")]
    except Exception:
        LOG.warning("Không đọc được danh sách lệnh")
        prefix = ["<b>Lệnh</b>\nKhông đọc được nguồn lệnh tổng hợp/Exness; MEXC paper đọc dự phòng."]
        try:
            with Session() as session:
                trades = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_(None))).all()
                rows = [{"symbol": trade.symbol, "side": trade.side, "environment": "paper",
                         "status": "chưa xác minh (chưa ghi nhận đóng)", "entry": trade.entry, "stop": trade.stop,
                         "target": trade.target, "size": trade.quantity, "size_unit": "coin"}
                        for trade in trades]
        except Exception:
            return prefix + ["Không đọc được lệnh MEXC paper."]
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
    if stale(demo_time):
        prefix.append(f"Dữ liệu Exness Demo đã cũ hoặc thiếu giờ: {stamp(demo_time)}; chưa xác minh lệnh.")
    if not rows:
        return prefix + ["<b>Lệnh</b>\nKhông có lệnh MEXC paper đang mở." if prefix else
                         "<b>Lệnh</b>\nKhông có lệnh đang mở hoặc đang đóng."]
    blocks = prefix
    for row in rows:
        try:
            plan_available = row.get("runner_position_id") in plans and not plans_failed
            try:
                parts = take_profits(plans.get(row.get("runner_position_id"), {}))
            except Exception:
                parts, plan_available = [], False
            targets = [part.get("price") for part in parts if isinstance(part, dict) and part.get("price") is not None]
            if not targets:
                targets = [target for target in (row.get("targets") or [row.get("target")]) if target is not None and target != ""]
            if len(targets) == 1:
                tp = f"TP: {number(targets[0])}"
            elif targets:
                tp = "\n".join(f"TP {index}: {number(target)}" for index, target in enumerate(targets, 1))
            else:
                tp = "TP: không đặt mức cố định" if plan_available else "TP: chưa có dữ liệu"
            if plans_failed and row.get("runner_position_id"):
                tp += "\nKhông đọc được đầy đủ các mức TP."
            snapshot_at = row.get("snapshot_at")
            account = runner_accounts.get(row.get("runner_position_id"))
            if not account and row.get("source") == "forex_broker":
                account = unquote(row.get("id", "").split(":", 2)[1]) if ":" in row.get("id", "") else None
            if snapshot_at is None and account:
                snapshot_at = snapshot_times.get(account)
            is_forex = row.get("environment") in ("demo", "live")
            if snapshot_at is None and row.get("environment") == "demo":
                snapshot_at = demo_time
            position_stamp = f"\nDữ liệu vị thế: {stamp(snapshot_at)}" if is_forex else ""
            state_label = {"open": "đang mở", "closing": "đang đóng"}.get(row.get("status"), row.get("status"))
            if is_forex and stale(snapshot_at):
                state_label = f"chưa xác minh còn mở, dữ liệu cũ {stamp(snapshot_at)}"
            side = {"long": "Mua (long)", "short": "Bán (short)"}.get(row.get("side"), row.get("side"))
            environment = {"demo": "Exness Demo", "live": "Exness Live", "paper": "MEXC paper"}.get(row.get("environment"), row.get("environment"))
            blocks.append(
                f"<b>{value(row.get('symbol'))}</b> | {value(side)} | {value(environment)}"
                f" | {value(state_label)}\nGiá vào: {number(row.get('entry'))}"
                f"\nSL: {number(row.get('stop'))}\n{tp}"
                f"\nKhối lượng: {number(row.get('size'))} {value(row.get('size_unit'))}"
                f"\nLãi/lỗ: {number(row.get('floating_pnl'), 'pnl')} {'USDT' if row.get('market') == 'futures' else 'USD' if row.get('market') == 'forex' else ''}"
                f"\nGiá cập nhật: {stamp(row.get('mark_updated_at'))}{position_stamp}"
            )
        except Exception:
            blocks.append("<b>Lệnh</b>\nKhông đọc được dữ liệu lệnh này.")
    return blocks


def status():
    lines = ["<b>Trạng thái</b>"]
    try:
        down = alerts.worker_down()
        with Session() as session:
            worker = session.get(BotState, 1)
            beat = worker.heartbeat if worker else None
        lines.append(f"Worker: {'không còn heartbeat' if down else 'đang hoạt động'}; {stamp(beat)}")
    except Exception:
        lines.append("Worker: không đọc được dữ liệu")
    try:
        result = status_api.runner_status()
        beat = result.get("heartbeat", {}).get("value")
        state = result.get("worker_status", {}).get("value")
        state_text = {"online": "đang hoạt động", "stale": "không còn heartbeat"}.get(state, "chưa có dữ liệu")
        lines.append(f"Runner: {state_text}; {stamp(beat)}")
    except Exception:
        lines.append("Runner: không đọc được dữ liệu")
    try:
        with Session() as session:
            halt = session.get(RiskHaltState, 1)
            halt_text = "bật" if halt and halt.halted else "tắt" if halt else "chưa có dữ liệu"
        lines.append(f"HALT: {halt_text}")
    except Exception:
        lines.append("HALT: không đọc được dữ liệu")
    return ["\n".join(lines)]


def chunks(blocks):
    current = ""
    for block in blocks:
        if len(block.encode()) > 4096:
            if current:
                yield current
                current = ""
            part = ""
            for line in block.split("\n"):
                candidate = f"{part}\n{line}" if part else line
                if len(candidate.encode()) > 4096:
                    if part:
                        yield part
                    part = "<b>Tiếp tục lệnh</b>\n" + line
                    if len(part.encode()) > 4096:
                        part = "<b>Lệnh</b>\nMột trường quá dài; không thể hiển thị an toàn."
                else:
                    part = candidate
            current = part
            continue
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate.encode()) > 4096:
            yield current
            current = block
        else:
            current = candidate
    if current:
        yield current


def response(text):
    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text.strip() else ""
    if command in ("/help", "/start"):
        return [HELP]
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
