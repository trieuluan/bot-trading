import importlib.util
from pathlib import Path

p = Path(__file__).resolve().parents[2] / "scripts" / "fx1_prereg_lock.py"
s = importlib.util.spec_from_file_location("fx1p", p)
m = importlib.util.module_from_spec(s)
s.loader.exec_module(m)


def test_prereg_locked_and_consistent():
    assert len(m.verify()) == 64
    log = m.trial_log()
    assert len(log) == 9 and log.locked_hash
    import pytest
    with pytest.raises(ValueError):
        log.add(m.Trial(trial_id="x", config_hash="y"))
