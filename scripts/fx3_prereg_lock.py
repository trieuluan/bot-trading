"""FX3 prereg (step 1, M15 execution of FX2 rules). Build/verify scripts/fx3-prereg.json. No backtest here.
  PYTHONPATH=. python scripts/fx3_prereg_lock.py build | verify
"""
import hashlib, json, sys
from pathlib import Path
from backend.app.fx2_research import P
from backend.app.research_validation import Trial, TrialLog

PATH = Path(__file__).with_name('fx3-prereg.json')
CUTOFF = 1768694400
PRIOR = {'EDGE1': 708, 'EDGE2': 10, 'EDGE3': 6, 'PORT1_PORT2': 204, 'FX1': 9, 'FX2': 4}  # 941
STEP0C = 4  # G1..G4 old-generation diagnostics, counted conservatively (owner-fixed N=949)
TRIALS = [
    {'id': 'A_kangaroo_zone_m15', 'family': 'FX3_m15_exec', 'kind': 'kangaroo', 'd1': False, 'tf_signal': 'H4', 'tf_exec': 'M15', 'symbols': 'all11'},
    {'id': 'B_big_shadow_zone_m15', 'family': 'FX3_m15_exec', 'kind': 'big_shadow', 'd1': False, 'tf_signal': 'H4', 'tf_exec': 'M15', 'symbols': 'all11'},
    {'id': 'C_last_kiss_m15', 'family': 'FX3_m15_exec', 'kind': 'last_kiss', 'd1': False, 'tf_signal': 'H4', 'tf_exec': 'M15', 'symbols': 'all11'},
    {'id': 'D_last_kiss_d1_m15', 'family': 'FX3_m15_exec', 'kind': 'last_kiss', 'd1': True, 'tf_signal': 'H4', 'tf_exec': 'M15', 'symbols': 'all11'},
]

def sha(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def trial_log():
    log = TrialLog(Trial(trial_id=t['id'], config_hash=sha(t), notes='prelock') for t in TRIALS)
    log.lock()
    return log

def spec():
    prior = sum(PRIOR.values())
    n = prior + STEP0C + len(TRIALS)
    assert prior == 941 and n == 949
    return {
        'name': 'FX3', 'labels': ['exploratory', 'paper_only'], 'live': False, 'touches_execution': False,
        'params': P,
        'hypothesis': {
            'rules': 'IDENTICAL to FX2 (scripts/fx2-prereg.json): signals/zones/stop/target/filters unchanged, evaluated on H4.',
            'change': 'execution only: entry H4 bar and the 12-bar hold are walked with M15 bid/ask. Stop-order fill = first M15 bar whose '
                      'ask-high (long)/bid-low (short) reaches trigger; gap fills at that bar open. Stop checked before target inside an M15 bar.',
            'mechanism': 'Osler 2003 order clustering at levels. FX2 H4 stop-first swept 19-24% of trades on the entry bar; M15 order resolves '
                         'whether that was real or an H4 artefact.',
            'H_M15': 'If the pattern edge is real, gross > 0 with t>=2 on >=100 day clusters. If gross <= 0, "no edge" is confirmed. '
                     'Both outcomes are published.',
            'ambiguity': 'primary = stop first when one M15 bar touches both; optimistic bound (target first on such bars) reported only as a bound.'},
        'costs': {'commission': 'api/owner_declared via fx1_cost_collect.load_cost_table', 'slippage': 'assumed; stress 0/1/2 bps/side. '
                  'Measured demo slippage (step 0, 110 trades) ~0.03-0.05 bps adverse: reported, NOT used to relax criteria.',
                  'spread': 'real M15 bid/ask', 'swap': 'not charged (0), disclosed',
                  'waterfall': ['gross', 'after_spread', 'after_commission', 'after_swap', 'after_slippage']},
        'criteria': {
            '1_gross': 'gross mean R > 0 and day-cluster t >= 2 on >= 100 clusters (fewer => underpowered, not pass)',
            '2_net': 'net mean R > 0 at 2 bps slippage/side, cost-complete',
            '3_gate': {'dsr_N': n, 'dsr_min': 0.9, 'max_dd_pct': 20, 'pbo_max': 0.2},
            '4_robust': '>= 60% calendar years positive; no single pair > 50% of PnL',
            'interpretation': 'gross>0 & net<0 => edge < cost; gross<=0 => no edge; fail is final, no waiver',
            'pre_stated': f'DSR>={0.9} at N={n} expected near-unreachable; fail stands'},
        'data': {'cutoff_epoch': CUTOFF, 'search_window': 'time < 2026-01-18Z only; holdout never read',
                 'm15_history_starts': '2022-05 (FX M15), so FX2-vs-FX3 comparison is on the SAME window',
                 'validation': 'paper forward >= 90 days only if a trial passes all gates'},
        'trials': TRIALS, 'n_trials_fx3_step1': len(TRIALS),
        'trial_count': {'prior': PRIOR, 'prior_total': prior, 'fx3_step0c_replays': STEP0C, 'fx3_step1': len(TRIALS), 'N': n,
                        'method': '941 (after FX2) + 4 (step 0c G1-G4 diagnostics, counted conservatively) + 4 (step 1 M15) = 949; '
                                  'trials correlated, selection bias NOT corrected'},
        'selection_disclosure': 'Step 0 demo results (incl. pair table with AUDUSD) were seen before this lock. Step 1 rules are FX2 verbatim '
                                'and were not derived from demo results. No AUDUSD-only branch (owner decision).',
        'trial_log_prelock_hash': trial_log().locked_hash,
        'trial_set_sha256': sha(TRIALS)}

def build():
    if PATH.exists():
        raise SystemExit('prereg exists; never rewrite')
    PATH.write_text(json.dumps(spec(), indent=1, sort_keys=True))
    print('written', PATH)

def verify():
    cur = json.loads(PATH.read_text())
    assert cur['trial_count']['N'] == 949 and len(cur['trials']) == 4
    assert cur['trial_set_sha256'] == sha(TRIALS) and cur['trial_log_prelock_hash'] == trial_log().locked_hash
    assert cur['params'] == P
    print('ok')

if __name__ == '__main__':
    {'build': build, 'verify': verify}[sys.argv[1]]()
