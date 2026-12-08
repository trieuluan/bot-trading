import json
from types import SimpleNamespace

from backend.app.forex_entry_policy import entry_node, levels
from scripts.forex_shadow_study import (
    entry_pair_report,
    observe_entry_pairs,
    open_study,
    replay_entry_pair,
    store,
)


def candle(stamp, *, open_price=100.0, close=100.0, low=98.0, high=101.0):
    return SimpleNamespace(time=stamp, open=open_price, close=close, low=low, high=high)


def market_setup(setup_id):
    signal = {
        "symbol": "NZDUSD", "strategy": "hast4_fixture", "side": "short",
        "stop": 105.0, "target": 85.0, "candle_time": 900, "available_at": 1800,
        "htf_ast_v2": True, "shadow_only": True, "generated": True,
        "exit_policy": "fixed_structural", "management_frame": "H1",
        "htf_structure": {"atr": 3.0, "level": 100.0, "invalidation": 105.0,
                          "target_reason": "H1 swing", "setup_time": 0},
    }
    signal["entry_policy"] = levels(signal, candle(900), entry_node("market"))
    return {
        "setup_id": setup_id, "confirm_time": 900, "recorded_at": 1801, "strategy": signal["strategy"],
        "strategy_version": "fixture", "side": "short", "signal": signal,
        "condition": {"point_digits": 3, "quote_currency": "USD"},
        "costs": {"verified": True, "commission_per_unit": 0, "slippage_bps": 0},
    }


def test_entry_pair_is_prospective_and_uses_closed_m15_confirmation(tmp_path):
    db = open_study(tmp_path / "shadow.db")
    sample = market_setup("pair")
    quotes = {("NZDUSD", 900): {"bid": candle(900)}}
    observe_entry_pairs(db, [("NZDUSD", market_setup("expired"))], quotes, 1920, 1800)
    observe_entry_pairs(db, [("NZDUSD", market_setup("historical"))], quotes, 1810, 1802)
    observe_entry_pairs(db, [("NZDUSD", sample)], quotes, 1805, 1800)
    observe_entry_pairs(db, [("NZDUSD", sample)], quotes, 1810, 1800)
    (key, encoded), = db.execute("SELECT id, data FROM entry_pairs")
    pair = json.loads(encoded)
    assert pair["observed_at"] == 1805
    assert pair["signal"] == sample["signal"]

    # A low crossing the level is insufficient. The next candle closes below it.
    bars = [candle(1800, low=97.0), candle(2700, close=97.8, low=97.0),
            candle(3600, open_price=98.0, close=86.0, low=84.0)]
    assert "stop_trigger_break" not in replay_entry_pair(pair, bars, bars, [], 3599)["results"]
    result = replay_entry_pair(pair, bars, bars, [], 4500)
    assert result["complete"]
    assert result["results"]["market"]["entry_time"] == 1800
    assert result["results"]["stop_trigger_break"]["confirmed_at"] == 3600
    assert result["results"]["stop_trigger_break"]["entry_time"] == 3600
    store(db, "entry_pairs", key, result, update=True)
    report = entry_pair_report(db)
    assert report["comparable"] == 1
    assert report["arms"]["market"]["fills"] == report["arms"]["stop_trigger_break"]["fills"] == 1


def test_entry_pair_counts_valid_no_fill_as_zero_but_excludes_missing_data(tmp_path):
    db = open_study(tmp_path / "shadow.db")
    sample = market_setup("pair")
    observe_entry_pairs(db, [("NZDUSD", sample)], {("NZDUSD", 900): {"bid": candle(900)}}, 1805, 1800)
    key, encoded = db.execute("SELECT id, data FROM entry_pairs").fetchone()
    pair = json.loads(encoded)
    assert not replay_entry_pair(pair, [], [], [], 7200)["complete"]
    missing = replay_entry_pair(pair, [], [], [], 1800 + 26 * 3600)
    store(db, "entry_pairs", key, missing, update=True)
    assert entry_pair_report(db)["inconclusive"] == 1

    bars = [candle(stamp, high=106.0) for stamp in (1800, 2700, 3600, 4500, 5400)]
    result = replay_entry_pair(pair, bars, bars, [], 6300)
    assert result["results"]["stop_trigger_break"]["reason"] == "stop_close_not_confirmed"
    store(db, "entry_pairs", key, result, update=True)
    report = entry_pair_report(db)
    assert report["comparable"] == 1
    assert report["arms"]["market"]["mean_r_per_setup"] == -1
    assert report["arms"]["stop_trigger_break"]["mean_r_per_setup"] == 0
