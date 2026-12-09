import unittest
from scripts.edge3_eval import DAY, clusters, evaluate, evaluate_gates, folds_for


def event(start, end, symbol='A', r=1):
    return {'signal': start, 'start': start, 'end': end, 'symbol': symbol, 'r': r}


class EvalTests(unittest.TestCase):
    def test_full_folds_and_crossing(self):
        origin = 0
        boundary = 365*DAY
        rows = [event(boundary-DAY*2, boundary-DAY), event(boundary+1, boundary+2),
                event(boundary+90*DAY-1, boundary+90*DAY+1), event(boundary+90*DAY+1, boundary+90*DAY+2)]
        fs = folds_for(rows, origin=origin, end=boundary+180*DAY-1)
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0].test, (1,))
        self.assertEqual(fs[0].train, (0,))

    def test_transitive_clusters_across_symbols(self):
        cs = clusters([event(1, 3, 'A'), event(2, 5, 'B'), event(4, 6, 'C'), event(8, 9, 'D')])
        self.assertEqual(len(cs), 2)
        self.assertEqual(len(cs[0].members), 3)

    def test_gates_and_insufficient(self):
        m = dict(clusters=100, event_weeks=30, dsr=.9, pbo=.2, max_drawdown_pct=20,
                 mean_r_1=.1, mean_r_2=.1, mean_r_3=.1, baseline_difference=.01)
        self.assertEqual(evaluate_gates(m)['status'], 'pass')
        m['pbo'] = .21
        self.assertEqual(evaluate_gates(m)['status'], 'fail')
        m['pbo'] = None
        self.assertEqual(evaluate_gates(m)['status'], 'insufficient')

    def test_empty_returns_insufficient_and_six_ids(self):
        ids = [str(i) for i in range(1, 7)]
        out = evaluate({k: [] for k in ids}, {k: [] for k in ids}, origin=0,
                       end=550*DAY, config_hashes={k: k for k in ids})
        self.assertEqual(len(out['trials']), 6)
        self.assertTrue(all(r['gate']['status'] == 'insufficient' for r in out['trials'].values()))
        self.assertEqual(len({len(row) for row in out['weekly_returns'].values()}), 1)
        with self.assertRaises(ValueError):
            evaluate({}, {}, origin=0, end=550*DAY, config_hashes={})


if __name__ == '__main__':
    unittest.main()
