#!/usr/bin/env python3
"""EDGE2 review draft. Only --self-test is executable; no holdout access.

Production adapter, immutable prereg verification, and one-shot registry protocol
remain unimplemented. Do not remove the execution guard before main review.
"""
import hashlib
import json
import math
import os
import random
import sys
from pathlib import Path
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timezone

STEP = 14400
WEEK = 604800
MONDAY_OFFSET = 3 * 86400  # Unix epoch was Thursday.
FUNDING_START = int(datetime(2025, 6, 16, tzinfo=timezone.utc).timestamp())
ALPHA = 0.05 / 718
CANDIDATES = (
    ('futures', 'H4', 'dist_sma20', 'b0', 6, 1),
    ('futures', 'H4', 'dist_sma50', 'b0', 6, 1),
    ('futures', 'H4', 'dist_ema20', 'b0', 3, 1),
    ('futures', 'H4', 'dist_ema20', 'b0', 6, 1),
    ('futures', 'H4', 'dist_ema50', 'b0', 6, 1),
    ('forex', 'H4', 'body_atr', 'b5', 6, -1),
    ('forex', 'H4', 'dist_sma20', 'b5', 6, -1),
    ('forex', 'H4', 'dist_sma50', 'b0', 3, 1),
    ('forex', 'H4', 'dist_sma50', 'b0', 6, 1),
    ('forex', 'H4', 'dist_ema50', 'b0', 6, 1),
)


def week(t):
    return (t + MONDAY_OFFSET) // WEEK


def funding_estimate(rates, entry, exit):
    """Forecast long funding using only the last settlement known at entry.

    rates: sorted (settlement timestamp seconds, rate); settlements (entry, exit].
    Forecast is always estimated, including zero when unavailable.
    """
    if exit < entry:
        raise ValueError('exit before entry')
    i = bisect_right(rates, (entry, math.inf)) - 1
    rate = rates[i][1] if entry >= FUNDING_START and i >= 0 else 0.0
    if not math.isfinite(rate):
        raise ValueError('non-finite funding rate')
    return rate * (exit // 28800 - entry // 28800), True


def net_return(venue, direction, entry_bid, entry_ask, exit_bid, exit_ask,
               funding=0.0, stress=False):
    """Execution at bid/ask; FX omits swap; futures charge 8bp/side fee.

    Futures input is a reference price repeated as bid and ask if no quotes exist;
    assumptions must be preregistered. Slippage 1bp/side, doubled in stress.
    """
    if direction not in (-1, 1) or venue not in ('futures', 'forex'):
        raise ValueError('invalid venue or direction')
    if not all(math.isfinite(x) and x > 0 for x in
               (entry_bid, entry_ask, exit_bid, exit_ask)):
        raise ValueError('invalid price')
    if entry_bid > entry_ask or exit_bid > exit_ask or not math.isfinite(funding):
        raise ValueError('invalid quote or funding')
    # Short return uses entry notional, not inverse-price return.
    gross = (exit_bid / entry_ask - 1) if direction == 1 else (1 - exit_ask / entry_bid)
    slip = 0.0002 if stress else 0.0001
    return gross - 2 * slip - (0.0016 if venue == 'futures' else 0) - direction * funding


def cluster_overlaps(events):
    """Merge connected [entry, exit) intervals per symbol; retain event members."""
    by_symbol = defaultdict(list)
    for e in events:
        if e['end'] <= e['start']:
            raise ValueError('invalid interval')
        by_symbol[e['symbol']].append(e)
    groups = []
    for symbol in sorted(by_symbol):
        active, end = [], None
        for e in sorted(by_symbol[symbol], key=lambda x: (x['start'], x['end'])):
            if active and e['start'] >= end:
                groups.append(active)
                active = []
            active.append(e)
            end = max(end, e['end']) if len(active) > 1 else e['end']
        if active:
            groups.append(active)
    return groups


def weekly_excess(events, start, end):
    """Paired candidate vs non-event baseline per symbol and UTC signal week.

    Cluster selected intervals globally per symbol, including events in strata
    without baseline. Each cluster contributes once to each signal week it spans,
    using that week's selected returns and same-symbol/week baseline. Cluster
    count is unique across weeks; missing_baseline counts discarded events.
    """
    if start >= end:
        raise ValueError('invalid period boundaries')
    baseline = defaultdict(list)
    selected = []
    for e in events:
        if not start <= e['signal'] < end:
            raise ValueError('signal outside period')
        if not math.isfinite(e['ret']):
            raise ValueError('non-finite return')
        if e['selected']:
            selected.append(e)
        else:
            baseline[(e['symbol'], week(e['signal']))].append(e['ret'])
    weekly = defaultdict(list)
    counts = {'events': 0, 'overlap_clusters': 0, 'missing_baseline': 0}
    for group in cluster_overlaps(selected):
        by_week = defaultdict(list)
        for e in group:
            wk = week(e['signal'])
            base = baseline[(e['symbol'], wk)]
            if not base:
                counts['missing_baseline'] += 1
                continue
            by_week[wk].append(e['ret'] - sum(base) / len(base))
            counts['events'] += 1
        if by_week:
            counts['overlap_clusters'] += 1
        for wk, excess in by_week.items():
            weekly[wk].append(sum(excess) / len(excess))
    return {wk: (sum(weekly[wk]), len(weekly[wk]))
            for wk in range(week(start), week(end - 1) + 1)}, counts


def bootstrap(weekly, direction, draws=100000, seed=1729):
    """Circular moving blocks; paired cluster totals and counts.

    CI uses the resampled ratio. The null test uses centered total excess per
    week, not the biased resampled ratio; circular sampling gives it exact zero
    expectation, even after conditioning on nonzero weight. Empty samples are
    rejected and redrawn. Wraparound imposes an artificial end-to-start
    adjacency, especially problematic across regimes; the block and test rules
    require preregistration and are not approved here.
    """
    if direction not in (-1, 1) or draws < math.ceil(1 / ALPHA):
        raise ValueError('invalid direction or insufficient bootstrap resolution')
    keys = sorted(weekly)
    n = len(keys)
    if n < 30:
        return {'status': 'insufficient_weeks', 'weeks': n, 'p_one': None}
    if any(b != a + 1 for a, b in zip(keys, keys[1:])):
        return {'status': 'noncontiguous_weeks', 'weeks': n, 'p_one': None}
    values = [weekly[k] for k in keys]
    if any(not math.isfinite(total) or not isinstance(weight, int) or weight < 0
           or (weight == 0 and total != 0) for total, weight in values):
        raise ValueError('invalid weekly total or weight')
    total_weight = sum(weight for _, weight in values)
    if not total_weight:
        return {'status': 'no_weight', 'weeks': n, 'p_one': None}
    mean = sum(total for total, _ in values) / total_weight
    block = max(4, math.ceil(n ** (1 / 3)))
    rng = random.Random(seed)
    null_ge = 0
    means = []
    empty = 0
    # ponytail: cap rejection to avoid pathological sparse periods; report failure.
    while len(means) < draws and empty < draws * 100:
        indices = []
        while len(indices) < n:
            start = rng.randrange(n)
            indices.extend((start + offset) % n for offset in range(block))
        sample = [values[i] for i in indices[:n]]
        weight = sum(w for _, w in sample)
        if not weight:
            empty += 1
            continue
        sample_mean = sum(t for t, _ in sample) / weight
        null_ge += direction * (sum(t - mean * w for t, w in sample) / n) >= direction * (sum(t for t, _ in values) / n)
        means.append(sample_mean)
    if len(means) < draws:
        return {'status': 'too_many_empty_samples', 'weeks': n, 'p_one': None,
                'empty_draws': empty}
    means.sort()
    return {'status': 'ok', 'weeks': n, 'mean': mean,
            'p_one': (null_ge + 1) / (draws + 1),
            'ci95': [means[int(.025 * draws)], means[min(draws - 1, int(.975 * draws))]],
            'bonferroni_alpha': ALPHA, 'block_weeks': block, 'draws': draws, 'seed': seed,
            'empty_draws': empty}


def read_market(connection, venue, symbol, start, end):
    """Read H4 candles through an already-open connection; no implicit connect.

    The caller owns snapshot and prereg checks. Futures candles have no bid/ask:
    return unavailable quotes rather than fabricating executable prices.
    """
    if start >= end:
        raise ValueError('invalid time range')
    if venue == 'futures':
        rows = connection.execute(
            'select time,open,high,low,close,volume from candles '
            'where symbol=? and interval=? and time>=? and time<? order by time',
            (symbol + '_USDT', 'Hour4', start, end)).fetchall()
        return [dict(time=t, open=o, high=h, low=l, close=c, volume=v,
                     quotes_available=False) for t, o, h, l, c, v in rows]
    if venue != 'forex':
        raise ValueError('invalid venue')
    rows = connection.execute(
        "select b.time,b.open,b.high,b.low,b.close,b.volume,"
        "a.open,a.high,a.low,a.close from candles b join candles a "
        "on a.symbol=b.symbol and a.tf=b.tf and a.time=b.time "
        "where b.symbol=? and b.tf='H4' and b.price_type='bid' "
        "and a.price_type='ask' and b.time>=? and b.time<? order by b.time",
        (symbol, start, end)).fetchall()
    return [dict(time=t, open=(bo+ao)/2, high=(bh+ah)/2, low=(bl+al)/2,
                 close=(bc+ac)/2, volume=v, bid_open=bo, bid_close=bc,
                 ask_open=ao, ask_close=ac, quotes_available=True)
            for t, bo, bh, bl, bc, v, ao, ah, al, ac in rows]


def summarize_period(events, direction, start, end, draws=100000, seed=1729):
    """Summarize one candidate/period, including base and stressed execution.

    Each eligible record carries base_net, stress_net, estimated_cost. Net means
    use selected events retained by strata with an available non-event baseline.
    """
    events = [e for e in events if start <= e['signal'] and e['end'] <= end]
    weekly, counts = weekly_excess(events, start, end)
    strata = defaultdict(list)
    for event in events:
        strata[(event['symbol'], week(event['signal']))].append(event)
    selected = []
    for rows in strata.values():
        if any(not row['selected'] for row in rows):
            selected.extend(row for row in rows if row['selected'])
    result = bootstrap(weekly, direction, draws=draws, seed=seed)
    result.update(counts)
    result['net_n'] = len(selected)
    for field in ('base_net', 'stress_net', 'estimated_cost'):
        values = [row[field] for row in selected]
        if any(not math.isfinite(value) for value in values):
            raise ValueError('invalid cost result')
        result[field + '_mean'] = sum(values) / len(values) if values else None
    return result


def two_periods(events, direction, full_start, clean_start, end, draws=100000):
    """Period membership requires the entire trade to fit inside [start, end)."""
    if not full_start < clean_start < end:
        raise ValueError('invalid period boundaries')
    output = {}
    for name, start in (('full', full_start), ('clean', clean_start)):
        eligible = [e for e in events if start <= e['signal'] and e['end'] <= end]
        output[name] = summarize_period(eligible, direction, start, end, draws=draws)
    return output


def one_shot(registry, prereg_bytes, approved_sha256, datasets, marker, spec, analyze):
    """One-shot protocol; caller must authenticate approval and lock inputs.

    The exclusive marker consumes the attempt even if hashing, seal or analysis
    fails. The dataset hash binds the ordered manifest of actual file digests.
    Registry and callback are injected so synthetic tests never access holdout.
    """
    actual = hashlib.sha256(prereg_bytes).hexdigest()
    if actual != approved_sha256 or len(approved_sha256) != 64:
        raise ValueError('prereg hash mismatch')
    if registry.state != 'unverified':
        raise ValueError('registry is not unverified')
    marker = Path(marker)
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(json.dumps({'prereg_sha256': actual}) + '\n')
        f.flush()
        os.fsync(f.fileno())
    dirfd = os.open(marker.parent, os.O_RDONLY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)
    registry.record_access({'action': 'open', 'prereg_sha256': actual})
    manifest = []
    for path in sorted(map(Path, datasets), key=str):
        # WAL or journal means the main DB digest is not a snapshot digest.
        if any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal')):
            raise ValueError('database sidecar exists; immutable snapshot required')
        digest = hashlib.sha256()
        with path.open('rb') as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b''):
                digest.update(chunk)
        manifest.append({'path': str(path), 'sha256': digest.hexdigest()})
    dataset_hash = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    seal = registry.seal(dataset_version=spec['dataset_version'], dataset_hash=dataset_hash,
                         universe=spec['universe'], sources=manifest,
                         cost_profile=spec['cost_profile'], calendar=spec['calendar'])
    result = analyze()
    return registry.run({'prereg_sha256': actual, 'manifest': manifest,
                         'seal_hash': seal, 'analysis': result})


def self_test():
    assert len(CANDIDATES) == 10 and len(set(CANDIDATES)) == 10
    assert week(0) == week(4 * 86400 - 1) and week(4 * 86400) == week(0) + 1
    entry = FUNDING_START + 28800
    assert funding_estimate([(entry - 1, .001), (entry + 1, .9)], entry, entry + 28800) == (.001, True)
    assert funding_estimate([], entry, entry + 28800) == (0, True)
    assert funding_estimate([(entry - 1, .001)], FUNDING_START - 1, FUNDING_START + 28800) == (0, True)
    assert abs(net_return('forex', -1, 100, 101, 98, 99) - .0098) < 1e-12
    rows = [dict(symbol='X', signal=0, start=1, end=4, ret=.10, selected=True),
            dict(symbol='X', signal=0, start=3, end=5, ret=.20, selected=True),
            dict(symbol='X', signal=0, start=6, end=7, ret=.02, selected=False)]
    w, c = weekly_excess(rows, -1, 10)
    for row in rows:
        row.update(base_net=.01, stress_net=.0098, estimated_cost=1)
    periods = two_periods(rows, 1, -1, 1, 10, draws=15000)
    assert periods['full']['net_n'] == 2 and periods['full']['base_net_mean'] == .01
    assert periods['clean']['net_n'] == 0
    assert abs(next(iter(w.values()))[0] - .13) < 1e-12
    assert c == {'events': 2, 'overlap_clusters': 1, 'missing_baseline': 0}
    assert bootstrap({0: (1, 1)}, 1)['status'] == 'insufficient_weeks'
    assert bootstrap({i * 2: (1, 1) for i in range(30)}, 1)['status'] == 'noncontiguous_weeks'
    result = bootstrap({i: (1.0, 1) for i in range(30)}, 1, draws=15000)
    assert result['p_one'] < ALPHA and result['block_weeks'] == 4
    assert result == bootstrap({i: (1.0, 1) for i in range(30)}, 1, draws=15000)
    boundary = 4 * 86400
    cross = [dict(symbol='X', signal=boundary - 1, start=0, end=10, ret=1, selected=True),
             dict(symbol='X', signal=boundary, start=9, end=20, ret=3, selected=True),
             dict(symbol='X', signal=boundary - 1, start=19, end=30, ret=5, selected=True),
             dict(symbol='X', signal=boundary - 1, start=30, end=31, ret=9, selected=True),
             dict(symbol='X', signal=boundary - 1, start=40, end=41, ret=0, selected=False)]
    w, c = weekly_excess(cross, boundary - 1, boundary + 1)
    assert w == {week(boundary - 1): (12.0, 2), week(boundary): (0, 0)}
    assert c == {'events': 3, 'overlap_clusters': 2, 'missing_baseline': 1}
    cross.append(dict(symbol='X', signal=boundary, start=41, end=42, ret=1, selected=False))
    w, c = weekly_excess(cross, boundary - 1, boundary + 1)
    assert w == {week(boundary - 1): (12.0, 2), week(boundary): (2.0, 1)}
    assert c == {'events': 4, 'overlap_clusters': 2, 'missing_baseline': 0}
    sparse = {i: (0.0, 0) for i in range(40)}
    sparse[0] = (2.0, 1)
    sparse[20] = (12.0, 3)
    result = bootstrap(sparse, 1, draws=15000, seed=7)
    assert result['mean'] == 3.5 and result['empty_draws'] > 0
    assert result['block_weeks'] == 4 and 0 <= result['p_one'] <= 1
    # Enumerate every circular start: residual block sums have exact zero mean,
    # including the truncated final block and nonuniform weights.
    residual = [total - 3.5 * weight for total, weight in sparse.values()]
    for length in (1, 2, 3, 4):
        assert abs(sum(sum(residual[(start + j) % 40] for j in range(length))
                       for start in range(40))) < 1e-12
    rng = random.Random(7)
    hits = empty = 0
    for _ in range(15000):
        while True:
            indices = [(start + j) % 40 for start in
                       (rng.randrange(40) for _ in range(10)) for j in range(4)]
            sample = [sparse[i] for i in indices]
            if sum(w for _, w in sample):
                break
            empty += 1
        hits += sum(t - 3.5 * w for t, w in sample) >= 14
    assert result['p_one'] == (hits + 1) / 15001 and result['empty_draws'] == empty
    assert bootstrap({i: (0, 0) for i in range(40)}, 1, draws=15000)['status'] == 'no_weight'
    assert bootstrap({i: (1, 1) for i in range(65)}, 1, draws=15000)['block_weeks'] == 5
    # Synthetic null: count false positives at an attainable nominal 5% level.
    rng = random.Random(9182)
    rejected = 0
    for trial in range(100):
        sample = {i: ((rng.gauss(0, 1), 1) if i % 3 == 0 else (0, 0))
                  for i in range(60)}
        rejected += bootstrap(sample, 1, draws=15000, seed=trial)['p_one'] <= .05
    assert rejected <= 15, rejected
    import sqlite3
    import tempfile
    db = sqlite3.connect(':memory:')
    db.execute('create table candles (symbol, tf, price_type, time, open, high, low, close, volume)')
    db.executemany('insert into candles values (?, ?, ?, ?, ?, ?, ?, ?, ?)', [
        ('X', 'H4', 'bid', 1, 1, 2, .5, 1.1, 10),
        ('X', 'H4', 'ask', 1, 1.01, 2.01, .51, 1.11, 10)])
    market = read_market(db, 'forex', 'X', 0, 2)
    assert len(market) == 1 and market[0]['ask_open'] == 1.01
    db.close()
    class FakeRegistry:
        state = 'unverified'
        def __init__(self):
            self.log = []
        def record_access(self, event):
            self.log.append(event['action'])
        def seal(self, **kwargs):
            self.log.append('seal')
            self.state = 'sealed'
            return 'synthetic-seal'
        def run(self, result):
            self.log.append('run')
            self.state = 'consumed'
            return result
    with tempfile.TemporaryDirectory() as temp:
        p = Path(temp)
        dataset = p / 'synthetic'
        dataset.write_bytes(b'synthetic data, not a database')
        prereg = b'synthetic prereg'
        sha = hashlib.sha256(prereg).hexdigest()
        registry = FakeRegistry()
        spec = dict(dataset_version='test', universe=[], cost_profile={}, calendar={})
        result = one_shot(registry, prereg, sha, [dataset], p / 'marker', spec, lambda: {'ok': True})
        assert registry.log == ['open', 'seal', 'run'] and result['analysis']['ok']
        try:
            one_shot(FakeRegistry(), prereg, sha, [dataset], p / 'marker', spec, lambda: None)
            raise AssertionError('retry accepted')
        except FileExistsError:
            pass
        failing = FakeRegistry()
        try:
            one_shot(failing, prereg, sha, [dataset], p / 'crash-marker', spec,
                     lambda: (_ for _ in ()).throw(RuntimeError('synthetic crash')))
        except RuntimeError:
            pass
        try:
            one_shot(FakeRegistry(), prereg, sha, [dataset], p / 'crash-marker', spec, lambda: None)
            raise AssertionError('crash retry accepted')
        except FileExistsError:
            pass
    print('synthetic self-test passed; no holdout access')


if __name__ == '__main__':
    if sys.argv[1:] == ['--self-test']:
        self_test()
    else:
        raise SystemExit('BLOCKED: review draft; no production adapter or approved prereg')
