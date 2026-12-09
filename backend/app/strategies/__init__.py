"""Pure, offline strategy evaluation. Timestamps are UTC epoch seconds.

Candle.time is the opening time. Context supplies as_of, interval, config and
capabilities. Strategies never submit orders; execution and portfolio risk are
independent gates. Config and plugins are trusted application code, not paths.
"""
import copy
import hashlib
import importlib
import json
import math

# ponytail: Add reviewed internal modules here; external plugin paths are unsupported.
# Relative to this package: works as backend.app.strategies (container, /app on path) and app.strategies (tests).
MODULES = (".blocks", ".donchian_ts_momentum", ".ema_pullback", ".bb_squeeze_breakout", ".rsi2_mean_reversion")


def discover():
    registry = {}
    for name in MODULES:
        module = importlib.import_module(name, __package__)
        if (not isinstance(module.id, str) or not module.id or
                not isinstance(module.version, str) or not module.version or
                not isinstance(module.requires, (tuple, list)) or
                any(not isinstance(x, str) or not x for x in module.requires) or
                not isinstance(module.config_schema, dict) or not callable(module.evaluate)):
            raise ValueError(f"invalid plugin: {name}")
        if module.id in registry:
            raise ValueError(f"duplicate strategy id: {module.id}")
        registry[module.id] = module
    return registry


def config_hash(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def evaluate(candles, context, filter_block=None):
    """Evaluate closed candles; optional filter receives only as-of snapshots.

    Filter returns {passed: bool, reason: str, as_of: int}. It cannot change
    strategy prices or features. Missing risk inputs prevent a ready result.
    """
    result = {"state": "invalid", "checklist": [], "entry": None, "SL": None, "TP": None, "size": None}
    try:
        config = context["config"]
        if type(config) is not dict or type(config.get("version")) is not int or config["version"] != 1:
            return result
        digest = config_hash(config)
        plugin = discover()[config["strategy"]]
        as_of, interval = context["as_of"], context["interval"]
        if type(as_of) is not int or type(interval) is not int or interval <= 0 or not candles:
            return result
        previous = None
        for candle in candles:
            t = candle.time
            values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
            if (type(t) is not int or t % interval or t + interval > as_of or
                (previous is not None and t != previous + interval) or
                any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in values) or
                candle.low <= 0 or candle.volume < 0 or candle.low > min(candle.open, candle.close) or
                candle.high < max(candle.open, candle.close)):
                return result
            previous = t
        result.update(config=copy.deepcopy(config), config_hash=digest, strategy_version=plugin.version,
                      input_as_of=candles[-1].time + interval, block_version=plugin.version)
        if as_of >= candles[-1].time + 2 * interval:
            result["state"] = "unavailable"
            return result
        capabilities = context.get("capabilities", {})
        for name in plugin.requires:
            capability = capabilities.get(name)
            if (not isinstance(capability, dict) or capability.get("value") is None or
                type(capability.get("as_of")) is not int or capability["as_of"] > as_of):
                result["state"] = "unavailable"
                return result
        decision = plugin.evaluate(tuple(candles), copy.deepcopy(context))
        if decision.get("state") not in ("no_signal", "unavailable", "invalid", "ready"):
            return result
        result.update(decision)
        if result["state"] == "ready" and filter_block is not None:
            verdict = filter_block(copy.deepcopy({"as_of": as_of, "checklist": result["checklist"]}))
            if (not isinstance(verdict, dict) or type(verdict.get("passed")) is not bool or
                not isinstance(verdict.get("reason"), str) or type(verdict.get("as_of")) is not int or verdict["as_of"] > as_of):
                result["state"] = "invalid"
            else:
                result["checklist"].append({"id": "filter", "passed": verdict["passed"], "observed": verdict["passed"],
                                            "expected": True, "reason": verdict["reason"], "as_of": verdict["as_of"]})
                if not verdict["passed"]:
                    result["state"] = "no_signal"
        if result["state"] == "ready":
            entry, stop, target, size = (result[k] for k in ("entry", "SL", "TP", "size"))
            side = result.get("side")
            if (side not in ("long", "short") or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0 for x in (entry, stop, size)) or
                (target is not None and (isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(target) or target <= 0)) or
                (side == "long" and (stop >= entry or (target is not None and target <= entry))) or
                (side == "short" and (stop <= entry or (target is not None and target >= entry)))):
                result["state"] = "invalid"
        if result["state"] != "ready":
            result.update(entry=None, SL=None, TP=None, size=None)
        return result
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, ZeroDivisionError):
        result.update(state="invalid", entry=None, SL=None, TP=None, size=None)
        return result
