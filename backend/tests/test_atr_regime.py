import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from app import strategies
from app.market import Candle
from app.strategies.atr_regime import H4, filter_block, snapshot


def candles(spreads):
    return [Candle(i * H4, 100, 100 + spread, 100 - spread, 100, 1)
            for i, spread in enumerate(spreads)]


class AtrRegimeTests(unittest.TestCase):
    def test_regimes_and_21_candle_warmup(self):
        flat = candles([1] * 21)
        result = snapshot(flat, 21 * H4)
        self.assertEqual((result.current, result.previous, result.regime, result.as_of),
                         (2, 2, "contraction", 21 * H4))
        self.assertIsNone(snapshot(flat[:-1], 20 * H4))
        expanded = snapshot(candles([1] * 15 + [2] * 6), 21 * H4)
        self.assertAlmostEqual(expanded.current, 20 / 7)
        self.assertEqual((expanded.previous, expanded.regime), (2, "expansion"))
        contracted = snapshot(candles([2] * 15 + [1] * 6), 21 * H4)
        self.assertLess(contracted.current, contracted.previous)
        self.assertEqual(contracted.regime, "contraction")

    def test_timestamps_and_invalid_inputs(self):
        data = candles([1] * 21)
        self.assertIsNotNone(snapshot(data, 22 * H4 - 1))
        invalid = [
            (data, 22 * H4),
            (data, 21 * H4 - 1),
            (data + [Candle(21 * H4, 100, 101, 99, 100, 1)], 21 * H4),
            (data[:10] + data[11:], 21 * H4),
            (data + [data[-1]], 22 * H4),
            (data[:-1] + [Candle(20 * H4 + 1, 100, 101, 99, 100, 1)], 22 * H4),
            (data[:-1] + [Candle(20 * H4, 100, float('nan'), 99, 100, 1)], 21 * H4),
            (candles([0] * 21), 21 * H4),
            (data, True),
            (None, 21 * H4),
            (data[:-1] + [Candle(20 * H4, 100, 101, 99, 100, -1)], 21 * H4),
            (data[:-1] + [Candle(20 * H4, 100, 99, 98, 100, 1)], 21 * H4),
        ]
        for values, as_of in invalid:
            with self.subTest(values=values, as_of=as_of):
                self.assertIsNone(snapshot(values, as_of))

    def test_true_range_uses_previous_close(self):
        data = candles([1] * 21)
        data[-1] = Candle(20 * H4, 110, 111, 109, 110, 1)
        result = snapshot(data, 21 * H4)
        self.assertAlmostEqual(result.current, 37 / 14)
        self.assertEqual(result.previous, 2)

    def test_adapter_fails_closed_and_preserves_strategy(self):
        data = candles([1] * 21)
        snap = snapshot(data, 21 * H4)
        plugin = SimpleNamespace(version="1", requires=(), evaluate=lambda c, x: {
            "state": "ready", "checklist": [], "entry": 100, "SL": 99,
            "TP": 102, "size": 1, "side": "long"})
        context = {"as_of": 21 * H4, "interval": H4, "config": {"version": 1, "strategy": "test"}}
        with patch.object(strategies, "discover", return_value={"test": plugin}):
            baseline = strategies.evaluate(data, context)
            passed = strategies.evaluate(data, context, filter_block(snap, "contraction"))
            for key in ("state", "entry", "SL", "TP", "size", "side"):
                self.assertEqual(passed[key], baseline[key], key)
            blocked = strategies.evaluate(data, context, filter_block(snap, "expansion"))
            self.assertEqual(blocked["state"], "no_signal")
            self.assertIsNone(blocked["entry"])
        for bad, as_of in ((None, 21 * H4), (snap, 20 * H4), (snap, 22 * H4),
                           (replace(snap, current=float('nan')), 21 * H4)):
            with self.subTest(snapshot=bad, as_of=as_of):
                verdict = filter_block(bad, "contraction")({"as_of": as_of, "checklist": []})
                self.assertEqual(verdict, {"passed": False, "reason": "atr_regime_unavailable", "as_of": as_of})
        with self.assertRaises(ValueError):
            filter_block(snap, "other")


if __name__ == "__main__":
    unittest.main()
