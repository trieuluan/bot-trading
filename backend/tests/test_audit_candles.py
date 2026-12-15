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
    assert report["coverage_status"] == "not_audited"
    assert report["market_candles"] == []
    assert report["workspace_candles"][0]["invalid_volume"] == 0
    assert db.read_bytes() == before
    missing = subprocess.run([sys.executable, str(script), "--sqlite", str(tmp_path / "missing.db")], capture_output=True)
    assert missing.returncode != 0 and not (tmp_path / "missing.db").exists()


def test_cli_expected_coverage_and_fail_closed(tmp_path):
    from datetime import datetime, timezone

    db = tmp_path / "snapshot.db"
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE workspace_candles (workspace_id, symbol, timeframe, price_type, time, open, high, low, close, tick_volume)')
        start = int(datetime(2026, 1, 5, 15, tzinfo=timezone.utc).timestamp())
        conn.executemany('INSERT INTO workspace_candles VALUES (?, ?, ?, ?, ?, 1, 2, 0.5, 1, NULL)', [
            ('w', 'EURUSD', '1h', 'bid', start - 3600),
            ('w', 'EURUSD', '1h', 'bid', start),
            ('w', 'EURUSD', '1h', 'bid', start + 7200),
        ])
    expected = {"start": start, "end": start + 7200, "series": [
        {"table": "workspace_candles", "workspace_id": "w", "symbol": "EURUSD", "timeframe": "1h", "price_type": side, "calendar": "exness"} for side in ("bid", "ask")
    ] + [{"table": "market_candles", "source": "x", "symbol": "A", "timeframe": "1h", "calendar": "24x7"}]}
    path = tmp_path / 'expected.json'
    def run():
        path.write_text(json.dumps(expected))
        return subprocess.run([sys.executable, str(script), '--sqlite', str(db), '--expected', str(path)], capture_output=True, text=True)
    proc = run()
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report['coverage_status'] == 'incomplete' and report['missing_stores'] == ['market_candles']
    bid, ask, store = report['expected']
    assert bid['missing_times'] == [start + 3600] and bid['present_count'] == 1
    assert ask['missing_times'] == [start, start + 3600]
    assert store['store_missing'] and store['missing_count'] is None
    assert 'not verified' in bid['warning']
    expected['series'][0]['calendar'] = 'unknown'
    assert run().returncode != 0
    expected['series'][0]['calendar'] = 'exness'
    expected['end'] += 1
    assert run().returncode != 0


def test_cli_exness_closed_session(tmp_path):
    from datetime import datetime, timezone

    db = tmp_path / 'snapshot.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE workspace_candles (workspace_id, symbol, timeframe, price_type, time, open, high, low, close, tick_volume)')
    start = int(datetime(2026, 1, 10, tzinfo=timezone.utc).timestamp())
    expected = {'start': start, 'end': start + 7200, 'series': [{
        'table': 'workspace_candles', 'workspace_id': 'w', 'symbol': 'XAUUSD',
        'timeframe': '1h', 'price_type': side, 'calendar': 'exness'} for side in ('bid', 'ask')]}
    path = tmp_path / 'expected.json'
    path.write_text(json.dumps(expected))
    proc = subprocess.run([sys.executable, str(script), '--sqlite', str(db), '--expected', str(path)], capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout)['expected'][0]
    assert result['expected_count'] == result['missing_count'] == 0
    assert result['warning'] and result['status'] == 'unknown'


def test_research_stores_cli(tmp_path):
    for venue, frame, db_frame in [('mexc', '1h', 'interval'), ('exness', 'H4', 'tf')]:
        db = tmp_path / (venue + '.db')
        with sqlite3.connect(db) as conn:
            side = ', price_type' if venue == 'exness' else ''
            conn.execute(f'CREATE TABLE candles (symbol, {db_frame}{side}, time, open, high, low, close, volume)')
        sides = ('bid', 'ask') if venue == 'exness' else (None,)
        series = [dict({'table': 'candles', 'symbol': 'EURUSD', 'timeframe': frame,
                        'calendar': 'exness' if venue == 'exness' else '24x7'},
                       **({'price_type': side} if side else {})) for side in sides]
        expected = {'start': 1767628800, 'end': 1767643200, 'series': series}
        path = tmp_path / (venue + '.json')
        path.write_text(json.dumps(expected))
        cmd = [sys.executable, str(script), '--sqlite', str(db), '--research', venue, '--expected', str(path)]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
        report = json.loads(proc.stdout)
        assert report['coverage_status'] == 'incomplete'
        assert all(x['missing_count'] > 0 for x in report['expected'])
        if venue == 'exness':
            expected['series'].pop()
            path.write_text(json.dumps(expected))
            assert subprocess.run(cmd, capture_output=True).returncode != 0
