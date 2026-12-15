import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exness_public_backfill as m


def row(t, bid=(1.0, 1.2, 0.9, 1.1), spread=0.01, volume=5):
    iso = f'1970-01-01T{t // 3600:02d}:{t % 3600 // 60:02d}:00Z'
    ask = tuple(x + spread for x in bid)
    keys = ('open', 'high', 'low', 'close')
    return {'time': iso, 'volume': volume, 'bid': dict(zip(keys, bid)), 'ask': dict(zip(keys, ask))}


class ExnessBackfillTest(unittest.TestCase):
    def test_windows_skip_done_and_cover_range(self):
        size = m.CAP * 14400
        self.assertEqual(list(m.windows(0, size * 2 + 14400, 14400, {(0, size)})), [(size, 2 * size), (2 * size, 2 * size + 14400)])

    def test_parse_rejects_bad_data(self):
        self.assertEqual(len(m.parse_rows([row(0)], 0, 14400, 14400)), 2)
        for bad in (row(3600), row(0, bid=(1.0, 0.5, 0.9, 1.1)), row(0, spread=-0.1), row(0, volume=-1)):
            with self.assertRaises(ValueError):
                m.parse_rows([bad], 0, 14400, 14400)
        with self.assertRaises(ValueError):  # candle not closed within the window
            m.parse_rows([row(0)], 0, 7200, 14400)
        with self.assertRaises(ValueError):  # conflicting duplicate
            m.parse_rows([row(0), row(0, volume=9)], 0, 14400, 14400)

    def test_ingest_idempotent_and_atomic(self):
        db = sqlite3.connect(':memory:')
        m.init(db)
        record = {'from': 0, 'to': 14400, 'queried_at': 1, 'rows': [row(0)]}
        self.assertEqual(m.ingest(db, 'EURUSD', 'H4', record), 1)
        self.assertEqual(m.ingest(db, 'EURUSD', 'H4', record), 1)
        self.assertEqual(db.execute('select count(*) from candles').fetchone()[0], 2)
        self.assertEqual(db.execute('select count(*) from requests').fetchone()[0], 1)
        with self.assertRaises(ValueError):
            m.ingest(db, 'EURUSD', 'H4', {'from': 0, 'to': 14400, 'queried_at': 2, 'rows': [row(3600)]})
        self.assertEqual(db.execute('select count(*) from requests').fetchone()[0], 1)

    def test_incomplete_windows_are_retried(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        m.init(db)
        m.ingest(db, 'EURUSD', 'M15', {'from': 0, 'to': 1800, 'queried_at': 1, 'rows': [row(0)]})
        self.assertEqual(m.completed_windows(db, 'EURUSD', 'M15'), set())
        m.ingest(db, 'EURUSD', 'M15', {'from': 0, 'to': 1800, 'queried_at': 2, 'rows': [row(900)]})
        self.assertEqual(m.completed_windows(db, 'EURUSD', 'M15'), {(0, 1800)})

    def test_empty_window_is_recorded_not_invented(self):
        db = sqlite3.connect(':memory:')
        m.init(db)
        self.assertEqual(m.ingest(db, 'EURUSD', 'M15', {'from': 0, 'to': 900, 'queried_at': 1, 'rows': []}), 0)
        self.assertEqual(db.execute('select count(*) from candles').fetchone()[0], 0)
        self.assertEqual(db.execute('select rows from requests').fetchone()[0], 0)
        self.assertEqual(m.completed_windows(db, 'EURUSD', 'M15'), set())
        self.assertEqual(list(m.windows(0, 900, 900, m.completed_windows(db, 'EURUSD', 'M15'))), [(0, 900)])


if __name__ == '__main__':
    unittest.main()
