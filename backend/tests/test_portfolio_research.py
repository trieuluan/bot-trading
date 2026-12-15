import json
import unittest
from unittest.mock import patch

from app.market import Candle
from app.portfolio_research import TRADERS, run_portfolio, run_trials, selected, summarize
from app.portfolio_simulator import Bar


class SelectorTests(unittest.TestCase):
    def test_equal_and_random_are_reproducible(self):
        t = 1736121600
        self.assertEqual(selected('equal', t, []), frozenset(TRADERS))
        self.assertEqual(selected('random', t, [], 4), selected('random', t + 3600, [], 4))
        self.assertEqual(len({next(iter(selected('random', t, [], i))) for i in range(100)}), 4)

    def test_102_trials_deterministic_and_failures_registered(self):
        bars = [Bar(t, 'BTC_USDT', (100, 101, 99, 100), (100, 101, 99, 100),
                    1, 1, .01, .01, 100, 0, 0, .1, 'futures') for t in (0, 900, 1800)]
        log1, results1 = run_trials(bars)
        log2, results2 = run_trials(bars)
        self.assertEqual(len(log1), 102)
        self.assertEqual(log1.locked_hash, log2.locked_hash)
        self.assertEqual(json.dumps(results1, sort_keys=True), json.dumps(results2, sort_keys=True))
        with patch('app.portfolio_research.run_portfolio', side_effect=ValueError('fixture')):
            failed, _ = run_trials(bars)
        self.assertEqual(len(failed), 102)
        self.assertTrue(all(t.status == 'failed' for t in failed))

    def test_week_boundary_and_missing_mark(self):
        monday = 1736121600
        curve = [{'timestamp': t, 'equity': 100 + (t - monday) / 604800}
                 for t in range(monday, monday + 604800 + 1, 900)]
        report = summarize(curve)
        self.assertEqual(report['weekly'][0]['status'], 'ok')
        self.assertAlmostEqual(report['weekly'][0]['return'], .01)
        del curve[100]
        report = summarize(curve)
        self.assertEqual(report['weekly'][0]['status'], 'unavailable')
        self.assertEqual(report['coverage']['missing_marks'], 1)

    def test_missing_bar_is_unavailable_even_when_flat(self):
        bars = [Bar(t, 'BTC_USDT', (100, 101, 99, 100), (100, 101, 99, 100),
                    1, 1, .01, .01, 100, 0, 0, .1, 'futures') for t in (0, 900, 2700, 3600)]
        result = run_portfolio(bars)
        points = {row['timestamp']: row['equity'] for row in result['curve']}
        self.assertIsNone(points[1800])
        self.assertGreater(result['coverage']['missing_marks'], 0)

    def test_h4_closed_candle_reaches_plugin(self):
        bars = [Bar(t, 'BTC_USDT', (100, 101, 99, 100), (100, 101, 99, 100),
                    1, 1, .01, .01, 100, 0, 0, .1, 'futures') for t in range(0, 14400 * 25, 900)]
        result = run_portfolio(bars)
        self.assertGreater(result['plugin_audit']['blocks'].get('no_signal', 0), 0)
        self.assertGreater(result['plugin_audit']['donchian_ts_momentum'].get('no_signal', 0), 0)

    def test_exness_signal_uses_bid_and_missing_quote_does_not_bridge_history(self):
        bars = [Bar(t, 'EURUSD', (100, 101, 99, 100), (102, 103, 101, 102),
                    1, 1, .01, .01, 100, 0, 0, .1, 'forex') for t in (0, 28800)]
        observed = []

        def capture(history, context):
            if context['interval'] == 14400:
                observed.append([(c.time, c.close) for c in history])
            return {'state': 'no_signal'}

        with patch('app.portfolio_research.evaluate', side_effect=capture):
            run_portfolio(bars, bar_seconds=14400, grid='events', session_tolerance=345600,
                          cluster='currency')
        self.assertTrue(observed)
        self.assertTrue(all(rows[-1][1] == 100 for rows in observed))
        self.assertTrue(all(len(rows) == 1 for rows in observed))

    def test_exness_regular_weekend_preserves_history(self):
        from datetime import datetime, timezone
        start = int(datetime(2025, 1, 3, 20, tzinfo=timezone.utc).timestamp())
        bars = [Bar(t, 'EURUSD', (100, 101, 99, 100), (102, 103, 101, 102),
                    1, 1, .01, .01, 100, 0, 0, .1, 'forex') for t in (start, start + 172800)]
        observed = []

        def capture(history, context):
            if context['interval'] == 14400:
                observed.append(len(history))
            return {'state': 'no_signal'}

        with patch('app.portfolio_research.evaluate', side_effect=capture):
            run_portfolio(bars, bar_seconds=14400, grid='events', session_tolerance=345600,
                          cluster='currency')
        self.assertIn(2, observed)

    def test_regime_uses_only_previous_closed_days(self):
        monday = 1736121600
        rows = [Candle(monday - (200 - i) * 86400, 1, 2, 1, 1 + i / 1000, 0) for i in range(200)]
        self.assertEqual(selected('regime', monday, rows), frozenset(('donchian_ts_momentum', 'ema_pullback')))
        self.assertEqual(selected('regime', monday, rows[:-1]), frozenset())
        stale = [Candle(c.time - 86400, c.open, c.high, c.low, c.close, c.volume) for c in rows]
        self.assertEqual(selected('regime', monday, stale), frozenset())
        rows.append(Candle(monday, 1, 1, 1, 0.1, 0))
        self.assertEqual(selected('regime', monday + 86400, rows), frozenset(('donchian_ts_momentum', 'ema_pullback')))


class PluginPnl(unittest.TestCase):
    def test_split(self):
        from app.portfolio_research import plugin_pnl
        def t(s, pnl, c):
            return {'strategy': s, 'pnl': pnl, 'closed_at': c}
        res = {'trades': [t('ema_pullback', 10, 1700000000), t('ema_pullback', -4, 1700100000), t('rsi2_mean_reversion', -2, 1800000000)],
               'curve': [{'timestamp': 1, 'equity': 100.0}, {'timestamp': 1700050000, 'equity': 90.0}, {'timestamp': 1700200000, 'equity': 95.0}],
               'positions': {}}
        out = plugin_pnl(res, 100.0)
        self.assertEqual((out['plugins']['ema_pullback']['net'], out['plugins']['ema_pullback']['max_dd']), (6, 4))
        self.assertEqual(out['plugins']['ema_pullback']['dd_window_pnl'], 10)
        self.assertEqual(out['plugins']['rsi2_mean_reversion']['by_year']['2027']['trades'], 1)
        self.assertEqual(out['total_net'], 4)

if __name__ == '__main__':
    unittest.main()
