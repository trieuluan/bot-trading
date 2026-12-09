import json

from backend.app import fx4_research as fx
from backend.app.fx1_research import B
from scripts import fx4_prereg_lock as lock

COST = {'commission': 0.0, 'contract_size': 100000.0, 'conv': lambda s, t: 1.0, 'slip_bps': 2.0}

def bar(t, o, h, lo, c, sp=0.00001):
    return B(t, (o, h, lo, c), (o + sp, h + sp, lo + sp, c + sp))

def test_bucket_keeps_only_complete_buckets():
    m = [bar(i * 900, 1, 1.1, 0.9, 1) for i in range(8)]
    assert [b.t for b in fx.bucket(m, 3600, 4, 900)] == [0, 3600]
    assert [b.t for b in fx.bucket(m[:3] + m[4:], 3600, 4, 900)] == [3600]  # missing M15 => bucket dropped
    h = fx.bucket(m, 3600, 4, 900)[0]
    assert h.bid == (1, 1.1, 0.9, 1)

def _series():
    """flat base, swing high at idx 6 (1.05), swing low idx 3, then one strong up candle breaking 1.05 and holding."""
    px = [1.00, 1.01, 1.0, 0.99, 1.0, 1.02, 1.05, 1.02, 1.03, 1.04, 1.03, 1.04, 1.12, 1.13, 1.14, 1.15, 1.16, 1.17]
    return [bar(i * 3600, px[i - 1] if i else px[0], p + 0.002, p - 0.002, p) for i, p in enumerate(px)]

def test_key_event_requires_one_strong_body_and_no_reset():
    bars = _series()
    atr = [0.01 if i >= 2 else None for i in range(len(bars))]
    ev = fx.key_events(bars, atr, {**fx.P, 'frac_n': 2})
    ups = [e for e in ev if e['dir'] > 0]
    assert len(ups) == 1 and ups[0]['k'] == 12 and abs(ups[0]['level'] - 1.052) < 1e-4  # body 0.08 >= 1.5*0.01
    assert ups[0]['ci'] == 15 and fx.state_series(bars, ev)[14] is None  # visible only after reset window closed
    # weak break (body < 1.5 ATR) -> staircase, no event
    weak = [*bars[:12], bar(12 * 3600, 1.04, 1.06, 1.039, 1.055), *bars[13:]]
    assert not [e for e in fx.key_events(weak, atr, {**fx.P, 'frac_n': 2}) if e['dir'] > 0 and e['k'] == 12]
    # reset: a later bar trades back to the broken level inside the reset window -> invalid
    reset = [*bars[:13], bar(13 * 3600, 1.12, 1.121, 1.04, 1.06), *bars[14:]]
    assert not [e for e in fx.key_events(reset, atr, {**fx.P, 'frac_n': 2}) if e['dir'] > 0 and e['k'] == 12]

def test_fill_models():
    b = bar(0, 1.0, 1.02, 0.98, 1.0, sp=0.0)
    assert fx._fill(b, 1, 'limit', 0.99) == 0.99 and fx._fill(b, 1, 'limit', 0.97) is None
    assert fx._fill(b, 1, 'stop', 1.01) == 1.01 and fx._fill(b, 1, 'stop', 1.03) is None
    g = bar(0, 0.95, 0.96, 0.94, 0.95, sp=0.0)  # gap below a long limit: fills at the open (better), stop-gap above
    assert fx._fill(g, 1, 'limit', 0.99) == 0.95 and fx._fill(g, -1, 'stop', 0.99) == 0.95

def _m15(n, drift=0.0):
    return [bar(i * 900, 1.0 + drift * i, 1.0005 + drift * i, 0.9995 + drift * i, 1.0 + drift * i) for i in range(n)]

def _ctx(m15):
    return {'m15': m15, 'm15t': [b.t for b in m15]}

def _sig(**kw):
    a = {'m0': 2, 't_dec': 1800, 'valid': 4, 'side': 1, 'mode': 'stop', 'trig': 1.0001, 'stop': 0.9951, 'atr': 0.004, 'hold': 10}
    a.update({k: kw.pop(k) for k in list(kw) if k in a})
    extra = {'tp_level': None, 'tp_min_r': 0, 'tp_fb_r': 2.0, **kw}
    return fx._sig(a['m0'], a['t_dec'], a['valid'], a['side'], a['mode'], a['trig'], a['stop'], a['atr'], 'T', a['hold'], **extra)

def test_execute_cost_filter_rband_and_day_cap():
    m = _m15(12)
    t, sk = fx.execute('EURUSD', _ctx(m), [_sig()], 'T', COST)
    assert len(t) == 1 and t[0]['tp_kind'] == 'fallback' and abs(t[0]['r_dist'] - (t[0]['entry'] - 0.9951)) < 1e-12
    assert fx.execute('EURUSD', _ctx(m), [_sig(stop=0.9999)], 'T', COST)[1].get('r_out_of_band') == 1  # R < 0.8 ATR
    wide = {**COST, 'commission': 1e6}
    assert fx.execute('EURUSD', _ctx(m), [_sig()], 'T', wide)[1].get('cost_filter') == 1
    # second signal same UTC day -> day cap (after the first trade exits)
    t2, sk2 = fx.execute('EURUSD', _ctx(_m15(40)), [_sig(), _sig(m0=14, t_dec=14 * 900)], 'T', COST)
    assert len(t2) == 1 and sk2.get('day_cap', 0) + sk2.get('busy', 0) == 1

def test_cancel_when_invalidated_before_fill_and_gap_guard():
    m = _m15(8)
    m[2] = bar(1800, 1.0, 1.0002, 0.99, 0.992)  # closes beyond the stop (0.9951) before the stop-entry trigger 1.01 is reached
    t, sk = fx.execute('EURUSD', _ctx(m), [_sig(trig=1.01)], 'T', COST)
    assert not t and sk.get('not_filled') == 1
    m2 = _m15(8)
    del m2[2]  # decision bar missing
    assert fx.execute('EURUSD', _ctx(m2), [_sig()], 'T', COST)[1].get('gap_at_decision') == 1

def test_partial_blend_between_legs():
    m = _m15(30)
    for i in range(3, 30):  # steady rise: partial leg hits 1.5R first, runner hits target later
        m[i] = bar(i * 900, 1.0 + 0.0004 * i, 1.0005 + 0.0004 * i, 0.9998 + 0.0004 * i, 1.0003 + 0.0004 * i)
    s = _sig(partial=(0.6, 1.5), tp_level=1.02, tp_min_r=3.0, hold=40)
    t, _ = fx.execute('EURUSD', _ctx(m), [s], 'T', COST)
    assert len(t) == 1 and t[0]['partial_frac'] == 0.6 and '+' in t[0]['reason']
    assert abs(t[0]['net_R'] - (t[0]['after_commission_R'] + t[0]['slippage_R'])) < 1e-9

def test_generators_registered_and_exactly_four_trials():
    assert set(fx.GEN) == {t['kind'] for t in lock.TRIALS} and len(lock.TRIALS) == 4

def test_prereg_n_953_and_deterministic_hash():
    s = lock.spec()
    assert s['trial_count']['N'] == 953 and s['trial_count']['prior_total'] == 949
    assert lock.spec()['trial_set_sha256'] == s['trial_set_sha256'] and lock.trial_log().locked_hash == s['trial_log_prelock_hash']
    assert s['data']['cutoff_epoch'] == 1768694400 and s['live'] is False and 'paper_only' in s['labels']
    assert s['criteria']['3_monthly']['worst_month_net_R_min'] == -3.0 and s['criteria']['4_dsr']['recorded_not_sole_gate']
    json.dumps(s, default=list)
