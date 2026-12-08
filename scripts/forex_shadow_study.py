"""Record prospective Forex shadow signals and comparisons without submitting orders."""

import argparse
import hashlib
import json
import logging
import math
import os
import sqlite3
import time
from collections import defaultdict, deque
from pathlib import Path

from sqlalchemy import select, text, tuple_

from backend.app.db import ExnessEntryIntent, ExnessExecutionState, Session, WorkspaceCandle
from backend.app.exness_feed import WORKSPACE
from backend.app.forex_entry_policy import entry_node, levels
from backend.app.forex_entry_replay import run
from backend.app.forex_htf_v4 import ledger_path
from backend.app.forex_symbols import configured_symbols

POLL_SECONDS = 5
RISK_MAX_AGE = 60
PRIOR_WEIGHT = 10
POLICY_VERSION = "bayes_10_same_ready_batch_v1"
TERMINAL = {"resolved", "excluded", "expired", "ambiguous"}
STUDY_PATH = Path("/study/forex-shadow-study.sqlite3")
ENTRY_PAIR_VERSION = "nzdusd_short_market_vs_stop_m15_v1"
ENTRY_PAIR_ARMS = ("market", "stop_trigger_break")
ENTRY_PAIR_NO_FILL = {
    "entry_expired", "stop_close_not_confirmed", "setup_invalidated", "poor_rr",
    "sl_too_tight", "sl_too_wide", "session_close_near", "stop_inside_spread",
    "next_open_outside_stop",
}


def encode(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True)


def identity(symbol, sample):
    return encode([symbol, sample["setup_id"], sample["strategy"]])


def features(symbol, sample):
    nodes = sample["tree"]["root"]["children"]
    return [nodes[1]["family"], sample["signal"]["entry_policy"]["policy"],
            sample["signal"]["exit_policy"], symbol]


def win_score(group, history, cutoff):
    """Use disjoint groups and only labels available before the signal."""
    wins, counts = [0] * 4, [0] * 4
    for known_at, other, won in history:
        if known_at >= cutoff:
            continue
        bucket = 0
        if other[:2] == group[:2]:
            bucket = 1 + (other[2] == group[2]) + (other[2:] == group[2:])
        wins[bucket] += won
        counts[bucket] += 1
    probability = (wins[0] + 1) / (counts[0] + 2)
    for won, count in zip(wins[1:], counts[1:]):
        probability = (won + PRIOR_WEIGHT * probability) / (count + PRIOR_WEIGHT)
    return probability, counts


def risk_at(history, cutoff):
    for observed_at, snapshot in reversed(history):
        verified = snapshot.get("verified_at", 0)
        if not (observed_at <= cutoff and 0 <= cutoff - verified <= RISK_MAX_AGE):
            continue
        day = snapshot.get("live_risk_day", {})
        try:
            drawdown = 100 * (1 - float(snapshot["broker"]["account_state"]["equity"])
                              / float(day["initial_equity"]))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
        if day.get("day") == cutoff // 86400 and math.isfinite(drawdown):
            limit = float(os.environ["EXNESS_LIVE_MAX_DAILY_DRAWDOWN_PCT"])
            halted = bool(day.get("halted")) or drawdown >= limit
            return {"observed_at": observed_at, "verified_at": verified, "drawdown_pct": drawdown,
                    "daily_limit_pct": limit, "halted": halted,
                    "reason": "daily_drawdown" if halted else None}
    return {"halted": None, "reason": "risk_snapshot_unavailable"}


def compare_batch(rows, observed_at):
    """Rank only setups observed together while their entry windows are still open."""
    ranked = sorted(rows, key=lambda row: (-row["score"], row["id"]))
    ids = [row["id"] for row in ranked]
    batch_id = hashlib.sha256(encode([POLICY_VERSION, ids]).encode()).hexdigest()
    random_pick = min(ids, key=lambda key: hashlib.sha256(f"{batch_id}/{key}".encode()).digest())
    return {"id": batch_id, "observed_at": observed_at, "ranks": ids,
            "score_pick": ids[0], "random_pick": random_pick}


def open_study(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS signals (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outcomes (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS labels (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS captures (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS live_decisions (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS entry_pairs (id TEXT PRIMARY KEY, data TEXT NOT NULL);
    """)
    return db


def store(db, table, key, data, *, update=False):
    conflict = "DO NOTHING"
    if update:
        conflict = f"DO UPDATE SET data=excluded.data WHERE {table}.data<>excluded.data"
    db.execute(f"INSERT INTO {table} VALUES (?, ?) ON CONFLICT(id) {conflict}", (key, encode(data)))


def observe_entry_pairs(db, entries, candles, now, started_at):
    """Record the same live-assigned setup prospectively under two shadow entry policies."""
    for symbol, sample in entries:
        signal = sample["signal"]
        market = signal["entry_policy"]
        if (symbol != "NZDUSD" or sample["side"] != "short" or market["policy"] != "market"
                or not sample["costs"].get("verified") or sample["recorded_at"] < started_at
                or not market["available_at"] <= now < market["expires_at"]):
            continue
        candle = candles.get((symbol, sample["confirm_time"]), {}).get("bid")
        if candle is None:
            continue
        key = encode([ENTRY_PAIR_VERSION, symbol, sample["setup_id"], sample["side"]])
        try:
            stop = levels(signal, candle, entry_node("stop_trigger_break"))
        except ValueError as exc:
            policies = {"market": market}
            results = {"stop_trigger_break": {"status": "excluded", "reason": str(exc)}}
        else:
            policies = {"market": market, "stop_trigger_break": stop}
            results = {}
        store(db, "entry_pairs", key, {
            "version": ENTRY_PAIR_VERSION, "setup_id": sample["setup_id"], "symbol": symbol,
            "strategy": sample["strategy"], "strategy_version": sample["strategy_version"],
            "observed_at": now, "signal": signal, "condition": sample["condition"],
            "costs": sample["costs"], "policies": policies, "results": results, "complete": False,
        })


def replay_entry_pair(pair, bids, asks, hours, now):
    start = pair["signal"]["available_at"]
    results = dict(pair["results"])
    for arm, policy in pair["policies"].items():
        if arm in results:
            continue
        result = run({**pair["signal"], "entry_policy": policy}, bids, asks, bids, hours,
                     pair["condition"], pair["costs"], now, duration=900, normalized=True)
        # Allow late candle backfill before freezing an incomplete label.
        if result["status"] not in TERMINAL or result.get("reason") == "replay_data_gap":
            if now < start + 26 * 3600:
                continue
            result = {"status": "excluded", "reason": "candle_coverage_incomplete"}
        results[arm] = {k: result[k] for k in ("status", "reason", "confirmed_at", "entry_time",
                        "entry", "label_available_at", "net_r_ex_swap", "resolution_seconds") if k in result}
    return {**pair, "results": results, "complete": len(results) == len(ENTRY_PAIR_ARMS)}


def settle_entry_pairs(db, now):
    rows = [(key, json.loads(value)) for key, value in db.execute(
        "SELECT id, data FROM entry_pairs WHERE json_extract(data, '$.complete') = 0")]
    if not rows:
        return
    oldest = min(pair["signal"]["available_at"] for _, pair in rows)
    with Session() as session:
        if session.bind.dialect.name == "postgresql":
            session.execute(text("SET TRANSACTION READ ONLY"))
        candles = list(session.scalars(select(WorkspaceCandle).where(
            WorkspaceCandle.workspace_id == WORKSPACE, WorkspaceCandle.symbol == "NZDUSD",
            WorkspaceCandle.timeframe.in_(("15m", "1h")), WorkspaceCandle.time >= oldest - 4 * 86400,
            WorkspaceCandle.time < now,
        ).order_by(WorkspaceCandle.time)))
    bids = [bar for bar in candles if bar.timeframe == "15m" and bar.price_type == "bid"]
    asks = [bar for bar in candles if bar.timeframe == "15m" and bar.price_type == "ask"]
    hours = [bar for bar in candles if bar.timeframe == "1h" and bar.price_type == "bid"]
    for key, pair in rows:
        updated = replay_entry_pair(pair, bids, asks, hours, now)
        if updated != pair:
            store(db, "entry_pairs", key, updated, update=True)


def entry_pair_value(result):
    if result["status"] == "resolved":
        value = result.get("net_r_ex_swap")
        if isinstance(value, (int, float)) and math.isfinite(value):
            return value
    if result.get("reason") in ENTRY_PAIR_NO_FILL:
        return 0.0
    return None


def entry_pair_report(db):
    summary = {"version": ENTRY_PAIR_VERSION, "observed": 0, "pending": 0, "comparable": 0,
               "inconclusive": 0, "arms": {arm: {"net_r": 0.0, "fills": 0} for arm in ENTRY_PAIR_ARMS}}
    for value, in db.execute("SELECT data FROM entry_pairs"):
        pair = json.loads(value)
        if pair["version"] != ENTRY_PAIR_VERSION:
            continue
        summary["observed"] += 1
        if not pair["complete"]:
            summary["pending"] += 1
            continue
        values = {arm: entry_pair_value(pair["results"][arm]) for arm in ENTRY_PAIR_ARMS}
        if any(value is None for value in values.values()):
            summary["inconclusive"] += 1
            continue
        summary["comparable"] += 1
        for arm, value in values.items():
            summary["arms"][arm]["net_r"] += value
            summary["arms"][arm]["fills"] += pair["results"][arm]["status"] == "resolved"
    for metrics in summary["arms"].values():
        count = summary["comparable"]
        metrics["mean_r_per_setup"] = metrics["net_r"] / count if count else None
    return summary


def snapshot_and_market(account, candle_keys, start):
    with Session() as session:
        if session.bind.dialect.name == "postgresql":
            session.execute(text("SET TRANSACTION READ ONLY"))
        state = session.get(ExnessExecutionState, account)
        snapshot = state.snapshot if state and state.snapshot.get("account_mode") == "real" else {}
        candles = {}
        if candle_keys:
            rows = session.scalars(select(WorkspaceCandle).where(
                    WorkspaceCandle.workspace_id == WORKSPACE, WorkspaceCandle.timeframe == "15m",
                    tuple_(WorkspaceCandle.symbol, WorkspaceCandle.time).in_(candle_keys)))
            for bar in rows:
                candles.setdefault((bar.symbol, bar.time), {})[bar.price_type] = bar
        intents = session.scalars(select(ExnessEntryIntent).where(
            ExnessEntryIntent.account == account, ExnessEntryIntent.available_at >= start
        ))
        decisions = {(row.symbol, row.setup_id, row.strategy): {
            "status": row.status, "reason": row.snapshot.get("reason"),
            "reason_code": row.snapshot.get("reason_code"), "updated_at": row.updated_at.timestamp(),
        } for row in intents}
        return snapshot, candles, decisions


def collect(db, account, symbols, started_at, risks, ledgers, signatures, entry_pair_started_at):
    now = time.time()
    for symbol in symbols:
        path = ledger_path(account, symbol)
        try:
            stat = path.stat()
            signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if signatures.get(symbol) != signature:
                ledgers[symbol] = json.loads(path.read_text())
                signatures[symbol] = signature
        except FileNotFoundError:
            continue
    known_ids = {row[0] for row in db.execute("SELECT id FROM signals")}
    entries, fresh = {}, {}
    for symbol, ledger in ledgers.items():
        capture = ledger.get("last_capture") or {}
        if capture.get("at", 0) >= started_at:
            store(db, "captures", encode([symbol, capture["time"], capture["status"]]),
                  {"symbol": symbol, **capture})
        for sample in ledger["samples"]:
            if not sample.get("live_assigned") or not sample["signal"].get("entry_policy"):
                continue
            key = identity(symbol, sample)
            entries[key] = (symbol, sample)
            if key not in known_ids and sample["recorded_at"] >= started_at:
                fresh[key] = (symbol, sample)

    pair_candidates = [item for item in entries.values()
                       if item[0] == "NZDUSD" and item[1]["recorded_at"] >= entry_pair_started_at
                       and item[1]["signal"]["entry_policy"]["expires_at"] > now]
    candle_keys = {(symbol, sample["confirm_time"])
                   for symbol, sample in (*fresh.values(), *pair_candidates)}
    snapshot, quotes, decisions = snapshot_and_market(account, candle_keys, max(started_at, now - 86400))
    now = time.time()
    observe_entry_pairs(db, pair_candidates, quotes, now, entry_pair_started_at)
    risks.append((now, snapshot))
    while risks and risks[0][0] < now - 900:
        risks.popleft()

    journal = {(row.get("symbol"), row.get("time"), row.get("selected")): row
               for row in snapshot.get("journal", [])}
    for key, (symbol, sample) in entries.items():
        label_at = sample.get("label_available_at")
        net_r = sample.get("net_r_ex_swap")
        if (sample["status"] == "resolved" and label_at is not None and label_at <= now
                and isinstance(net_r, (int, float)) and math.isfinite(net_r)):
            # Existing labels seed the study. New labels are usable from first observation.
            known_at = label_at if label_at < started_at and sample["recorded_at"] < started_at else now
            store(db, "labels", key, [known_at, features(symbol, sample), net_r > 0])
        if key not in known_ids and key not in fresh:
            continue
        if sample["status"] in TERMINAL:
            store(db, "outcomes", key, {
                field: sample.get(field) for field in ("status", "reason", "entry_time", "label_available_at",
                                                        "net_r_ex_swap", "resolution_seconds")
            }, update=True)
        decision = decisions.get((symbol, sample["setup_id"], sample["strategy"]))
        record = journal.get((symbol, sample["confirm_time"], sample["strategy"]))
        if decision or record:
            store(db, "live_decisions", key, {
                "intent": decision, "journal": {
                    field: record.get(field) for field in ("outcome", "reason", "at", "events")
                } if record else None,
            }, update=True)

    if not fresh:
        return
    history = [json.loads(value) for (value,) in db.execute("SELECT data FROM labels")]
    for key, (symbol, sample) in fresh.items():
        signal = sample["signal"]
        group = features(symbol, sample)
        score, counts = win_score(group, history, signal["available_at"])
        quote = quotes.get((symbol, sample["confirm_time"]), {})
        spread = quote["ask"].close - quote["bid"].close if quote.keys() >= {"bid", "ask"} else None
        risk = risk_at(risks, sample["recorded_at"])
        entry = signal["entry_policy"]
        row = {"id": key, "symbol": symbol, "setup_id": sample["setup_id"], "strategy": sample["strategy"],
               "strategy_version": sample["strategy_version"], "features": group, "score": score,
               "sample_counts": counts, "score_version": POLICY_VERSION, "side": sample["side"],
               "candle_time": sample["confirm_time"], "available_at": signal["available_at"],
               "recorded_at": sample["recorded_at"], "first_observed_at": now,
               "expires_at": entry["expires_at"], "status_at_observation": sample["status"],
               "spread": spread if spread is not None and spread >= 0 else None,
               "spread_source": "M15 bid/ask close", "costs": {
                   field: sample["costs"].get(field) for field in ("commission_per_unit", "slippage_bps")
               }, "risk": risk}
        store(db, "signals", key, row)
    stamps = {sample["signal"]["available_at"] for _, sample in fresh.values()}
    eligible = defaultdict(list)
    for key, (_, sample) in entries.items():
        signal = sample["signal"]
        stamp = signal["available_at"]
        if (stamp in stamps and sample["status"] in {"waiting", "pending"}
                and stamp <= now < signal["entry_policy"]["expires_at"]):
            saved = db.execute("SELECT data FROM signals WHERE id=?", (key,)).fetchone()
            if saved:
                eligible[stamp].append(json.loads(saved[0]))
    for stamp, rows in eligible.items():
        batch = compare_batch(rows, now)
        store(db, "batches", batch["id"], {**batch, "available_at": stamp, "keep_halt_pick": None,
                                           "risk": risk_at(risks, now), "policy_version": POLICY_VERSION})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry-pairs-report", action="store_true",
                        help="Report the prospective NZDUSD entry comparison as JSON.")
    if parser.parse_args().entry_pairs_report:
        with sqlite3.connect(f"{STUDY_PATH.as_uri()}?mode=ro", uri=True) as db:
            print(encode(entry_pair_report(db)))
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    account = os.environ["EXNESS_ACCOUNT_ID"]
    symbols = configured_symbols()
    db = open_study(STUDY_PATH)
    entry_pair_start_key = f"started_at:{ENTRY_PAIR_VERSION}"
    with db:
        db.execute("INSERT OR IGNORE INTO metadata VALUES ('started_at', ?)", (str(int(time.time())),))
        db.execute("INSERT OR IGNORE INTO metadata VALUES ('policy_version', ?)", (POLICY_VERSION,))
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?, ?)", (entry_pair_start_key, str(time.time())))
    settings = dict(db.execute("SELECT key, value FROM metadata"))
    if settings["policy_version"] != POLICY_VERSION:
        raise RuntimeError("Shadow study policy changed; start a separate study")
    started_at = int(settings["started_at"])
    entry_pair_started_at = float(settings[entry_pair_start_key])
    risks, ledgers, signatures = deque(), {}, {}
    last_pair_poll = 0
    logging.info("Forex shadow study active for %d symbols, policy %s", len(symbols), POLICY_VERSION)
    logging.info("Prospective entry comparison active: %s", ENTRY_PAIR_VERSION)
    while True:
        try:
            with db:
                collect(db, account, symbols, started_at, risks, ledgers, signatures, entry_pair_started_at)
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('last_poll_at', ?)", (str(int(time.time())),))
            now = int(time.time())
            if now - last_pair_poll >= 60:
                with db:
                    settle_entry_pairs(db, now)
                last_pair_poll = now
        except Exception as exc:
            logging.error("Shadow study poll failed: %s", type(exc).__name__)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
