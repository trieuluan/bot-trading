import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import portfolio_run as P
import app.portfolio_research as research


def test_exness_build_and_actual_trial_runner(tmp_path, monkeypatch):
    monkeypatch.setattr(P, 'ART', tmp_path)
    monkeypatch.setattr(P, 'TRIAL_CONFIGS', [('random', 0)])
    (tmp_path / 'portfolio2-manifest-B.json').write_text('{}')
    rows = [['ec', 'EURUSD', side, t, *ohlc] for t in (0, 14400, 28800)
            for side, ohlc in [('bid', (100, 101, 99, 100)), ('ask', (101, 102, 100, 101))]]
    data = P.build_exness(rows)
    assert len(data['bars']) == 3
    results, _, _, options = P.run_venue('exness', data, None)
    assert options['scheduled_forex'] is True
    assert results['random:0']['status'] == 'ok'
    assert json.loads((tmp_path / 'portfolio2-results-exness.json').read_text())['trials']
    missing = P.build_exness([r for r in rows if not (r[2] == 'ask' and r[3] == 14400)])
    assert missing['missing_quote_ts']['EURUSD'] == {14400}
    results, _, _, _ = P.run_venue('exness', missing, None)
    assert results['random:0']['status'] == 'failed'
    assert results['random:0']['quote_coverage']['bar_missing_quote'] == 1
    both = P.build_exness([r for r in rows if r[3] != 14400])
    assert both['missing_both_ts']['EURUSD'] == {14400}
    results, _, _, _ = P.run_venue('exness', both, None)
    assert results['random:0']['status'] == 'failed'
    assert results['random:0']['quote_coverage']['bar_missing_both'] == 1
    monkeypatch.setattr(P, 'TRIAL_CONFIGS', [('equal', 0)])
    results, special, _, _ = P.run_venue('exness', both, None)
    assert results['equal:0']['status'] == 'failed' and not special
    monkeypatch.setattr(P, 'TRIAL_CONFIGS', [('random', 0)])
    monkeypatch.setitem(P.COSTS, 'exness', {**P.COSTS['exness'], 'contract_size': {'fx': 1, 'XAUUSD': 1}})
    both = P.build_exness([r for r in rows + [r[:1] + ['GBPUSD'] + r[2:] for r in rows] if r[3] != 14400])
    monkeypatch.setattr(research, 'selected', lambda *args: set(research.TRADERS))
    monkeypatch.setattr(research, 'evaluate', lambda history, ctx: {
        'state': 'ready', 'side': 'long', 'SL': 95, 'TP': 110} if ctx['as_of'] == 14400 else {'state': 'no_signal'})
    results, special, _, _ = P.run_venue('exness', both, None)
    assert not special and results['random:0']['status'] == 'failed'
    assert results['random:0']['quote_coverage']['candidate_missing_entry_quote'] == 2
    assert results['random:0']['quote_coverage']['candidate_missing_conversion'] == 0
    assert results['random:0']['quote_coverage']['bar_missing_both'] == 2
    assert results['random:0']['quote_coverage']['bar_missing_conversion'] == 0
    conversion_rows = [r[:1] + ['EURJPY'] + r[2:] for r in rows]
    conversion_rows += [['ec', 'USDJPY', side, t, *ohlc] for t in (0, 28800)
                        for side, ohlc in [('bid', (100, 101, 99, 100)), ('ask', (101, 102, 100, 101))]]
    missing_conversion = P.build_exness(conversion_rows)
    results, _, _, _ = P.run_venue('exness', missing_conversion, None)
    assert results['random:0']['status'] == 'failed'
    assert results['random:0']['quote_coverage']['candidate_missing_conversion'] == 1
    assert results['random:0']['quote_coverage']['bar_missing_both'] == 1
    assert results['random:0']['quote_coverage']['bar_missing_conversion'] == 1
    monkeypatch.undo()
    monkeypatch.setattr(P, 'ART', tmp_path)
    monkeypatch.setattr(P, 'TRIAL_CONFIGS', [('random', 0)])
    conversion = [r[:1] + ['EURJPY'] + r[2:] for r in rows]
    missing_conv = P.build_exness(conversion)
    assert len(missing_conv['missing_conv_ts']['EURJPY']) == 3
    results, _, _, _ = P.run_venue('exness', missing_conv, None)
    assert results['random:0']['status'] == 'failed'
    assert results['random:0']['quote_coverage']['bar_missing_conversion'] == 3
    from datetime import datetime, timezone
    friday = int(datetime(2025, 1, 3, 20, tzinfo=timezone.utc).timestamp())
    weekend = [['ec', 'EURUSD', side, t, *ohlc] for t in (friday, friday + 172800)
               for side, ohlc in [('bid', (100, 101, 99, 100)), ('ask', (101, 102, 100, 101))]]
    closed = P.build_exness(weekend)
    assert closed['dropped'] == 0
    results, _, _, _ = P.run_venue('exness', closed, None)
    assert results['random:0']['status'] == 'ok'
