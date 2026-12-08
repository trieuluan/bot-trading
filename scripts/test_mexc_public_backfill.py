import sqlite3
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import mexc_public_backfill as m


class BackfillTest(unittest.TestCase):
    def test_backfill_bounds_pagination_and_idempotence(self):
        db = sqlite3.connect(':memory:')
        m.init(db)
        calls = []

        def getter(path, params):
            calls.append((path, params.copy()))
            if '/kline/' in path:
                step = m.INTERVALS[params['interval']]
                times = [0, step, step * 2]
                return ({k: times if k == 'time' else [1, 2, 3] for k in ('time', 'open', 'high', 'low', 'close', 'vol', 'amount')}, path, 'hash')
            page = params['page_num']
            return ({'currentPage': page, 'pageSize': 100, 'totalPage': 2, 'resultList': [{'symbol': 'BTC_USDT', 'settleTime': (200 if page == 1 else 100) * 1000, 'fundingRate': .01}]}, path, 'hash')

        for _ in range(2):
            m.backfill(db, 100, 86400 * 2, ('BTC',), getter)
        self.assertEqual(db.execute('SELECT count(*) FROM candles').fetchone()[0], 3)
        self.assertEqual(db.execute('SELECT count(*) FROM funding').fetchone()[0], 2)
        self.assertEqual(sum('/funding' in p for p, _ in calls), 4)
        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_retry_and_nonretryable_error(self):
        error = HTTPError('url', 429, 'rate limit', {}, None)
        with patch.object(m.time, 'sleep') as sleep, patch.object(m, 'urlopen', side_effect=[error, HTTPError('url', 403, 'blocked', {}, None)]) as request:
            with self.assertRaises(HTTPError):
                m.fetch('/x', {}, retries=5)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(sleep.call_count, 2)

    def test_rejects_inconsistent_candles(self):
        db = sqlite3.connect(':memory:')
        m.init(db)
        def getter(path, params):
            return ({'time': [1], 'open': [], 'high': [], 'low': [], 'close': [], 'vol': [], 'amount': []}, path, 'hash')
        with self.assertRaises(ValueError):
            m.backfill(db, 0, 86400, ('BTC',), getter)


if __name__ == '__main__':
    unittest.main()
