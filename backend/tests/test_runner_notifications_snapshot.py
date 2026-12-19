import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from backend.app import notifications


def runner_messages(venue):
    messages = {}
    original_queue, original_env = notifications.queue, notifications._runner_env_tag
    notifications.queue = lambda session, key, message: messages.update({key: message})
    notifications._runner_env_tag = lambda venue, account: {"mexc": "PAPER · MEXC", "exness": "DEMO · EXNESS"}[venue]
    pos = {"id": "internal", "broker_order_id": "123" if venue == "mexc" else "456", "venue": venue,
           "account": "demo", "symbol": "BTC_USDT" if venue == "mexc" else "XAUUSD", "side": "long",
           "size": 100.0, "entry": 100.0, "stop": 90.0, "risk": 1000.0, "strategy": "<strategy>&",
           "opened_at": 100, "execution_plan": {"initial_stop": 90.0, "risk_dist": 10.0,
           "be_activate_r": 1.0, "trail_activate_r": 1.5, "entry_mode": "staged", "fill_reason": "<fill>&"}}
    try:
        snapshots = {}

        def capture(name, call):
            messages.clear()
            call()
            assert len(messages) == 1
            snapshots[name] = next(iter(messages.items()))

        capture("open_tp", lambda: notifications.notify_runner_open(None, {**pos, "open_fee": 2}, 100, 90, 120, 3700))
        capture("open_pending_no_tp", lambda: notifications.notify_runner_open(None, {**pos, "broker_order_id": "pending:42"}, 100, 90, None, 3700))
        capture("open_missing_id", lambda: notifications.notify_runner_open(None, {**pos, "broker_order_id": None}, 100, 90, 120, 3700))
        capture("sl_be", lambda: notifications.notify_runner_stop_update(None, pos, 90, 100.5, 3700))
        trail = {**pos, "execution_plan": {**pos["execution_plan"], "trail_activated": True}}
        capture("sl_trail", lambda: notifications.notify_runner_stop_update(None, trail, 100.5, 105, 3700))
        tp1_be = {**trail, "execution_plan": {**trail["execution_plan"], "tp1_done": True}}
        capture("sl_tp1_be", lambda: notifications.notify_runner_stop_update(None, tp1_be, 90, 101, 3700))
        capture("sl_leg", lambda: notifications.notify_runner_leg_stop_update(None, trail, {"id": "leg<1>", "old_stop": 100.5, "stop": 105}, 3700))
        capture("tp1", lambda: notifications.notify_runner_partial(None, pos, {"closed_size": 50, "remaining_size": 50, "exit_price": 110, "realized_net": 50}, 101.0, 3700))
        costs = {"close_fee": 2, "funding": 1} if venue == "mexc" else {"close_fee": -2, "swap": -0.5}
        capture("close_profit", lambda: notifications.notify_runner_close(None, {**pos, "exit_price": 110, **costs}, 50, "channel_exit", 3700))
        capture("close_loss_original_sl", lambda: notifications.notify_runner_close(None, {**pos, "exit_price": 90}, -1000, "stop_loss", 3700))
        capture("close_be", lambda: notifications.notify_runner_close(None, {**pos, "stop": 100.5}, 5, "broker_stop_match", 3700))
        capture("close_trail", lambda: notifications.notify_runner_close(None, {**trail, "stop": 105}, 25, "broker_stop_match", 3700))
        incomplete = {**pos, "execution_plan": {**pos["execution_plan"], "inferred_close_reason": "channel_exit", "net_pnl_incomplete": True}}
        capture("close_incomplete", lambda: notifications.notify_runner_close(None, incomplete, -5, "broker_exit", 3700))
        no_risk = {**pos, "risk": None, "execution_plan": {"risk_dist": None}}
        capture("sl_missing_risk", lambda: notifications.notify_runner_stop_update(None, no_risk, 90, 100.5, 3700))
        capture("close_missing_risk", lambda: notifications.notify_runner_close(None, no_risk, -5, "broker_exit", 3700))
        return snapshots
    finally:
        notifications.queue, notifications._runner_env_tag = original_queue, original_env


@pytest.mark.parametrize("venue", ["mexc", "exness"])
def test_runner_notification_snapshots(venue):
    actual = runner_messages(venue)
    expected = json.loads(Path(__file__).with_name("runner_notification_snapshots.json").read_text())
    assert {name: list(value) for name, value in actual.items()} == expected[venue]
    leg_hash = hashlib.sha256(b"internal:leg<1>:105.0").hexdigest()
    assert {name: key for name, (key, _) in actual.items()} == {
        "open_tp": "runner:internal:open", "open_pending_no_tp": "runner:internal:open", "open_missing_id": "runner:internal:open",
        "sl_be": "runner:internal:sl:100.5", "sl_trail": "runner:internal:sl:105.0",
        "sl_tp1_be": "runner:internal:sl:101.0",
        "sl_leg": f"runner:leg-sl:{leg_hash}", "tp1": "runner:internal:tp1",
        **{name: "runner:internal:close" for name in ("close_profit", "close_loss_original_sl", "close_be", "close_trail", "close_incomplete", "close_missing_risk")},
        "sl_missing_risk": "runner:internal:sl:100.5",
    }
    for _, message in actual.values():
        assert len(message) < 4000
        ET.fromstring(f"<root>{message}</root>")
    assert "R" not in actual["sl_missing_risk"][1].split("🛑 SL", 1)[1]
    assert "R)" not in actual["close_missing_risk"][1]


def test_runner_long_dynamic_text_is_escaped_and_bounded(monkeypatch):
    messages = []
    monkeypatch.setattr(notifications, "queue", lambda session, key, message: messages.append(message))
    monkeypatch.setattr(notifications, "_runner_env_tag", lambda venue, account: "DEMO <&>")
    pos = {"id": "p", "broker_order_id": "1<&>", "venue": "exness", "account": "a", "symbol": "EUR<&>USD",
           "side": "long", "strategy": "<&>" * 4000, "size": 1, "risk": None}
    notifications.notify_runner_open(None, pos, 100, 90, None, 100)
    assert len(messages[0]) < 4000
    assert "#1&lt;&amp;&gt;" in messages[0]
    assert "EUR&lt;&amp;&gt;USD" in messages[0] and "[DEMO &lt;&amp;&gt;]" in messages[0]
    ET.fromstring(f"<root>{messages[0]}</root>")
