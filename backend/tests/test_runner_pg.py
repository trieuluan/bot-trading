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
        c.execute(text("UPDATE runtime_controls SET enabled = true, mode = 'open' WHERE environment = 'futures_paper'"))
        d = datetime.fromtimestamp(CLOSE, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        c.execute(text("INSERT INTO equity_snapshots (venue, account, utc_day, equity, as_of, source) VALUES ('mexc', 'a', :d, '10000', :t, 'broker_statement')"),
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


def test_finalize_nonfinite_pnl_on_postgres(pg, monkeypatch):
    from backend.app import db, runner

    engine, *_ = pg
    monkeypatch.setattr(db, "engine", engine)
    with engine.begin() as conn:
        _pos(conn, "pg-nonfinite", account="pg-nonfinite", symbol="PG_NAN", status="open")
        pos = conn.execute(runner.POS.select().where(runner.POS.c.id == "pg-nonfinite")).mappings().one()
    runner._finalize(pos, float("nan"), "broker_close", CLOSE + 100, "manual")
    with engine.connect() as conn:
        result = conn.execute(runner.POS.select().where(runner.POS.c.id == "pg-nonfinite")).mappings().one()
        assert result["status"] == "closed" and result["net_pnl"] is None
        assert conn.execute(text("SELECT count(*) FROM paper_notifications WHERE id=:id"),
                            {"id": "runner:pg-nonfinite:close"}).scalar_one() == 1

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


def test_halt_and_switch_commit_while_exness_post_waits(pg, monkeypatch):
    from threading import Event, Thread
    from types import SimpleNamespace

    from sqlalchemy.orm import sessionmaker

    from backend.app import db, runner, runner_broker

    engine, *_ = pg
    session = sessionmaker(bind=engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "Session", session)
    monkeypatch.setattr(runner_broker, "Session", session)
    with engine.begin() as c:
        c.execute(text("UPDATE runtime_controls SET enabled=true, mode='open' WHERE environment='forex_demo'"))
        c.execute(text("UPDATE risk_halt_state SET halted=false"))
    with session.begin() as s:
        s.add(db.RunnerPosition(id="pg-split", venue="exness", account="pg-ex", symbol="EURUSD",
                                strategy="ema_pullback", side="long", status="pending", size=4000,
                                entry=1.1, stop=1.08, risk=80, notional=4400, order_id="pg-split",
                                execution_plan={"partial_enabled": True, "tp1": 1.12, "tp2": 1.13,
                                                "entry_environment": "forex_demo"}))
    started, release = Event(), Event()
    sent = []

    def mutate(method, key, body, *, on_submit, **kwargs):
        on_submit({})
        sent.append(key)
        started.set()
        assert release.wait(5)
        return {"position_id": "101"}

    client = SimpleNamespace(api=SimpleNamespace(account_id="pg-ex"), mutate=mutate,
                             prepare=lambda *a, **kw: dict(volume_step="0.01", volume_min="0.01",
                                                          volume_max="1", contract_size="100000", point_digits=5),
                             snapshot=lambda: {"positions": [], "orders": []})
    broker = runner_broker.ExnessDemoBroker(client, None, lambda *_: iter(()))
    ev = {"id": None, "position_id": "pg-split", "candle_close": CLOSE, "timeframe": 14400}
    t = Thread(target=runner._submit, args=(ev, broker, CLOSE + 10))
    t.start()
    try:
        assert started.wait(3)
        with engine.begin() as c:
            c.execute(text("SET LOCAL lock_timeout = '1s'"))
            c.execute(text("UPDATE risk_halt_state SET halted=true"))
            c.execute(text("UPDATE runtime_controls SET enabled=false WHERE environment='forex_demo'"))
    finally:
        release.set()
        t.join(5)
    assert not t.is_alive() and sent == [broker._leg_key("pg-split", "tp1")]
