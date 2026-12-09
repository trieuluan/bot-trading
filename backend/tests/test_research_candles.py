import os
import sqlite3
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

from app.market import Candle
from app.research_candles import data_dir, resample, store


def make(start, count):
    return [Candle(start + i * 900, i + 10, i + 12, i + 9, i + 11, 2) for i in range(count)]


class ResearchCandlesTest(unittest.TestCase):
    def test_data_dir_env_override(self):
        with unittest.mock.patch.dict(os.environ, {'RESEARCH_DATA_DIR': '/tmp/rd-x'}):
            self.assertEqual(data_dir(), Path('/tmp/rd-x'))

    def test_aggregate_gap_closed_and_duplicates(self):
        bars = make(0, 96)
        self.assertEqual(resample(bars, 86400, as_of=86400), [Candle(0, 10, 107, 9, 106, 192)])
        self.assertEqual(len(resample(bars, 14400, as_of=86400)), 6)
        self.assertEqual(resample(bars, 86400, as_of=86399), [])
        self.assertEqual(resample(bars[:30] + bars[31:], 86400, as_of=86400), [])
        self.assertEqual(resample(make(900, 16), 14400, as_of=20000), [])
        with self.assertRaises(ValueError):
            resample(bars + bars[:1], 86400, as_of=86400)

    def test_forex_weekend_and_dst_not_filled(self):
        start = int(datetime(2024, 3, 10, tzinfo=timezone.utc).timestamp())
        bars = make(start, 96)
        self.assertEqual(len(resample(bars, 86400, as_of=start + 86400)), 1)
        self.assertEqual(resample(bars[:50], 86400, as_of=start + 86400), [])

    def test_idempotency_and_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'research.sqlite'
            args = dict(source='test', symbol='X', price_type='bid', version='v1', seconds=14400, as_of=14400)
            bars = make(0, 16)
            self.assertEqual(store(path, candles=bars, **args), 1)
            self.assertEqual(store(path, candles=bars, **args), 1)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM candles').fetchone()[0], 1)
            bars[0] = Candle(0, 11, 12, 9, 11, 2)
            with self.assertRaises(ValueError):
                store(path, candles=bars, **args)


if __name__ == '__main__':
    unittest.main()
