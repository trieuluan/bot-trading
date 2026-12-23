"""API-side worker watchdog. Requires TELEGRAM_* env; no exchange credentials."""

import asyncio
import json
import logging
import os
import re
import socket
import time
from dataclasses import dataclass
from datetime import timezone
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import select

from .db import BotState, Session

STALE_SECONDS = 90
CHECK_SECONDS = 30


@dataclass(frozen=True)
class AlertResult:
    status: str
    retry_after: int = 0

    def __bool__(self):
        return self.status == "sent"


def worker_message(down):
    if down:
        return "🚨 <b>CẢNH BÁO: WORKER BOT DỪNG</b>\nKhông nhận được heartbeat &gt; 90s. Tiến trình có thể đã crash hoặc máy ngủ."
    return "✅ <b>THÔNG BÁO: WORKER BOT HOẠT ĐỘNG LẠI</b>\nHeartbeat đã phục hồi bình thường."


def send_alert(message, parse_mode="HTML"):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return AlertResult("retry")
    use_html = parse_mode == "HTML" and ("<b>" in message or "<code>" in message)
    request = Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": message, "disable_web_page_preview": True,
                         **({"parse_mode": "HTML"} if use_html else {})}).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            return AlertResult("sent" if json.load(response).get("ok") is True else "unknown")
    except HTTPError as exc:
        try:
            body = json.load(exc)
        except (ValueError, OSError):
            body = {}
        if not isinstance(body, dict):
            body = {}
        if use_html and exc.code == 400 and "can't parse entities" in str(body.get("description", "")).lower():
            return send_alert(unescape(re.sub(r"</?[a-z][^>]*>", "", message)), parse_mode=None)
        if exc.code == 429:
            parameters = body.get("parameters")
            delay = parameters.get("retry_after", 0) if isinstance(parameters, dict) else 0
            return AlertResult("retry", max(0, delay) if isinstance(delay, int) else 0)
        logging.error("Telegram alert rejected: HTTP %s", exc.code)
        return AlertResult("unknown" if 500 <= exc.code < 600 else "rejected")
    except URLError as exc:
        if isinstance(exc.reason, (ConnectionRefusedError, socket.gaierror)):
            return AlertResult("retry")
        logging.error("Telegram alert outcome unknown; manual reconciliation required")
        return AlertResult("unknown")
    except (TimeoutError, ValueError, OSError):
        logging.error("Telegram alert outcome unknown; manual reconciliation required")
        return AlertResult("unknown")


def worker_down(now=None):
    with Session() as session:
        beat = session.scalar(select(BotState.heartbeat).where(BotState.id == 1))
    now = time.time() if now is None else now
    return beat is None or now - beat.replace(tzinfo=timezone.utc).timestamp() > STALE_SECONDS


async def watchdog():
    if not os.getenv("TELEGRAM_BOT_TOKEN") or not os.getenv("TELEGRAM_CHAT_ID"):
        return
    down = False
    retry_at = 0
    await asyncio.sleep(STALE_SECONDS)
    while True:
        try:
            now_down = await asyncio.to_thread(worker_down)
            if now_down != down and time.monotonic() >= retry_at:
                message = worker_message(now_down)
                result = await asyncio.to_thread(send_alert, message)
                if result or result.status in ("unknown", "rejected"):
                    down = now_down
                else:
                    retry_at = time.monotonic() + result.retry_after
        except Exception:
            logging.error("Worker watchdog unavailable; check database")
        await asyncio.sleep(CHECK_SECONDS)
