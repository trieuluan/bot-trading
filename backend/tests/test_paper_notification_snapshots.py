import json
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

from backend.app import notifications


def paper_messages():
    result = {}
    original = notifications.queue
    notifications.queue = lambda session, key, message: result.update({key: message})
    trade = SimpleNamespace(id=330, symbol="NEAR_USDT", side="long", entry_time=1700000000,
        origin="auto", entry=100.0, stop=90.0, target=120.0, quantity=10.0, contracts=10.0,
        leverage=5, entry_fee=1.0, exit_fee=1.0, funding_cost=0.5, exit=110.0,
        exit_time=1700011520, exit_reason="channel_exit", net_pnl=98.0,
        monitoring={"risk": 10.0, "original_quantity": 10.0, "realized_net": 20.0})
    audit = {"strategy": "rule_tree:abc123", "generation": 1, "genome": {"exit_profile": "htf_breakout"}}
    snapshots = {}
    def capture(name, callback):
        result.clear()
        callback()
        assert len(result) == 1
        snapshots[name] = list(next(iter(result.items())))
    try:
        capture("open", lambda: notifications.notify_open(None, trade, audit, 10000, "<lý do>&"))
        trade.monitoring["trail_activated"] = True
        for name, pnl, reason, stop in (("close_profit", 98, "channel_exit", 105), ("close_loss", -101, "stop_loss", 90),
                                       ("close_equal", 0, "take_profit", 100.5), ("close_be", 5, "stop_loss", 100.5),
                                       ("close_trail", 20, "stop_loss", 105)):
            trade.net_pnl, trade.exit_reason, trade.stop = pnl, reason, stop
            capture(name, lambda: notifications.notify_close(None, trade))
        trade.monitoring = {}
        capture("missing_risk_open", lambda: notifications.notify_open(None, trade, None, 10000))
        capture("missing_risk_close", lambda: notifications.notify_close(None, trade))
        return snapshots
    finally:
        notifications.queue = original


def test_paper_notification_snapshots():
    actual = paper_messages()
    expected = json.loads(Path(__file__).with_name("paper_notification_snapshots.json").read_text())
    assert actual == expected
    prefix = "1700000000-NEAR_USDT-330"
    assert {name: value[0] for name, value in actual.items()} == {
        "open": f"{prefix}-0-open", "missing_risk_open": f"{prefix}-0-open",
        **{name: f"{prefix}-2-close" for name in ("close_profit", "close_loss", "close_equal", "close_be", "close_trail", "missing_risk_close")},
    }
    for _, message in actual.values():
        assert len(message) < 4000
        ET.fromstring(f"<root>{message.replace('<blockquote expandable>', '<blockquote>')}</root>")
    assert "risk gốc" not in actual["missing_risk_close"][1]
    assert "R:R" not in actual["missing_risk_open"][1]
    assert notifications._holding_time(11520) == "3h12"
    assert notifications._holding_time(100800) == "1 ngày 4h"


