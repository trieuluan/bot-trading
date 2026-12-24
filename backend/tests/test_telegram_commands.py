import asyncio
import io
import time
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from backend.app import telegram_commands as commands


def message(text="/help", **changes):
    item = {"chat": {"id": 42, "type": "private"}, "from": {"id": 42},
            "date": int(time.time()), "text": text}
    item.update(changes)
    return {"update_id": 10, "message": item}


def test_authorization():
    assert commands.authorized(message(), 42)
    assert not commands.authorized(message(chat={"id": 42, "type": "group"}), 42)
    assert not commands.authorized(message(chat={"id": 43, "type": "private"}), 42)
    assert not commands.authorized(message(**{"from": {"id": 43}}), 42)
    assert not commands.authorized(message(**{"from": {"id": True}}), 42)
    assert not commands.authorized(message(date=int(time.time()) - 301), 42)
    assert commands.authorized(message(date=1060), 42, now=1000)
    assert not commands.authorized(message(date=1061), 42, now=1000)
    assert not commands.authorized({"message": {}}, 42)


def test_commands_and_partial_balance(monkeypatch):
    def read(session, environment=None):
        if environment in ("forex_demo", "forex_live"):
            raise ValueError("source failed")
        return {"futures_paper": {"balance": 42, "equity": 42, "currency": "USDT",
                "synced_at": int(time.time()) - 500,
                "equity_provenance": "wallet_balance_unmarked_positions"}}

    monkeypatch.setattr(commands.portfolio_analytics, "read_account_capitals", read)
    text = "\n".join(commands.response("/balance@tenbot"))
    assert "Exness Demo" in text and "Không đọc được" in text
    assert "MEXC paper" in text and "42" in text and "cũ" in text
    assert "Equity: chưa tính được" in text and "chưa tính được lãi/lỗ" in text
    assert "/balance" in commands.response("/help")[0]
    assert commands.response("/start") == commands.response("/help")
    assert "/help" in commands.response("xin chào")[0]
    monkeypatch.setattr(commands, "status", lambda: ["status-test"])
    assert commands.response("/status") == ["status-test"]


def test_balance_isolates_exness_accounts(monkeypatch):
    def extract(state, account, risk, cap, environment):
        if environment == "forex_demo":
            raise ValueError("demo unavailable")
        return {"balance": 100, "equity": 101, "unrealized_pnl": 1,
                "synced_at": int(time.time()), "account_id": None}

    monkeypatch.setattr(commands.portfolio_analytics, "_extract_exness_account_capital", extract)
    text = "\n".join(commands.balance())
    assert "Exness Demo</b>\nKhông đọc được" in text
    assert "Exness Live" in text and "Equity: 101" in text and "MEXC paper" in text


def test_malformed_demo_snapshot_keeps_live(monkeypatch):
    from backend.app.db import ExnessExecutionState, Session

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo-private")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "live-private")
    now = int(time.time())
    with Session.begin() as session:
        session.add_all([
            ExnessExecutionState(account="demo-private", enabled=True, started_at=now, snapshot="bad"),
            ExnessExecutionState(account="live-private", enabled=True, started_at=now,
                                 snapshot={"account_mode": "real", "verified_at": now,
                                           "broker": {"account_state": {"balance": 90, "equity": 100,
                                                                        "currency": "USD"}}}),
        ])
    text = "\n".join(commands.balance())
    assert "Exness Demo</b>\nKhông đọc được" in text
    assert "Exness Live" in text and "Equity: 100.0" in text
    assert "demo-private" not in text and "live-private" not in text


def test_orders_filter_escape_and_chunks(monkeypatch):
    rows = [
        {"environment": "shadow", "status": "open", "symbol": "SHADOW"},
        {"environment": "demo", "status": "pending", "symbol": "PENDING"},
        {"environment": "demo", "status": "open", "symbol": "X<&", "side": "long",
         "entry": 1, "stop": 2, "target": 3, "size": 4, "size_unit": "lot",
         "floating_pnl": None, "runner_position_id": "pos"},
    ]
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: rows)
    monkeypatch.setattr(commands, "take_profits", lambda plan: [{"price": number} for number in range(5)])
    monkeypatch.setattr(commands, "Session", lambda: FakeSession([SimpleNamespace(id="pos", account="demo", execution_plan={}, snapshot={})]))
    text = "\n".join(commands.response("/orders"))
    assert "SHADOW" not in text and "PENDING" not in text
    assert "X&lt;&amp;" in text and "TP 5: 4" in text and "chưa có dữ liệu" in text
    blocks = commands.orders() * 40
    pages = list(commands.chunks(blocks))
    assert len(pages) > 1 and all(len(page) <= 4096 for page in pages)
    assert sum(page.count("X&lt;&amp;") for page in pages) == 40
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: rows[:2])
    assert "Không có lệnh" in "\n".join(commands.response("/orders"))


class FakeSession:
    def __init__(self, rows=None, objects=None):
        self.rows = rows or []
        self.objects = objects or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def scalars(self, statement):
        return self

    def all(self):
        return self.rows

    def get(self, model, key):
        return self.objects.get(model)


def test_status(monkeypatch):
    now = int(time.time())
    objects = {commands.BotState: SimpleNamespace(heartbeat=commands.datetime.fromtimestamp(now, commands.timezone.utc)),
               commands.RiskHaltState: SimpleNamespace(halted=True)}
    monkeypatch.setattr(commands, "Session", lambda: FakeSession(objects=objects))
    monkeypatch.setattr(commands.alerts, "worker_down", lambda: False)
    monkeypatch.setattr(commands.status_api, "runner_status", lambda: {
        "heartbeat": {"value": now - 10}, "worker_status": {"value": "online"}})
    text = commands.response("/status")[0]
    assert "Worker: đang hoạt động" in text and "Runner: đang hoạt động" in text
    assert "HALT: bật" in text and "giây" in text


def test_retry_delay_and_secret_logging(caplog):
    error = commands.TelegramRequestError(429, 37)
    assert commands.retry_delay(error, 2) == 37
    assert commands.retry_delay(commands.TelegramRequestError(409), 2) == 60
    assert commands.retry_delay(TimeoutError("token-secret"), 4) == 4
    assert "token-secret" not in caplog.text and "webhook" in caplog.text


def test_request_exception_does_not_expose_token(monkeypatch):
    def rejected(request, timeout):
        body = io.BytesIO(b'{"parameters": {"retry_after": 37}}')
        raise HTTPError(request.full_url, 429, "token-secret", {}, body)

    monkeypatch.setattr(commands, "urlopen", rejected)
    with pytest.raises(commands.TelegramRequestError) as caught:
        commands.telegram_request("token-secret", "getUpdates", {}, 13)
    assert "token-secret" not in str(caught.value)
    assert caught.value.__context__ is None
    assert commands.retry_delay(caught.value, 1) == 37


@pytest.mark.parametrize("code,expected", [(409, 60), (429, 37), (503, 1)])
def test_poll_http_errors_wait(monkeypatch, code, expected):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    def request(token, method, payload, timeout):
        if method == "setMyCommands":
            raise TimeoutError
        raise commands.TelegramRequestError(code, 37)

    async def stop(delay):
        assert delay == expected
        raise asyncio.CancelledError

    monkeypatch.setattr(commands, "telegram_request", request)
    monkeypatch.setattr(commands.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(commands.telegram_commands_loop())


def test_live_snapshot_and_paper_fallback(monkeypatch):
    from backend.app.db import ExnessExecutionState, PaperTrade, Session

    now = int(time.time())
    with Session.begin() as session:
        session.add(ExnessExecutionState(account="private-account", enabled=True, started_at=now,
                    snapshot={"verified_at": now, "broker": {
                        "positions": [{"position_id": "999", "instrument": "EURUSD", "direction": "buy",
                                       "volume": "0.1", "open_price": "1.05"}],
                        "orders": [{"position_id": "999", "order_type": "sltp",
                                    "stop_loss_price": "1.0", "take_profit_price": "1.1"},
                                   {"position_id": "999", "order_type": "sltp",
                                    "take_profit_price": "1.2"}]}}))
        session.add(PaperTrade(id=91, symbol="BTC_USDT", side="long", entry_time=now,
                               entry=100, quantity=1, contracts=1, stop=90, target=120,
                               entry_fee=0, exit_fee=0, funding_cost=0))
    monkeypatch.setattr(commands, "live_account_id", lambda: "private-account")
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: [])
    text = "\n".join(commands.orders())
    assert "EURUSD" in text and "Live" in text and "1.05" in text and "1.1" in text and "1.2" in text
    assert "private-account" not in text and "999" not in text

    def broken():
        raise ValueError("Exness offline")

    monkeypatch.setattr(commands.unified_orders, "orders", broken)
    text = "\n".join(commands.orders())
    assert "Không đọc được" in text and "BTC_USDT" in text and "chưa xác minh" in text


def test_many_targets_split_on_safe_boundaries(monkeypatch):
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: [{
        "environment": "paper", "status": "open", "symbol": "A<&", "runner_position_id": "pos"}])
    monkeypatch.setattr(commands, "take_profits", lambda plan: [{"price": number} for number in range(900)])
    monkeypatch.setattr(commands, "Session", lambda: FakeSession([SimpleNamespace(id="pos", account="demo", execution_plan={}, snapshot={})]))
    pages = list(commands.chunks(commands.orders()))
    assert len(pages) > 1 and all(len(page.encode()) <= 4096 for page in pages)
    assert "TP 900: 899" in "\n".join(pages)
    assert all(page.count("<b>") == page.count("</b>") for page in pages)


def test_no_environment_does_not_poll(monkeypatch):
    monkeypatch.setattr(commands, "telegram_request", lambda *args: pytest.fail("network called"))
    asyncio.run(commands.telegram_commands_loop())


def test_poll_offset_errors_and_cancel(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token-secret")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    requests = []
    sent = []

    def request(token, method, payload, timeout):
        requests.append((method, payload, timeout))
        if method == "setMyCommands":
            return True
        if len([item for item in requests if item[0] == "getUpdates"]) == 1:
            return [message("/bad"), {**message("/help", date=int(time.time()) - 301), "update_id": 11},
                    {**message("/help"), "update_id": 12}]
        raise TimeoutError("token-secret")

    def response(text):
        if text == "/bad":
            raise ValueError("token-secret")
        return ["<b>ok</b>"]

    async def stop(delay):
        assert delay == 1
        raise asyncio.CancelledError

    monkeypatch.setattr(commands, "telegram_request", request)
    monkeypatch.setattr(commands, "response", response)
    monkeypatch.setattr(commands.alerts, "send_alert", lambda text: sent.append(text) or True)
    monkeypatch.setattr(commands.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(commands.telegram_commands_loop())
    polls = [item for item in requests if item[0] == "getUpdates"]
    assert polls[1][1]["offset"] == 13 and polls[0][1]["allowed_updates"] == ["message"]
    assert polls[0][2] == 8 and polls[0][1]["timeout"] == 5
    assert requests[0][1]["scope"] == {"type": "chat", "chat_id": 42}
    assert sent == ["<b>ok</b>"] and "token-secret" not in caplog.text


def test_lifespan_cancels_commands(monkeypatch):
    from backend.app import main

    started = asyncio.Event()
    cancelled = []

    async def task():
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.append(True)

    async def run():
        async with main.lifespan(main.app):
            await started.wait()

    monkeypatch.setattr(main, "validate_mode", lambda: None)
    monkeypatch.setattr(main.quotes, "start", lambda: None)
    monkeypatch.setattr(main.quotes, "stop", lambda: asyncio.sleep(0))
    monkeypatch.setattr(main, "watchdog", task)
    monkeypatch.setattr(main, "notifications_loop", task)
    monkeypatch.setattr(main, "telegram_commands_loop", task)
    asyncio.run(run())
    assert len(cancelled) == 3


def test_numbers_and_ages(monkeypatch):
    monkeypatch.setattr(commands.time, "time", lambda: 2_000_000)
    assert commands.number("9871.23", "money") == "9,871.23"
    assert commands.number(-11.134566, "pnl") == "-11.13"
    assert commands.number("0.011937150337906788") == "0.01193715"
    for item in (None, "nan", "inf", "bad", True):
        assert commands.number(item) == "chưa có dữ liệu"
    assert "cũ 14 ngày" in commands.stamp(2_000_000 - 14 * 86400)
    assert "cũ 22 phút" in commands.stamp(2_000_000 - 22 * 60)
    assert "20 giây trước" in commands.stamp(2_000_000 - 20)


def test_real_unified_orders_and_stale_snapshots(monkeypatch):
    from backend.app.db import ExnessExecutionState, PaperTrade, RunnerPosition, Session

    now = int(time.time())
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    snapshot = {"verified_at": now, "broker": {"positions": [{
        "position_id": "123", "instrument": "EURUSD", "create_time": commands.datetime.fromtimestamp(now, commands.timezone.utc).isoformat(),
        "direction": "buy", "volume": "0.1", "open_price": "1.05"}], "orders": []}}
    with Session.begin() as session:
        session.add(ExnessExecutionState(account="demo", enabled=True, started_at=now, snapshot=snapshot))
        session.add(RunnerPosition(id="runner", venue="exness", account="demo", symbol="EURUSD", strategy="test",
                                   side="long", status="open", size=0.1, entry=1.05, stop=1, risk=1,
                                   notional=100, order_id="order", broker_order_id="123", opened_at=now,
                                   execution_plan={}))
        session.add(PaperTrade(id=91, symbol="BTC_USDT", side="short", entry_time=now, entry=100,
                               quantity=1, contracts=1, stop=110, target=90, entry_fee=0,
                               exit_fee=0, funding_cost=0))
    commands.unified_orders.orders()
    text = "\n".join(commands.orders())
    assert "EURUSD" in text and "BTC_USDT" in text
    assert "Mua (long) | Exness Demo | đang mở" in text
    assert "Bán (short) | MEXC paper | đang mở" in text
    assert "TP: không đặt mức cố định" in text and "TP: 90" in text
    with Session.begin() as session:
        state = session.get(ExnessExecutionState, "demo")
        state.snapshot = {**snapshot, "verified_at": now - 14 * 86400}
    text = "\n".join(commands.orders())
    assert "chưa xác minh còn mở" in text and "cũ 14 ngày" in text
    with Session.begin() as session:
        state = session.get(ExnessExecutionState, "demo")
        state.snapshot = {"broker": snapshot["broker"]}
    assert "chưa xác minh còn mở" in "\n".join(commands.orders())
    with Session.begin() as session:
        state = session.get(ExnessExecutionState, "demo")
        state.snapshot = {"verified_at": now - 14 * 86400, "broker": {"positions": [], "orders": []}}
        session.query(RunnerPosition).delete()
        session.query(PaperTrade).delete()
    assert "Dữ liệu Exness Demo đã cũ" in "\n".join(commands.orders())
    with Session.begin() as session:
        state = session.get(ExnessExecutionState, "demo")
        state.snapshot = {"broker": {"positions": [], "orders": []}}
    assert "thiếu giờ" in "\n".join(commands.orders())


def test_order_tp_and_stale_live(monkeypatch):
    now = int(time.time())
    row = {"environment": "live", "status": "closing", "symbol": "X", "side": "short",
           "target": None, "snapshot_at": now - 14 * 86400, "runner_position_id": "runner"}
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: [row])
    monkeypatch.setattr(commands, "Session", lambda: FakeSession([SimpleNamespace(
        id="runner", account="live", execution_plan={}, snapshot={})]))
    monkeypatch.setattr(commands, "take_profits", lambda plan: [])
    text = "\n".join(commands.orders())
    assert "TP: không đặt mức cố định" in text and "chưa xác minh còn mở" in text
    assert "cũ 14 ngày" in text and "Bán (short) | Exness Live" in text
    row["snapshot_at"] = now
    row["target"] = "1.234567899"
    text = "\n".join(commands.orders())
    assert "TP: 1.2345679" in text and "đang đóng" in text
    row["target"] = None
    monkeypatch.setattr(commands, "take_profits", lambda plan: (_ for _ in ()).throw(ValueError()))
    assert "TP: chưa có dữ liệu" in "\n".join(commands.orders())
    row.pop("runner_position_id")
    assert "TP: chưa có dữ liệu" in "\n".join(commands.orders())


def test_balance_warning_and_numeric_values(monkeypatch):
    now = int(time.time())
    def read(session, environment=None):
        return {environment: {"balance": "9871.23", "equity": "9729.530884832211",
                              "unrealized_pnl": "-11.134566999999151", "currency": "USD",
                              "synced_at": now - 14 * 86400}}
    monkeypatch.setattr(commands.portfolio_analytics, "read_account_capitals", read)
    text = "\n".join(commands.balance())
    assert "<b>Exness Demo</b>\nCảnh báo:" in text
    assert "Số dư: 9,871.23" in text and "Equity: 9,729.53" in text
    assert "Lãi/lỗ đang mở: -11.13" in text and "cũ 14 ngày" in text


def test_sample_renders(monkeypatch):
    now = 1_700_000_000
    monkeypatch.setattr(commands.time, "time", lambda: now)
    monkeypatch.setattr(commands.portfolio_analytics, "read_account_capitals", lambda session, environment=None: {
        environment: {"balance": "9871.23", "equity": "9729.53", "unrealized_pnl": "-11.13",
                      "currency": "USDT", "synced_at": now}})
    monkeypatch.setattr(commands, "paper_mark_times", lambda: [])
    monkeypatch.setattr(commands, "Session", lambda: FakeSession(objects={
        commands.BotState: SimpleNamespace(heartbeat=now - 20),
        commands.RiskHaltState: SimpleNamespace(halted=False)}))
    monkeypatch.setattr(commands, "demo_account_id", lambda: "demo")
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: [{
        "symbol": "BTC_USDT", "side": "long", "environment": "paper", "status": "open",
        "market": "futures", "entry": "42000.123456789", "stop": 41000, "target": 44000,
        "size": "0.011937150337906788", "size_unit": "coin", "floating_pnl": "-11.13456",
        "mark_updated_at": now - 20}])
    monkeypatch.setattr(commands.alerts, "worker_down", lambda: False)
    monkeypatch.setattr(commands.status_api, "runner_status", lambda: {
        "heartbeat": {"value": now - 20}, "worker_status": {"value": "online"}})
    for command in ("/balance", "/orders", "/status", "/help"):
        print(f"\n--- {command} ---\n" + "\n\n".join(commands.response(command)))
