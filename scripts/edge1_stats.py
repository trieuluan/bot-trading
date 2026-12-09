#!/usr/bin/env python3
"""EDGE1: conditional forward-return scan on candles, multiple-comparison corrected. stdlib only.

Usage: edge1_stats.py prelock|explore|test|report   (artifacts -> $HIVEKANBAN_ARTIFACTS_DIR)
prelock freezes split dates + feature spec + planned test count BEFORE any result exists.
explore runs EXPLORE part only, picks survivors (BH FDR) and writes them. test runs the TEST part ONCE,
survivors only. Holdout (time >= SPLIT2) is never selected from the DB.
"""
import hashlib, json, math, os, sqlite3, sys
from bisect import bisect_right, insort, bisect_left
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def ep(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


SPLIT1, SPLIT2 = ep('2024-07-24'), ep('2026-01-18')  # ~60% / ~85% of 2021-01-01..2026-12-08; >=SPLIT2 sealed
DB = Path(os.environ.get('RESEARCH_DATA_DIR', '/Users/louis/Development/bot-trading-data/research'))
ART = Path(os.environ.get('HIVEKANBAN_ARTIFACTS_DIR', '.'))
WARM, FUT_RT, FX_SLIP, Q, WEEK = 300, 0.0020, 0.0001, 0.05, 604800
FUT = ['AVAX', 'BNB', 'BTC', 'DOGE', 'ETH', 'LINK', 'NEAR', 'SOL', 'SUI', 'XRP']
FX = ['AUDUSD', 'EURGBP', 'EURJPY', 'EURUSD', 'GBPJPY', 'GBPUSD', 'NZDUSD', 'USDCAD', 'USDCHF', 'USDJPY', 'XAUUSD']
UNITS = [('futures', 'H4', 14400, [1, 3, 6]), ('futures', 'D1', 86400, [1, 2, 3]), ('forex', 'H4', 14400, [1, 3, 6])]
E = lambda *x: {'type': 'edges', 'edges': list(x)}
SPEC = {
    'split1': SPLIT1, 'split2': SPLIT2, 'warm': WARM, 'q': Q, 'cluster': 'ISO-ish week (t//604800)',
    'features': {
        'run': {'type': 'cat', 'labels': ['up2', 'up3', 'up4+', 'dn2', 'dn3', 'dn4+']},
        'body_atr': E(-1.5, -.75, 0, .75, 1.5), 'range_atr': E(.5, 1, 1.5, 2.5),
        'hour': {'type': 'cat', 'labels': [f'h{h:02d}' for h in range(0, 24, 4)], 'tf': ['H4']},
        'dow': {'type': 'cat', 'labels': [f'd{d}' for d in range(7)]},
        'rvol_rank': E(.2, .4, .6, .8),
        'dist_sma20': E(-3, -1.5, 0, 1.5, 3), 'dist_sma50': E(-3, -1.5, 0, 1.5, 3),
        'dist_ema20': E(-3, -1.5, 0, 1.5, 3), 'dist_ema50': E(-3, -1.5, 0, 1.5, 3),
        'pos5d': E(.1, .3, .7, .9), 'pos20d': E(.1, .3, .7, .9),
        'btc_corr': {**E(.3, .6, .8), 'venue': ['futures']},
        'atr_ratio': E(.7, 1, 1.5), 'vol_spike': E(.5, 1, 2, 3),
    },
    'units': [[v, tf, s, hs] for v, tf, s, hs in UNITS],
    'cost': {'futures_roundtrip': FUT_RT, 'fx_slip_per_side': FX_SLIP},
}


def nlabels(f):
    return len(f['labels']) if f['type'] == 'cat' else len(f['edges']) + 1


def label_of(f, k):
    return f['labels'][k] if f['type'] == 'cat' else f'b{k}'


def cells():
    out = []
    for v, tf, _, hs in UNITS:
        for name, f in SPEC['features'].items():
            if tf not in f.get('tf', [tf]) or v not in f.get('venue', [v]):
                continue
            for k in range(nlabels(f)):
                for h in hs:
                    out.append((v, tf, name, label_of(f, k), h))
    return out


def sha(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True).encode()).hexdigest()


# ---- stats ----
def _betacf(a, b, x):
    qab, qap, qam, c, d = a + b, a + 1, a - 1, 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 / max(abs(1 + aa * d), 1e-300) * (1 if 1 + aa * d >= 0 else -1)
        c = 1 + aa / c
        c = c if abs(c) > 1e-300 else 1e-300
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 / max(abs(1 + aa * d), 1e-300) * (1 if 1 + aa * d >= 0 else -1)
        c = 1 + aa / c
        c = c if abs(c) > 1e-300 else 1e-300
        de = d * c
        h *= de
        if abs(de - 1) < 1e-14:
            break
    return h


def betainc(a, b, x):
    if x <= 0 or x >= 1:
        return 0.0 if x <= 0 else 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x))
    return bt * _betacf(a, b, x) / a if x < (a + 1) / (a + b + 2) else 1 - bt * _betacf(b, a, 1 - x) / b


def t_p2(t, df):
    """two-sided Student-t p-value"""
    return betainc(df / 2, .5, df / (df + t * t))


def bh(ps, q=Q):
    """Benjamini-Hochberg: returns set of rejected indices"""
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    kmax = 0
    for r, i in enumerate(order, 1):
        if ps[i] <= r / m * q:
            kmax = r
    return set(order[:kmax])


def cluster_t(weeks):
    """weeks: {wk: [sum, count]} -> (mean of weekly means, t, p, k)"""
    ms = [s / c for s, c in weeks.values() if c]
    k = len(ms)
    if k < 30:
        return (sum(ms) / k if k else 0.0), 0.0, 1.0, k
    mu = sum(ms) / k
    var = sum((x - mu) ** 2 for x in ms) / (k - 1)
    if var <= 0:
        return mu, 0.0, 1.0, k
    t = mu / math.sqrt(var / k)
    return mu, t, t_p2(t, k - 1), k


def binx(f, x):
    return None if x is None else bisect_right(f['edges'], x)


# ---- data ----
def load_futures(sym, tf, end):
    con = sqlite3.connect(f'file:{DB}/mexc-public.sqlite?mode=ro', uri=True)
    iv = {'H4': 'Hour4', 'D1': 'Day1'}[tf]
    r = con.execute('select time,open,high,low,close,volume from candles where symbol=? and interval=? and time<? order by time',
                    (f'{sym}_USDT', iv, end)).fetchall()
    f = con.execute('select settle_time_ms,funding_rate from funding where symbol=? and settle_time_ms<? order by 1',
                    (f'{sym}_USDT', end * 1000)).fetchall()
    con.close()
    return {'t': [x[0] for x in r], 'o': [x[1] for x in r], 'h': [x[2] for x in r], 'l': [x[3] for x in r],
            'c': [x[4] for x in r], 'v': [x[5] for x in r], 'fund': f}


def load_fx(sym, end):
    con = sqlite3.connect(f'file:{DB}/exness-public.sqlite?mode=ro', uri=True)
    d = {}
    for pt in ('bid', 'ask'):
        d[pt] = {x[0]: x[1:] for x in con.execute(
            "select time,open,high,low,close,volume from candles where symbol=? and tf='H4' and price_type=? and time<?",
            (sym, pt, end))}
    con.close()
    ts = sorted(set(d['bid']) & set(d['ask']))
    b, a = [d['bid'][t] for t in ts], [d['ask'][t] for t in ts]
    mid = lambda j: [(x[j] + y[j]) / 2 for x, y in zip(b, a)]
    return {'t': ts, 'o': mid(0), 'h': mid(1), 'l': mid(2), 'c': mid(3), 'v': [x[4] for x in b],
            'bo': [x[0] for x in b], 'bc': [x[3] for x in b], 'ao': [x[0] for x in a], 'ac': [x[3] for x in a]}


# ---- features ----
def compute_features(S, tf, venue, btc_ret):
    t, o, h, l, c, v = S['t'], S['o'], S['h'], S['l'], S['c'], S['v']
    n = len(t)
    step = 14400 if tf == 'H4' else 86400
    spd = 86400 // step
    tr = [0.0] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, n)]
    atr = [None] * n
    if n > 15:
        atr[14] = sum(tr[1:15]) / 14
        for i in range(15, n):
            atr[i] = (atr[i - 1] * 13 + tr[i]) / 14
    r1 = [0.0] + [math.log(c[i] / c[i - 1]) for i in range(1, n)]
    cs = [0.0]
    ts_ = [0.0]
    for i in range(n):
        cs.append(cs[-1] + c[i])
        ts_.append(ts_[-1] + tr[i])
    ema = {}
    for p in (20, 50):
        e, a, out = c[0], 2 / (p + 1), []
        for x in c:
            e = a * x + (1 - a) * e
            out.append(e)
        ema[p] = out
    sd = [None] * n
    for i in range(20, n):
        w = r1[i - 19:i + 1]
        m = sum(w) / 20
        sd[i] = math.sqrt(sum((x - m) ** 2 for x in w) / 19)
    rank = [None] * n
    win = []
    for i in range(20, n):
        if len(win) >= 250:
            rank[i] = bisect_left(win, sd[i]) / len(win)
            win.pop(bisect_left(win, sd[i - 250]))
        insort(win, sd[i])
    run, rl = [None] * n, 0
    for i in range(n):
        d = 1 if c[i] > o[i] else -1 if c[i] < o[i] else 0
        rl = (rl + d if rl * d > 0 else d) if d else 0
        if abs(rl) >= 2:
            run[i] = ('up' if rl > 0 else 'dn') + (str(abs(rl)) if abs(rl) < 4 else '4+')
    F = SPEC['features']
    feats = [None] * n
    for i in range(WARM, n):
        a = atr[i - 1]
        if not a:
            continue
        d = {}
        d['run'] = run[i]
        d['body_atr'] = binx(F['body_atr'], (c[i] - o[i]) / a)
        d['range_atr'] = binx(F['range_atr'], (h[i] - l[i]) / a)
        if tf == 'H4':
            d['hour'] = (t[i] // 3600) % 24 // 4
        d['dow'] = ((t[i] // 86400) + 3) % 7
        d['rvol_rank'] = binx(F['rvol_rank'], rank[i])
        for p in (20, 50):
            d[f'dist_sma{p}'] = binx(F[f'dist_sma{p}'], (c[i] - (cs[i + 1] - cs[i + 1 - p]) / p) / a)
            d[f'dist_ema{p}'] = binx(F[f'dist_ema{p}'], (c[i] - ema[p][i]) / a)
        for nm, days in (('pos5d', 5), ('pos20d', 20)):
            w = days * spd
            hi, lo = max(h[i - w + 1:i + 1]), min(l[i - w + 1:i + 1])
            d[nm] = binx(F[nm], (c[i] - lo) / (hi - lo)) if hi > lo else None
        m50 = (ts_[i + 1] - ts_[i - 49]) / 50
        d['atr_ratio'] = binx(F['atr_ratio'], ((ts_[i + 1] - ts_[i - 4]) / 5) / m50) if m50 > 0 else None
        pv = sum(v[i - 20:i]) / 20
        d['vol_spike'] = binx(F['vol_spike'], v[i] / pv) if pv > 0 else None
        if btc_ret is not None:
            xs = r1[i - 29:i + 1]
            ys = [btc_ret.get(t[j]) for j in range(i - 29, i + 1)]
            if None not in ys:
                mx, my = sum(xs) / 30, sum(ys) / 30
                sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
                sxx, syy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
                d['btc_corr'] = binx(F['btc_corr'], sxy / math.sqrt(sxx * syy)) if sxx > 0 and syy > 0 else None
        feats[i] = d
    return feats, step


# ---- scan ----
def fund_long(S, sym_mean, t0, t1):
    """funding paid by a long between t0 (entry) and t1 (exit), fraction of notional; (value, estimated)"""
    f = S['fund']
    if f and t0 * 1000 >= f[0][0]:
        return sum(r for ms, r in f if t0 * 1000 < ms <= t1 * 1000), False
    return sym_mean * (t1 // 28800 - t0 // 28800), True


def scan(period, want):
    """period 'explore'|'test'; want: set of cell tuples to accumulate (None = all)."""
    acc = {}
    end = SPLIT1 if period == 'explore' else SPLIT2
    nev = defaultdict(int)
    for venue, tf, step, hs in UNITS:
        syms = FUT if venue == 'futures' else FX
        btc = None
        if venue == 'futures':
            B = load_futures('BTC', tf, end)
            btc = {B['t'][i]: math.log(B['c'][i] / B['c'][i - 1]) for i in range(1, len(B['t']))}
        for sym in syms:
            S = load_futures(sym, tf, end) if venue == 'futures' else load_fx(sym, end)
            feats, _ = compute_features(S, tf, venue, btc if sym != 'BTC' else None)
            t, n = S['t'], len(S['t'])
            fm = (sum(r for _, r in S['fund']) / len(S['fund'])) if venue == 'futures' and S['fund'] else 0.0
            for h in hs:
                ev = []
                for i in range(WARM, n - h):
                    j = i + h
                    if t[j] - t[i] != h * step:
                        continue
                    ex = t[j] + step
                    if period == 'explore':
                        if ex > SPLIT1:
                            continue
                    elif t[i] < SPLIT1 or ex > SPLIT2:
                        continue
                    if venue == 'futures':
                        ret = S['c'][j] / S['o'][i + 1] - 1
                        fl, est = fund_long(S, fm, t[i + 1], ex)
                        nl, ns = ret - fl - FUT_RT, -ret + fl - FUT_RT
                    else:
                        ret = S['c'][j] / S['o'][i + 1] - 1
                        nl = S['bc'][j] / S['ao'][i + 1] - 1 - 2 * FX_SLIP
                        ns = S['bo'][i + 1] / S['ac'][j] - 1 - 2 * FX_SLIP
                        est = True
                    ev.append((i, ret, nl, ns, est))
                if not ev:
                    continue
                baseline = defaultdict(list)
                for i, ret, *_ in ev:
                    baseline[t[i] // WEEK].append(ret)
                baseline = {week: sum(values) / len(values) for week, values in baseline.items()}
                nev[(venue, tf, h)] += len(ev)
                for i, ret, nl, ns, est in ev:
                    fd = feats[i]
                    if not fd:
                        continue
                    wk = t[i] // WEEK
                    x = ret - baseline[wk]
                    for name, val in fd.items():
                        if val is None:
                            continue
                        f = SPEC['features'][name]
                        key = (venue, tf, name, label_of(f, val if f['type'] == 'edges' else (val if isinstance(val, int) else f['labels'].index(val))), h)
                        if want is not None and key not in want:
                            continue
                        a = acc.get(key)
                        if a is None:
                            a = acc[key] = {'n': 0, 's': 0.0, 'ss': 0.0, 'nl': 0.0, 'ns': 0.0, 'est': 0, 'w': {}}
                        a['n'] += 1
                        a['s'] += x
                        a['ss'] += x * x
                        a['nl'] += nl
                        a['ns'] += ns
                        a['est'] += est
                        w = a['w'].setdefault(wk, [0.0, 0])
                        w[0] += x
                        w[1] += 1
    return acc, {'|'.join(map(str, k)): v for k, v in nev.items()}


def summarize(key, a):
    venue, tf, name, lab, h = key
    if a is None or a['n'] == 0:
        return dict(venue=venue, tf=tf, feat=name, label=lab, h=h, n=0, k=0, mean_bps=0.0, d=0.0, t=0.0, p=1.0,
                    dir=0, net_dir_bps=0.0, est_share=0.0, netL_bps=0.0, netS_bps=0.0)
    n = a['n']
    mean = a['s'] / n
    sd = math.sqrt(max(a['ss'] / n - mean * mean, 0)) or 1.0
    cm, t, p, k = cluster_t(a['w'])
    dr = 1 if cm >= 0 else -1
    nl, ns = a['nl'] / n * 1e4, a['ns'] / n * 1e4
    return dict(venue=venue, tf=tf, feat=name, label=lab, h=h, n=n, k=k, mean_bps=cm * 1e4, ev_mean_bps=mean * 1e4,
                d=mean / sd, t=t, p=p, dir=dr, netL_bps=nl, netS_bps=ns, net_dir_bps=nl if dr > 0 else ns,
                est_share=a['est'] / n)


def keyof(r):
    return (r['venue'], r['tf'], r['feat'], r['label'], r['h'])


def lock_check():
    pre = json.loads((ART / 'edge1-trial-prelock.json').read_text())
    assert sha(SPEC) == pre['spec_hash'], 'SPEC changed after prelock'
    assert len(cells()) == pre['n_tests_planned']
    return pre


def prelock():
    p = ART / 'edge1-trial-prelock.json'
    if p.exists():
        sys.exit('prelock exists; refusing to overwrite')
    body = {
        'hypothesis': 'none (exploratory scan; no prior rule). H0 per cell: mean forward return in bin == unconditional mean.',
        'split_iso': {'explore': ['data start', '2024-07-24'], 'test': ['2024-07-24', '2026-01-18'],
                      'holdout_sealed': ['2026-01-18', 'data end (never queried)']},
        'split_epochs': [SPLIT1, SPLIT2], 'spec': SPEC, 'spec_hash': sha(SPEC), 'n_tests_planned': len(cells()),
        'procedure': 'explore: weekly-cluster t-test per cell, BH FDR q=0.05 over ALL planned cells + net>0 after cost. '
                     'test: survivors only, once, same sign, one-sided p<0.05/m_surv, net>0. No threshold changes.',
    }
    body['locked_hash'] = sha(body)
    p.write_text(json.dumps(body, indent=2, sort_keys=True) + '\n')
    print('planned tests', body['n_tests_planned'], 'hash', body['locked_hash'])


def explore():
    pre = lock_check()
    out = ART / 'edge1-explore.json'
    if out.exists():
        sys.exit('explore already run')
    acc, nev = scan('explore', None)
    rows = [summarize(k, acc.get(k)) for k in cells()]
    assert len(rows) == pre['n_tests_planned']
    ps = [r['p'] for r in rows]
    rej = bh(ps)
    m = len(rows)
    for i, r in enumerate(rows):
        r['bh'] = i in rej
        r['p_bonf'] = min(1.0, r['p'] * m)
        r['survivor'] = bool(r['bh'] and r['net_dir_bps'] > 0)
    res = {'prelock_hash': pre['locked_hash'], 'm': m, 'raw_p_lt_05': sum(p < .05 for p in ps), 'bh_rejected': len(rej),
           'bonf_rejected': sum(r['p_bonf'] < .05 for r in rows), 'survivors': sum(r['survivor'] for r in rows),
           'events': nev, 'rows': rows}
    out.write_text(json.dumps(res, indent=1) + '\n')
    print({k: v for k, v in res.items() if k not in ('rows', 'events')})


def test():
    pre = lock_check()
    out = ART / 'edge1-test.json'
    if out.exists():
        sys.exit('test already run (one shot)')
    ex = json.loads((ART / 'edge1-explore.json').read_text())
    surv = [r for r in ex['rows'] if r['survivor']]
    want = {keyof(r) for r in surv}
    acc, nev = scan('test', want) if want else ({}, {})
    ms = max(len(surv), 1)
    rows = []
    for r in surv:
        s = summarize(keyof(r), acc.get(keyof(r)))
        # one-sided p in explore direction
        p1 = s['p'] / 2 if s['dir'] == r['dir'] and s['mean_bps'] != 0 else 1 - s['p'] / 2
        s.update(explore_dir=r['dir'], p_one=p1, alpha=Q / ms, explore_mean_bps=r['mean_bps'], explore_p=r['p'],
                 explore_net_dir_bps=r['net_dir_bps'])
        net = s['netL_bps'] if r['dir'] > 0 else s['netS_bps']
        s['test_net_bps'] = net
        s['keep'] = bool(s['dir'] == r['dir'] and p1 < Q / ms and net > 0)
        rows.append(s)
    res = {'prelock_hash': pre['locked_hash'], 'm_survivors': len(surv), 'kept': sum(r['keep'] for r in rows), 'rows': rows}
    out.write_text(json.dumps(res, indent=1) + '\n')
    print({k: v for k, v in res.items() if k != 'rows'})


def report():
    raise SystemExit('Báo cáo tự động bị vô hiệu hóa: phương pháp và funding có sai lệch; xem edge1-report.md đã hiệu đính.')
    pre = lock_check()
    ex = json.loads((ART / 'edge1-explore.json').read_text())
    te = json.loads((ART / 'edge1-test.json').read_text())
    L = []
    w = L.append
    iso = lambda e: datetime.fromtimestamp(e, timezone.utc).strftime('%Y-%m-%d')
    w('# EDGE1: đặc điểm thống kê trong data nến\n')
    w(f'Mốc chia (khoá TRƯỚC khi chạy, hash `{pre["locked_hash"][:16]}`): KHÁM PHÁ < {iso(SPLIT1)}; KIỂM [{iso(SPLIT1)}, {iso(SPLIT2)}); '
      f'HOLDOUT >= {iso(SPLIT2)} niêm phong (SQL luôn `time < {iso(SPLIT2)}`, không tải). Sự kiện vắt qua mốc bị bỏ.\n')
    w(f'**Tổng số phép thử: {ex["m"]}** (mọi ô feature x bin x horizon x venue/tf, kể cả ô thiếu mẫu p=1). '
      f'Futures H4 + D1 (10 cặp), Forex H4 (11 cặp) tách riêng.\n')
    w('## Kết quả phần KHÁM PHÁ\n')
    w(f'- p thô < 0.05: **{ex["raw_p_lt_05"]}** (kỳ vọng ngẫu nhiên ~{ex["m"] * .05:.0f})')
    w(f'- BH FDR q=0.05: **{ex["bh_rejected"]}** | Bonferroni 0.05: **{ex["bonf_rejected"]}**')
    w(f'- BH + lãi ròng sau phí > 0: **{ex["survivors"]}** (vào phần KIỂM)\n')
    rows = sorted(ex['rows'], key=lambda r: r['p'])[:15]
    w('### 15 ô p nhỏ nhất (mô tả, không phải kết luận)\n')
    w('| venue | tf | feature | bin | h | n | cụm tuần | excess bps (cụm) | d | p thô | BH | ròng/lệnh bps (hướng theo dấu) | est funding/cost |')
    w('|---|---|---|---|--:|--:|--:|--:|--:|--:|---|--:|--:|')
    for r in rows:
        w(f'| {r["venue"]} | {r["tf"]} | {r["feat"]} | {r["label"]} | {r["h"]} | {r["n"]} | {r["k"]} | {r["mean_bps"]:.1f} | {r["d"]:.3f} | '
          f'{r["p"]:.2g} | {"Y" if r["bh"] else "-"} | {r["net_dir_bps"]:.1f} | {r["est_share"]:.0%} |')
    w('\n## Phần KIỂM (một lần, chỉ survivor)\n')
    if not te['rows']:
        w('Không có survivor từ phần KHÁM PHÁ, không chạy KIỂM.\n')
    else:
        w(f'Ngưỡng: cùng dấu, p một phía < 0.05/{te["m_survivors"]}, ròng > 0.\n')
        w('| venue | tf | feature | bin | h | dấu | excess KP bps | excess KIỂM bps | p một phía | ròng KIỂM bps | giữ |')
        w('|---|---|---|---|--:|--:|--:|--:|--:|--:|---|')
        for r in te['rows']:
            w(f'| {r["venue"]} | {r["tf"]} | {r["feat"]} | {r["label"]} | {r["h"]} | {r["explore_dir"]:+d} | {r["explore_mean_bps"]:.1f} | '
              f'{r["mean_bps"]:.1f} | {r["p_one"]:.3g} | {r["test_net_bps"]:.1f} | {"**GIỮ**" if r["keep"] else "loại"} |')
    w(f'\n**Còn lại sau cả hai phần: {te["kept"]}**\n')
    w('## Cách tính / giới hạn\n')
    w('- Tín hiệu tại đóng nến t, vào open t+1, thoát close t+h (H4: h=1,3,6; D1: h=1,2,3). Bỏ sự kiện vắt qua khe thời gian (cuối tuần forex).')
    w('- Excess = lợi suất - trung bình vô điều kiện cùng symbol/horizon/giai đoạn (loại drift). p: t-test trên trung bình theo TUẦN '
      '(cụm = tuần UTC, gộp mọi cặp + chồng lấn), cần >= 30 cụm. Effect d = mean/sd theo sự kiện.')
    w('- Phí: futures 20 bps khứ hồi (8 fee + 2 slip mỗi chiều) + funding (thật từ 2025-06-16, trước đó ước bằng trung bình symbol: '
      '`funding_estimated`); forex bid/ask thật + 1 bp slip/chiều, không swap (`cost_estimated`). Ròng = lợi suất thô theo hướng của dấu excess.')
    w('- Các horizon/feature tương quan dương; BH vẫn hợp lệ (PRDS) nhưng m thực chất hiệu dụng nhỏ hơn. BH áp trên toàn bộ m, không theo từng nhóm.')
    w('- Giờ H4 theo giờ mở nến UTC; DST/lịch phiên broker chưa phân loại. btc_corr chỉ futures (không có BTC).')
    (ART / 'edge1-report.md').write_text('\n'.join(L) + '\n')
    print('wrote report')


if __name__ == '__main__':
    {'prelock': prelock, 'explore': explore, 'test': test, 'report': report}[sys.argv[1]]()
