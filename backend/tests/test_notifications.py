import io
import hashlib
import json
import threading
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest
from sqlalchemy import select

from backend.app.db import PaperNotification, PaperTrade, PaperWallet, Session
from backend.app.notifications import (
    deliver,
    notify_close,
    notify_open,
    notify_partial,
    notify_stop_update,
    queue,
)
from backend.app.paper import close_position


def test_notifications_queue_and_deliver(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock-chat")
    monkeypatch.setattr("backend.app.notifications.send_alert", lambda msg: sent.append(msg) or True)

    with Session.begin() as session:
        wallet = session.get(PaperWallet, 1)
        wallet.initial_balance = wallet.balance = 10000
        trade = PaperTrade(
            symbol="BTC_USDT", side="long", entry_time=1700000000,
            origin="auto", entry=80000, quantity=0.1, contracts=100, leverage=50,
            stop=79000, target=82000, entry_fee=2.0, exit_fee=0, funding_cost=0,
            monitoring={"exit_policy": "trail", "risk": 1000},
        )
        session.add(trade)
        session.flush()

        notify_open(session, trade, {
            "strategy": "rule_tree:137edf99aa",
            "generation": 1,
            "genome": {"exit_profile": "htf_breakout", "exit_policy": "trail"},
            "exit_policy": "trail",
        }, 10000, "Breakout H1 + nến xác nhận")

        notify_partial(session, trade, 81000, 0.05, 48.0, 0.05, 1700000900)

        close_position(session, wallet, trade, "take_profit", 1700001800, price=82000)

    deliver()

    assert len(sent) == 3
    assert "MỞ LỆNH" in sent[0]
    assert "Breakout HTF #137edf · G1" in sent[0]
    assert "CHỐT MỘT PHẦN" in sent[1]
    assert "ĐÓNG LỆNH" in sent[2]
    assert "Chạm TP" in sent[2]
    assert "<b>MỞ LỆNH LONG</b>" in sent[0]
    assert "<blockquote expandable>" in sent[0]
    assert "✅ <b>ĐÓNG LỆNH LONG · LÃI</b>" in sent[2]

    with Session() as session:
        pending = session.scalars(select(PaperNotification).where(PaperNotification.sent_at.is_(None))).all()
        assert len(pending) == 0
    deliver()
    assert len(sent) == 3

def test_rollback_never_sends_and_duplicates_only_queue_once():
    with pytest.raises(RuntimeError), Session.begin() as session:
        queue(session, "rollback", "Must not send")
        raise RuntimeError("Transaction failed")
    with Session() as session:
        assert session.get(PaperNotification, "rollback") is None
    with Session.begin() as session:
        queue(session, "unique", "Message")
        queue(session, "unique", "Duplicate")
    with Session() as session:
        assert [item.message for item in session.scalars(select(PaperNotification))] == ["Message"]

def test_failure_retries_after_backoff(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    attempts = []
    monkeypatch.setattr("backend.app.notifications.send_alert", lambda msg: attempts.append(msg) or False)
    with Session.begin() as session:
        queue(session, "retry", "Retry me")
    deliver(100)
    deliver(101)
    assert attempts == ["Retry me"]
    monkeypatch.setattr("backend.app.notifications.send_alert", lambda msg: attempts.append(msg) or True)
    deliver(110)
    deliver(111)
    assert attempts == ["Retry me", "Retry me"]
    with Session() as session:
        item = session.get(PaperNotification, "retry")
        assert item.attempts == 2
        assert item.sent_at == 110

def test_alert_html_and_legacy_payload(monkeypatch):
    from backend.app.alerts import send_alert
    payloads = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return b'{"ok":true}'

    def urlopen(request, **kwargs):
        payloads.append(json.loads(request.data))
        return Response()

    monkeypatch.setattr("backend.app.alerts.urlopen", urlopen)
    assert send_alert("✅ <b>TEST</b>")
    assert send_alert("Legacy text with < 10 and > 5")
    assert payloads[0]["parse_mode"] == "HTML"
    assert "parse_mode" not in payloads[1]


def test_timeout_is_not_retried(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-secret")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    calls = []
    def timeout(request, **kwargs):
        calls.append(1)
        raise TimeoutError("fake-secret")
    monkeypatch.setattr("backend.app.alerts.urlopen", timeout)
    with Session.begin() as session:
        queue(session, "timeout", "message")
    deliver(100)
    deliver(10000)
    with Session() as session:
        item = session.get(PaperNotification, "timeout")
        assert item.retry_at == -1 and item.sent_at is None and item.attempts == 1
    assert len(calls) == 1 and "fake-secret" not in caplog.text


def test_rate_limit_and_connection_retry(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    calls = []
    def failure(request, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise HTTPError(request.full_url, 429, "rate limit", {}, io.BytesIO(b'{"parameters":{"retry_after":75}}'))
        raise URLError(ConnectionRefusedError())
    monkeypatch.setattr("backend.app.alerts.urlopen", failure)
    with Session.begin() as session:
        queue(session, "rate", "message")
    deliver(100)
    deliver(174)
    assert len(calls) == 1
    deliver(175)
    with Session() as session:
        item = session.get(PaperNotification, "rate")
        assert item.retry_at == 195 and item.attempts == 2


@pytest.mark.parametrize("description,expected", [("Bad Request: can't parse entities", 2), ("Bad Request: chat not found", 1)])
def test_only_parse_error_falls_back(monkeypatch, description, expected):
    from backend.app.alerts import send_alert
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    payloads = []
    def rejection(request, **kwargs):
        payloads.append(json.loads(request.data))
        raise HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(json.dumps({"description": description}).encode()))
    monkeypatch.setattr("backend.app.alerts.urlopen", rejection)
    assert not send_alert("<b>test</b>")
    assert len(payloads) == expected
    if expected == 2:
        assert "parse_mode" not in payloads[1]


def test_two_workers_claim_once(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    entered, release = threading.Event(), threading.Event()
    calls = []
    def send(message):
        calls.append(message)
        entered.set()
        assert release.wait(5)
        return True
    monkeypatch.setattr("backend.app.notifications.send_alert", send)
    with Session.begin() as session:
        queue(session, "concurrent", "message")
    first = threading.Thread(target=deliver, args=(100,))
    first.start()
    try:
        assert entered.wait(5)
        deliver(100)
    finally:
        release.set()
        first.join(5)
    assert not first.is_alive() and calls == ["message"]


def test_long_keys_and_html_are_not_cut_mid_tag():
    with Session.begin() as session:
        queue(session, "x" * 100 + "a", "<b>" + "&amp;" * 4000 + "</b>")
        queue(session, "x" * 100 + "b", "other")
    with Session() as session:
        rows = session.scalars(select(PaperNotification)).all()
        assert len(rows) == 2 and len({row.id for row in rows}) == 2
        message = next(row.message for row in rows if row.message != "other")
        assert len(message) <= 4000 and message.startswith("<b>Notification</b>") and message.endswith("…")


def test_crashed_claim_is_visible_and_never_retried(monkeypatch, caplog):
    from backend.app.notifications import unresolved_notifications

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    calls = []
    def crash(message):
        calls.append(message)
        raise RuntimeError("simulated crash")
    monkeypatch.setattr("backend.app.notifications.send_alert", crash)
    with Session.begin() as session:
        queue(session, "crashed", "message")
    with pytest.raises(RuntimeError):
        deliver(2000)
    assert unresolved_notifications() == [{"id": "crashed", "attempts": 1, "status": "sending", "claimed_at": 2000}]
    deliver(3799)
    assert not caplog.records
    deliver(3800)
    deliver(10000)
    assert unresolved_notifications() == [{"id": "crashed", "attempts": 1, "status": "unknown", "claimed_at": None}]
    assert len(calls) == 1
    assert sum("crashed claim expired" in record.message for record in caplog.records) == 1


def test_runner_keys_remain_compatible_with_existing_rows():
    from backend.app.notifications import (
        notify_runner_close, notify_runner_leg_stop_update, notify_runner_open,
        notify_runner_partial, notify_runner_stop_update,
    )

    position_id = "12345678-1234-1234-1234-123456789abc"
    pos = {"id": position_id, "venue": "mexc", "account": "paper", "symbol": "BTC_USDT",
           "side": "long", "size": 1}
    stop = 123.123456789
    leg = {"id": "leg-1", "stop": stop, "old_stop": 120}
    identity = hashlib.sha256(f"{position_id}:leg-1:{round(stop, 6)}".encode()).hexdigest()
    keys = [f"runner:{position_id}:open", f"runner:{position_id}:tp1",
            f"runner:{position_id}:close", f"runner:{position_id}:sl:{round(stop, 6)}",
            f"runner:leg-sl:{identity}"]
    with Session.begin() as session:
        for key in keys:
            queue(session, key, "existing")
    with Session.begin() as session:
        notify_runner_open(session, pos, 120, 119, 130, 100)
        notify_runner_partial(session, pos, {}, now=100)
        notify_runner_close(session, pos, 1, "test", 100)
        notify_runner_stop_update(session, pos, 120, stop, 100)
        notify_runner_leg_stop_update(session, pos, leg, 100)
    with Session() as session:
        rows = session.scalars(select(PaperNotification)).all()
        assert {row.id for row in rows} == set(keys)
        assert all(row.message == "existing" for row in rows)


@pytest.mark.parametrize("net, label", [(12, "✅"), (-12, "❌"), (0, "➖")])
def test_close_color_uses_pnl_not_sl_reason(monkeypatch, net, label):
    sent = []
    monkeypatch.setattr("backend.app.notifications.queue", lambda session, key, msg: sent.append(msg))
    monkeypatch.setattr("backend.app.notifications.audit_of", lambda *args: None)
    trade = SimpleNamespace(
        id=1, symbol="ETH_USDT", side="long", origin="manual", entry_time=1700000000,
        exit_time=1700001800, entry=100, exit=101, quantity=1, net_pnl=net,
        exit_reason="stop_loss", exit_fee=1, funding_cost=0, monitoring={},
    )
    notify_close(None, trade)
    assert sent[0].startswith(label)
    assert "🛑 Chạm SL" in sent[0]


def test_open_escapes_strategy_and_reason(monkeypatch):
    sent = []
    monkeypatch.setattr("backend.app.notifications.queue", lambda session, key, msg: sent.append(msg))
    trade = SimpleNamespace(
        id=1, symbol="ETH_USDT", side="short", origin="auto", entry_time=1700000000,
        entry=100, stop=101, target=98, quantity=1, contracts=1, leverage=10, entry_fee=1,
    )
    notify_open(None, trade, {"strategy": "<script>", "genome": {"family": "A&B"}}, 1000, "H1 < H4 & <b>unsafe</b>")
    assert "A&amp;B" in sent[0]
    assert "H1 &lt; H4 &amp; &lt;b&gt;unsafe&lt;/b&gt;" in sent[0]

def test_strategy_line_uses_readable_profile():
    from backend.app.notifications import strategy_line
    rule = {"op": "all", "children": [{"feature": "trend"}, {"feature": "wick_sweep"}, {"feature": "engulfing"}]}
    audit = {"strategy": "rule_tree:3a1709ff", "generation": 1, "genome": {"family": "rule_tree", "rule": rule}}
    assert strategy_line(audit) == "Quét thanh khoản HTF #3a1709 · G1"
    audit["genome"] = {"family": "rule_tree", "rule": {"feature": "trend"}}
    assert strategy_line(audit) == "Cây tự sinh #3a1709 · G1"
    audit["genome"]["exit_profile"] = "htf_fib"
    assert strategy_line(audit) == "Fibonacci thoái lui HTF #3a1709 · G1"


def test_notify_stop_update_formats_and_queues(monkeypatch):
    sent = []
    monkeypatch.setattr("backend.app.notifications.queue", lambda s, k, msg: sent.append((k, msg)))
    monkeypatch.setattr("backend.app.notifications.audit_of", lambda s, t: {
        "strategy": "rule_tree:3a1709ff", "generation": 1,
        "genome": {"exit_profile": "htf_sweep", "family": "rule_tree"}
    })
    trade = SimpleNamespace(
        id=138, symbol="ETH_USDT", side="short", entry=2428.48, stop=2451.51, target=2394.0,
        quantity=3.45, entry_time=1700000000, origin="auto", monitoring={"risk": 23.03},
    )
    notify_stop_update(None, trade, 2451.51, 2420.0, 1700000900, ref_price=2415.0)
    assert len(sent) == 1
    key, msg = sent[0]
    assert "1-stop-1700000900" in key
    assert "🛡 <b>DỜI SL SHORT</b>" in msg
    assert "2,451.51" in msg and "2,420" in msg
    assert "✅ Khóa lãi" in msg
    assert "+29.26 USDT" in msg
    assert "Δ giá -31.51" in msg
    assert "-1.00R → +0.37R (nâng +1.37R)" in msg
    assert "Khoảng cách tới SL: <b>5</b>" in msg and "phía trên close nến" in msg

    sent.clear()
    notify_stop_update(None, trade, 2451.51, 2428.48, 1700000900)
    assert "⚖️ Hòa vốn" in sent[0][1]


def test_notify_target_update_only_and_both(monkeypatch):
    sent = []
    monkeypatch.setattr("backend.app.notifications.queue", lambda s, k, msg: sent.append(msg))
    monkeypatch.setattr("backend.app.notifications.audit_of", lambda s, t: None)
    trade = SimpleNamespace(id=1, symbol="ETH_USDT", side="long", entry=100, stop=95,
                            target=108, quantity=2, entry_time=1700000000, origin="auto",
                            monitoring={"risk": 5})
    notify_stop_update(None, trade, 95, 95, 1700000900, old_target=112)
    assert "DỜI TP LONG" in sent[0] and "112" in sent[0] and "108" in sent[0]
    assert "Khóa lãi" not in sent[0]
    sent.clear()
    notify_stop_update(None, trade, 95, 101, 1700000900, old_target=112)
    assert "DỜI SL/TP LONG" in sent[0] and "Khóa lãi" in sent[0]
    sent.clear()
    notify_stop_update(None, trade, 95, 101, 1700000900, old_target=108)
    assert "DỜI SL LONG" in sent[0] and "🎯 TP:" not in sent[0]
    sent.clear()
    notify_stop_update(None, trade, 95, 95, 1700000900, old_target=108)
    assert sent == []


def test_blocked_signal_alert_once_per_bar():
    from backend.app.notifications import notify_blocked
    setup = SimpleNamespace(side="long", entry=100.0, stop=95.0, target=110.0)
    with Session.begin() as session:
        for _ in range(2):
            notify_blocked(session, "SUI_USDT", 1700000000, setup, "margin", "Không đủ ký quỹ khả dụng: cần 5.00, còn 1.00 USDT")
            session.flush()
        rows = session.scalars(select(PaperNotification).where(PaperNotification.id.like("%SUI_USDT-blocked-margin"))).all()
        assert len(rows) == 1 and "THIẾU KÝ QUỸ" in rows[0].message and "SUI_USDT" in rows[0].message


def test_entry_policy_shown_in_strategy_line_and_open_message():
    from backend.app.notifications import entry_line, strategy_line
    audit = {"strategy": "rule_tree:3a1709ffff", "generation": 1, "entry_policy": "body38",
             "limit_level": 3.81032, "genome": {"exit_profile": "default"}}
    assert strategy_line(audit) == "Cây tự sinh #3a1709 · G1 · Chờ 38% thân nến"
    assert entry_line(audit) == "🎯 Vào: Chờ 38% thân nến @ <code>3.81032</code>"
    assert strategy_line({**audit, "entry_policy": "market"}) == "Cây tự sinh #3a1709 · G1"
    assert entry_line({"entry_policy": "market"}) == "🎯 Vào: Market"


def test_runner_notifications_for_futures_and_forex(monkeypatch):
    from backend.app.notifications import (
        notify_runner_close,
        notify_runner_open,
        notify_runner_partial,
        notify_runner_stop_update,
    )
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "28000110257")
    fx_pos = {
        "id": "17e84341-ebe7-4835-9b60-64024d493c01",
        "venue": "exness",
        "account": "30000149831",
        "symbol": "EURUSD",
        "strategy": "donchian_ts_momentum",
        "side": "short",
        "size": 9000.0,
        "risk": 50.0,
    }
    mexc_pos = {
        "id": "f104d4c7-33af-4246-883e-a7ee72618b3d",
        "venue": "mexc",
        "account": "mexc_paper",
        "symbol": "SUI_USDT",
        "strategy": "ema_pullback",
        "side": "long",
        "size": 100.0,
        "risk": 25.0,
    }
    with Session.begin() as session:
        notify_runner_open(session, fx_pos, 1.07942, 1.08454, None, 1796920222)
        notify_runner_partial(session, fx_pos, {"realized_net": 37.5, "exit_price": 1.07174}, 1.07878, 1796925000)
        notify_runner_stop_update(session, fx_pos, 1.08454, 1.07878, 1796925005)
        notify_runner_close(session, fx_pos, 75.0, "channel_exit", 1796930000)
        notify_runner_open(session, mexc_pos, 0.577, 0.54, 0.65, 1796951757)
        session.flush()
        rows = session.scalars(select(PaperNotification).where(PaperNotification.id.like("runner:%"))).all()
        assert len(rows) == 5
        msgs = {r.id: r.message for r in rows}
        assert "DEMO · EXNESS" in msgs["runner:17e84341-ebe7-4835-9b60-64024d493c01:open"]
        assert "0.09 lot" in msgs["runner:17e84341-ebe7-4835-9b60-64024d493c01:open"]
        assert "CHỐT TP1 (50%)" in msgs["runner:17e84341-ebe7-4835-9b60-64024d493c01:tp1"]
        assert "DỜI SL" in msgs["runner:17e84341-ebe7-4835-9b60-64024d493c01:sl:1.07878"]
        assert "+1.50R" in msgs["runner:17e84341-ebe7-4835-9b60-64024d493c01:close"]
        assert "PAPER · MEXC" in msgs["runner:f104d4c7-33af-4246-883e-a7ee72618b3d:open"]
