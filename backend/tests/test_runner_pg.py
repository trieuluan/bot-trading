"""Real PostgreSQL concurrency tests. Skipped unless RW_PG_URL points at a throwaway PostgreSQL server
(e.g. docker run -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=t postgres:16-alpine ->
RW_PG_URL=postgresql+psycopg://postgres:t@127.0.0.1:55432/postgres). A fresh database is created and dropped."""
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from backend.app.risk_admission import account_lock_key
from backend.tests.test_runner import CLOSE

URL = os.getenv("RW_PG_URL")
pytestmark = pytest.mark.skipif(not URL, reason="RW_PG_URL not set: no PostgreSQL available")
ROOT = Path(__file__).resolve().parents[2]

@pytest.fixture(scope="module")
def pg():
    admin = create_engine(URL, isolation_level="AUTOCOMMIT")
    name = "rw_" + uuid.uuid4().hex[:8]
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(URL).set(database=name).render_as_string(hide_password=False)
    env = {**os.environ, "DATABASE_URL": url, "PYTHONPATH": f"{ROOT}:{ROOT / 'backend'}"}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True)
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))  # migration seeds HALT; fail-closed by design
        d = datetime.fromtimestamp(CLOSE, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        c.execute(text("INSERT INTO equity_snapshots VALUES (:d, '10000', :t, 'broker_statement')"),
                  {"d": d.date().isoformat(), "t": int(d.timestamp())})
    yield engine, url, env
    engine.dispose()
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))

def _pos(c, pid, account="a", symbol="BTC_USDT", status="pending"):
    c.execute(text("INSERT INTO runner_positions (id, venue, account, symbol, strategy, side, status, size, entry, stop,"
                   " risk, notional, stop_on_broker, order_id) VALUES (:id,'mexc',:a,:s,'x','long',:st,1,1,1,1,1,false,:id)"),
              {"id": pid, "a": account, "s": symbol, "st": status})

def test_partial_unique_index_one_active_per_pair(pg):
    engine, *_ = pg
    with engine.begin() as c:
        _pos(c, "p1", symbol="PU_1")
    with pytest.raises(IntegrityError), engine.begin() as c:
        _pos(c, "p2", symbol="PU_1", status="open")
    with engine.begin() as c:
        c.execute(text("UPDATE runner_positions SET status='closed' WHERE id='p1'"))
        _pos(c, "p3", symbol="PU_1")  # closed rows do not hold the pair
        _pos(c, "p4", symbol="PU_2")  # other pair / other account fine
        _pos(c, "p5", account="b", symbol="PU_1")

def test_advisory_lock_serializes_same_account_only(pg):
    engine, *_ = pg
    key = account_lock_key("lockacct")
    a, b = engine.connect(), engine.connect()
    try:
        a.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
        assert not b.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": key}).scalar()
        b.rollback()
        assert b.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": account_lock_key("other")}).scalar()
        b.rollback()
        a.commit()  # released at transaction end
        assert b.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": key}).scalar()
        b.rollback()
    finally:
        a.close()
        b.close()

def test_runner_locked_blocks_other_connection(pg):
    """runner._locked on PostgreSQL really holds the account lock until commit."""
    engine, url, env = pg
    code = ("from backend.app import runner\n"
            "import time,sys\n"
            "with runner._locked('lockrun'):\n print('held', flush=True); time.sleep(2)\n")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    with engine.connect() as c:
        assert not c.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": account_lock_key("lockrun")}).scalar()
    p.wait(timeout=10)

def _race(pg, tmp_path, jobs):
    engine, url, env = pg
    ledger = tmp_path / "ledger"
    ledger.write_text("")
    start = time.time() + 6  # let interpreters import, then release together
    procs = [subprocess.Popen([sys.executable, str(ROOT / "backend/tests/pg_race_worker.py"), str(start), str(ledger), str(o), s],
                              cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for o, s in jobs]
    outs = [p.communicate(timeout=60) for p in procs]
    assert all(p.returncode == 0 for p in procs), [o[1][-800:] for o in outs]
    return [json.loads(o[0].strip().splitlines()[-1]) for o in outs], ledger.read_text().split()

def test_race_two_processes_same_candle_one_submit(pg, tmp_path):
    engine, *_ = pg
    out, submits = _race(pg, tmp_path, [(0, "BTC_USDT"), (0, "BTC_USDT")])
    assert len(submits) == 1 and any(r["status"] == "opened" for r in out)
    assert {r["status"] for r in out} <= {"opened", "busy", "duplicate"}
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM runner_evaluations WHERE symbol='BTC_USDT'")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM runner_positions WHERE symbol='BTC_USDT' AND status='open'")).scalar() == 1

def test_race_two_processes_different_candles_one_position_per_pair(pg, tmp_path):
    engine, *_ = pg
    out, submits = _race(pg, tmp_path, [(0, "ETH_USDT"), (1, "ETH_USDT")])  # distinct claims, same pair
    assert len(submits) <= 1
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM runner_positions WHERE symbol='ETH_USDT'"
                              " AND status IN ('pending','open','closing')")).scalar() <= 1
    assert sum(r["status"] == "opened" for r in out) <= 1
