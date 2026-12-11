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
    with pytest.raises(AdmissionRejected, match="invalid limits"):  # locked PORT runs keep the default ceilings
        check([], exposure("A"), notional_limit=3.01, strict_defaults=True)
    check([], exposure("A"), notional_limit=3.01)  # UI1: above default is allowed, only absurd values rejected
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

@pytest.mark.parametrize("kw", [dict(notional_limit=0), dict(notional_limit=float("nan")), dict(order_limit=0),
                                dict(order_limit=1.5), dict(order_limit=0.05, portfolio_limit=0.04), dict(beta_limit=0),
                                dict(beta_limit=1.5), dict(beta_limit=True), dict(portfolio_limit=float("inf")),
                                dict(portfolio_limit=1.01, order_limit=0.5), dict(pair_limit=0.001)])
def test_absurd_limits_rejected(kw):
    with pytest.raises(AdmissionRejected, match="invalid limits"):
        check([], exposure("A"), **kw)

def test_above_default_limits_and_pair_limit():
    check([exposure(str(i), risk=100) for i in range(8)], exposure("A", risk=100), order_limit=0.01,
          portfolio_limit=0.09, beta_limit=20, notional_limit=5)
    with pytest.raises(AdmissionRejected, match="pair risk"):  # per-plugin: same pair, summed risk > pair cap
        check([exposure("A", risk=40)], exposure("A", "short", risk=40), allow_same_pair=True, pair_limit=0.005 * 1.5,
              order_limit=0.005, portfolio_limit=0.04)
    check([exposure("A", risk=40)], exposure("A", "short", risk=40), allow_same_pair=True, pair_limit=0.02)


def test_zero_risk_exposure_allowed_for_be_and_rejected_for_candidate():
    # BE-locked existing exposure (risk=0.0) frees portfolio risk budget
    be_rows = [exposure(f"P{i}", risk=0.0, notional=100) for i in range(8)]
    check(be_rows, exposure("NEW", risk=50, notional=100), portfolio_limit=0.005, order_limit=0.005, beta_limit=10)

    # Candidate with risk=0.0 or bool risk in exposures is still rejected
    with pytest.raises(AdmissionRejected, match="missing or invalid exposure"):
        check([exposure("A", risk=0.0)], exposure("B", risk=0.0))
    with pytest.raises(AdmissionRejected, match="missing or invalid exposure"):
        check([exposure("A", risk=False)], exposure("B", risk=50))

    # BE-locked exposure still counts toward pair occupied, gross notional, BTC-beta, and currency limits
    with pytest.raises(AdmissionRejected, match="pair already occupied"):
        check([exposure("A", risk=0.0)], exposure("A", risk=50))
    with pytest.raises(AdmissionRejected, match="gross notional limit"):
        check([exposure("A", risk=0.0, notional=19500)], exposure("B", risk=50, notional=1000))
    with pytest.raises(AdmissionRejected, match="BTC-beta direction limit"):
        check([exposure(f"P{i}", risk=0.0, notional=100) for i in range(3)], exposure("NEW", risk=50, notional=100))
    with pytest.raises(AdmissionRejected, match="currency direction limit"):
        check(
            [exposure("EURUSD", risk=0.0, notional=100), exposure("EURGBP", risk=0.0, notional=100)],
            exposure("EURJPY", risk=50, notional=100),
            cluster="currency",
            beta_limit=2,
        )
