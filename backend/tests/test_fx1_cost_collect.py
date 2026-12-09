import ast
import importlib.util
import sqlite3
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fx1_cost_collect.py"
spec = importlib.util.spec_from_file_location("fx1c", SCRIPT)
fx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fx)

FORBIDDEN = ("exness_demo_client", "exness_execution", "exness_management", "runner_broker", "auto_paper", "exness_worker")


def test_no_order_imports_or_calls():
    tree = ast.parse(SCRIPT.read_text())
    for n in ast.walk(tree):
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] + [a.name for a in n.names] if isinstance(n, ast.ImportFrom) else []
        assert not any(f in x for x in names for f in FORBIDDEN)
        if isinstance(n, ast.Attribute):
            assert n.attr not in ("mutate", "account", "limits", "post", "delete", "patch")


def test_redact_whitelist():
    out = fx.redact_spec({"instrument": "EURUSD", "swap_long": "-1", "account_id": "123", "api_key": "k"})
    assert out == {"instrument": "EURUSD", "swap_long": "-1"}


def test_commission_priority():
    api = {"commission_settings": {"commission_type": "per_lot_per_trade", "commission_value": {"amount": "7", "currency": "USD"}}}
    assert fx.commission_from(api, {"commission": {"*": {"usd_per_lot_per_side": 9}}}, "EURUSD") == (3.5, "api")
    assert fx.commission_from({}, {"commission": {"*": {"usd_per_lot_per_side": 3.5}}}, "EURUSD") == (3.5, "owner_declared")
    assert fx.commission_from({}, {}, "EURUSD") == (None, "missing")


def test_spread_idempotent():
    db = sqlite3.connect(":memory:")
    db.executescript(fx.SCHEMA)
    rows = [{"time": "2026-01-01T00:00:00Z", "bid": {"close": 1.1}, "ask": {"close": 1.1002}},
            {"time": "2026-01-01T00:01:00Z", "bid": {"close": 1.2}, "ask": {"close": 1.1}}]
    assert fx.store_spreads(db, "EURUSD", rows) == 1
    assert fx.store_spreads(db, "EURUSD", rows) == 0


def test_guard(monkeypatch):
    import pytest
    monkeypatch.setenv("EXNESS_ENVIRONMENT", "real")
    with pytest.raises(SystemExit):
        fx.guard()
    monkeypatch.setenv("EXNESS_ENVIRONMENT", "demo")
    monkeypatch.setenv("EXNESS_DEMO_ORDERS_ENABLED", "true")
    with pytest.raises(SystemExit):
        fx.guard()


def test_cost_table_labels():
    import json
    db = sqlite3.connect(":memory:")
    db.executescript(fx.SCHEMA)
    spec = {"swap_long": "-5.9", "swap_short": "0", "contract_size": "100000",
            "commission_settings": {"commission_type": "per_lot_per_side", "commission_value": {"amount": "2.5", "currency": "USD"}}}
    db.execute("INSERT INTO symbol_spec_snapshot VALUES('EURUSD',100,'demo_api','demo',?, 'h')", (json.dumps(spec),))
    assert fx.load_cost_table(db, 50) == {}
    t = fx.load_cost_table(db, 200)["EURUSD"]
    assert t["commission_usd_per_lot_per_side"] == {"value": 2.5, "source": "api", "collected_at": 100}
    assert t["slippage"]["source"] == "assumed" and "swap_snapshot_constant" in t["swap_long"]["label"]
