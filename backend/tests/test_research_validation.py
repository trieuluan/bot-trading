import json
import math

import pytest

from backend.app.research_validation import (
    CostedTrade,
    Decision,
    Event,
    GateError,
    GateSpec,
    HoldoutConsumedError,
    HoldoutRegistry,
    Trial,
    TrialLog,
    cluster_decisions,
    deflated_sharpe,
    evaluate_gate,
    expanding_purged_folds,
    fold_leakage,
    max_drawdown_pct,
    mean_r,
    pbo_cscv,
    preregister,
    spec_hash,
    stress_slippage,
    time_block_ci,
)

# ------------------------------------------------------------- walk-forward


def test_walk_forward_purges_overlap_and_embargoes_boundary():
    # Test window starts at 20 with embargo 5: train may only hold spans ending <= 15.
    events = [Event(0, 10), Event(5, 60), Event(12, 18), Event(20, 25), Event(30, 40)]
    folds = expanding_purged_folds(events, train_span=20, test_span=10, embargo=5)
    assert folds[0].train == (0,)  # [5,60] overlaps test; [12,18] sits inside the embargo gap
    assert folds[0].test == (3,)
    assert [f.index for f in folds] == [0, 1]
    assert fold_leakage(folds, events, embargo=5) == []


def test_walk_forward_expanding_train_grows_across_folds():
    events = [Event(t, t + 2) for t in range(0, 100, 4)]
    folds = expanding_purged_folds(events, train_span=20, test_span=10, embargo=2)
    assert len(folds) >= 3
    trains = [set(f.train) for f in folds]
    for earlier, later in zip(trains, trains[1:]):
        assert earlier < later  # expanding: strictly more history every fold


def test_walk_forward_leakage_detector_catches_overlap():
    events = [Event(0, 10), Event(5, 25), Event(22, 28)]
    folds = expanding_purged_folds(events, train_span=20, test_span=10, embargo=0)
    assert folds[0].train == (0,)
    assert folds[0].test == (2,)
    poisoned = type(folds[0])(folds[0].index, folds[0].test_start, folds[0].test_end,
                              (0, 1, 2), folds[0].test)
    problems = fold_leakage([poisoned], events, embargo=0)
    assert any("leaks" in p for p in problems)
    assert any("share events" in p for p in problems)


def test_no_finite_horizon_blocks_purge_claim():
    with pytest.raises(ValueError):
        expanding_purged_folds([object()], train_span=1, test_span=1)


# --------------------------------------------------------------- trial / DSR


def test_dsr_counts_every_trial_including_failures():
    returns = (0.01, -0.005, 0.012, 0.004)
    solo = TrialLog([Trial("t0", "h0", oos_returns=returns)])
    solo.lock()
    alone = deflated_sharpe(solo, selected_id="t0")
    assert alone["n_trials"] == 1

    trials = [Trial("t0", "h0", oos_returns=returns)]
    trials += [Trial(f"t{i}", f"h{i}", oos_returns=(-0.01, 0.002, -0.004, 0.001))
               for i in range(1, 11)]
    trials += [Trial(f"t{i}", f"h{i}", status="failed") for i in range(11, 16)]
    log = TrialLog(trials)
    log.lock()
    crowded = deflated_sharpe(log, selected_id="t0")
    assert crowded["n_trials"] == 16
    assert crowded["n_failed"] == 5
    # Same return stream facing 16 attempts must clear a higher bar than one attempt.
    assert crowded["sr0"] > alone["sr0"]
    assert crowded["dsr"] < alone["dsr"]


def test_dsr_insufficient_on_short_or_missing_series():
    log = TrialLog([Trial("t0", "h0", oos_returns=(0.01,))])
    log.lock()
    assert deflated_sharpe(log, selected_id="t0")["status"] == "insufficient"

    log = TrialLog([Trial("t0", "h0", status="failed")])
    log.lock()
    assert deflated_sharpe(log, selected_id="t0")["status"] == "insufficient"

    # V[SR] needs two measurable trial Sharpes; failed noise must not fake a benchmark.
    log = TrialLog([
        Trial("t0", "h0", oos_returns=(0.01, 0.02)),
        Trial("t1", "h1", oos_returns=(0.0, 0.0)),  # zero variance: not measurable
        Trial("t2", "h2", status="failed"),
    ])
    log.lock()
    assert deflated_sharpe(log, selected_id="t0")["status"] == "insufficient"


def test_dsr_requires_locked_registry():
    log = TrialLog([Trial("t0", "h0", oos_returns=(0.01, 0.02))])
    with pytest.raises(ValueError):
        deflated_sharpe(log, selected_id="t0")


def test_dsr_positive_edge_passes_gate_threshold():
    returns = tuple(0.004 + 0.002 * math.sin(i) for i in range(120))
    log = TrialLog([Trial("t0", "h0", oos_returns=returns, periods_per_year=252)])
    log.lock()
    result = deflated_sharpe(log, selected_id="t0")
    assert result["status"] == "ok"
    assert result["dsr"] >= 0.90
    assert result["periods_per_year"] == 252


# ----------------------------------------------------------------------- PBO


def test_pbo_high_for_overfit_matrix_low_for_uniform_edge():
    rng_rows_uniform = [[0.01] * 12, [0.005] * 12]
    assert pbo_cscv(rng_rows_uniform)["pbo"] == 0.0

    overfit = [[0.05 if j < 6 else -0.05 for j in range(12)],
               [-0.05 if j < 6 else 0.05 for j in range(12)]]
    result = pbo_cscv(overfit)
    assert result["status"] == "ok"
    assert result["pbo"] >= 0.20


def test_pbo_insufficient_without_blocks_or_configs():
    assert pbo_cscv([[0.01]])["status"] == "insufficient"
    assert pbo_cscv([[0.01, 0.02, 0.03]])["status"] == "insufficient"


# ------------------------------------------------------- insufficient sample


def test_gate_never_passes_on_insufficient_sample_or_missing_costs():
    spec = GateSpec()
    locked = spec_hash(spec)
    results = {
        "dsr": {"status": "insufficient", "dsr": None},
        "pbo": {"status": "unavailable", "pbo": None},
        "mean_r": {"value": 0.4, "costs_provenance": False},
        "independent_events": {"count": 40},
        "phases": {"walk_forward": {"status": "insufficient", "max_dd_pct": None},
                   "holdout": {"status": "insufficient", "max_dd_pct": None},
                   "forward": {"status": "insufficient", "max_dd_pct": None}},
        "holdout_runs": 0,
        "forward_days": 30,
    }
    verdict = evaluate_gate(spec=spec, locked_hash=locked, results=results)
    assert verdict["overall"] == "not_pass"
    assert verdict["criteria"]["independent_events"]["status"] == "insufficient"
    assert verdict["criteria"]["mean_r"]["status"] == "unavailable"
    assert verdict["execution_authorized"] is False


# ---------------------------------------------------------- holdout registry


def test_holdout_seals_runs_once_and_refuses_second_run(tmp_path):
    registry = HoldoutRegistry(tmp_path)
    seal_hash = registry.seal(
        dataset_version="v1", dataset_hash="abc", universe=["BTC_USDT"],
        sources="mexc", cost_profile="futures-default", calendar="247")
    assert registry.state == "sealed"

    first = registry.run({"mean_r": 0.31})
    assert first["status"] == "consumed"
    assert first["seal_hash"] == seal_hash
    assert registry.state == "consumed"
    assert registry.verify()

    with pytest.raises(HoldoutConsumedError):
        registry.run({"mean_r": 0.99})


def test_holdout_immutability_detects_tampering(tmp_path):
    registry = HoldoutRegistry(tmp_path)
    registry.seal(dataset_version="v1", dataset_hash="abc", universe=[], sources="x",
                  cost_profile="y", calendar="247")
    registry.run({"mean_r": 0.1})
    record = json.loads((tmp_path / "result.json").read_text())
    record["result"]["mean_r"] = 999
    (tmp_path / "result.json").write_text(json.dumps(record))
    assert registry.verify() is False


def test_holdout_contaminated_blocks_run(tmp_path):
    registry = HoldoutRegistry(tmp_path)
    registry.seal(dataset_version="v1", dataset_hash="abc", universe=[], sources="x",
                  cost_profile="y", calendar="247")
    registry.mark_contaminated("config tuned on holdout returns")
    with pytest.raises(GateError):
        registry.run({"mean_r": 0.1})


# ------------------------------------------------------------------- stress


def test_stress_slippage_2x_3x_and_per_market_report():
    trade = CostedTrade(market="futures", gross=1.0, risk=1.0, fee=0.1, spread=0.05,
                        slippage=0.1, funding_swap=0.02, provenance=True)
    trade_fx = CostedTrade(market="forex", gross=1.0, risk=1.0, fee=0.05, spread=0.1,
                           slippage=0.05, funding_swap=0.01, provenance=True)
    report = stress_slippage([trade, trade_fx], multipliers=(2.0, 3.0))

    fut = report["futures"]
    assert fut["status"] == "ok"
    assert set(report) == {"forex", "futures"}
    assert [s["multiplier"] for s in fut["stress"]] == [2.0, 3.0]
    baseline = (1.0 - 0.1 - 0.05 - 0.02 - 0.1)
    x2 = (1.0 - 0.1 - 0.05 - 0.02 - 0.2)
    x3 = (1.0 - 0.1 - 0.05 - 0.02 - 0.3)
    assert fut["baseline"]["mean_r"] == pytest.approx(baseline)
    assert fut["stress"][0]["mean_r"] == pytest.approx(x2)
    assert fut["stress"][1]["mean_r"] == pytest.approx(x3)
    # Stress must be strictly worse than baseline when slippage is positive.
    assert fut["stress"][1]["mean_r"] < fut["stress"][0]["mean_r"] < fut["baseline"]["mean_r"]


def test_stress_unavailable_without_provenance_or_baseline_slippage():
    no_prov = CostedTrade(market="futures", gross=1.0, risk=1.0, slippage=0.1, provenance=False)
    assert stress_slippage([no_prov])["futures"]["status"] == "unavailable"
    no_base = CostedTrade(market="futures", gross=1.0, risk=1.0, slippage=None, provenance=True)
    report = stress_slippage([no_base])
    assert report["futures"]["status"] == "unavailable"
    assert "slippage" in report["futures"]["reason"]


# ------------------------------------------------------- event clustering


def test_cluster_collapse_same_candle_beta_and_symbol_events():
    # Three same-side signals at one candle close: two BTC-beta symbols -> 1 event,
    # one non-beta symbol -> its own event.
    decisions = [
        Decision("s", "1", "BTC_USDT", 1, 100, 100, 140, is_btc_beta=True, r_multiple=0.4),
        Decision("s", "1", "ETH_USDT", 1, 100, 100, 140, is_btc_beta=True, r_multiple=0.2),
        Decision("s", "1", "SOL_USDT", 1, 100, 100, 140, is_btc_beta=False, r_multiple=1.0),
    ]
    clusters = cluster_decisions(decisions)
    assert len(clusters) == 2
    beta = next(c for c in clusters if c.symbol == "")
    assert set(beta.members) == {0, 1}
    assert beta.counts  # one independent event, counted once
    assert beta.r_multiple == pytest.approx(0.3)
    assert mean_r(clusters)["n"] == 2


def test_cluster_merges_overlapping_holding_spans_transitively():
    decisions = [
        Decision("s", "1", "ETH_USDT", 1, 100, 100, 150, is_btc_beta=True, r_multiple=0.4),
        Decision("s", "1", "BTC_USDT", 1, 120, 120, 160, is_btc_beta=True, r_multiple=0.2),
        Decision("s", "1", "ETH_USDT", 1, 155, 155, 200, is_btc_beta=True, r_multiple=0.6),
        Decision("s", "1", "ETH_USDT", 1, 300, 300, 340, is_btc_beta=True, r_multiple=0.5),
    ]
    clusters = cluster_decisions(decisions)
    assert len(clusters) == 2
    merged = clusters[0]
    assert set(merged.members) == {0, 1, 2}  # transitive overlap even across candles
    assert clusters[1].members == (3,)


def test_cluster_counts_once_across_folds_and_separates_strategies():
    decisions = [
        Decision("s", "1", "ETH_USDT", 1, 100, 100, 150, is_btc_beta=True, fold=1, r_multiple=0.3),
        Decision("s", "1", "ETH_USDT", 1, 130, 130, 180, is_btc_beta=True, fold=2, r_multiple=0.5),
        Decision("other", "1", "ETH_USDT", 1, 130, 130, 180, is_btc_beta=True, fold=2, r_multiple=0.7),
    ]
    clusters = cluster_decisions(decisions)
    assert len(clusters) == 2  # different strategies never merge by default
    spanning = clusters[0]
    assert set(spanning.members) == {0, 1}
    assert spanning.folds == (1, 2)  # recorded, but counted once
    assert sum(c.counts for c in clusters) == 2
    assert mean_r(clusters)["n"] == 2

    merged = cluster_decisions(decisions, merge_strategies=True)
    assert len(merged) == 1  # sensitivity analysis only
    assert sum(c.counts for c in merged) == 1


def test_cluster_excludes_censored_from_gate_count():
    decisions = [
        Decision("s", "1", "ETH_USDT", 1, 100, 100, 150, is_btc_beta=True,
                 outcome="censored", r_multiple=None),
        Decision("s", "1", "BTC_USDT", 1, 300, 300, 340, is_btc_beta=True, r_multiple=0.5),
    ]
    clusters = cluster_decisions(decisions)
    assert len(clusters) == 2
    assert [c.counts for c in clusters] == [False, True]
    assert mean_r(clusters)["n"] == 1
    assert mean_r([clusters[0]])["status"] == "insufficient"


# ---------------------------------------------------------------- the gate


def test_gate_spec_cannot_be_loosened():
    with pytest.raises(ValueError):
        GateSpec(dsr_min=0.5)
    with pytest.raises(ValueError):
        GateSpec(pbo_max=0.9)
    with pytest.raises(ValueError):
        GateSpec(max_dd_pct=50.0)
    with pytest.raises(ValueError):
        GateSpec(min_independent_events=10)
    with pytest.raises(ValueError):
        GateSpec(forward_days=30)
    with pytest.raises(ValueError):
        GateSpec(holdout_runs=2)


def test_gate_preregistration_locks_hash_before_results(tmp_path):
    spec = GateSpec(universe="BTC_USDT", data_version="d1", trial_log_hash="t", holdout_seal_hash="h")
    locked = preregister(spec, tmp_path)
    assert preregister(spec, tmp_path) == locked  # idempotent

    other = GateSpec(universe="ETH_USDT", data_version="d1")
    with pytest.raises(GateError):
        preregister(other, tmp_path)

    with pytest.raises(GateError):
        evaluate_gate(spec=other, locked_hash=locked, results={})


def test_gate_pass_requires_every_criterion_and_never_enables_live():
    spec = GateSpec()
    locked = spec_hash(spec)
    results = {
        "dsr": {"status": "ok", "dsr": 0.93},
        "pbo": {"status": "ok", "pbo": 0.11},
        "mean_r": {"value": 0.22, "costs_provenance": True},
        "independent_events": {"count": 128},
        "phases": {
            "walk_forward": {"status": "ok", "max_dd_pct": 12.0},
            "holdout": {"status": "ok", "max_dd_pct": 8.0},
            "forward": {"status": "ok", "max_dd_pct": 15.0},
        },
        "holdout_runs": 1,
        "forward_days": 90,
    }
    verdict = evaluate_gate(spec=spec, locked_hash=locked, results=results)
    assert verdict["overall"] == "pass"
    assert verdict["execution_authorized"] is False

    weak = dict(results, dsr={"status": "ok", "dsr": 0.7})
    verdict = evaluate_gate(spec=spec, locked_hash=locked, results=weak)
    assert verdict["overall"] == "not_pass"
    assert verdict["criteria"]["dsr"]["status"] == "fail"


def test_max_drawdown_marks_open_positions_and_refuses_missing_marks():
    assert max_drawdown_pct([100, 110, 88])["value"] == pytest.approx(20.0)
    assert max_drawdown_pct([100, 110, 88])["status"] == "ok"
    assert max_drawdown_pct([100, None])["status"] == "unavailable"
    assert max_drawdown_pct([])["status"] == "insufficient"


def test_time_block_ci_needs_two_blocks():
    assert time_block_ci([0.1] * 3, block_size=3)["status"] == "insufficient"
    result = time_block_ci([0.1, 0.1, -0.1, -0.1], block_size=2)
    assert result["status"] == "ok"
    assert result["n_blocks"] == 2


def test_trial_log_roundtrip_and_append_only(tmp_path):
    path = tmp_path / "trials.json"
    log = TrialLog([Trial("t0", "h0", oos_returns=(0.01, 0.02))])
    log.save(path)
    restored = TrialLog.load(path)
    assert len(restored) == 1
    assert restored.locked_hash == log.locked_hash
    with pytest.raises(ValueError):
        restored.add(Trial("t1", "h1"))


def _good(days):
    return {
        "dsr": {"status": "ok", "dsr": 0.93},
        "pbo": {"status": "ok", "pbo": 0.11},
        "mean_r": {"value": 0.22, "costs_provenance": True},
        "independent_events": {"count": 128},
        "phases": {n: {"status": "ok", "max_dd_pct": 10.0} for n in ("walk_forward", "holdout", "forward")},
        "holdout_runs": 1,
        "forward_days": days,
    }


def test_early_live_milestones():
    spec = GateSpec()
    locked = spec_hash(spec)
    def v(r):
        return evaluate_gate(spec=spec, locked_hash=locked, results=r)
    a = v(_good(29))
    assert not a["early_live_eligible"] and not a["full_pass"] and a["overall"] == "not_pass"
    b = v(_good(30))
    assert b["early_live_eligible"] and not b["full_pass"] and b["overall"] == "not_pass"
    c = v(_good(90))
    assert c["early_live_eligible"] and c["full_pass"] and c["overall"] == "pass"
    for x in (a, b, c):
        assert x["execution_authorized"] is False
    weak = dict(_good(60), dsr={"status": "ok", "dsr": 0.7})
    w = v(weak)
    assert not w["early_live_eligible"] and not w["full_pass"]
    assert not v(dict(_good(60), independent_events={"count": 99}))["early_live_eligible"]
