"""FX1 prereg: build/verify scripts/fx1-prereg.json and its locked (empty-returns) TrialLog. No backtest here.

  PYTHONPATH=. python scripts/fx1_prereg_lock.py build   # writes json (refuses if one exists)
  PYTHONPATH=. python scripts/fx1_prereg_lock.py verify
"""
import hashlib
import json
import sys
from pathlib import Path

from backend.app.research_validation import Trial, TrialLog

PATH = Path(__file__).with_name('fx1-prereg.json')
CUTOFF = 1768694400  # 2026-01-18T00:00:00Z, consumed holdout; rows >= CUTOFF never read
PRIOR = {'EDGE1': 708, 'EDGE2': 10, 'EDGE3': 6, 'PORT1_PORT2': 204}
H1 = {'family': 'H1_asia_london_breakout', 'tf': 'M15', 'symbols': 'all11'}
TRIALS = [
    {**H1, 'id': f'H1_w{w}_t{t}', 'params': {'entry_window_hours': w, 'target_R': t}}
    for w in (2, 3) for t in (1.5, 2.0)
] + [
    {'family': 'H2_asia_range_mean_reversion', 'tf': 'M15', 'symbols': 'all11', 'id': f'H2_b{b}_s{s}',
     'params': {'band_sd': b, 'stop_sd': s}} for b, s in ((2.0, 1.0), (2.0, 1.5), (2.5, 1.0))
] + [
    {'family': 'H3_swap_carry_gross_only', 'tf': 'H4', 'symbols': 'all11', 'id': f'H3_k{k}', 'params': {'k': k}}
    for k in (3, 2)
]


def sha(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def trial_log():
    log = TrialLog(Trial(trial_id=t['id'], config_hash=sha(t), notes='prelock: returns filled at run time against same ids/hashes')
                   for t in TRIALS)
    log.lock()
    return log


def spec():
    n_prior = sum(PRIOR.values())
    log = trial_log()
    return {
        'name': 'FX1', 'labels': ['exploratory', 'paper_only'], 'live': False, 'touches_execution': False,
        'plan': 'plan.md (owner-approved 2026-12-09; N=937, H3 gross only, raw-spread demo)',
        'hypotheses': {
            'H1_asia_london_breakout': {
                'mechanism': 'Thin Asian liquidity builds a range; London open brings real order flow, breakouts continue only if range >> spread.',
                'range': 'M15 high/low from 09:00 Asia/Tokyo to 08:00 Europe/London same day (DST-aware ZoneInfo, no hardcoded UTC)',
                'entry': 'M15 close beyond range within entry_window_hours after 08:00 London',
                'stop': 'opposite range boundary; R=|entry-stop| measured; skip if range < 3x median spread of that hour (A1 table) or > 2.5*ATR14(H1)',
                'exit': 'target_R or 16:00 London, whichever first; one trade per pair per day'},
            'H2_asia_range_mean_reversion': {
                'mechanism': 'Thin Asian-session flow lacks direction; price reverts to the mean inside the range unless spread eats the amplitude.',
                'entry': 'fade touch of Bollinger(20, band_sd) on M15 between Tokyo 09:00 and London 08:00; exclude 21:00-23:00 UTC rollover',
                'stop': 'stop_sd * SD(20) beyond entry (R measured)', 'target': 'middle band', 'exit': 'forced flat before London 08:00'},
            'H3_swap_carry_gross_only': {
                'mechanism': 'Swap proxies rate differential; long high-yield/short low-yield basket earns carry with crash risk.',
                'rules': 'H4, weekly rebalance, top-k long / bottom-k short by swap net of spread, vol-scaled, stop 3*ATR14(D1), report net USD delta',
                'label': 'gross only, swap net chưa đáng tin (swap_snapshot_constant, units_unverified)',
                'scope': 'only criterion 1 (gross) evaluated; no net conclusion, no paper promotion on net'}},
        'trials': TRIALS, 'n_trials_fx1': len(TRIALS),
        'trial_count': {'prior': PRIOR, 'prior_total': n_prior, 'fx1': len(TRIALS), 'N': n_prior + len(TRIALS),
                        'method': 'EDGE1 708 + EDGE2 10 + EDGE3 6 + PORT1/PORT2 204 + FX1 9 = 937; hand count, some trials correlated, conservative approximation; selection bias NOT corrected'},
        'trial_set_sha256': sha([[t['id'], sha(t)] for t in TRIALS]),
        'trial_log_prelock_hash': log.locked_hash,
        'data': {'search_window': 'time < 1768694400 (2026-01-18Z) only; holdout >= cutoff consumed, never read or used to decide',
                 'cutoff_epoch': CUTOFF, 'source': '$RESEARCH_DATA_DIR/exness-public.sqlite (H4 11 pairs, M15 11 pairs), bid+ask',
                 'evaluation': 'anchored walk-forward by calendar year, fixed rules, no parameter selection by year',
                 'validation': 'paper forward >= 90 days from lock date (180 recommended)'},
        'costs': {'spread': 'real bid/ask candles', 'commission': 'demo_api per-lot (2.5-3.5 USD/lot/side) via fx1_cost_collect.load_cost_table',
                  'swap': 'demo_api snapshot constant', 'slippage': 'assumed; stress 0/1/2 bps per side',
                  'waterfall': ['gross', 'after_spread', 'after_commission', 'after_swap', 'after_slippage'],
                  'report': 'gross PnL by pair and by plugin before costs, commission reported separately'},
        'criteria': {
            '1_gross': 'gross mean R > 0 and day/currency-cluster t >= 2 on >= 100 independent clusters (only criterion applied to H3)',
            '2_net': 'net mean R > 0 with cost-complete (api/owner_declared) costs + 2 bps slippage',
            '3_gate': {'dsr_min': 0.90, 'dsr_N': n_prior + len(TRIALS), 'pbo_max': 0.20, 'max_dd_pct': 20},
            '4_robust': '>= 60% of calendar years positive; no single pair > 50% of PnL',
            'interpretation': 'gross>0 & net<0 => edge < cost; gross<=0 => no edge; fail is final, no waiver',
            'pre_stated': 'DSR>=0.90 at N=937 is expected to be near-unreachable; fail stands'},
        'resources': 'single core, <= ~0.8 GB, sequential per pair, read-only sqlite',
        'code_lock': 'strategy/backtest code not written yet; its git hash is recorded in manifest A before first run and must postdate this file',
    }


def build():
    if PATH.exists():
        raise SystemExit('prereg exists; never rewrite')
    PATH.write_text(json.dumps(spec(), sort_keys=True, indent=2, ensure_ascii=False) + '\n')


def verify():
    s = json.loads(PATH.read_text())
    assert s == json.loads(json.dumps(spec(), ensure_ascii=False)), 'prereg drifted from generator'
    assert s['trial_count']['N'] == 937 and len(s['trials']) == 9 and len({t['id'] for t in s['trials']}) == 9
    assert s['trial_log_prelock_hash'] == trial_log().locked_hash
    assert s['data']['cutoff_epoch'] == CUTOFF
    return s['trial_set_sha256']


if __name__ == '__main__':
    {'build': build, 'verify': lambda: print(verify())}[sys.argv[1]]()
