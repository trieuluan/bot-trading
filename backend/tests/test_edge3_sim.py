import unittest
from dataclasses import replace
from app.market import Candle
from scripts.edge3_sim import H4, events, simulate, trade_r


def candles():
    result = [Candle(i * H4, 100, 101, 99, 100, 1) for i in range(310)]
    result[300] = Candle(300 * H4, 100, 101, 89, 90, 1)
    return result


def row(symbol, start=0, end=2*H4, price=100, exit_price=102):
    return {'symbol': symbol, 'start': start, 'end': end, 'entry': price,
            'exit': exit_price, 'atr': 2, 'marks': tuple((t, exit_price if t == end else price) for t in range(start+H4, end+1, H4))}


class SimulationTests(unittest.TestCase):
    def test_closed_signal_next_open_and_horizon(self):
        data = candles()
        found = events('X', data, 'dist_sma20', 3, as_of=310*H4)
        signal = next(e for e in found if e['signal'] == 301*H4)
        self.assertEqual((signal['start'], signal['end']), (301*H4, 304*H4))
        self.assertEqual(signal['entry'], data[301].open)
        self.assertEqual(signal['exit'], data[303].close)
        self.assertTrue(signal['funding_estimated'])
        with self.assertRaises(ValueError):
            events('X', data, 'dist_sma20', 3, as_of=309*H4)

    def test_b0_boundary_is_strict(self):
        data = candles()
        for offset, expected in ((1e-7, False), (-1e-7, True)):
            value = 100 - 120/19 + offset
            data[300] = Candle(300*H4, 100, 101, value, value, 1)
            found = events('X', data, 'dist_sma20', 3, as_of=310*H4)
            self.assertEqual(any(e['signal'] == 301*H4 for e in found), expected)

    def test_no_future_and_gap(self):
        data = candles()
        before = events('X', data[:304], 'dist_sma20', 3, as_of=304*H4)
        changed = data[:304] + [replace(c, close=99) for c in data[304:]]
        after = events('X', changed, 'dist_sma20', 3, as_of=310*H4)
        self.assertEqual(before, [e for e in after if e['end'] <= 304*H4])
        gap = data[:302] + data[303:]
        self.assertFalse(any(e['signal'] == 301*H4 for e in events('X', gap, 'dist_sma20', 3, as_of=310*H4)))

    def test_r_and_slippage(self):
        expected = ((102*(1-.0001)) - (100*(1+.0001)) - .0004*(102*(1-.0001)+100*(1+.0001))) / 2
        self.assertAlmostEqual(trade_r(100, 102, 2), expected)
        self.assertGreater(trade_r(100, 102, 2, 1), trade_r(100, 102, 2, 2))
        self.assertGreater(trade_r(100, 102, 2, 2), trade_r(100, 102, 2, 3))

    def test_max_three_and_weekly_equity(self):
        result = simulate([row(s) for s in ('D','B','A','C')])
        self.assertEqual([t['symbol'] for t in result['trades']], ['A','B','C'])
        self.assertTrue(all(t['size'] == .0025 for t in result['trades']))
        self.assertAlmostEqual(result['equity'][-1][1], 1 + 3*.005*trade_r(100, 102, 2))
        self.assertEqual(len(result['weekly_returns']), 1)
        self.assertAlmostEqual(result['weekly_returns'][0][1], result['equity'][-1][1]-1)
        self.assertGreater(result['max_drawdown'], 0)

    def test_missing_mark_and_unordered(self):
        e = row('A')
        e['marks'] = ((e['end'], e['exit']),)
        with self.assertRaises(ValueError):
            simulate([e])
        data = candles()
        data[4] = data[3]
        with self.assertRaises(ValueError):
            events('X', data, 'dist_ema20', 6, as_of=310*H4)


if __name__ == '__main__':
    unittest.main()
