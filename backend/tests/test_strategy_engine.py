from types import SimpleNamespace

import pytest

from app.market import Candle
from app import strategies


def candles():
    return [Candle(i * 60, 10, 11, 9, 10, 1) for i in range(5)]


def context():
    return {"as_of": 300, "interval": 60, "config": {"version": 1, "strategy": "blocks", "blocks": [
        {"id": "channel", "type": "donchian", "period": 3},
        {"id": "bands", "type": "bollinger", "period": 3},
        {"id": "average", "type": "ema", "period": 3},
        {"id": "range", "type": "atr", "period": 3},
    ]}}


def test_discovery_duplicate(monkeypatch):
    monkeypatch.setattr(strategies, "MODULES", ("app.strategies.blocks", "app.strategies.blocks"))
    with pytest.raises(ValueError, match="duplicate"):
        strategies.discover()


def test_input_and_determinism():
    first = strategies.evaluate(candles(), context())
    assert first == strategies.evaluate(candles(), context())
    assert first["state"] == "no_signal"
    assert strategies.evaluate(candles() + [candles()[-1]], context())["state"] == "invalid"
    assert strategies.evaluate(candles(), {**context(), "as_of": 240})["state"] == "invalid"
    assert strategies.evaluate(candles()[:-1], context())["state"] == "unavailable"
    assert strategies.evaluate(candles(), {**context(), "config": {"version": 2}})["state"] == "invalid"


def test_breakout_excludes_signal_candle():
    changed = candles()
    changed[-1] = Candle(240, 10, 50, 9, 40, 1)
    original = strategies.evaluate(candles(), context())
    result = strategies.evaluate(changed, context())
    assert result["checklist"][:2] == original["checklist"][:2]
    assert result["checklist"][0]["observed"] == {"upper": 11, "lower": 9}


def test_requires_and_filter(monkeypatch):
    plugin = SimpleNamespace(version="1", requires=("funding",), evaluate=lambda c, x: {
        "state": "ready", "checklist": [], "entry": 10, "SL": 9, "TP": 12, "size": 1, "side": "long"})
    monkeypatch.setattr(strategies, "discover", lambda: {"blocks": plugin})
    assert strategies.evaluate(candles(), context())["state"] == "unavailable"
    ctx = {**context(), "capabilities": {"funding": {"value": 0.01, "as_of": 300}}}
    baseline = strategies.evaluate(candles(), ctx)
    passed = strategies.evaluate(candles(), ctx, lambda features: {"passed": True, "reason": "ok", "as_of": features["as_of"]})
    assert all(passed[k] == baseline[k] for k in ("entry", "SL", "TP", "size", "state"))
    blocked = strategies.evaluate(candles(), ctx, lambda features: {"passed": False, "reason": "blocked", "as_of": features["as_of"]})
    assert blocked["state"] == "no_signal" and blocked["entry"] is None
    assert strategies.evaluate(candles(), {**ctx, "capabilities": {"funding": {"value": 1, "as_of": 301}}})["state"] == "unavailable"
