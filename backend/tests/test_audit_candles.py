import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

script = Path(__file__).resolve().parents[2] / 'scripts/audit_candles.py'
spec = importlib.util.spec_from_file_location('audit_candles', script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
audit_rows = module.audit_rows


def test_audit_series_and_irregular_gaps():
    keys = ("source", "symbol", "timeframe")
    rows = [
        ("x", "A", "1m", 0, 1., 2., 0.5, 1., 0.),
        ("x", "A", "1m", 180, 1., 0.5, 0.8, 1., -1.),
        ("x", "A", "1m", 250, 1., 2., 0.5, 1., 1.),
        ("x", "A", "1m", 250, 1., 2., 0.5, 1., 1.),
        ("x", "B", "1h", 0, 1., 2., 0.5, 1., None),
    ]
    a, b = list(audit_rows(rows, keys, "volume"))
    assert (a["gap_count"], a["estimated_missing"], a["irregular_intervals"]) == (2, 3, 1)
    assert (a["invalid_ohlc"], a["invalid_volume"], a["duplicate_times"]) == (1, 1, 1)
    assert b["invalid_volume"] == 1 and b["gap_count"] == 0


def test_cli_sqlite_read_only(tmp_path):
    db = tmp_path / "snapshot.db"
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE market_candles (source, symbol, timeframe, time, open, high, low, close, volume)')
        conn.execute('CREATE TABLE workspace_candles (workspace_id, symbol, timeframe, price_type, time, open, high, low, close, tick_volume)')
        conn.execute("INSERT INTO workspace_candles VALUES ('w', 'EURUSD', '1m', 'bid', 60, 1, 2, 0.5, 1, NULL)")
    before = db.read_bytes()
    script = Path(__file__).resolve().parents[2] / "scripts" / "audit_candles.py"
    proc = subprocess.run([sys.executable, str(script), "--sqlite", str(db)], capture_output=True, text=True, check=True)
    report = json.loads(proc.stdout)
    assert report["market_candles"] == []
    assert report["workspace_candles"][0]["invalid_volume"] == 0
    assert db.read_bytes() == before
    missing = subprocess.run([sys.executable, str(script), "--sqlite", str(tmp_path / "missing.db")], capture_output=True)
    assert missing.returncode != 0 and not (tmp_path / "missing.db").exists()
