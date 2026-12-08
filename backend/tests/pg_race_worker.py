"""Subprocess body for the PostgreSQL race test. argv: start_at_epoch, ledger_path, close_offset_candles, strategy_symbol."""
import fcntl
import json
import sys
import time
from datetime import datetime, timezone

from backend.app import runner
from backend.tests.test_runner import CLOSE, H4, SIZE, candles

start_at, ledger, offset, symbol = float(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4]

class FileBroker:
    """Shared across processes via an append-only ledger; submit is idempotent by key."""
    stop_capable = True
    def find_order(self, key):
        with open(ledger) as f:
            return {"broker_order_id": "b", "stop_attached": True} if any(row.strip() == key for row in f) else None
    def submit(self, key, *a):
        with open(ledger, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(key + "\n")
        return {"status": "accepted", "broker_order_id": "b", "stop_attached": True}
    def close(self, *a):
        return {"net_pnl": 1.0, "source": "t"}

while time.time() < start_at:
    pass
close = CLOSE + offset * H4
res = runner.process_close(venue="mexc", account="a", symbol=symbol, strategy="donchian_ts_momentum", timeframe=H4,
                           candle_close=close, candles=candles(), mode="paper", broker=FileBroker(), size=SIZE,
                           equity=10000, equity_at=datetime.fromtimestamp(close, timezone.utc), now=CLOSE + 10)
print(json.dumps(res))
