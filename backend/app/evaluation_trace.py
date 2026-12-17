"""Explicit persistence boundary for pure strategy evaluations; caller owns transaction."""

import copy
import json
import math
from uuid import uuid4

from .db import EvaluationTrace

FEATURES = (
    "atr",
    "atr_regime",
    "er_h4",
    "bandwidth",
    "cost_to_risk",
    "funding",
    "currency_strength",
    "utc_session",
    "btc_correlation",
    "macro_safe",
    "candle_quality",
    "structure_quality",
    "confluence_quality",
    "setup_quality_q",
)
STRING_FEATURES = ("utc_session", "atr_regime")


def _number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def feature_snapshot(as_of, features):
    """Only retain explicitly supplied, already-known features and their provenance."""
    result = {}
    for name in FEATURES:
        item = features.get(name)
        if item is None:
            result[name] = {"value": None, "as_of": None, "source": None, "missing": True}
            continue
        if not isinstance(item, dict):
            raise ValueError("invalid feature")
        timestamp, source, value = item.get("as_of"), item.get("source"), item.get("value")
        if type(timestamp) is not int or timestamp > as_of or not isinstance(source, str) or not source:
            raise ValueError("invalid feature provenance")
        if value is not None and not (
            _number(value) or (name in STRING_FEATURES and isinstance(value, str) and value)
        ):
            raise ValueError("invalid feature value")
        result[name] = {"value": value, "as_of": timestamp, "source": source, "missing": value is None}
    return result


def persist_evaluation(
    session,
    *,
    as_of,
    market,
    mode,
    symbol,
    evaluation,
    features=None,
    strategy=None,
    blocked_reason=None,
    would_block=None,
    planned=None,
    order_id=None,
    evaluation_id=None,
):
    if type(as_of) is not int or any(not isinstance(v, str) or not v for v in (market, mode, symbol)):
        raise ValueError("invalid evaluation metadata")
    if evaluation.get("state") not in ("ready", "no_signal", "unavailable", "invalid", "blocked"):
        raise ValueError("invalid evaluation state")
    input_as_of = evaluation.get("input_as_of")
    if input_as_of is not None and (type(input_as_of) is not int or input_as_of > as_of):
        raise ValueError("invalid input timestamp")
    checklist = []
    for check in evaluation.get("checklist", []):
        timestamp = check.get("as_of")
        if timestamp is not None and (type(timestamp) is not int or timestamp > as_of):
            raise ValueError("invalid checklist timestamp")
        checklist.append(
            {
                key: copy.deepcopy(check.get(key))
                for key in ("id", "passed", "observed", "expected", "reason", "as_of")
            }
        )
    if planned is None and evaluation.get("state") == "ready" and evaluation.get("entry") is not None:
        planned = {
            "side": evaluation.get("side"),
            "entry": evaluation.get("entry"),
            "stop": evaluation.get("SL"),
            "target": evaluation.get("TP"),
        }
    snapshot = {
        "version": 1,
        "state": evaluation["state"],
        "input_as_of": input_as_of,
        "strategy_information_start": evaluation.get("strategy_information_start"),
        "information_start": evaluation.get("information_start"),
        "information_windows": evaluation.get("information_windows"),
        "information_missing": evaluation.get("information_missing"),
        "checklist": checklist,
        "entry": evaluation.get("entry"),
        "stop": evaluation.get("SL"),
        "target": evaluation.get("TP"),
        "size": evaluation.get("size"),
        "side": evaluation.get("side"),
        "blocked_reason": blocked_reason,
        "would_block": list(would_block or []),
        "planned": copy.deepcopy(planned),
        "label": evaluation.get("label"),
        "features": feature_snapshot(as_of, features or {}),
    }
    # Reject non-JSON and non-finite data before it reaches storage.
    json.dumps(snapshot, allow_nan=False)
    trace = EvaluationTrace(
        id=evaluation_id or str(uuid4()),
        as_of=as_of,
        market=market,
        mode=mode,
        symbol=symbol,
        strategy=strategy,
        strategy_version=evaluation.get("strategy_version"),
        config_hash=evaluation.get("config_hash"),
        snapshot=snapshot,
        order_id=order_id,
    )
    session.add(trace)
    return trace


def label_closed_order(trace, *, order_id, status, closed_at, net_pnl, initial_risk, source):
    """Label only a linked closed order with known net PnL and initial monetary risk."""
    if (
        status != "closed"
        or not order_id
        or trace.order_id != order_id
        or type(closed_at) is not int
        or closed_at < trace.as_of
    ):
        raise ValueError("invalid closed order linkage")
    if not _number(net_pnl) or not _number(initial_risk) or initial_risk <= 0 or not isinstance(source, str) or not source:
        raise ValueError("invalid label inputs")
    r = net_pnl / initial_risk
    if not math.isfinite(r):
        raise ValueError("invalid R multiple")
    label = {
        "version": 1,
        "r_multiple": r,
        "outcome": "win" if r > 0 else "loss" if r < 0 else "breakeven",
        "closed_at": closed_at,
        "source": source,
    }
    if trace.label is not None and trace.label != label:
        raise ValueError("closed order label already recorded")
    trace.label = label
    return label


def label_shadow_trace(
    trace,
    *,
    closed_at,
    r_multiple,
    exit_price=None,
    reason=None,
    source="shadow_counterfactual",
):
    """Label an unexecuted trace via counterfactual replay; never mix with broker/paper fills."""
    if trace.order_id is not None or type(closed_at) is not int or closed_at < trace.as_of:
        raise ValueError("shadow label only allowed for unexecuted traces after as_of")
    if not _number(r_multiple) or not isinstance(source, str) or not source:
        raise ValueError("invalid shadow label inputs")
    label = {
        "version": 1,
        "r_multiple": float(r_multiple),
        "outcome": "win" if r_multiple > 0 else "loss" if r_multiple < 0 else "breakeven",
        "closed_at": closed_at,
        "exit_price": float(exit_price) if _number(exit_price) else None,
        "reason": reason,
        "source": source,
    }
    if trace.label is not None and trace.label != label:
        raise ValueError("shadow label already recorded")
    trace.label = label
    return label
