"""FX4 audit helpers (exploratory / paper_only). READ-ONLY: imports the locked rules, changes none, selects no parameter.
  PYTHONPATH=. python scripts/fx4_audit.py diag    # -> $HIVEKANBAN_ARTIFACTS_DIR/fx4-audit-diag.json (funnels, context conflicts, bucket checks)
  PYTHONPATH=.:/tmp/mpl python scripts/fx4_audit.py plots   # -> fx4-audit-<A..D><1..6>.png + fx4-audit-samples.json (fixed seed)
matplotlib is NOT a repo dependency: install it into a temp dir (pip install --target /tmp/mpl matplotlib). Local sqlite only, data < 2026-01-18Z.
Sampling protocol (fixed, not cosmetic): per trial, SEED-seeded uniform draw of 6 signals; population = all signals, EXCEPT trial A where
it is the signals that reached a fill attempt (uniform over 23k re-emitted standing orders would show ~0 fills).
"""
import json
import os
import random
import sys
import time
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

from backend.app import fx4_research as fx
from backend.app.fx1_research import mid
from backend.app.fx2_research import d1_trend, trend_at
from scripts.fx1_cost_collect import connect, data_dir, load_cost_table, load_overrides
from scripts.fx1_run import SYMBOLS, conv_series, make_cost, net_at
from scripts.fx4_prereg_lock import TRIALS

ART = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.'))
SEED, PER_TRIAL = 20260118, 6
H4, H1, D1, M15 = 14400, 3600, 86400, 900
LABEL = {'A': 'A_key_level_ob_limit', 'B': 'B_mss_reversal_pair', 'C': 'C_fake_break_fade', 'D': 'D_pullback_runner_partial'}
KIND = {t['id']: t['kind'] for t in TRIALS}

def per_symbol():
    pub = data_dir() / 'exness-public.sqlite'
    table = load_cost_table(connect(), int(time.time()), load_overrides())
    conv = conv_series(pub, fx.CUTOFF)
    for sym in SYMBOLS:
        c = fx.build_ctx(fx.load_bars(pub, sym, 'M15'), fx.load_bars(pub, sym, 'H4'))
        yield sym, c, make_cost(sym, table, conv)

def ctx_of(c, tr, t):
    j = bisect_right(c['h1c'], t) - 1
    f = lambda e: None if e is None else e['dir']  # noqa: E731
    return {'d1_key': f(fx._ev_at(c, 'd1', t)), 'h4_key': f(fx._ev_at(c, 'h4', t)),
            'h1_key': f(c['st_h1'][j] if j >= 0 else None), 'd1_sma': trend_at(tr, t)}

def rel(side, v):
    return 'none' if v in (None, 0) else ('agree' if v == side else 'OPPOSE')

def c_sweep_depth(c, sig):
    """Depth (ATR_H1) of the sweep beyond the H4 origin for a C signal: K = origin of the same-direction H4 state seen in the last 8 H1 bars."""
    for off in range(0, 9):
        e = fx._ev_at(c, 'h4', sig['t_dec'] - off * H1)
        if e is not None and e['dir'] == sig['side']:
            ext = sig['stop'] + sig['side'] * fx.P['c_stop_atr'] * sig['atr']
            return sig['side'] * (e['origin'] - ext) / sig['atr']
    return None

def plan_target(sig, fill):
    side, r, lvl = sig['side'], abs(fill - sig['stop']), sig.get('tp_level')
    if sig.get('tp_band'):
        return lvl
    if lvl is not None and side * (lvl - fill) >= sig['tp_min_r'] * r:
        return lvl
    return fill + side * sig['tp_fb_r'] * r

def isolated(sym, c, sig, tid, cost):
    t, sk = fx.execute(sym, c, [sig], tid, cost)
    return (t[0] if t else None), (next(iter(sk)) if sk else None)

def quant(v):
    v = sorted(v)
    return {'n': len(v), **({q: v[min(len(v) - 1, int(p * len(v)))] for q, p in (('p10', .1), ('p50', .5), ('p90', .9))} if v else {})}

# ----------------------------------------------------------------------------------------------- diag
def diag():
    cnt, geo, bk = defaultdict(Counter), defaultdict(list), defaultdict(list)
    for sym, c, cost in per_symbol():
        tr = d1_trend(c['h4'])
        m15_start = c['m15'][0].t
        sigs, trades = {}, {}
        for t in TRIALS:
            sigs[t['id']] = fx.GEN[t['kind']](c)
            trades[t['id']] = fx.execute(sym, c, sigs[t['id']], t['id'], cost)[0]
        for tid in sigs:  # context conflicts vs larger timeframes, signals and executed trades
            for kind, items in (('signal', [(s['t_dec'], s['side']) for s in sigs[tid]]),
                                ('trade', [(x['signal_t'], x['side']) for x in trades[tid]])):
                for t, side in items:
                    k = ctx_of(c, tr, t)
                    for nm in ('d1_key', 'h4_key', 'd1_sma', 'h1_key'):
                        cnt[f'{tid}|{kind}|{nm}'][rel(side, k[nm])] += 1
        # key-event geometry
        for name in ('h1', 'h4', 'd1'):
            ev = c['ev_' + name]
            cnt['events'][name] += len(ev)
            cnt['events_no_ob'][name] += sum(e['ob'] is None for e in ev)
            cnt['bars'][name] += len(c[name])
            cnt['state_alive_bars'][name] += sum(s is not None for s in c['st_' + name])
        for e in c['ev_h4']:
            d, a = e['dir'], e['atr']
            geo['h4_level_minus_origin_atr'].append(d * (e['level'] - e['origin']) / a)
            if e['ob']:
                base = e['ob'][1] if d > 0 else e['ob'][0]
                geo['h4_obbase_minus_origin_atr'].append(d * (base - e['origin']) / a)
                dist = d * (base - e['origin']) / a
                cnt['ob_dist_from_origin_atr_h4']['<=0.5' if dist <= 0.5 else '<=1.0' if dist <= 1.0 else '>1.0'] += 1
        # H1 key events vs D1 state (basis of trial B)
        for e in c['ev_h1']:
            big = fx._ev_at(c, 'd1', c['h1'][e['ci']].t + H1)
            cnt['h1_event_vs_d1_state']['none' if big is None else ('same' if big['dir'] == e['dir'] else 'opposite')] += 1
        for s in sigs[LABEL['A']]:  # price distance to the A limit when the order is emitted (ATR_H1; >0 = limit is that far away)
            if s['m0'] < len(c['m15']):
                bk['A_dist_to_limit_atr_at_emit'].append(s['side'] * (mid(c['m15'][s['m0']], 0) - s['trig']) / s['atr'])
        for s in sigs[LABEL['B']]:  # age (days) of the D1 key-state used by B at the decision bar
            e = fx._ev_at(c, 'd1', s['t_dec'])
            bk['B_d1_state_age_days'].append((s['t_dec'] - c['d1'][e['ci']].t) / D1)
        # trial B funnel on stop distance / target side
        for s in sigs[LABEL['B']]:
            r = abs(s['trig'] - s['stop'])
            rr = s['side'] * (s['tp_level'] - s['trig']) / r if r else float('nan')
            bk['B_R_atr'].append(r / s['atr'])
            bk['B_RR'].append(rr)
        for s in sigs[LABEL['C']]:
            dep = c_sweep_depth(c, s)
            if dep is not None:
                bk['C_sweep_depth_atr_h1'].append(dep)
        days_h4 = Counter(b.t // D1 * D1 for b in c['h4'])
        kept = {b.t for b in c['d1']}
        for dday, n in days_h4.items():
            if dday not in kept:
                cnt['d1_dropped_days_by_weekday'][datetime.fromtimestamp(dday, UTC).strftime('%a')] += 1
                cnt['d1_dropped_days_h4bars'][str(n)] += 1
        for dday in kept:
            cnt['d1_kept_days_by_weekday'][datetime.fromtimestamp(dday, UTC).strftime('%a')] += 1
        # trial A: events vs signals vs touch
        A = LABEL['A']
        ev_with_sig = Counter()
        first_sig = {}
        for s in sigs[A]:
            e = fx._ev_at(c, 'h4', s['t_dec'])
            ev_with_sig[e['ci']] += 1
            first_sig.setdefault(e['ci'], s['t_dec'])
        cnt['A']['signals'] += len(sigs[A])
        for e in c['ev_h4']:
            t0 = c['h4'][e['ci']].t + H4
            if e['ob'] is None or t0 < m15_start:
                continue
            cnt['A']['events_with_ob_in_m15_window'] += 1
            hi0 = bisect_left(c['h1c'], t0)
            a = c['atr_h1'][hi0] if hi0 < len(c['h1']) else None
            if a is None:
                continue
            w, touched_at, n_alive = 0.25 * a, None, 0
            for hi in range(hi0, len(c['h1'])):
                if fx._ev_at(c, 'h4', c['h1c'][hi]) is not e:
                    break
                n_alive += 1
                b = c['h1'][hi]
                if (e['dir'] > 0 and mid(b, 2) <= e['ob'][0] + w) or (e['dir'] < 0 and mid(b, 1) >= e['ob'][1] - w):
                    touched_at = hi - hi0 + 1
                    break
            if e['ci'] in ev_with_sig:
                cnt['A']['events_with_signal'] += 1
                bk['A_h1_bars_to_first_signal'].append((first_sig[e['ci']] - t0) / H1)
                bk['A_signals_per_event'].append(ev_with_sig[e['ci']])
            elif touched_at is not None:
                cnt['A']['events_no_signal_zone_touched'] += 1
                bk['A_h1_bars_to_touch_no_signal'].append(touched_at)
            else:
                cnt['A']['events_no_signal_never_touched'] += 1
        for e in c['ev_h4']:  # A events: how did each event end, and was the zone ever touched while alive?
            if e['ob'] is None or e['end'] is None or c['h4'][e['ci']].t + H4 < m15_start:
                continue
            nxt = e['end'] + 1
            st = c['st_h4'][nxt] if nxt < len(c['st_h4']) else None
            if nxt >= len(c['h4']):
                why = 'data_end'
            elif st is not None and st is not e:
                why = 'replaced_by_newer_event'
            elif e['dir'] * (mid(c['h4'][nxt], 3) - e['origin']) < 0:
                why = 'origin_breached(close)'
            else:
                why = 'expired(ev_life)'
            cnt['A_event_end'][why] += 1
        # buckets
        cnt['bucket']['h4_bars_not_on_4h_grid'] += sum(b.t % H4 for b in c['h4'])
        cnt['bucket']['m15_bars'] += len(c['m15'])
        cnt['bucket']['h1_bars_x4'] += 4 * len(c['h1'])
        cnt['bucket']['h4_bars'] += len(c['h4'])
        cnt['bucket']['d1_bars_x6'] += 6 * len(c['d1'])
        gaps = Counter(c['h1'][i + 1].t - c['h1'][i].t for i in range(len(c['h1']) - 1))
        cnt['bucket']['h1_gaps_gt_1h'] += sum(v for k, v in gaps.items() if k > H1)
        cnt['bucket']['h1_gaps_gt_3d'] += sum(v for k, v in gaps.items() if k > 3 * D1)
        print(sym, 'ok', flush=True)
    out = {'counts': {k: dict(v) for k, v in cnt.items()}, 'quantiles': {k: quant([x for x in v if x == x]) for k, v in {**geo, **bk}.items()}}
    rr = [x for x in bk['B_RR'] if x == x]
    rs = bk['B_R_atr']
    out['B_funnel'] = {'signals': len(rs), 'R_in_band_0.8_3.0': sum(0.8 <= x <= 3.0 for x in rs),
                       'RR_negative(target_behind_entry)': sum(x < 0 for x in rr), 'RR_lt_1': sum(x < 1 for x in rr),
                       'RR_in_band_2.7_4.0': sum(2.7 <= x <= 4.0 for x in rr),
                       'R_and_RR_both_in_band': sum(0.8 <= a <= 3.0 and 2.7 <= b <= 4.0 for a, b in zip(rs, bk['B_RR'], strict=True))}
    (ART / 'fx4-audit-diag.json').write_text(json.dumps(out, indent=1, sort_keys=True, default=str))
    print(json.dumps(out, indent=1, sort_keys=True, default=str))

# ----------------------------------------------------------------------------------------------- plots
def collect():
    """pass 1 (light): every signal with its real/isolated outcome; ctx is rebuilt per symbol later (memory)."""
    recs = defaultdict(list)
    for sym, c, cost in per_symbol():
        tr = d1_trend(c['h4'])
        for t in TRIALS:
            tid = t['id']
            sigs = fx.GEN[t['kind']](c)
            real = {(x['signal_t'], x['side']): x for x in fx.execute(sym, c, sigs, tid, cost)[0]}
            for s in sorted(sigs, key=lambda x: x['m0']):
                x = real.pop((s['t_dec'], s['side']), None)  # pop: duplicate signals (same decision bar) must not share one trade
                iso, why = (None, None) if x else isolated(sym, c, s, tid, cost)
                out = 'TRADE' if x else ('NOT TRADED in real run (busy/day-cap); isolated would fill' if iso else f'SKIP: {why}')
                filled = bool(x or iso or why not in ('not_filled', 'gap_at_decision'))
                e4 = fx._ev_at(c, 'h4', s['t_dec'])
                recs[tid].append({'sym': sym, 'sig': s, 'trade': x, 'iso': iso, 'outcome': out, 'filled': filled, 'why': why,
                                  'ev': (sym, e4['ci']) if e4 else None, 'ctx': ctx_of(c, tr, s['t_dec'])})
        print(sym, 'collected', flush=True)
    return recs

def pick(recs):
    rng, chosen = random.Random(SEED), {}
    for k, tid in LABEL.items():
        pop = sorted(recs[tid], key=lambda r: (r['sym'], r['sig']['m0']))
        pop_used = [r for r in pop if r['filled']] if k == 'A' else pop
        chosen[k] = {'population': len(pop), 'population_used': len(pop_used), 'items': rng.sample(pop_used, PER_TRIAL)}
    return chosen

def plot_all(chosen):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    pub = data_dir() / 'exness-public.sqlite'
    table = load_cost_table(connect(), int(time.time()), load_overrides())
    conv = conv_series(pub, fx.CUTOFF)
    dn = lambda t: mdates.date2num(datetime.fromtimestamp(t, UTC))  # noqa: E731
    meta = []
    by_sym = defaultdict(list)
    for k, grp in chosen.items():
        for i, r in enumerate(grp['items'], 1):
            by_sym[r['sym']].append((k, i, r))

    def candles(ax, bars, t0, t1, sec):
        for b in bars:
            if t0 <= b.t <= t1:
                o, h, lo, cl = (mid(b, i) for i in range(4))
                col = '#2a9d8f' if cl >= o else '#d1495b'
                x = dn(b.t + sec / 2)
                ax.vlines(x, lo, h, color=col, lw=0.7, zorder=2)
                ax.bar(x, max(abs(cl - o), 1e-9), bottom=min(o, cl), width=sec / 86400 * 0.7, color=col, zorder=3)

    for sym in sorted(by_sym):
        c = fx.build_ctx(fx.load_bars(pub, sym, 'M15'), fx.load_bars(pub, sym, 'H4'))
        cost = make_cost(sym, table, conv)
        del cost  # only isolated outcomes were needed in pass 1
        for k, i, r in by_sym[sym]:
            s, x = r['sig'], r['trade'] or r['iso']
            t, side, a = s['t_dec'], s['side'], s['atr']
            e4, d1 = fx._ev_at(c, 'h4', t), fx._ev_at(c, 'd1', t)
            if k == 'C' and e4 is None:  # display only: H4 state may have expired between the H1 sweep decision and the M15 trigger
                for off in range(1, 9):
                    cand = fx._ev_at(c, 'h4', t - off * H1)
                    if cand is not None and cand['dir'] == side:
                        e4 = cand
                        break
            e1 = None
            if k == 'B':
                for e in c['ev_h1']:
                    if e['dir'] == side and abs(e['origin'] - (s['stop'] + side * fx.P['b_stop_atr'] * a)) < 1e-9 and c['h1'][e['ci']].t + H1 <= t:
                        e1 = e
            ev = e1 if k == 'B' else e4
            fill = x['entry'] if x else s['trig']
            tgt = plan_target(s, fill)
            R = abs(fill - s['stop'])
            lv = []  # (price, label, color, style)
            if ev:
                lv += [(ev['level'], 'broken extreme', '#7b2cbf', '--'), (ev['origin'], 'origin (stop ref / "key level")', '#1d4ed8', '-')]
            if d1:
                lv.append((d1['origin'], f"D1 key-state origin ({'up' if d1['dir'] > 0 else 'down'})", '#6b7280', '-.'))
            if k == 'C':
                lv.append((s['stop'] + side * fx.P['c_stop_atr'] * a, 'H1 sweep extreme', '#f59e0b', ':'))
            if k == 'D':
                lv.append((s['stop'] + side * fx.P['d_stop_atr'] * a, 'pullback extreme', '#f59e0b', ':'))
            ob = ev['ob'] if (ev and k in 'AD') else None
            w = fx.P['zone_atr'] * a
            win = {'h4': (t - 8 * D1, t + 3 * D1), 'h1': (t - 3 * D1, t + 1.5 * D1)}
            t_end = max(x['t_exit'] if x else t, t + 10 * H1) + 2 * H1
            win['m15'] = (t - 12 * H1, t_end)
            fig, axs = plt.subplots(3, 1, figsize=(13, 10.6), gridspec_kw={'height_ratios': [1, 1, 1.35]})
            for ax, (nm, bars, sec) in zip(axs, (('h4', c['h4'], H4), ('h1', c['h1'], H1), ('m15', c['m15'], M15)), strict=True):
                t0, t1 = win[nm]
                if nm == 'h4':
                    for b in c['d1']:
                        if t0 - D1 <= b.t <= t1:
                            o, cl = mid(b, 0), mid(b, 3)
                            ax.bar(dn(b.t), abs(cl - o), bottom=min(o, cl), width=1.0, align='edge', alpha=0.13, zorder=0,
                                   color='#2a9d8f' if cl >= o else '#d1495b')
                candles(ax, bars, t0, t1, sec)
                vis = [mid(b, j) for b in bars if t0 <= b.t <= t1 for j in (1, 2)]
                ys = vis + [fill, s['stop'], tgt]
                lo, hi = min(ys), max(ys)
                pad = (hi - lo) * 0.06
                ax.set_ylim(lo - pad, hi + pad)
                ax.set_xlim(dn(t0), dn(t1))
                for price, lab, col, st in lv:
                    if lo - pad <= price <= hi + pad:
                        ax.axhline(price, color=col, ls=st, lw=1.0, alpha=0.9, zorder=1)
                        ax.text(dn(t0), price, ' ' + lab, color=col, fontsize=6.5, va='bottom', zorder=5)
                if ob and nm != 'h4' or ob and nm == 'h4':
                    ax.axhspan(ob[1] - w, ob[0] + w, color='#f4a261', alpha=0.25, zorder=0)
                ax.axvline(dn(t), color='k', lw=0.8, ls=':', zorder=1)
                if ev:
                    tb = ev['t_break'] if nm != 'h4' or k != 'B' else None
                    if tb and t0 <= tb <= t1:
                        ax.axvline(dn(tb), color='#7b2cbf', lw=0.8, ls=':', zorder=1)
                if nm == 'm15':
                    for price, lab, col in ((s['trig'], f"order trig ({s['mode']})", '#2563eb'), (s['stop'], 'stop', '#dc2626'), (tgt, 'target', '#16a34a')):
                        ax.axhline(price, color=col, lw=1.1, zorder=4)
                        ax.text(dn(t1), price, lab + ' ', color=col, fontsize=7, ha='right', va='bottom', zorder=5)
                    if s.get('partial'):
                        pl = fill + side * s['partial'][1] * R
                        ax.axhline(pl, color='#16a34a', ls='--', lw=0.9)
                        ax.text(dn(t1), pl, f"partial {s['partial'][0]:.0%} @{s['partial'][1]}R ", color='#16a34a', fontsize=7, ha='right', va='bottom')
                    if x:
                        ax.plot(dn(x['t_entry']), x['entry'], marker='^' if side > 0 else 'v', color='#2563eb', ms=9, zorder=6)
                        ax.plot(dn(x['t_exit']), x['exit'], marker='X', color='k', ms=9, zorder=6)
                ax.set_title({'h4': 'D1 (shaded bodies) + H4', 'h1': 'H1 (bucket of M15)', 'm15': 'M15'}[nm], fontsize=9, loc='left')
                ax.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d %H:%M'))
                ax.tick_params(labelsize=7)
            ck = r['ctx']
            if x:
                net = f"net@2bps {net_at(x, 2):+.2f}R gross {x['gross_R']:+.2f}R exit={x['reason']}"
            elif r['why'] in ('not_filled', 'gap_at_decision'):
                net = 'order never filled (' + r['why'] + ')'
            else:
                net = f"order WOULD fill; skipped by filter: {r['why']} (no outcome simulated)"
            title = f"{LABEL[k]}  {sym}  {datetime.fromtimestamp(t, UTC):%Y-%m-%d %H:%M}Z  {'LONG' if side > 0 else 'SHORT'}  | {r['outcome']}"
            cap = (f"{net}   R={R / a:.2f} ATR_H1   target={side * (tgt - fill) / R:+.2f}R (neg = behind entry)   (isolated=run without busy/day-cap)\n"
                   f"vs side -> D1 key-state: {rel(side, ck['d1_key'])} | D1 SMA50 trend (FX2 def): {rel(side, ck['d1_sma'])} | "
                   f"H4 key-state: {rel(side, ck['h4_key'])} | H1 key-state: {rel(side, ck['h1_key'])}")
            fig.suptitle(title, fontsize=9.5, x=0.01, ha='left', y=0.995)
            fig.text(0.01, 0.006, cap, fontsize=8, family='monospace', va='bottom')
            fig.subplots_adjust(top=0.955, bottom=0.085, hspace=0.28, left=0.05, right=0.99)
            fn = f'fx4-audit-{k}{i}.png'
            fig.savefig(ART / fn, dpi=85)
            plt.close(fig)
            meta.append({'file': fn, 'trial': LABEL[k], 'symbol': sym, 't_decision_utc': f'{datetime.fromtimestamp(t, UTC):%Y-%m-%d %H:%M}',
                         'side': 'LONG' if side > 0 else 'SHORT', 'outcome': r['outcome'], 'net_R_2bps': round(net_at(x, 2), 3) if x else None,
                         'gross_R': round(x['gross_R'], 3) if x else None, 'exit': x['reason'] if x else None, 'R_over_ATR_H1': round(R / a, 2),
                         'target_R_signed': round(side * (tgt - fill) / R, 2), 'context_vs_side': {n: rel(side, v) for n, v in ck.items()},
                         'sweep_depth_atr_h1': (round(c_sweep_depth(c, s), 2) if k == 'C' and c_sweep_depth(c, s) is not None else None),
                         'population': chosen[k]['population'], 'population_used': chosen[k]['population_used']})
        del c
        print(sym, 'plotted', flush=True)
    meta.sort(key=lambda m: m['file'])
    (ART / 'fx4-audit-samples.json').write_text(json.dumps({'seed': SEED, 'per_trial': PER_TRIAL, 'samples': meta}, indent=1))
    print(len(meta), 'png')

def funnel(recs):
    out = {}
    for tid, rs in recs.items():
        o2 = Counter((r['why'] or ('TRADE' if r['trade'] else 'iso_fill')) for r in rs)
        d = {'signals': len(rs), 'filled_attempts(isolated)': sum(r['filled'] for r in rs), 'real_trades': sum(r['trade'] is not None for r in rs),
             'outcome_isolated_reason': dict(o2)}
        ev = defaultdict(lambda: [0, 0, 0])
        for r in rs:
            if r['ev']:
                ev[r['ev']][0] += 1
                ev[r['ev']][1] += r['filled']
                ev[r['ev']][2] += r['trade'] is not None
        d['events_with_signal'] = len(ev)
        d['events_with_filled_signal'] = sum(v[1] > 0 for v in ev.values())
        d['events_with_real_trade'] = sum(v[2] > 0 for v in ev.values())
        d['signals_per_event_median'] = median(v[0] for v in ev.values()) if ev else None
        out[tid] = d
    (ART / 'fx4-audit-funnel.json').write_text(json.dumps(out, indent=1, sort_keys=True))
    print(json.dumps(out, indent=1, sort_keys=True))

def plots():
    recs = collect()
    funnel(recs)
    plot_all(pick(recs))

if __name__ == '__main__':
    {'diag': diag, 'plots': plots}[sys.argv[1]]()
