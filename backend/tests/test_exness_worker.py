import os
from pathlib import Path
import subprocess
import sys


def test_worker_logging_emits_observations_and_suppresses_httpx_info():
    root = Path(__file__).resolve().parents[2]
    script = """
import logging
import signal
import threading
from bot import exness_worker

class Stopped:
    def is_set(self):
        return True

exness_worker.validate_mode = lambda: None
exness_worker.threading.Event = Stopped
exness_worker.signal.signal = lambda *args: None
exness_worker.worker_heartbeat = lambda enabled: None
exness_worker.main()
logging.getLogger("exness_feed").info("obs candle_first_write")
logging.getLogger("httpx").info("HTTP_INFO_SENTINEL")
"""
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=root, env=os.environ.copy(),
        capture_output=True, text=True, check=True,
    )
    assert "obs candle_first_write" in result.stderr
    assert "HTTP_INFO_SENTINEL" not in result.stderr
