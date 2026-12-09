import unittest

from app.risk_admission import AdmissionRejected, Exposure, check_admission, currency_legs


def ex(sym, side='long'):
    return Exposure(sym, side, 10, 1000)

def chk(rows, cand, **kw):
    return check_admission(10000, rows, cand, {}, 0, 14400, cluster='currency', **kw)

class CurrencyCluster(unittest.TestCase):
    def test_legs(self):
        self.assertEqual(currency_legs('EURUSD'), (('EUR', 1), ('USD', -1)))
        self.assertIsNone(currency_legs('BTC_USDT'))

    def test_shared_currency_same_direction_blocked(self):
        rows = [ex('EURUSD'), ex('EURJPY'), ex('EURGBP')]  # long EUR x3
        with self.assertRaises(AdmissionRejected) as c:
            chk(rows, ex('EURCHF'))
        self.assertIn('currency', str(c.exception))
        # long GBPUSD + short USDCAD(=long CAD? no: short USD) share short-USD with long EURUSD
        rows = [ex('EURUSD'), ex('GBPUSD'), ex('AUDUSD')]  # short USD x3
        with self.assertRaises(AdmissionRejected):
            chk(rows, ex('NZDUSD'))

    def test_opposite_leg_and_unrelated_not_blocked(self):
        rows = [ex('EURUSD'), ex('GBPUSD'), ex('AUDUSD')]
        chk(rows, ex('NZDUSD', 'short'))  # long USD, opposite of short-USD crowd; NZD leg alone
        chk(rows, ex('USDJPY'))           # long USD, opposite of short-USD
        chk([ex('EURUSD'), ex('EURJPY'), ex('EURGBP')], ex('AUDCAD'))  # no shared currency
        chk([ex('EURUSD'), ex('EURJPY')], ex('EURGBP'))                # third on EUR is allowed

    def test_unknown_symbol_and_mode_rejected(self):
        with self.assertRaises(AdmissionRejected):
            chk([], ex('BTC_USDT'))
        with self.assertRaises(AdmissionRejected):
            check_admission(10000, [], ex('A'), {}, 0, 14400, cluster='x')

    def test_default_mode_unchanged(self):
        rows = [ex('A'), ex('B'), ex('C')]
        with self.assertRaises(AdmissionRejected) as c:
            check_admission(10000, rows, ex('D'), {}, 0, 14400)
        self.assertIn('BTC-beta', str(c.exception))

class MexcUnchanged(unittest.TestCase):
    def test_explicit_btc_beta_equals_default(self):
        from app.portfolio_research import run_portfolio
        from app.portfolio_simulator import Bar
        bars = [Bar(t, s, (100 + t / 9e4,) * 4, (100 + t / 9e4,) * 4, 1, 1, .01, .01, 100, 0, 0, .1, 'futures')
                for t in range(0, 14400 * 40, 14400) for s in ('BTC_USDT', 'ETH_USDT')]
        kw = dict(bar_seconds=14400, grid='events', halt_on_missing_mark=False)
        a, b = run_portfolio(bars, **kw), run_portfolio(bars, cluster='btc_beta', **kw)
        self.assertEqual((a['curve'], a['trades'], a['rejected']), (b['curve'], b['trades'], b['rejected']))
