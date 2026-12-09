"""FX2 prereg: build/verify scripts/fx2-prereg.json and its locked (empty-returns) TrialLog. No backtest here.

  PYTHONPATH=. python scripts/fx2_prereg_lock.py build   # writes json (refuses if one exists)
  PYTHONPATH=. python scripts/fx2_prereg_lock.py verify
"""
import hashlib
import json
import sys
from pathlib import Path

from backend.app.fx2_research import P
from backend.app.research_validation import Trial, TrialLog

PATH = Path(__file__).with_name('fx2-prereg.json')
CUTOFF = 1768694400  # 2026-01-18T00:00:00Z, consumed holdout; rows >= CUTOFF never read
PRIOR = {'EDGE1': 708, 'EDGE2': 10, 'EDGE3': 6, 'PORT1_PORT2': 204, 'FX1': 9}  # 937 already includes the 9 FX1 trials
TRIALS = [
    {'id': 'A_kangaroo_zone', 'family': 'FX2_naked_forex', 'kind': 'kangaroo', 'd1': False, 'tf': 'H4', 'symbols': 'all11'},
    {'id': 'B_big_shadow_zone', 'family': 'FX2_naked_forex', 'kind': 'big_shadow', 'd1': False, 'tf': 'H4', 'symbols': 'all11'},
    {'id': 'C_last_kiss', 'family': 'FX2_naked_forex', 'kind': 'last_kiss', 'd1': False, 'tf': 'H4', 'symbols': 'all11'},
    {'id': 'D_last_kiss_d1', 'family': 'FX2_naked_forex', 'kind': 'last_kiss', 'd1': True, 'tf': 'H4', 'symbols': 'all11'},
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
        'name': 'FX2', 'labels': ['exploratory', 'paper_only'], 'live': False, 'touches_execution': False,
        'plan': 'plan.md (owner-approved; Naked Forex zone patterns on H4; N=941)',
        'params': P,
        'hypotheses': {
            'zone': 'fractal swing N=5 (confirmed after the 5th right bar closes), zone = level +/- 0.25*ATR14, valid 200 H4 bars; '
                    'DEVIATES from the book (hand-drawn zones, >=2 touches)',
            'mechanism': 'stop/take-profit orders cluster near price levels (Osler 2003) => reaction at zones; stop at the signal-candle '
                         'extreme makes R larger than FX1 so costs/R are smaller',
            'A_kangaroo_zone': 'one-sided long tail at zone; open+close in outer third, inside prior range, tail beyond prior 2 bars, prior bar <= 2 ATR',
            'B_big_shadow_zone': 'bar engulfs prior range, range > max of prior 5, close in outer 25%, extreme inside zone',
            'C_last_kiss': 'close beyond zone edge by >= 0.2 ATR, then within 12 bars a bar touches the edge (+/-0.1 ATR) and closes on the break side',
            'D_last_kiss_d1': 'C restricted to direction of D1 trend (close>SMA50 and SMA50>SMA50 10d ago). Chosen by mechanism '
                              '(continuation pattern), not by results.',
            'entry': 'stop order beyond signal-candle extreme, valid for the next H4 bar only; gap fills at the open',
            'stop': 'signal-candle extreme +/- 0.1*ATR14; R=|entry-stop| measured; skip R<0.5 or >3 ATR14',
            'target': 'nearest opposite zone edge (inset 0.1 ATR14); skip if <1R; fallback 2R only when no opposite zone in 200 bars; '
                      'time exit 12 H4 bars; stop checked before target (also on the entry bar)',
            'cost_filter': 'enter only if (entry-bar spread + round-turn commission)/R < 10%'},
        'trials': TRIALS, 'n_trials_fx2': len(TRIALS),
        'trial_count': {'prior': PRIOR, 'prior_total': n_prior, 'fx2': len(TRIALS), 'N': n_prior + len(TRIALS),
                        'method': 'EDGE1 708 + EDGE2 10 + EDGE3 6 + PORT1/PORT2 204 + FX1 9 = 937 (FX1 included) + FX2 4 = 941; '
                                  'hand count, trials correlated, selection bias NOT corrected'},
        'trial_set_sha256': sha([[t['id'], sha(t)] for t in TRIALS]),
        'trial_log_prelock_hash': log.locked_hash,
        'data': {'search_window': 'time < 1768694400 (2026-01-18Z) only; holdout consumed, never read or used to decide',
                 'cutoff_epoch': CUTOFF, 'source': '$RESEARCH_DATA_DIR/exness-public.sqlite (H4 11 pairs), bid+ask',
                 'evaluation': 'fixed rules, per calendar year; no parameter selection',
                 'validation': 'paper forward >= 90 days from lock date (180 recommended)'},
        'costs': {'spread': 'real bid/ask candles', 'commission': 'api/owner_declared via fx1_cost_collect.load_cost_table',
                  'swap': 'not charged (0), flat < 12 H4 bars but may cross rollover: disclosed', 'slippage': 'assumed; stress 0/1/2 bps/side',
                  'waterfall': ['gross', 'after_spread', 'after_commission', 'after_swap', 'after_slippage']},
        'criteria': {
            '1_gross': 'gross mean R > 0 and day-cluster t >= 2 on >= 100 clusters (fewer => underpowered, not pass)',
            '2_net': 'net mean R > 0 with cost-complete costs + 2 bps slippage',
            '3_gate': {'dsr_min': 0.90, 'dsr_N': n_prior + len(TRIALS), 'pbo_max': 0.20, 'max_dd_pct': 20},
            '4_robust': '>= 60% of calendar years positive; no single pair > 50% of PnL',
            'interpretation': 'gross>0 & net<0 => edge < cost; gross<=0 => no edge; fail is final, no waiver',
            'pre_stated': 'DSR>=0.90 at N=941 is expected to be near-unreachable; fail stands'},
        'unverified_vs_book': ['Big Shadow range threshold', 'Last Kiss stop rule (secondary sources conflict)', 'zone definition'],
        'resources': 'single core, <= ~0.8 GB, sequential per pair, read-only sqlite',
    }


def build():
    if PATH.exists():
        raise SystemExit('prereg exists; never rewrite')
    PATH.write_text(json.dumps(spec(), sort_keys=True, indent=2, ensure_ascii=False) + '\n')


def verify():
    s = json.loads(PATH.read_text())
    assert s == json.loads(json.dumps(spec(), ensure_ascii=False)), 'prereg drifted from generator'
    assert s['trial_count']['N'] == 941 and len(s['trials']) == 4 and len({t['id'] for t in s['trials']}) == 4
    assert s['trial_log_prelock_hash'] == trial_log().locked_hash
    assert s['data']['cutoff_epoch'] == CUTOFF
    return s['trial_set_sha256']


if __name__ == '__main__':
    {'build': build, 'verify': lambda: print(verify())}[sys.argv[1]]()
