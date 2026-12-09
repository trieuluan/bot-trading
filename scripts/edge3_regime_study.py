#!/usr/bin/env python3
"""EDGE3 pre-registration only. Historical study execution is not implemented.

This module never opens a market-data store. A sealed manifest is necessary but
not sufficient authorization to run the study; see the explicit run blocker.
"""
import argparse
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

PRELOCK_SHA = "601319c3c5089e5415ef2d3a4d9cf2aac0896b52329d521d6ffba70438b62477"
REFERENCE_SHA = "ccf2b9baca8ee45cc36678c7600b750b0f99fd10da6ef5e4a26453543bf9507b"
END = datetime(2026, 1, 18, tzinfo=timezone.utc)
ORIGIN = datetime(2021, 1, 1, tzinfo=timezone.utc)
UNIVERSE = ["AVAX", "BNB", "BTC", "DOGE", "ETH", "LINK", "NEAR", "SOL", "SUI", "XRP"]
CONFIGS = [("dist_sma20", 6), ("dist_ema20", 3), ("dist_ema20", 6)]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_manifest(prereg_path, prelock_path, reference_path):
    """Validate fixed EDGE1/2 definitions without opening the market dataset."""
    prereg = json.loads(Path(prereg_path).read_text())
    prelock = json.loads(Path(prelock_path).read_text())
    if file_hash(prelock_path) != PRELOCK_SHA or file_hash(reference_path) != REFERENCE_SHA:
        raise ValueError("EDGE1 prelock or reference hash mismatch")
    provenance = prereg.get("provenance", {})
    if (provenance.get("edge1_prelock_sha256") != PRELOCK_SHA or
        provenance.get("files", {}).get("edge1_reference.py") != REFERENCE_SHA or
        prereg.get("dataset_version") != "EDGE2-2026-12-09" or
        prereg.get("universe", {}).get("futures") != UNIVERSE):
        raise ValueError("EDGE2 provenance, version or universe mismatch")
    features = prelock["spec"]["features"]
    if prelock["spec"]["warm"] != 300 or any(features[name]["edges"][0] != -3 for name, _ in CONFIGS):
        raise ValueError("EDGE1 feature definition mismatch")
    candidates = prereg.get("candidates", [])
    if any(["futures", "H4", name, "b0", h, 1] not in candidates for name, h in CONFIGS):
        raise ValueError("EDGE2 candidates mismatch")
    trials = []
    for name, horizon in CONFIGS:
        for regime in ("contraction", "expansion"):
            config = {"signal": name, "bin": "b0", "threshold": -3, "horizon": horizon,
                      "direction": "long", "regime": regime}
            trials.append({"id": str(len(trials) + 1), "config": config, "config_sha256": digest(config)})
    folds = []
    start = ORIGIN + timedelta(days=365)
    while start + timedelta(days=90) <= END:
        folds.append({"train_start": ORIGIN.isoformat(), "train_end": start.isoformat(),
                      "test_start": start.isoformat(), "test_end": (start + timedelta(days=90)).isoformat()})
        start += timedelta(days=90)
    return {
        "status": "draft_not_valid_for_study", "execution_implemented": False,
        "prereg_sha256": file_hash(prereg_path), "prelock_sha256": PRELOCK_SHA,
        "reference_sha256": REFERENCE_SHA, "runner_sha256": file_hash(__file__),
        "dataset_version": prereg["dataset_version"], "universe": UNIVERSE,
        "trials": trials, "historical_trials": {"EDGE1": 708, "EDGE2": 10},
        "split": {"origin": ORIGIN.isoformat(), "exclusive_end": END.isoformat(),
                  "train_days": 365, "test_days": 90, "embargo_hours": 24, "folds": folds},
        "signal": {"warmup_bars": 300, "atr": "EDGE1 Wilder ATR14 at t-1",
                   "entry": "open t+1", "exit": "close t+h", "continuous_bars": True},
        "regime": {"atr": "_common.atr SMA14 at t and t-6", "minimum_contiguous_bars": 21,
                   "contraction": "atr(t) <= atr(t-6)", "missing": "fail_closed"},
        "portfolio": {"initial_equity": 1.0, "risk": "0.005 * equity at entry",
                      "risk_unit": "ATR14 at signal close", "size": "0.005 * equity / ATR14",
                      "max_open_long_positions": 3, "entry_tie_break": "preregistered universe order",
                      "mark_to_market": "H4 close", "notional_cap": None,
                      "warning": "notional exposure and implied leverage must be reported"},
        "cost": {"round_trip_fee_bps": 8, "slippage_bps_per_side": [1, 2, 3],
                 "fee_basis": "entry and exit fill notional", "funding": "last rate known at entry; missing zero and estimated; charge at exit"},
        "selection": "largest eligible OOS mean net R, tie by lowest trial ID",
        "gates": {"clusters": 100, "event_weeks": 30, "dsr": 0.90, "pbo": 0.20,
                  "max_drawdown_pct": 20, "net_r_positive_all_costs": True,
                  "baseline_difference_positive": True},
        "limitation": "DSR N=6 is conditional and does not correct 718 historical selections",
    }


def seal_manifest(path, manifest):
    """Create a new sealed manifest; never overwrite an existing lock."""
    payload = {"manifest": manifest, "sha256": digest(manifest)}
    data = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        Path(path).unlink(missing_ok=True)
        raise
    return payload["sha256"]


def verify_manifest(path):
    payload = json.loads(Path(path).read_text())
    if payload.get("sha256") != digest(payload.get("manifest")):
        raise ValueError("manifest hash mismatch")
    return payload["manifest"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    lock = sub.add_parser("lock")
    lock.add_argument("--prereg", required=True)
    lock.add_argument("--prelock", required=True)
    lock.add_argument("--reference", required=True)
    lock.add_argument("--output", required=True)
    sub.add_parser("run")
    args = parser.parse_args(argv)
    if args.command == "run":
        raise SystemExit("BLOCKED: study runner, snapshot verification, portfolio accounting and statistical gates are not implemented; no data accessed")
    print(seal_manifest(args.output, build_manifest(args.prereg, args.prelock, args.reference)))


if __name__ == "__main__":
    main()
