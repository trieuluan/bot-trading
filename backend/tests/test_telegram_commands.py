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
    assert "Equity: <b>chưa tính được" in text and "chưa tính được lãi/lỗ" in text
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
    assert "Exness Live" in text and "Equity: <b>101" in text and "MEXC paper" in text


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
                                                                        "leverage": 100, "used_margin": 0}}}),
        ])
    text = "\n".join(commands.balance())
    assert "Exness Demo</b>\nKhông đọc được" in text
    assert "Exness Live" in text and "Equity: <b>100.00 USD</b>" in text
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
    assert "X&lt;&amp;" in text and "TP5 4.00000" in text and "chưa rõ lãi/lỗ" in text
    blocks = commands.orders() * 40
    pages = list(commands.chunks(blocks))
    assert len(pages) > 1 and all(len(page) <= 4096 for page in pages)
    assert sum(page.count("X&lt;&amp;") for page in pages) == 40
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: rows[:2])
    monkeypatch.setattr(commands, "demo_account_id", lambda: "demo")
    monkeypatch.setattr(commands, "Session", lambda: FakeSession([SimpleNamespace(
        account="demo", snapshot={"verified_at": time.time()})]))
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
    assert "Worker:" in text and "Runner:" in text and "giây trước" in text
    assert "HALT: <b>ĐANG BẬT</b>" in text and "CẢNH BÁO HỆ THỐNG" in text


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
    assert "Không đọc được" in text and "<b>BTC</b>" in text and "chưa xác minh" in text


def test_many_targets_split_on_safe_boundaries(monkeypatch):
    from xml.etree import ElementTree
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: [{
        "environment": "paper", "status": "open", "symbol": "A<&", "runner_position_id": "pos"}])
    monkeypatch.setattr(commands, "take_profits", lambda plan: [{"price": number} for number in range(900)])
    monkeypatch.setattr(commands, "Session", lambda: FakeSession([SimpleNamespace(id="pos", account="demo", execution_plan={}, snapshot={})]))
    pages = list(commands.chunks(commands.orders()))
    assert len(pages) > 1 and all(len(page.encode()) <= 4096 for page in pages)
    assert "TP900 899.00" in "\n".join(pages)
    assert all(page.count("<b>") == page.count("</b>") for page in pages)
    assert all(ElementTree.fromstring("<root>" + page + "</root>") is not None for page in pages)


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
    assert commands.age_text(commands.age_seconds(2_000_000 - 14 * 86400)) == "14 ngày"
    assert commands.age_text(commands.age_seconds(2_000_000 - 22 * 60)) == "22 phút"
    assert commands.age_text(commands.age_seconds(2_000_000 - 20)) == "20 giây"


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
    assert "EURUSD" in text and "<b>BTC</b>" in text
    assert "<b>Exness Demo · 1 lệnh</b>" in text and "<b>EURUSD</b> · Mua" in text
    assert "<b>MEXC paper · 1 lệnh</b>" in text and "<b>BTC</b> · Bán" in text
    assert "TP không đặt" in text and "TP 90" in text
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
    assert "<b>Exness Demo</b>\n⚠️ số cũ" in "\n".join(commands.orders())
    with Session.begin() as session:
        state = session.get(ExnessExecutionState, "demo")
        state.snapshot = {"broker": {"positions": [], "orders": []}}
    assert "chưa rõ giờ cập nhật" in "\n".join(commands.orders())


def test_order_tp_and_stale_live(monkeypatch):
    now = int(time.time())
    row = {"environment": "live", "status": "closing", "symbol": "X", "side": "short",
           "target": None, "snapshot_at": now - 14 * 86400, "runner_position_id": "runner"}
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: [row])
    monkeypatch.setattr(commands, "Session", lambda: FakeSession([SimpleNamespace(
        id="runner", account="live", execution_plan={}, snapshot={})]))
    monkeypatch.setattr(commands, "take_profits", lambda plan: [])
    text = "\n".join(commands.orders())
    assert "TP không đặt" in text and "chưa xác minh còn mở" in text
    assert "cũ 14 ngày" in text and "<b>Exness Live · 1 lệnh</b>" in text and "· Bán ·" in text
    row["snapshot_at"] = now
    row["target"] = "1.234567899"
    text = "\n".join(commands.orders())
    assert "TP 1.23457" in text and "đang đóng" in text
    row["target"] = None
    monkeypatch.setattr(commands, "take_profits", lambda plan: (_ for _ in ()).throw(ValueError()))
    assert "TP chưa rõ" in "\n".join(commands.orders())
    row.pop("runner_position_id")
    assert "TP chưa rõ" in "\n".join(commands.orders())


def test_balance_warning_and_numeric_values(monkeypatch):
    now = int(time.time())
    def read(session, environment=None):
        return {environment: {"balance": "9871.23", "equity": "9729.530884832211",
                              "unrealized_pnl": "-11.134566999999151", "currency": "USD",
                              "synced_at": now - 14 * 86400}}
    monkeypatch.setattr(commands.portfolio_analytics, "read_account_capitals", read)
    text = "\n".join(commands.balance())
    assert "<b>Exness Demo</b>\n⚠️ Số liệu cũ 14 ngày" in text
    assert "Số dư: 9,871.23" in text and "Equity: <b>9,729.53 USD</b>" in text
    assert "Đang mở: <b>-11.13</b>" in text and "cũ 14 ngày" in text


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


def test_format_helpers(monkeypatch):
    now = 1_700_000_000
    monkeypatch.setattr(commands.time, "time", lambda: now)
    assert commands.reply_time() == "05:13"
    assert commands.age_seconds(now - 90) == 90
    assert commands.age_seconds(str((now - 90) * 1000)) == 90
    assert commands.age_seconds(commands.datetime.fromtimestamp(now - 90, commands.timezone.utc)) == 90
    assert commands.age_seconds("2023-11-14T22:11:50Z") == 90
    for invalid in (None, True, "nan", "inf", "bad", 10**100):
        assert commands.age_seconds(invalid) is None
    for amount in (-0.004, 0, 0.004):
        assert commands.number(amount, "pnl") == "0.00"
        assert commands.pnl_icon(amount) == "⚪"
    assert commands.pnl_icon(None) == "⚪"
    assert commands.pnl_icon(0.01) == "🟢"
    assert commands.pnl_icon(-0.01) == "🔴"


def test_balance_real_exness_snapshots(monkeypatch):
    from backend.app.db import ExnessExecutionState, Session

    now = int(time.time())
    for mode in ("DEMO", "LIVE"):
        monkeypatch.setenv(f"EXNESS_{mode}_ACCOUNT_ID", mode.lower())
    with Session.begin() as session:
        for account, mode in (("demo", "demo"), ("live", "real")):
            session.add(ExnessExecutionState(account=account, enabled=True, started_at=now,
                snapshot={"account_mode": mode, "verified_at": now, "broker": {"account_state": {
                    "balance": 100, "equity": 101, "leverage": 100, "used_margin": 0}}}))
    text = "\n".join(commands.balance())
    assert "<b>Exness Demo</b>" in text and "<b>Exness Live</b>" in text
    assert text.count("Equity: <b>101.00 USD</b>") == 2


@pytest.mark.parametrize("age", [0, 91])
def test_mirror_live_snapshot_in_balance_and_orders(monkeypatch, age):
    from backend.app.db import ExnessExecutionState, Session
    from bot import exness_mirror as mirror

    now = 1_700_000_000
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "live")
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo")
    monkeypatch.setattr(commands.time, "time", lambda: now - age)
    api = SimpleNamespace(account_id="live", get=lambda path: {
        "account_state": {"balance": 100, "equity": 101},
        "positions": [{"position_id": "123", "instrument": "EURUSD", "direction": "buy",
                       "volume": "0.1", "open_price": "1.05",
                       "create_time": "2023-11-14T00:00:00Z"}], "orders": []})
    assert mirror.sync_snapshot(api, "real")
    with Session() as session:
        snapshot = session.get(ExnessExecutionState, "live").snapshot
        assert snapshot["account_mode"] == "real" and "heartbeat" not in snapshot
        assert snapshot["verified_at"] == now - age
    monkeypatch.setattr(commands.time, "time", lambda: now)
    commands.unified_orders.orders()
    balance = "\n".join(commands.balance())
    orders = "\n".join(commands.orders())
    assert "Exness Live" in balance and "101.00" in balance
    assert "Exness Live" in orders and "EURUSD" in orders
    assert ("Số liệu cũ" in balance) == bool(age)
    assert ("chưa xác minh còn mở" in orders) == bool(age)


@pytest.fixture
def restore_near_wallet():
    from backend.app.db import PaperWallet, Session

    with Session() as session:
        wallet = session.get(PaperWallet, 8)
        original_quote = wallet.quote if wallet else None
        existed = wallet is not None
    yield
    with Session.begin() as session:
        wallet = session.get(PaperWallet, 8)
        if wallet and existed:
            wallet.quote = original_quote
        elif wallet:
            session.delete(wallet)


def test_balance_paper_costs_and_mark_warnings(monkeypatch, restore_near_wallet):
    from backend.app.db import PaperTrade, PaperWallet, Session

    now = int(time.time())
    monkeypatch.setattr(commands.portfolio_analytics, "read_account_capitals", lambda session, environment=None: {
        environment: {"balance": 100, "equity": 105, "unrealized_pnl": 5,
                      "currency": "USDT", "synced_at": None if environment == "futures_paper" else now}})
    with Session.begin() as session:
        wallet = session.get(PaperWallet, 8)
        if wallet is None:
            wallet = PaperWallet(id=8, funding_cursor=0)
            session.add(wallet)
        wallet.quote = {"time": now - 300, "fairPrice": 2}
        session.add_all([
            PaperTrade(id=101, symbol="NEAR_USDT", side="long", entry_time=now, entry=1,
                       quantity=1, contracts=1, stop=0.9, entry_fee=2, funding_cost=-0.37),
            PaperTrade(id=102, symbol="BTC_USDT", side="long", entry_time=now, entry=1,
                       quantity=1, contracts=1, stop=0.9, entry_fee=10, funding_cost=0, exit_time=now),
        ])
    text = "\n".join(commands.balance())
    assert "<b>MEXC paper</b>\n⚠️ Chưa rõ giờ cập nhật" in text
    assert "Đang mở: <b>+5.00</b> <i>(theo giá)</i>" in text
    assert "Phí 1.63 đã trừ vào số dư" in text
    assert "⚠️ Giá NEAR cũ 5 phút" in text
    with Session.begin() as session:
        session.get(PaperTrade, 101).funding_cost = -2.5
        session.get(PaperWallet, 8).quote = {}
    text = "\n".join(commands.balance())
    assert "Funding nhận ròng 0.50 đã cộng vào số dư" in text
    assert "⚠️ Giá NEAR chưa rõ giờ" in text
    with Session.begin() as session:
        session.get(PaperTrade, 101).exit_time = now
    text = "\n".join(commands.balance())
    assert "Phí các lệnh" not in text and "Funding nhận" not in text and "⚠️ Giá" not in text


def test_paper_cost_read_failure(monkeypatch):
    def broken():
        raise ValueError("offline")
    monkeypatch.setattr(commands, "Session", broken)
    assert commands.paper_open_costs() == "Phí các lệnh đang mở: không đọc được"


@pytest.mark.parametrize("problem", ["worker", "runner", "halt", "worker_error", "runner_error", "halt_error", "missing"])
def test_status_failure_modes(monkeypatch, problem):
    now = 1_700_000_000
    monkeypatch.setattr(commands.time, "time", lambda: now)
    objects = {commands.BotState: SimpleNamespace(heartbeat=now - (300 if problem == "worker" else 2)),
               commands.RiskHaltState: SimpleNamespace(halted=problem == "halt")}
    if problem == "missing":
        objects[commands.BotState].heartbeat = None
    class StatusSession(FakeSession):
        def get(self, model, key):
            if (problem == "worker_error" and model == commands.BotState or
                    problem == "halt_error" and model == commands.RiskHaltState):
                raise ValueError("offline")
            return super().get(model, key)
    monkeypatch.setattr(commands, "Session", lambda: StatusSession(objects=objects))
    monkeypatch.setattr(commands.alerts, "worker_down", lambda: problem == "worker")
    def runner():
        if problem == "runner_error":
            raise ValueError("offline")
        return {"heartbeat": {"value": now - (300 if problem == "runner" else 15)},
                "worker_status": {"value": "stale" if problem == "runner" else "online"}}
    monkeypatch.setattr(commands.status_api, "runner_status", runner)
    text = commands.status()[0]
    assert "⚠️ CẢNH BÁO HỆ THỐNG" in text
    component = "Worker" if problem in ("worker", "worker_error", "missing") else "Runner" if problem.startswith("runner") else "HALT"
    assert f"{component}: <b>" in text
    if problem.endswith("error"):
        assert f"{component}: <b>Không đọc được</b>" in text


def test_status_healthy(monkeypatch):
    now = 1_700_000_000
    monkeypatch.setattr(commands.time, "time", lambda: now)
    monkeypatch.setattr(commands, "Session", lambda: FakeSession(objects={
        commands.BotState: SimpleNamespace(heartbeat=now - 2),
        commands.RiskHaltState: SimpleNamespace(halted=False)}))
    monkeypatch.setattr(commands.alerts, "worker_down", lambda: False)
    monkeypatch.setattr(commands.status_api, "runner_status", lambda: {
        "heartbeat": {"value": now - 15}, "worker_status": {"value": "online"}})
    assert commands.status() == ["<b>✅ HỆ THỐNG ỔN ĐỊNH · 05:13</b>\n\n<blockquote>HALT: <b>Tắt</b>\nRunner: 15 giây trước\nWorker: 2 giây trước</blockquote>"]


def test_render_block_one_examples(monkeypatch, restore_near_wallet):
    from backend.app.db import ExnessExecutionState, PaperTrade, PaperWallet, Session

    now = 1_700_000_000
    monkeypatch.setattr(commands.time, "time", lambda: now)
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "live")
    with Session.begin() as session:
        for account, mode, balance, equity in (("demo", "demo", 12817.60, 12920.37),
                                               ("live", "real", 251.06, 251.06)):
            session.add(ExnessExecutionState(account=account, enabled=True, started_at=now,
                snapshot={"account_mode": mode, "verified_at": now, "broker": {"account_state": {
                    "balance": balance, "equity": equity, "leverage": 100, "used_margin": 0}}}))
        wallet = session.get(PaperWallet, 8)
        if wallet is None:
            wallet = PaperWallet(id=8, funding_cursor=0)
            session.add(wallet)
        wallet.quote = {"time": now, "fairPrice": 2}
        session.add(PaperTrade(id=103, symbol="NEAR_USDT", side="long", entry_time=now,
            entry=2, quantity=187, contracts=187, stop=1, entry_fee=2, funding_cost=-0.37))
    read = commands.portfolio_analytics.read_account_capitals
    def accounts(session, environment=None):
        if environment == "futures_paper":
            return {environment: {"balance": 5318.85, "equity": 5349.04, "unrealized_pnl": 30.19,
                                  "currency": "USDT", "synced_at": now}}
        return read(session, environment=environment)
    monkeypatch.setattr(commands.portfolio_analytics, "read_account_capitals", accounts)
    monkeypatch.setattr(commands.alerts, "worker_down", lambda: False)
    monkeypatch.setattr(commands.status_api, "runner_status", lambda: {
        "heartbeat": {"value": now - 15}, "worker_status": {"value": "online"}})
    with Session.begin() as session:
        session.get(commands.BotState, 1).heartbeat = commands.datetime.fromtimestamp(now - 2, commands.timezone.utc)
        halt = session.get(commands.RiskHaltState, 1)
        if halt is None:
            session.add(commands.RiskHaltState(id=1, halted=False))
        else:
            halt.halted = False
    print("\n--- /balance bình thường ---\n" + "\n\n".join(commands.balance()))
    print("\n--- /status tốt ---\n" + commands.status()[0])
    with Session.begin() as session:
        live = session.get(ExnessExecutionState, "live")
        live.snapshot = {**live.snapshot, "verified_at": now - 14 * 86400}
        session.get(PaperWallet, 8).quote = {"time": now - 300, "fairPrice": 2}
    monkeypatch.setattr(commands.status_api, "runner_status", lambda: {
        "heartbeat": {"value": now - 300}, "worker_status": {"value": "stale"}})
    print("\n--- /balance dữ liệu cũ ---\n" + "\n\n".join(commands.balance()))
    print("\n--- /status xấu ---\n" + commands.status()[0])


def install_order_data(monkeypatch, rows, now, demo_age=0, plans=None):
    monkeypatch.setattr(commands.time, "time", lambda: now)
    monkeypatch.setattr(commands, "demo_account_id", lambda: "demo")
    monkeypatch.setattr(commands, "live_account_id", lambda: "live")
    state = SimpleNamespace(id="runner", account="demo", execution_plan=plans or {},
                            snapshot={"verified_at": now - demo_age})
    monkeypatch.setattr(commands, "Session", lambda: FakeSession([state]))
    monkeypatch.setattr(commands.unified_orders, "orders", lambda: rows)


def order_rows(now):
    return [
        {"source": "forex_demo_runner", "environment": "demo", "status": "open",
         "symbol": "EURUSD", "side": "long", "entry": 1.05, "stop": 1.04,
         "target": None, "size": 10000, "size_unit": "units", "floating_pnl": 1.005,
         "snapshot_at": now, "current_price": 1.06, "mark_updated_at": now - 61,
         "commission": None, "swap": None, "runner_position_id": "runner"},
        {"source": "futures_paper", "environment": "paper", "status": "closing",
         "symbol": "NEAR_USDT", "side": "short", "entry": 2.2056, "stop": 2.3501,
         "target": None, "size": 187.6, "size_unit": "coin", "floating_pnl": -11.92,
         "mark_updated_at": now - 10},
        {"source": "futures_paper", "environment": "paper", "status": "open",
         "symbol": "BNB_USDT", "side": "long", "entry": 458.69, "stop": 444.69,
         "target": None, "size": 1.58, "size_unit": "coin", "floating_pnl": 15.45,
         "mark_updated_at": now - 20},
    ]


def test_orders_group_totals_and_missing(monkeypatch):
    now = 1_700_000_001
    rows = order_rows(now)
    install_order_data(monkeypatch, rows, now)
    text = "\n\n".join(commands.orders())
    assert "LỆNH ĐANG MỞ: 3" in text
    assert "<b>Exness Demo · 1 lệnh</b>\n🟢 <b>+1.00 USD</b> <i>chưa gồm đủ phí</i>" in text
    assert "<b>MEXC paper · 2 lệnh</b>\n🟢 <b>+3.53 USDT</b> <i>sau phí</i>" in text
    assert "🔴 <b>NEAR</b> · Bán · <b>-11.92</b> · đang đóng" in text
    assert "188 coin" in text and "10000 đơn vị" in text
    rows[2]["floating_pnl"] = None
    text = "\n".join(commands.orders())
    assert "<b>MEXC paper · 2 lệnh</b>\n⚪ <b>chưa đủ dữ liệu</b>" in text
    assert "chưa đủ dữ liệu</b> <i>" not in text
    assert "⚪ <b>BNB</b> · Mua · <b>chưa rõ lãi/lỗ</b>" in text
    rows[0]["commission"] = 0
    rows[0]["swap"] = 0
    assert "USD</b> <i>sau phí</i>" in "\n".join(commands.orders())
    rows[1]["floating_pnl"], rows[2]["floating_pnl"] = 0.004, 0.004
    assert "<b>+0.01 USDT</b>" in "\n".join(commands.orders())
    rows[1]["floating_pnl"], rows[2]["floating_pnl"] = 2.675, 0
    assert "<b>+2.68 USDT</b>" in "\n".join(commands.orders())
    rows[1]["floating_pnl"], rows[2]["floating_pnl"] = 0.0025, 0.0025
    assert "⚪ <b>0.00 USDT</b>" in "\n".join(commands.orders())


@pytest.mark.parametrize("opening_age,expected_age,warning", [(29, 14, False), (46, 31, True)])
def test_forex_candle_close_age(monkeypatch, opening_age, expected_age, warning):
    now = (1_700_000_000 // 900) * 900 + (opening_age * 60 % 900)
    rows = order_rows(now)[:1]
    rows[0]["snapshot_at"] = now
    rows[0]["mark_updated_at"] = now - opening_age * 60
    rows[0]["mark_source"] = "candle_15m"
    install_order_data(monkeypatch, rows, now)
    text = "\n".join(commands.orders())
    assert (f"⚠️ Giá cũ {expected_age} phút" in text) == warning
    assert ("Giá tính đến" in text) != warning


def test_orders_old_demo_and_fallback(monkeypatch):
    now = 1_700_000_001
    rows = order_rows(now)
    rows[0]["snapshot_at"] = now - 300
    install_order_data(monkeypatch, rows, now, demo_age=300)
    text = "\n".join(commands.orders())
    assert "LỆNH ĐANG MỞ: 2" in text and "Chưa xác minh: 1 lệnh" in text
    assert "<b>Exness Demo · 1 lệnh</b>\n⚠️ số cũ 5 phút\n⚠️ 1 lệnh chưa xác minh còn mở" in text
    assert "⚪ <b>EURUSD</b> · Mua · <b>chưa rõ lãi/lỗ</b>" in text
    rows.clear()
    text = "\n".join(commands.orders())
    assert "<b>Exness Demo</b>\n⚠️ số cũ 5 phút" in text and "Không có lệnh đang mở" not in text


def test_order_mark_missing_stale_and_previous_day(monkeypatch):
    zone = commands.timezone(commands.timedelta(hours=7))
    now = commands.datetime(2025, 1, 2, 0, 10, tzinfo=zone).timestamp()
    rows = order_rows(now)
    rows[0]["mark_updated_at"] = now - 11 * 60 + 1
    rows[1]["mark_updated_at"] = now - 300
    rows[2]["mark_updated_at"] = None
    install_order_data(monkeypatch, rows, now)
    text = "\n".join(commands.orders())
    assert "Giá tính đến 23:59 01/01" in text
    assert "⚠️ Giá cũ 5 phút" in text and "⚠️ Giá chưa rõ giờ" in text
    rows[0]["mark_updated_at"] = None
    assert "⚠️ Giá chưa rõ giờ" in commands.orders()[2]


def test_order_number_precision_and_tp(monkeypatch):
    assert commands.order_prices([1.234561, 1.234562], "EURUSD", True) == ["1.234561", "1.234562"]
    assert commands.order_prices([150.1, 149.2], "USDJPY", True) == ["150.100", "149.200"]
    assert commands.order_prices([2000, 1999], "XAUUSD", True) == ["2000.000", "1999.000"]
    assert commands.order_prices([0.000012346, 0.000011111], "X", False) == ["0.00001235", "0.00001111"]
    assert commands.order_prices([99.99999, 100], "X", False) == ["99.99999", "100.000"]
    assert commands.order_size(0.00123456, "coin") == "0.001235"
    now = 1_700_000_001
    rows = order_rows(now)[:1]
    plans = {"take_profits": [{"price": 1.06}, {"price": 1.07}, {"price": 1.08}]}
    install_order_data(monkeypatch, rows, now, plans=plans)
    assert "TP1 1.06000 · TP2 1.07000\nTP3 1.08000" in "\n".join(commands.orders())


def test_many_orders_pages_and_bad_row(monkeypatch):
    from xml.etree import ElementTree
    now = 1_700_000_001
    rows = [{**order_rows(now)[1], "symbol": f"TOKEN{index}_USDT"} for index in range(60)]
    rows.insert(20, {"environment": "paper", "status": "open", "symbol": "BAD", "targets": 123})
    install_order_data(monkeypatch, rows, now)
    pages = list(commands.chunks(commands.orders()))
    assert len(pages) > 1 and all(len(page.encode()) <= 4096 for page in pages)
    assert all(page.count("<b>") == page.count("</b>") for page in pages)
    assert all(ElementTree.fromstring("<root>" + page + "</root>") is not None for page in pages)
    assert all(f"TOKEN{index}" in "\n".join(pages) for index in range(60))
    assert "Không đọc được dữ liệu một lệnh" in "\n".join(pages)


def test_runner_online_100_seconds(monkeypatch):
    now = 1_700_000_001
    monkeypatch.setattr(commands.time, "time", lambda: now)
    monkeypatch.setattr(commands, "Session", lambda: FakeSession(objects={
        commands.BotState: SimpleNamespace(heartbeat=now - 100),
        commands.RiskHaltState: SimpleNamespace(halted=False)}))
    monkeypatch.setattr(commands.alerts, "worker_down", lambda: False)
    monkeypatch.setattr(commands.status_api, "runner_status", lambda: {
        "heartbeat": {"value": now - 100}, "worker_status": {"value": "online"}})
    assert "✅ HỆ THỐNG ỔN ĐỊNH" in commands.status()[0]


def test_render_order_examples(monkeypatch):
    now = 1_700_000_001
    rows = order_rows(now)
    install_order_data(monkeypatch, rows, now)
    print("\n--- /orders bình thường ---\n" + "\n\n".join(commands.orders()))
    install_order_data(monkeypatch, rows, now, plans={"take_profits": [
        {"price": 1.06}, {"price": 1.07}, {"price": 1.08}]})
    print("\n--- /orders 3 TP ---\n" + "\n\n".join(commands.orders()))
    rows[0]["snapshot_at"] = now - 300
    print("\n--- /orders Demo cũ ---\n" + "\n\n".join(commands.orders()))


def test_aligned_real_tick_keeps_actual_timestamp(monkeypatch):
    from backend.app.exness_quotes import quotes

    tick = 1_700_000_000 // 900 * 900
    now = tick + 31 * 60
    monkeypatch.setattr(commands.time, "time", lambda: now)
    monkeypatch.setattr(quotes, "active_account", "demo")
    monkeypatch.setattr(quotes, "_active_mode", "demo")
    monkeypatch.setattr(quotes, "snapshot", lambda symbol: {
        "quote": {"bid": 1.05, "ask": 1.06, "time": tick}})
    marks = commands.unified_orders._latest_open_marks(FakeSession(), set(), {"EURUSD"}, account="demo")
    row = {"mark_updated_at": marks[("forex", "EURUSD")][2], "current_price": 1.05}
    assert commands.mark_time(row, True) == tick
    assert commands.age_seconds(commands.mark_time(row, True)) == 31 * 60
    row["mark_source"] = "candle_15m"
    assert commands.mark_time(row, True) == tick + 900
    monkeypatch.setattr(commands.time, "time", lambda: tick + 899)
    assert commands.mark_time(row, True) == tick

@pytest.mark.parametrize("source,age,warning", [
    ("tick", 31, True), ("candle_15m", 31, False), ("candle_15m", 46, True),
    (None, 31, False),
])
def test_real_unified_forex_mark_sources_and_render(monkeypatch, source, age, warning):
    from backend.app.db import ExnessExecutionState, RunnerPosition, Session, WorkspaceCandle
    from backend.app.exness_quotes import quotes

    mark = 1_700_000_000 // 900 * 900
    now = mark + age * 60
    monkeypatch.setattr(commands.time, "time", lambda: now)
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "demo")
    monkeypatch.setattr(quotes, "active_account", "demo")
    monkeypatch.setattr(quotes, "_active_mode", "demo")
    monkeypatch.setattr(quotes, "snapshot", lambda symbol: {"quote": {
        "bid": 1.06, "ask": 1.07, "time": mark}} if source == "tick" else {})
    position = {"position_id": "123", "side": "long", "open_price": 1.05,
                "volume": 0.1, "status": "open", "open_time": mark}
    monkeypatch.setattr(commands.unified_orders, "execution_account_rows",
                        lambda account, symbol: (None, None, None, [position] if symbol == "EURUSD" else []))
    snapshot = {"verified_at": now, "broker": {"positions": [
        {"position_id": "123", "instrument": "EURUSD", "commission": 0, "swap": 0}], "orders": []}}
    with Session.begin() as session:
        session.add(ExnessExecutionState(account="demo", enabled=True, started_at=now, snapshot=snapshot))
        session.add(RunnerPosition(id="fallback", venue="exness", account="demo", symbol="GBPUSD",
                                   strategy="test", side="long", status="open", size=100, entry=1.05,
                                   stop=1, risk=1, notional=105, order_id="fallback-order",
                                   broker_order_id="456", opened_at=mark, execution_plan={}))
        if source == "candle_15m":
            for symbol in ("EURUSD", "GBPUSD"):
                for price_type in ("bid", "ask"):
                    session.add(WorkspaceCandle(workspace_id="exness_forex", symbol=symbol, timeframe="15m",
                                                price_type=price_type, time=mark, open=1.06, high=1.06,
                                                low=1.06, close=1.06))
    rows = [row for row in commands.unified_orders.orders() if row.get("source") in
            ("forex_broker", "forex_demo_runner")]
    assert {row["source"] for row in rows} == {"forex_broker", "forex_demo_runner"}
    assert all(row["mark_source"] == source for row in rows)
    assert all(row["mark_updated_at"] == (mark if source else None) for row in rows)
    text = "\n\n".join(commands.orders())
    assert ("⚠️ Giá cũ" in text) == warning
    if source == "candle_15m" and not warning:
        expected = commands.datetime.fromtimestamp(mark + 900, commands.timezone(commands.timedelta(hours=7)))
        assert "Giá tính đến " + expected.strftime("%H:%M") in text
    print(f"\n--- {source} tuổi {age} phút ---\n{text}")


def test_chunks_preserve_long_nested_html_and_entities():
    from xml.etree import ElementTree

    block = "<blockquote><b>" + "á&lt;&amp;" * 1500 + "</b>\n<i>" + "⚠️ TP " * 1200 + "</i></blockquote>"
    pages = list(commands.chunks([block]))
    assert len(pages) > 1 and all(len(page.encode()) <= 4096 for page in pages)
    original = "".join(ElementTree.fromstring("<root>" + block + "</root>").itertext())
    actual = "".join("".join(ElementTree.fromstring("<root>" + page + "</root>").itertext()) for page in pages)
    assert actual == original


def test_render_missing_data(monkeypatch):
    now = 1_700_000_001
    rows = order_rows(now)
    rows[0]["snapshot_at"] = now - 300
    rows[1]["floating_pnl"] = None
    rows[1]["mark_updated_at"] = None
    install_order_data(monkeypatch, rows, now, demo_age=300)
    text = "\n\n".join(commands.orders())
    assert "chưa đủ dữ liệu" in text and "chưa rõ lãi/lỗ" in text
    assert "chưa xác minh còn mở" in text and "Giá chưa rõ giờ" in text
    print("\n--- /orders thiếu dữ liệu ---\n" + text)
