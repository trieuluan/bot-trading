#!/usr/bin/env python3
"""EDGE2 one-shot holdout adapter. No command opens research data.

run_holdout requires independently approved SHA-256 of the exact prereg JSON bytes.
Inputs must be immutable SQLite snapshots, protected externally against modification.
"""
import hashlib
import json
import os
import sqlite3
from pathlib import Path

import edge1_reference as ref
import edge2_stats as stats
from backend.app.research_validation import HoldoutRegistry


def _hash_files(paths):
    manifest = []
    for venue in ('futures', 'forex'):
        path = Path(paths[venue])
        if any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal')):
            raise ValueError('SQLite sidecar present; immutable snapshot required')
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
        manifest.append({'venue': venue, 'path': str(path), 'sha256': digest.hexdigest()})
    encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
    return manifest, hashlib.sha256(encoded).hexdigest()


def _events(connections, spec):
    results = {key: [] for key in stats.CANDIDATES}
    for venue in ('futures', 'forex'):
        start, end = spec['periods'][venue]['full_start'], spec['periods'][venue]['end']
        con = connections[venue]
        keys = [key for key in stats.CANDIDATES if key[0] == venue]
        for symbol in spec['universe'][venue]:
            if venue == 'futures':
                rows = con.execute('select time,open,high,low,close,volume from candles where symbol=? and interval=? and time<? order by time', (symbol + '_USDT', 'Hour4', end)).fetchall()
                fund = con.execute('select settle_time_ms,funding_rate from funding where symbol=? and settle_time_ms<? order by 1', (symbol + '_USDT', end * 1000)).fetchall()
                data = dict(zip(('t', 'o', 'h', 'l', 'c', 'v'), map(list, zip(*rows)))) if rows else {'t': []}
                rates = [(ms / 1000, rate) for ms, rate in fund]
            else:
                quotes = {}
                for side in ('bid', 'ask'):
                    rows = con.execute("select time,open,high,low,close,volume from candles where symbol=? and tf='H4' and price_type=? and time<? order by time", (symbol, side, end)).fetchall()
                    quotes[side] = {row[0]: row[1:] for row in rows}
                times = sorted(quotes['bid'].keys() & quotes['ask'].keys())
                b, a = ([quotes[side][t] for t in times] for side in ('bid', 'ask'))
                data = {'t': times, 'v': [x[4] for x in b],
                        'bo': [x[0] for x in b], 'bc': [x[3] for x in b],
                        'ao': [x[0] for x in a], 'ac': [x[3] for x in a]}
                for i, name in enumerate(('o', 'h', 'l', 'c')):
                    data[name] = [(x[i] + y[i]) / 2 for x, y in zip(b, a)]
                rates = []
            if not data['t']:
                continue
            features, step = ref.compute_features(data, 'H4', venue, None)
            times = data['t']
            for h in sorted({key[4] for key in keys}):
                for i in range(ref.WARM, len(times) - h):
                    j = i + h
                    if times[i] < start or times[j] + step > end or features[i] is None:
                        continue
                    if any(times[k + 1] - times[k] != step for k in range(i, j)):
                        continue
                    entry, exit = times[i + 1], times[j] + step
                    ret = data['c'][j] / data['o'][i + 1] - 1
                    if venue == 'futures':
                        funding, estimated = stats.funding_estimate(rates, entry, exit)
                        eb = ea = data['o'][i + 1]
                        xb = xa = data['c'][j]
                    else:
                        funding, estimated = 0, True
                        eb, ea, xb, xa = data['bo'][i + 1], data['ao'][i + 1], data['bc'][j], data['ac'][j]
                    for key in keys:
                        _, _, feature, label, horizon, direction = key
                        if horizon != h:
                            continue
                        results[key].append({'symbol': symbol, 'signal': times[i], 'start': entry, 'end': exit,
                                             'ret': ret, 'selected': features[i].get(feature) == int(label[1:]),
                                             'base_net': stats.net_return(venue, direction, eb, ea, xb, xa, funding),
                                             'stress_net': stats.net_return(venue, direction, eb, ea, xb, xa, funding, True),
                                             'estimated_cost': int(estimated)})
    return results


def run_holdout(*, registry_dir, prereg_bytes, approved_sha256):
    """Consume one attempt. Return registry receipt; complete output lives in result.json.

    Prereg JSON keys: candidates, periods (per venue: full_start, clean_start, end), draws, dataset_version,
    universe (futures/forex symbol lists), sources (futures/forex absolute paths),
    cost_profile, calendar. Call only after independent approval and snapshot locking.
    """
    actual = hashlib.sha256(prereg_bytes).hexdigest()
    if not isinstance(approved_sha256, str) or actual != approved_sha256:
        raise ValueError('prereg hash mismatch')
    spec = json.loads(prereg_bytes)
    if spec['candidates'] != [list(c) for c in stats.CANDIDATES]:
        raise ValueError('preregistered candidates differ')
    from datetime import datetime, timezone
    def timestamp(value):
        return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp())
    clean = {'futures': timestamp('2026-10-18T09:45:00'),
             'forex': timestamp('2026-10-23T20:00:00')}
    expected = {venue: {'full_start': ref.SPLIT2, 'clean_start': start,
                        'end': timestamp('2026-12-09T00:00:00')} for venue, start in clean.items()}
    if spec['periods'] != expected:
        raise ValueError('invalid holdout periods')
    if type(spec['draws']) is not int or spec['draws'] < 15000:
        raise ValueError('invalid bootstrap draws')
    if set(spec['sources']) != {'futures', 'forex'} or set(spec['universe']) != {'futures', 'forex'}:
        raise ValueError('invalid sources or universe')
    if any(not isinstance(v, list) or not v or any(not isinstance(s, str) or not s for s in v) or len(set(v)) != len(v) for v in spec['universe'].values()):
        raise ValueError('invalid universe')
    if any(not isinstance(p, str) or not Path(p).is_absolute() for p in spec['sources'].values()):
        raise ValueError('source paths must be absolute')
    if not spec['dataset_version'] or not spec['cost_profile'] or not spec['calendar']:
        raise ValueError('missing prereg metadata')
    registry = HoldoutRegistry(registry_dir)
    if registry.state != 'unverified':
        raise ValueError('registry is not unverified')
    marker = registry.dir / 'edge2-attempt.marker'
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(actual + '\n')
        handle.flush()
        os.fsync(handle.fileno())
    dirfd = os.open(registry.dir, os.O_RDONLY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)
    registry.record_access({'action': 'open', 'prereg_sha256': actual})
    with (registry.dir / 'access.jsonl').open('rb') as handle:
        os.fsync(handle.fileno())
    manifest, dataset_hash = _hash_files(spec['sources'])
    seal_hash = registry.seal(dataset_version=spec['dataset_version'], dataset_hash=dataset_hash,
                              universe=spec['universe'], sources=manifest,
                              cost_profile=spec['cost_profile'], calendar=spec['calendar'])
    connections = {}
    try:
        for venue, path in spec['sources'].items():
            connections[venue] = sqlite3.connect(Path(path).as_uri() + '?mode=ro&immutable=1', uri=True)
        events = _events(connections, spec)
    finally:
        for connection in connections.values():
            connection.close()
    analysis = [{'candidate': list(key), 'periods': stats.two_periods(events[key], key[-1],
                spec['periods'][key[0]]['full_start'], spec['periods'][key[0]]['clean_start'],
                spec['periods'][key[0]]['end'], draws=spec['draws'])}
                for key in stats.CANDIDATES]
    if _hash_files(spec['sources']) != (manifest, dataset_hash):
        raise ValueError('dataset changed during analysis')
    return registry.run({'prereg_sha256': actual, 'dataset_hash': dataset_hash,
                         'seal_hash': seal_hash, 'analysis': analysis})


def self_test():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = {name: str(root / (name + '.sqlite')) for name in ('futures', 'forex')}
        for name, path in paths.items():
            with sqlite3.connect(path) as db:
                if name == 'futures':
                    db.execute('create table candles(symbol, interval, time, open, high, low, close, volume)')
                    db.execute('create table funding(symbol, settle_time_ms, funding_rate)')
                else:
                    db.execute('create table candles(symbol, tf, price_type, time, open, high, low, close, volume)')
        from datetime import datetime, timezone
        ts = lambda s: int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())
        spec = {'candidates': [list(c) for c in stats.CANDIDATES],
                'periods': {venue: {'full_start': ref.SPLIT2, 'clean_start': ts(clean),
                                    'end': ts('2026-12-09T00:00:00')}
                            for venue, clean in [('futures', '2026-10-18T09:45:00'),
                                                 ('forex', '2026-10-23T20:00:00')]},
                'draws': 15000, 'dataset_version': 'synthetic', 'universe': {'futures': ['X'], 'forex': ['Y']},
                'sources': paths, 'cost_profile': 'synthetic', 'calendar': 'UTC'}
        prereg = json.dumps(spec).encode()
        sha = hashlib.sha256(prereg).hexdigest()
        directory = root / 'registry'
        try:
            run_holdout(registry_dir=directory, prereg_bytes=prereg, approved_sha256='0' * 64)
            raise AssertionError('bad prereg accepted')
        except ValueError:
            assert not directory.exists()
        connect = sqlite3.connect
        def checked_connect(*args, **kwargs):
            registry = HoldoutRegistry(directory)
            assert registry.state == 'sealed' and registry.verify()
            assert (directory / 'edge2-attempt.marker').exists()
            assert json.loads((directory / 'access.jsonl').read_text().splitlines()[0])['action'] == 'open'
            return connect(*args, **kwargs)
        sqlite3.connect = checked_connect
        two_periods = stats.two_periods
        seen_periods = []
        def checked_periods(events, direction, full_start, clean_start, end, **kwargs):
            seen_periods.append((full_start, clean_start, end))
            return two_periods(events, direction, full_start, clean_start, end, **kwargs)
        stats.two_periods = checked_periods
        try:
            receipt = run_holdout(registry_dir=directory, prereg_bytes=prereg, approved_sha256=sha)
        finally:
            sqlite3.connect = connect
            stats.two_periods = two_periods
        assert seen_periods == [(spec['periods'][key[0]]['full_start'],
                                 spec['periods'][key[0]]['clean_start'],
                                 spec['periods'][key[0]]['end']) for key in stats.CANDIDATES]
        registry = HoldoutRegistry(directory)
        assert receipt['status'] == 'consumed' and registry.verify()
        result = json.loads((directory / 'result.json').read_text())['result']
        assert len(result['analysis']) == 10 and all(set(x['periods']) == {'full', 'clean'} for x in result['analysis'])
        actions = [json.loads(line)['action'] for line in (directory / 'access.jsonl').read_text().splitlines()]
        assert actions == ['open', 'seal', 'run']
        try:
            run_holdout(registry_dir=directory, prereg_bytes=prereg, approved_sha256=sha)
            raise AssertionError('retry accepted')
        except ValueError:
            pass
        failed = root / 'failed'
        Path(paths['futures'] + '-wal').write_bytes(b'synthetic sidecar')
        for attempt in range(2):
            try:
                run_holdout(registry_dir=failed, prereg_bytes=prereg, approved_sha256=sha)
                raise AssertionError('failed attempt retried')
            except (ValueError, FileExistsError):
                pass
        assert (failed / 'edge2-attempt.marker').exists()
    print('synthetic SQLite + real registry integration passed; no research DB accessed')


if __name__ == '__main__':
    import sys
    if sys.argv[1:] != ['--self-test']:
        raise SystemExit('Only --self-test is executable; holdout requires explicit API call')
    self_test()
