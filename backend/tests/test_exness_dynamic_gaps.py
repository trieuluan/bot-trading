from datetime import datetime, timezone

import pytest

from backend.app import runner
from backend.app.db import ForexGapAudit, Session, WorkspaceCandle, WorkspaceFeedState
from backend.app.exness import ExnessError
from backend.app.exness_feed import LIVE_WORKSPACE, WORKSPACE
from backend.app.exness_gaps import recheck_h4_gaps, verified_closed_intervals
from backend.app.exness_sessions import _closed_bucket
from backend.app.market import Candle
from bot import runner_worker as w

H4 = 14400
D1 = 86400


class _DynamicGapApi:
    candle_limit = 1000

    def __init__(self, h4_rows=None, m15_rows=None, error=None):
        self.h4_rows = h4_rows
        self.m15_rows = m15_rows
        self.error = error
        self.calls = []

    def candles(self, symbol, code, start, end, now=None):
        self.calls.append((symbol, code, start, end))
        if self.error is not None:
            raise self.error
        if code == "H4":
            return [] if self.h4_rows is None else self.h4_rows(start, end)
        if code == "M15":
            return [] if self.m15_rows is None else self.m15_rows(start, end)
        return []


def _bar_dict(stamp: int, price: float = 2650.0) -> dict:
    return {
        "time": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
        "volume": 10,
        "bid": {"open": price, "high": price + 2.0, "low": price - 2.0, "close": price + 0.5},
        "ask": {"open": price + 0.5, "high": price + 2.5, "low": price - 1.5, "close": price + 1.0},
    }


def _seed_h4(symbol: str, times: list[int], *, checked_until: int, workspace_id=WORKSPACE) -> list[Candle]:
    candles = []
    rows = []
    for t in times:
        px = 2650.0 if symbol == "XAUUSD" else 1.10
        candles.append(Candle(t, px, px + 0.01, px - 0.01, px, 10.0))
        for side in ("bid", "ask"):
            rows.append(
                WorkspaceCandle(
                    workspace_id=workspace_id,
                    symbol=symbol,
                    timeframe="4h",
                    price_type=side,
                    time=t,
                    open=px,
                    high=px + 0.01,
                    low=px - 0.01,
                    close=px,
                    tick_volume=10,
                )
            )
    with Session.begin() as s:
        s.add_all(rows)
        s.merge(
            WorkspaceFeedState(
                workspace_id=workspace_id,
                symbol=symbol,
                timeframe="4h",
                started_at=times[0],
                checked_until=checked_until,
            )
        )
    return candles


def test_h4_gap_backfill_and_rate_limit_are_scoped_to_connection():
    start = int(datetime(2026, 10, 7, 0, 0, tzinfo=timezone.utc).timestamp())
    end = start + 3 * H4
    for workspace in (WORKSPACE, LIVE_WORKSPACE):
        _seed_h4("XAUUSD", [start, start + 2 * H4], checked_until=end, workspace_id=workspace)
    live = _DynamicGapApi(h4_rows=lambda lo, hi: [_bar_dict(lo, 4100)])
    live._mode = "real"
    assert recheck_h4_gaps(live, now=end, workspace_id=LIVE_WORKSPACE)[0]["status"] == "backfilled"
    with Session() as session:
        row = session.get(WorkspaceCandle, (LIVE_WORKSPACE, "XAUUSD", "4h", "bid", start + H4))
        assert row.open == 4100
        assert session.get(WorkspaceCandle, (WORKSPACE, "XAUUSD", "4h", "bid", start + H4)) is None
        assert session.get(ForexGapAudit, (WORKSPACE, "XAUUSD", start, start + 2 * H4)) is None
    demo = _DynamicGapApi(error=ExnessError("limited", 120, rate_limited=True))
    demo._mode = "demo"
    with pytest.raises(ExnessError):
        recheck_h4_gaps(demo, now=end, workspace_id=WORKSPACE)
    with Session() as session:
        assert session.get(ForexGapAudit, (WORKSPACE, "XAUUSD", start, start + 2 * H4)).snapshot["status"] == "api_error"
        assert session.get(ForexGapAudit, (LIVE_WORKSPACE, "XAUUSD", start, start + 2 * H4)).snapshot["status"] == "backfilled"


def test_dynamic_broker_verified_gaps_bridge_h4_and_d1_across_symbols():
    start = int(datetime(2026, 9, 14, 0, 0, tzinfo=timezone.utc).timestamp())
    end = int(datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc).timestamp())
    tg_lo = int(datetime(2026, 11, 27, 20, 0, tzinfo=timezone.utc).timestamp())
    tg_hi = int(datetime(2026, 11, 29, 20, 0, tzinfo=timezone.utc).timestamp())  # 52h after Fri 16:00
    xm_lo = int(datetime(2026, 12, 24, 20, 0, tzinfo=timezone.utc).timestamp())
    xm_hi = int(datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc).timestamp())  # 76h after Thu 16:00

    for symbol in ("XAUUSD", "EURUSD"):
        times = [
            t
            for t in range(start, end, H4)
            if not _closed_bucket(t, H4, symbol)
            and not (tg_lo <= t < tg_hi)
            and not (xm_lo <= t < xm_hi)
        ]
        raw = _seed_h4(symbol, times, checked_until=end)

        # Fail-closed before broker verification: Christmas gap truncates chain to post-Dec-27 bars only.
        unverified = w.prepare_forex_candles(raw, H4, end, symbol)
        assert len(unverified) < 25

        api = _DynamicGapApi()
        res = recheck_h4_gaps(api, now=end, symbol=symbol, max_checks=5)
        assert len(res) == 2
        assert all(item["status"] == "no_bars_returned" for item in res)
        assert any(c[1] == "M15" for c in api.calls)

        # Second pass does not re-query verified empty holiday gaps.
        calls_before = len(api.calls)
        assert recheck_h4_gaps(api, now=end + 60, symbol=symbol, max_checks=5) == []
        assert len(api.calls) == calls_before

        bridged_h4 = w.prepare_forex_candles(raw, H4, end, symbol)
        assert len(bridged_h4) == len(raw)
        assert len(bridged_h4) > 350
        assert runner.find_gaps(bridged_h4, H4, end) == []

        # D1 chain also bridges cleanly across Christmas Friday (Thu Dec 24 -> Mon Dec 28) on both symbols.
        d1_end = int(datetime(2026, 12, 30, 0, 0, tzinfo=timezone.utc).timestamp())
        bridged_d1 = w.prepare_forex_candles(raw, D1, d1_end, symbol)
        assert bridged_d1 is not None
        assert len(bridged_d1) > 60
        assert runner.find_gaps(bridged_d1, D1, d1_end) == []


def test_dynamic_gap_midweek_holiday_and_real_outage_self_heal():
    start = int(datetime(2026, 10, 5, 0, 0, tzinfo=timezone.utc).timestamp())  # Monday
    end = start + 10 * D1
    hole_a = start + 2 * D1 + 4 * 3600  # Wed 04:00 (after)
    hole_b = hole_a + 28 * 3600  # Thu 08:00 (before) -> 28h mid-week holiday

    times = [
        t for t in range(start, end, H4) if not _closed_bucket(t, H4, "GBPUSD") and not (hole_a < t < hole_b)
    ]
    raw_gbp = _seed_h4("GBPUSD", times, checked_until=end)
    assert len(w.prepare_forex_candles(raw_gbp, H4, end, "GBPUSD")) < len(raw_gbp)

    # Empty response from broker on GBPUSD bridges even a 28h mid-week holiday.
    empty_api = _DynamicGapApi()
    res_gbp = recheck_h4_gaps(empty_api, now=end, symbol="GBPUSD")
    assert len(res_gbp) == 1 and res_gbp[0]["status"] == "no_bars_returned"
    assert len(w.prepare_forex_candles(raw_gbp, H4, end, "GBPUSD")) == len(raw_gbp)

    # Real outage on USDJPY where broker DOES have historical bars -> self-heals by backfilling DB.
    raw_jpy_times = [
        t for t in range(start, end, H4) if not _closed_bucket(t, H4, "USDJPY") and not (hole_a < t < hole_b)
    ]
    _seed_h4("USDJPY", raw_jpy_times, checked_until=end)
    real_api = _DynamicGapApi(
        h4_rows=lambda lo, hi: [_bar_dict(t, 150.0) for t in range(lo, hi, H4) if not _closed_bucket(t, H4, "USDJPY")]
    )
    res_jpy = recheck_h4_gaps(real_api, now=end, symbol="USDJPY")
    assert len(res_jpy) == 1 and res_jpy[0]["status"] == "backfilled"
    assert res_jpy[0]["h4_bars"] == 6
    with Session() as s:
        stored_count = s.query(WorkspaceCandle).filter_by(
            workspace_id=WORKSPACE, symbol="USDJPY", timeframe="4h", price_type="bid"
        ).count()
    assert stored_count == len(raw_jpy_times) + 6


@pytest.mark.parametrize("case", ["inconsistent_m15", "api_error", "beyond_checked_until"])
def test_dynamic_gaps_fail_closed_on_suspicious_or_unverified_states(case):
    start = int(datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc).timestamp())
    end = start + 5 * D1
    after = start + 4 * 3600
    before = after + 52 * 3600

    times = [t for t in range(start, end, H4) if not (after < t < before)]
    checked_until = after + 24 * 3600 if case == "beyond_checked_until" else end
    raw = _seed_h4("XAUUSD", times, checked_until=checked_until)

    if case == "inconsistent_m15":
        api = _DynamicGapApi(m15_rows=lambda lo, _hi: [_bar_dict(lo)])
        res = recheck_h4_gaps(api, now=end, symbol="XAUUSD")
        assert res[0]["status"] == "inconsistent_timeframes"
    elif case == "api_error":
        api = _DynamicGapApi(error=ExnessError("temporary outage", retry_after=120))
        res = recheck_h4_gaps(api, now=end, symbol="XAUUSD")
        assert res[0]["status"] == "api_error"
    else:
        # Even if a no_bars_returned audit exists for (after, before), checked_until < before blocks trusting it.
        with Session.begin() as s:
            s.add(
                ForexGapAudit(
                    workspace_id=WORKSPACE,
                    symbol="XAUUSD",
                    after=after,
                    before=before,
                    checked_at=end,
                    retry_at=end + 86400,
                    snapshot={
                        "frame": "4h",
                        "status": "no_bars_returned",
                        "after": after,
                        "before": before,
                        "queried_from": after + H4,
                        "queried_to": before,
                    },
                )
            )
        assert verified_closed_intervals("XAUUSD") == []

    prepped = w.prepare_forex_candles(raw, H4, end, "XAUUSD")
    assert len(prepped) < len(raw)


def test_fwd_exness_targets_d1_reads_over_200_daily_bars_for_rsi2():
    from backend.app import strategies

    end_d1 = int(datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    start = end_d1 - 330 * D1
    times = [t for t in range(start, end_d1, H4) if not _closed_bucket(t, H4, "EURGBP")]
    _seed_h4("EURGBP", times, checked_until=end_d1)

    targets = w.fwd_exness_targets(None, ["EURGBP"], mode="shadow")
    rsi_target = next(t for t in targets if t.strategy == "rsi2_mean_reversion")
    d1_rows = rsi_target.candles(D1, end_d1)
    assert d1_rows is not None
    assert len(d1_rows) >= 210

    ev = strategies.evaluate(
        d1_rows,
        {
            "as_of": end_d1,
            "interval": D1,
            "position": "flat",
            "size": 1000.0,
            "bars_held": 0,
            "config": w.FWD1_CONFIGS["rsi2_mean_reversion"],
        },
    )
    assert ev["state"] in ("no_signal", "ready")
