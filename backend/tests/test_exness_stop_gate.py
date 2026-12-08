from unittest.mock import MagicMock

from backend.app import exness_execution as ee
from backend.app.db import ExnessEntryIntent, Session
from backend.app.forex_entry_intents import audit
from backend.tests.test_exness_execution import NOW, dummy_api, seed_executor  # noqa: F401
from backend.tests.test_exness_execution import setup_env  # noqa: F401


def test_entry_refused_when_stop_management_unavailable(monkeypatch):
    api = dummy_api()
    seed_executor(api, monkeypatch)
    client = MagicMock(can_modify=False)
    client.prepare.return_value = api.condition("XAUUSD")
    monkeypatch.setattr(ee, "ExnessDemoClient", lambda *_: client)
    monkeypatch.setattr(ee, "session_closed_ahead", lambda *a, **k: False)
    monkeypatch.setattr(ee, "load_frames", lambda *_: {})
    result = ee._symbol_execution_tick(api, {"positions": [], "orders": []}, NOW, "XAUUSD")
    assert result == "stop_management_unavailable"
    client.mutate.assert_not_called()


def test_audit_denominator_and_reasons():
    rows = [("a", "cancelled", {"reason_code": "preflight_failed"}), ("b", "cancelled", {"reason": "pilot_disabled"}),
            ("c", "completed", {}), ("d", "waiting", {})]
    with Session.begin() as session:
        for i, status, snap in rows:
            session.add(ExnessEntryIntent(id=i, account="demo1", symbol="XAUUSD", setup_id=i, strategy="s",
                                          side="long", status=status, available_at=NOW, expires_at=NOW + 1, snapshot=snap))
    result = audit("demo1", "XAUUSD")
    assert (result["total"], result["terminal"], result["cancelled"], result["cancel_rate"]) == (4, 3, 2, 0.6667)
    assert result["cancel_reasons"] == {"preflight_failed": 1, "pilot_disabled": 1}
    assert audit("other")["cancel_rate"] is None


def test_can_modify_valid_on_fresh_client_after_prepare():
    from backend.app.exness_demo_client import ExnessDemoClient
    api = dummy_api()
    assert ExnessDemoClient(api).can_modify is False  # nothing prepared yet
    ExnessDemoClient(api).prepare("XAUUSD", require_flat=False)
    assert ExnessDemoClient(api).can_modify is True  # fresh client, shared api cache
