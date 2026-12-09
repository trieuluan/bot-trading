"""FX4 prereg: build/verify scripts/fx4-prereg.json and its locked (empty-returns) TrialLog. No backtest here.

  PYTHONPATH=. python scripts/fx4_prereg_lock.py build   # writes json (refuses if one exists)
  PYTHONPATH=. python scripts/fx4_prereg_lock.py verify
"""
import hashlib
import json
import sys
from pathlib import Path

from backend.app.fx4_research import P
from backend.app.research_validation import Trial, TrialLog

PATH = Path(__file__).with_name('fx4-prereg.json')
CUTOFF = 1768694400  # 2026-01-18T00:00:00Z, consumed holdout; rows >= CUTOFF never read
PRIOR = {'EDGE1': 708, 'EDGE2': 10, 'EDGE3': 6, 'PORT1_PORT2': 204, 'FX1': 9, 'FX2': 4, 'FX3': 8}  # 949 = FX3 report N
TRIALS = [
    {'id': 'A_key_level_ob_limit', 'family': 'FX4_mtf_price_action', 'kind': 'key_level_ob_limit', 'symbols': 'all11'},
    {'id': 'B_mss_reversal_pair', 'family': 'FX4_mtf_price_action', 'kind': 'mss_reversal_pair', 'symbols': 'all11'},
    {'id': 'C_fake_break_fade', 'family': 'FX4_mtf_price_action', 'kind': 'fake_break_fade', 'symbols': 'all11'},
    {'id': 'D_pullback_runner_partial', 'family': 'FX4_mtf_price_action', 'kind': 'pullback_runner_partial', 'symbols': 'all11'},
]

def sha(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True, separators=(',', ':'), default=list).encode()).hexdigest()

def trial_log():
    log = TrialLog(Trial(trial_id=t['id'], config_hash=sha(t), notes='prelock: returns filled at run time against same ids/hashes')
                   for t in TRIALS)
    log.lock()
    return log

def spec():
    n_prior = sum(PRIOR.values())
    log = trial_log()
    return {
        'name': 'FX4', 'labels': ['exploratory', 'paper_only'], 'live': False, 'touches_execution': False,
        'plan': 'plan.md (owner-approved; multi-timeframe D1/H4 -> H1 -> M15 price action, medio-rules.md mechanisms)',
        'params': P,
        'hypotheses': {
            'common': 'D1 = bucket of H4 (6 bars/UTC day), H1 = bucket of M15 (4 bars), closed-bar only. H1/M15-dependent => sample from 2022-05. '
                      'Key level = fractal swing (N=3) extreme closed beyond by ONE candle with body >= 1.5*ATR(tf) and not reset by the next 3 bars '
                      '(staircase => no event). OB = body of last opposite-colour candle (<=10 bars) before the break, zone +/- 0.25*ATR_H1. '
                      'Numeric thresholds are FX4 specifications, NOT quotes from the videos.',
            'mechanism': 'orders cluster near levels (Osler 2003); break accepted by the market (continues) vs not accepted (retraces) '
                         '(medio #65); wide stops beyond the key level avoid the FX1 cost-eats-R failure (medio #66/#56).',
            'A_key_level_ob_limit': 'H4 key-level break = trend; H1 >=2 swings in trend direction since the break and no opposite H1 event; '
                                    'limit at unused OB edge, valid 8 M15; zone touched before placement => no order; stop = origin +/- 0.3 ATR_H1; '
                                    'target = post-break extreme (>=1.5R) else 2R; hold 80 M15',
            'B_mss_reversal_pair': 'D1 key-event state is the large wave; H1 key event against it (MSS of the small wave); M15 within 8 bars: '
                                   'strong close beyond previous bar (body>=50% range, no spinning top); stop order beyond the signal bar; '
                                   'stop = H1 event origin +/- 0.25 ATR_H1; target = origin of the small wave (min/max of last 3 swings), RR in [2.7,4] else skip; hold 48 M15',
            'C_fake_break_fade': 'H1 sweep beyond the H4 key level (origin) by >=0.1 ATR and H1 close back within 2 bars (not accepted); '
                                 'M15 strong engulfing at the level inside the sweep extreme; stop order; stop = sweep extreme +/- 0.5 ATR_H1; target 2R; hold 32 M15',
            'D_pullback_runner_partial': 'H4 key-level break; price pulls into OB zone, H1 closes hold it; M15 BOS of the pullback swing then limit at the '
                                         'broken swing (valid 8 M15); stop beyond pullback extreme +/- 0.3 ATR_H1; 60% off at 1.5R, 40% runner to post-break extreme (>=3R else 3R); hold 160 M15',
            'entry': 'limit (fill when touched, gap fills at open) or stop order; order cancelled once price closes beyond the stop before fill; never re-placed',
            'cost_filter': 'enter only if (entry-bar spread + round-turn commission)/R < 10%; R in [0.8, 3.0]*ATR_H1',
            'cap': 'max 1 trade per UTC day per pair; 1 open position per pair; stop checked before target (also on the fill bar)',
            'partial_cost_note': 'D blends two full fills (partial leg and runner) sharing one entry; costs per leg weighted by size (60/40)'},
        'trials': TRIALS, 'n_trials_fx4': len(TRIALS),
        'trial_count': {'prior': PRIOR, 'prior_total': n_prior, 'fx4': len(TRIALS), 'N': n_prior + len(TRIALS),
                        'method': '937 (EDGE1 708 + EDGE2 10 + EDGE3 6 + PORT1/PORT2 204 + FX1 9) + FX2 4 = 941; + FX3 8 (4 replay G1-G4 + 4 step-1) = 949; '
                                  '+ FX4 4 = 953; hand count, trials correlated, selection bias NOT corrected'},
        'trial_set_sha256': sha([[t['id'], sha(t)] for t in TRIALS]),
        'trial_log_prelock_hash': log.locked_hash,
        'data': {'search_window': 'time < 1768694400 (2026-01-18Z) only; holdout consumed, never read or used to decide',
                 'cutoff_epoch': CUTOFF, 'source': '$RESEARCH_DATA_DIR/exness-public.sqlite (H4 + M15, 11 pairs), bid+ask; no H1/D1 stored',
                 'evaluation': 'fixed rules, per calendar month; no parameter selection; sample 2022-05..2025-12 (M15 availability)',
                 'validation': 'paper forward >= 90 days from lock date (180 recommended)'},
        'costs': {'spread': 'real bid/ask candles', 'commission': 'api/owner_declared via fx1_cost_collect.load_cost_table (missing => stop)',
                  'swap': 'not charged (0), M15 holds up to 40h may cross rollover: disclosed', 'slippage': 'assumed 2 bps/side; stress 0/1/2',
                  'waterfall': ['gross', 'after_spread', 'after_commission', 'after_swap', 'after_slippage']},
        'criteria': {
            '1_gross': 'gross mean R > 0 and day-cluster t >= 2 on >= 100 clusters (fewer => underpowered, not pass)',
            '2_net': 'net mean R > 0 with cost-complete costs + 2 bps slippage',
            '3_monthly': {'window': 'every calendar month 2022-05..2025-12 (44); a month with no trades counts as NOT positive',
                          'pct_months_positive_min': 0.60, 'worst_month_net_R_min': -3.0, 'mean_monthly_net_R_min_exclusive': 0.0,
                          'basis': 'sum of net R at 2 bps slippage per calendar month (R-multiples; 1R ~ 1% virtual equity => -3R = -3%)'},
            '4_dsr': {'dsr_N': n_prior + len(TRIALS), 'recorded_not_sole_gate': True,
                      'note': 'N=953 makes DSR>=0.9 near-unreachable; recorded for honesty, the monthly gate is the owner goal'},
            '5_robust_recorded': 'pct calendar years positive, max pair share of net PnL, PBO: recorded, not gates',
            '6_forward': 'paper forward >= 90 days after lock before any further step',
            'interpretation': 'gross>0 & net<0 => edge < cost; gross<=0 => no edge; fail is final, no waiver',
            'pass_definition': 'gates 1+2+3 all true on the same trial; DSR not required'},
        'unverified_vs_book': ['key-level body threshold 1.5 ATR, reset window 3 bars, fractal N=3', 'OB definition and zone width',
                               'third-candle rule (strong pair), acceptance rule (<=2 H1 bars)', 'all numbers are FX4 encodings of qualitative video rules'],
        'resources': 'single core, <= ~0.8 GB, sequential per pair, read-only sqlite',
    }

def build():
    if PATH.exists():
        raise SystemExit('prereg exists; never rewrite')
    PATH.write_text(json.dumps(spec(), sort_keys=True, indent=2, ensure_ascii=False, default=list) + '\n')

def verify():
    s = json.loads(PATH.read_text())
    assert s == json.loads(json.dumps(spec(), ensure_ascii=False, default=list)), 'prereg drifted from generator'
    assert s['trial_count']['N'] == 953 and len(s['trials']) == 4 and len({t['id'] for t in s['trials']}) == 4
    assert s['trial_log_prelock_hash'] == trial_log().locked_hash
    assert s['data']['cutoff_epoch'] == CUTOFF
    return s['trial_set_sha256']

if __name__ == '__main__':
    {'build': build, 'verify': lambda: print(verify())}[sys.argv[1]]()
