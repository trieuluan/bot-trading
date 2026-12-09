"""Exploratory portfolio metrics; no execution or Live eligibility.

Marks are (aware datetime, equity or None), ordered strictly by time. Callers
must include every expected replay tick, representing missing marks with None.
Boundary returns never interpolate or forward-fill. Percentages are fractions.
"""
import math
import random
from datetime import datetime, timedelta, timezone
from statistics import mean, stdev


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware datetimes")
    return value.astimezone(timezone.utc)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _marks(marks):
    result = []
    for timestamp, value in marks:
        timestamp = _utc(timestamp)
        if result and timestamp <= result[-1][0]:
            raise ValueError("marks must be strictly increasing")
        if value is not None and (not _number(value) or value < 0):
            raise ValueError("equity must be finite and nonnegative or None")
        result.append((timestamp, value))
    return result


def periodic_returns(marks, start, end, *, frequency):
    """Return every complete calendar period in [start,end]; gaps remain explicit.

    start/end must themselves be exact UTC calendar boundaries. A missing mark
    anywhere in a period, including its endpoints, makes that period unavailable.
    """
    start, end = _utc(start), _utc(end)
    if frequency not in ('weekly', 'monthly') or start >= end:
        raise ValueError("invalid frequency or range")
    def boundary(t):
        return (t.hour, t.minute, t.second, t.microsecond) == (0, 0, 0, 0) and (t.weekday() == 0 if frequency == 'weekly' else t.day == 1)
    if not boundary(start) or not boundary(end):
        raise ValueError("start and end must be calendar boundaries")
    points = _marks(marks)
    lookup = dict(points)
    periods = []
    current = start
    while current < end:
        following = current + timedelta(days=7) if frequency == 'weekly' else current.replace(year=current.year + (current.month == 12), month=current.month % 12 + 1)
        first, last = lookup.get(current), lookup.get(following)
        missing = first is None or last is None or any(value is None for t, value in points if current <= t <= following)
        available = not missing and first > 0
        periods.append({'start': current, 'end': following, 'status': 'ok' if available else 'unavailable',
                        'equity_start': first, 'equity_end': last,
                        'pnl': last - first if available else None,
                        'return': last / first - 1 if available else None})
        current = following
    return periods


def max_drawdown(marks):
    """MTM drawdown over all supplied ticks; missing equity invalidates result."""
    points = _marks(marks)
    if not points or any(v is None for _, v in points) or points[0][1] <= 0:
        return {'status': 'unavailable', 'max_drawdown': None}
    peak, worst = points[0][1], 0.0
    for _, value in points:
        peak = max(peak, value)
        worst = max(worst, (peak - value) / peak)
    return {'status': 'ok', 'max_drawdown': worst}


def paired_block_bootstrap(left, right, *, block_size=4, samples=10000, seed=2026):
    """Moving-block percentile CI of mean paired weekly return differences.

    Inputs are periodic_returns output with identical, consecutive weekly bounds.
    At least two full blocks are required; no missing weeks may be discarded.
    """
    if not isinstance(block_size, int) or isinstance(block_size, bool) or block_size < 1 or not isinstance(samples, int) or isinstance(samples, bool) or samples < 1:
        raise ValueError('invalid bootstrap parameters')
    base = {'status': 'insufficient', 'mean_difference': None, 'ci_low': None, 'ci_high': None,
            'block_size': block_size, 'samples': samples, 'seed': seed}
    if len(left) != len(right) or len(left) < 2 * block_size:
        return base
    differences = []
    previous = None
    for a, b in zip(left, right):
        if (a.get('start'), a.get('end')) != (b.get('start'), b.get('end')):
            return base
        try:
            start, end = _utc(a['start']), _utc(a['end'])
        except (KeyError, ValueError):
            return base
        if start.weekday() != 0 or start.time() != datetime.min.time() or end - start != timedelta(days=7) or (previous is not None and previous != start):
            return base
        if a.get('status') != 'ok' or b.get('status') != 'ok' or not _number(a.get('return')) or not _number(b.get('return')):
            return base
        differences.append(a['return'] - b['return'])
        previous = end
    rng = random.Random(seed)
    n = len(differences)
    estimates = []
    for _ in range(samples):
        draw = []
        while len(draw) < n:
            index = rng.randrange(n - block_size + 1)
            draw.extend(differences[index:index + block_size])
        estimates.append(mean(draw[:n]))
    estimates.sort()
    def quantile(p):
        position = (samples - 1) * p
        i = int(position)
        return estimates[i] + (estimates[min(i + 1, samples - 1)] - estimates[i]) * (position - i)
    return {**base, 'status': 'ok', 'mean_difference': mean(differences), 'ci_low': quantile(.025), 'ci_high': quantile(.975)}


def trial_statistics(log, *, selected_id, weekly_boundaries, expected_trials=102):
    """DSR/PBO only for locked, complete, synchronized weekly trial logs.

    weekly_boundaries is a mapping trial_id -> sequence of (start,end) pairs;
    failed trials remain counted and make both scores insufficient. PBO uses
    consecutive four-week compounded blocks. Unknown history remains unknown.
    """
    trials = list(log)
    n_failed = sum(t.status != 'ok' for t in trials)
    base = {'status': 'insufficient', 'n_trials': len(trials), 'n_failed': n_failed,
            'sharpe_variance': None, 'dsr': None, 'pbo': None,
            'assumption': 'independent trials assumed; random seeds correlated; prior selection history unknown',
            'label': 'exploratory / paper_only'}
    if not getattr(log, 'locked_hash', None) or len(trials) < expected_trials or n_failed or not trials:
        return base
    ids = [t.trial_id for t in trials]
    if selected_id not in ids or len(set(ids)) != len(ids) or set(weekly_boundaries) != set(ids):
        return base
    bounds = weekly_boundaries[ids[0]]
    if len(bounds) < 16 or any(tuple(weekly_boundaries[i]) != tuple(bounds) for i in ids):
        return base
    try:
        normalized = [(_utc(a), _utc(b)) for a, b in bounds]
    except (TypeError, ValueError):
        return base
    if any(a.weekday() != 0 or a.time() != datetime.min.time() or b - a != timedelta(days=7) or (i and normalized[i-1][1] != a) for i, (a, b) in enumerate(normalized)):
        return base
    n = len(bounds)
    # ponytail: PBO uses 16 equal blocks over the most recent weeks when history exceeds 64 weeks.
    width = 4 if n <= 64 else n // 16
    if n <= 64 and n % 4:
        return base
    used = n if n <= 64 else 16 * width
    rows = [list(t.oos_returns) for t in trials]
    if any(len(row) != n or any(not _number(v) or v <= -1 for v in row) or stdev(row) == 0 for row in rows):
        return base
    sharpes = [mean(row) / stdev(row) for row in rows]
    variance = stdev(sharpes) ** 2
    base['sharpe_variance'] = variance
    base['pbo_blocks'] = {'weeks_per_block': width, 'weeks_used': used, 'weeks_total': n}
    if variance == 0:
        return base
    blocks = [[math.prod(1 + v for v in row[i:i+width]) - 1 for i in range(n - used, n, width)] for row in rows]
    count = len(blocks[0])
    # ponytail: cap CSCV at 16 blocks; use bounded split sampling for longer histories.
    if count > 16 or count % 2:
        return base
    if any(stdev(row) == 0 for row in blocks):
        return base
    try:
        from .research_validation import deflated_sharpe, pbo_cscv
    except ImportError:
        return {**base, 'reason': 'research_validation unavailable'}
    dsr = deflated_sharpe(log, selected_id=selected_id, periods_per_year=52)
    pbo = pbo_cscv(blocks, seed=2026)
    if dsr.get('status') != 'ok' or pbo.get('status') != 'ok':
        return base
    return {**base, 'status': 'ok', 'dsr': dsr['dsr'], 'pbo': pbo['pbo']}


def research_gate(*, clusters, weeks, base_return, stress_return, maxdd, paired_ci, dsr=None, pbo=None, integrity=None):
    """Descriptive pre-paper gate. False checks fail; missing checks insufficient."""
    values = {'clusters': (clusters, lambda x: x >= 100), 'weeks': (weeks, lambda x: x >= 52),
              'base_return': (base_return, lambda x: x > 0), 'stress_return': (stress_return, lambda x: x > 0),
              'maxdd': (maxdd, lambda x: 0 <= x <= .20), 'paired_ci': (paired_ci, lambda x: x > 0),
              'dsr': (dsr, lambda x: .90 <= x <= 1), 'pbo': (pbo, lambda x: 0 <= x <= .20)}
    checks = {name: ('insufficient' if not _number(value) else 'pass' if test(value) else 'fail') for name, (value, test) in values.items()}
    checks['integrity'] = 'pass' if integrity is True else 'fail' if integrity is False else 'insufficient'
    status = 'fail' if 'fail' in checks.values() else 'insufficient' if 'insufficient' in checks.values() else 'pass'
    return {'status': status, 'checks': checks, 'label': 'exploratory / paper_only', 'live_eligible': False}
