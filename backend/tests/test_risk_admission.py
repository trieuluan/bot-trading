from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import create_engine, text

from backend.app.risk_admission import AdmissionRejected, Exposure, admit, btc_beta, check_admission


def exposure(symbol, side="long", risk=50, notional=1000):
    return Exposure(symbol, side, risk, notional)


def check(rows, candidate, **kwargs):
    return check_admission(10000, rows, candidate, {}, 0, 14400, **kwargs)


def test_limits_and_pending_exposures():
    check([exposure("A"), exposure("B")], exposure("C"))
    with pytest.raises(AdmissionRejected, match="BTC-beta"):
        check([exposure("A"), exposure("B"), exposure("C")], exposure("D"))
    check([exposure("A"), exposure("B"), exposure("C", "short")], exposure("D"))
    with pytest.raises(AdmissionRejected, match="pair"):
        check([exposure("A")], exposure("A", "short"))
    with pytest.raises(AdmissionRejected, match="order risk"):
        check([], exposure("A", risk=50.01))
    with pytest.raises(AdmissionRejected, match="portfolio risk"):
        check([exposure(str(i), risk=50) for i in range(8)], exposure("A"), beta_limit=3)
    with pytest.raises(AdmissionRejected, match="notional"):
        check([exposure("A", notional=19500)], exposure("B"))
    check([exposure("A", notional=29000)], exposure("B"), notional_limit=3)
    with pytest.raises(AdmissionRejected, match="invalid limits"):
        check([], exposure("A"), notional_limit=3.01)
    with pytest.raises(AdmissionRejected, match="invalid exposure"):
        check([exposure("A", risk=None)], exposure("B"))


def test_beta_as_of_and_missing_data():
    step = 86400
    closes = [(i * step, 100 + i + (i % 3)) for i in range(91)]
    inverse = [(t, 1000 - p) for t, p in closes]
    data = {"BTC_USDT": closes, "A": closes, "B": inverse}
    assert btc_beta("A", data, 90 * step, step)
    assert not btc_beta("B", data, 90 * step, step)
    assert btc_beta("B", data, 91 * step, step)
    assert btc_beta("B", {}, 90 * step, step)
    assert btc_beta("B", {"BTC_USDT": closes, "B": closes + [closes[-1]]}, 90 * step, step)


def test_concurrent_admission_serializes_reservations(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'risk.db'}", connect_args={"timeout": 5})
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE reservations (symbol TEXT, side TEXT, risk FLOAT, notional FLOAT)"))
    barrier = Barrier(2)
    def run(symbol):
        barrier.wait()
        def read(conn):
            rows = [Exposure(*row) for row in conn.execute(text("SELECT symbol, side, risk, notional FROM reservations"))]
            return 10000, rows, {}, 0, 14400
        def write(conn, row):
            conn.execute(text("INSERT INTO reservations VALUES (:symbol, :side, :risk, :notional)"), vars(row))
        try:
            admit(engine, "account", exposure(symbol), read, write, beta_limit=1)
            return True
        except AdmissionRejected:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, ["A", "B"])) == [False, True]
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM reservations")) == 1
