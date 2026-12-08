"""C5 research gate: purged walk-forward, DSR/PBO, cost stress, sealed holdout.

Owner-locked thresholds, frozen before any result is viewed and never relaxed
afterwards: DSR >= 0.90; PBO <= 0.20; max drawdown <= 20% on OOS portfolio equity
per account/currency, mark-to-market after all costs, peak-to-trough including
open positions (reported separately for walk-forward, holdout, forward); mean R
> 0 after costs with provenance; >= 100 independent OOS events clustered per
c0-decisions; forward paper 90 consecutive days; holdout consumed exactly once.

Insufficient samples, missing cost provenance or an uncomputable PBO report
insufficient/unavailable and never pass. A pass does not enable Live.
"""
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from random import Random
from statistics import NormalDist, mean, median, stdev

GATE_VERSION = "c5-gate-1"
LIVE_ENABLED_BY_GATE = False
_EULER = 0.5772156649015328606
_NORMAL = NormalDist()


class GateError(ValueError):
    pass


class HoldoutConsumedError(GateError):
    pass


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"invalid {name}")
    return float(value)


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def _sha(obj) -> str:
    return hashlib.sha256(_canonical(obj)).hexdigest()


# ---------------------------------------------------------------- walk-forward


@dataclass(frozen=True)
class Event:
    """One OOS-eligible event: decision at `start`, label/holding resolved at `end`."""

    start: int
    end: int
    label: str = ""

    def __post_init__(self):
        if isinstance(self.start, bool) or isinstance(self.end, bool):
            raise ValueError("timestamps must be UTC Unix seconds")
        if not isinstance(self.start, int) or not isinstance(self.end, int):
            raise ValueError("timestamps must be UTC Unix seconds")
        if self.end < self.start:
            raise ValueError("event horizon must be finite and end >= start")


@dataclass(frozen=True)
class Fold:
    index: int
    test_start: int
    test_end: int
    train: tuple[int, ...]
    test: tuple[int, ...]


def expanding_purged_folds(events, *, train_span, test_span, embargo=None, origin=None):
    """Expanding train, test windows shared across all pairs, purge + embargo at every edge.

    A finite holding horizon is mandatory: without a resolved `end` per event a
    complete purge cannot be claimed. Train keeps only events whose label span
    ends at or before `test_start - embargo`, so no train label or holding
    overlaps a test window and an embargo gap of the declared max holding horizon
    separates them. With `embargo=None` the gap is the longest event span. Warm-up
    before the first test window is train only and never scored.
    """
    events = list(events)
    if not events:
        return []
    if not all(isinstance(e, Event) for e in events):
        raise ValueError("events must be Event")
    if isinstance(train_span, bool) or not isinstance(train_span, int) or train_span <= 0:
        raise ValueError("invalid train_span")
    if isinstance(test_span, bool) or not isinstance(test_span, int) or test_span <= 0:
        raise ValueError("invalid test_span")
    if embargo is None:
        embargo = max(e.end - e.start for e in events)
    if isinstance(embargo, bool) or not isinstance(embargo, int) or embargo < 0:
        raise ValueError("invalid embargo")
    if origin is None:
        origin = min(e.start for e in events)
    if isinstance(origin, bool) or not isinstance(origin, int):
        raise ValueError("invalid origin")
    last_start = max(e.start for e in events)
    folds = []
    test_start = origin + train_span
    while test_start <= last_start:
        test_end = test_start + test_span
        test = tuple(i for i, e in enumerate(events) if test_start <= e.start < test_end)
        if test:
            cut = test_start - embargo
            train = tuple(i for i, e in enumerate(events) if e.end <= cut)
            folds.append(Fold(len(folds), test_start, test_end, train, test))
        test_start = test_end
    return folds


def fold_leakage(folds, events, *, embargo=None) -> list:
    """Human-readable leakage violations for a fold plan; empty means clean."""
    events = list(events)
    if embargo is None:
        embargo = max((e.end - e.start for e in events), default=0)
    problems = []
    for fold in folds:
        overlap = set(fold.train) & set(fold.test)
        if overlap:
            problems.append(f"fold {fold.index}: train/test share events {sorted(overlap)}")
        for i in fold.train:
            if events[i].end > fold.test_start - embargo:
                problems.append(f"fold {fold.index}: train event {i} leaks into test window")
        for i in fold.test:
            if not fold.test_start <= events[i].start < fold.test_end:
                problems.append(f"fold {fold.index}: test event {i} outside test window")
    return problems


# ------------------------------------------------------------------ trial log


@dataclass(frozen=True)
class Trial:
    """One registered trial with synchronized OOS returns; failed trials keep their id."""

    trial_id: str
    config_hash: str
    status: str = "ok"  # "ok" | "failed"
    oos_returns: tuple = ()
    periods_per_year: float = None
    notes: str = ""

    def __post_init__(self):
        if not self.trial_id or not self.config_hash:
            raise ValueError("trial_id and config_hash are required")
        if self.status not in ("ok", "failed"):
            raise ValueError("status must be ok|failed")
        returns = tuple(_finite(v, "oos_return") for v in self.oos_returns)
        object.__setattr__(self, "oos_returns", returns)
        if self.periods_per_year is not None:
            ppy = _finite(self.periods_per_year, "periods_per_year")
            if ppy <= 0:
                raise ValueError("periods_per_year must be positive")
            object.__setattr__(self, "periods_per_year", ppy)


class TrialLog:
    """Append-only registry of every trial with OOS returns, failed ones included.

    DSR and PBO must run against a locked log: the registry is complete before
    any score is computed, so the trial count deflating DSR is the real one.
    """

    def __init__(self, trials=()):
        self._trials = []
        self._locked_hash = None
        for trial in trials:
            self.add(trial)

    def add(self, trial):
        if self._locked_hash is not None:
            raise ValueError("trial log locked; register all trials before locking")
        if not isinstance(trial, Trial):
            raise ValueError("trial must be Trial")
        if any(t.trial_id == trial.trial_id for t in self._trials):
            raise ValueError(f"duplicate trial_id {trial.trial_id}")
        self._trials.append(trial)

    def __len__(self):
        return len(self._trials)

    def __iter__(self):
        return iter(self._trials)

    @property
    def trials(self):
        return tuple(self._trials)

    @property
    def locked_hash(self):
        return self._locked_hash

    def lock(self):
        if self._locked_hash is None:
            self._locked_hash = _sha([asdict(t) for t in self._trials])
        return self._locked_hash

    def save(self, path):
        locked = self.lock()
        payload = {"locked_hash": locked, "trials": [asdict(t) for t in self._trials]}
        Path(path).write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n")
        return locked

    @classmethod
    def load(cls, path):
        payload = json.loads(Path(path).read_text())
        log = cls(
            Trial(trial_id=t["trial_id"], config_hash=t["config_hash"], status=t["status"],
                  oos_returns=tuple(t["oos_returns"]), periods_per_year=t["periods_per_year"],
                  notes=t.get("notes", ""))
            for t in payload["trials"]
        )
        if log.lock() != payload.get("locked_hash"):
            raise ValueError("trial log hash mismatch")
        return log


# ------------------------------------------------------------------------ DSR


def _moments(values):
    n = len(values)
    m = sum(values) / n
    m2 = sum((v - m) ** 2 for v in values) / n
    m3 = sum((v - m) ** 3 for v in values) / n
    m4 = sum((v - m) ** 4 for v in values) / n
    return m, m2, m3, m4


def _period_sharpe(values):
    if len(values) < 2:
        return None
    try:
        sd = stdev(values)
    except Exception:
        return None
    if sd <= 0:
        return None
    return mean(values) / sd


def deflated_sharpe(log, *, selected_id=None, periods_per_year=None):
    """Deflated Sharpe Ratio over the actual registered trial count.

    N counts every trial including failed ones; E[max SR] under N trials raises
    the benchmark, so surviving many attempts must earn a higher raw Sharpe.
    DSR = PSR(E[max SR]) with sample skew/kurtosis of the selected trial's OOS
    returns, all in per-period units. Trials must be locked first.
    """
    if not isinstance(log, TrialLog):
        raise ValueError("log must be TrialLog")
    if log.locked_hash is None:
        raise ValueError("lock the trial log before computing DSR")
    trials = list(log)
    if not trials:
        return {"status": "insufficient", "dsr": None, "n_trials": 0, "reason": "no trials"}
    if selected_id is None:
        if len(trials) != 1:
            raise ValueError("selected_id required when the log holds several trials")
        selected = trials[0]
    else:
        matches = [t for t in trials if t.trial_id == selected_id]
        if not matches:
            raise ValueError(f"unknown trial {selected_id}")
        selected = matches[0]
    returns = list(selected.oos_returns)
    if selected.status != "ok" or len(returns) < 2:
        return {
            "status": "insufficient", "dsr": None, "n_trials": len(trials),
            "n_returns": len(returns), "reason": "selected trial has too few OOS returns",
        }
    if periods_per_year is None:
        periods_per_year = selected.periods_per_year
    sr = _period_sharpe(returns)
    if sr is None:
        return {
            "status": "unavailable", "dsr": None, "n_trials": len(trials),
            "n_returns": len(returns), "reason": "zero variance OOS returns",
        }
    _, m2, m3, m4 = _moments(returns)
    if m2 <= 0:
        return {"status": "unavailable", "dsr": None, "n_trials": len(trials), "reason": "zero variance"}
    skew = (m3 / m2**1.5) if m2 > 0 else 0.0
    kurt = (m4 / m2**2) if m2 > 0 else 3.0
    n = len(trials)
    per_trial_sr = [s for s in (_period_sharpe(list(t.oos_returns)) for t in trials) if s is not None]
    if n == 1:
        sr0 = 0.0
    elif len(per_trial_sr) < 2:
        return {
            "status": "insufficient", "dsr": None, "n_trials": n,
            "reason": "fewer than two measurable trial Sharpes: V[SR] unknown, cannot deflate honestly",
        }
    else:
        v_sr = stdev(per_trial_sr) ** 2
        sr0 = math.sqrt(v_sr) * ((1 - _EULER) * _NORMAL.inv_cdf(1 - 1 / n)
                                 + _EULER * _NORMAL.inv_cdf(1 - 1 / (n * math.e)))
    denom = 1 - skew * sr + ((kurt - 1) / 4) * sr**2
    if denom <= 0:
        return {
            "status": "unavailable", "dsr": None, "n_trials": n,
            "reason": "degenerate PSR denominator",
        }
    z = (sr - sr0) * math.sqrt(len(returns) - 1) / math.sqrt(denom)
    return {
        "status": "ok",
        "dsr": _NORMAL.cdf(z),
        "n_trials": n,
        "n_failed": sum(1 for t in trials if t.status == "failed"),
        "n_returns": len(returns),
        "sr": sr,
        "sr0": sr0,
        "skew": skew,
        "kurtosis": kurt,
        "periods_per_year": periods_per_year,
    }


# ------------------------------------------------------------------------ PBO


def _block_sharpe(values):
    if len(values) < 2:
        return -math.inf
    sd = stdev(values)
    if sd <= 0:
        return -math.inf
    return mean(values) / sd


def pbo_cscv(returns_matrix, *, max_combinations=2048, seed=0):
    """Probability of backtest overfitting via CSCV on the development matrix.

    Rows are configurations, columns are synchronized OOS time blocks. For every
    half-split of blocks the in-sample winner is ranked out-of-sample; PBO is the
    fraction of splits where that winner falls below the OOS median. Development
    only; a complement to purged walk-forward, never a replacement.
    """
    rows = [tuple(_finite(v, "block return") for v in row) for row in returns_matrix]
    n_strategies = len(rows)
    if n_strategies < 2:
        return {"status": "insufficient", "pbo": None, "reason": "need >= 2 configurations"}
    n_blocks = len(rows[0])
    if any(len(r) != n_blocks for r in rows):
        raise ValueError("ragged returns matrix")
    half = n_blocks // 2
    if half < 2:
        return {
            "status": "insufficient", "pbo": None, "n_strategies": n_strategies,
            "n_blocks": n_blocks, "reason": "need >= 4 synchronized time blocks",
        }
    splits = list(combinations(range(n_blocks), half))
    if len(splits) > max_combinations:
        splits = Random(seed).sample(splits, max_combinations)
    omega = 0
    for split in splits:
        chosen = set(split)
        out_cols = [j for j in range(n_blocks) if j not in chosen]
        in_sr = [_block_sharpe([rows[i][j] for j in split]) for i in range(n_strategies)]
        best = max(range(n_strategies), key=lambda i: (in_sr[i], -i))
        out_sr = [_block_sharpe([rows[i][j] for j in out_cols]) for i in range(n_strategies)]
        if out_sr[best] < median(out_sr):
            omega += 1
    return {
        "status": "ok",
        "pbo": omega / len(splits),
        "combinations": len(splits),
        "n_strategies": n_strategies,
        "n_blocks": n_blocks,
    }


# --------------------------------------------------------------------- stress


@dataclass(frozen=True)
class CostedTrade:
    """One closed OOS trade with cost components in account currency."""

    market: str
    gross: float
    risk: float
    fee: float = 0.0
    spread: float = 0.0
    slippage: float = None  # None = baseline slippage unavailable
    funding_swap: float = 0.0
    provenance: bool = False

    def __post_init__(self):
        if not self.market:
            raise ValueError("market is required")
        for name in ("gross", "risk", "fee", "spread", "funding_swap"):
            _finite(getattr(self, name), name)
        _finite(self.risk, "risk")
        if self.risk <= 0:
            raise ValueError("risk must be positive")
        if self.slippage is not None:
            _finite(self.slippage, "slippage")


def stress_slippage(trades, multipliers=(2.0, 3.0)):
    """Re-price OOS trades with slippage x2 and x3, reported per market.

    Missing baseline slippage or missing cost provenance marks the whole market
    unavailable: costs are never silently treated as zero.
    """
    trades = list(trades)
    if not all(isinstance(t, CostedTrade) for t in trades):
        raise ValueError("trades must be CostedTrade")
    for m in multipliers:
        m = _finite(m, "multiplier")
        if m <= 0:
            raise ValueError("multiplier must be positive")
    by_market = {}
    for trade in trades:
        by_market.setdefault(trade.market, []).append(trade)
    report = {}
    for market, rows in sorted(by_market.items()):
        blocked = [
            r for r in rows if not r.provenance or r.slippage is None
        ]
        if blocked:
            reasons = set()
            for r in blocked:
                if not r.provenance:
                    reasons.add("cost provenance missing")
                if r.slippage is None:
                    reasons.add("baseline slippage missing")
            report[market] = {"status": "unavailable", "reason": "; ".join(sorted(reasons))}
            continue

        def mean_r(mult):
            values = [
                (r.gross - r.fee - r.spread - r.funding_swap - mult * r.slippage) / r.risk
                for r in rows
            ]
            return {"status": "ok", "mean_r": mean(values), "n": len(values)}

        entry = {"status": "ok", "baseline": mean_r(1.0), "stress": []}
        for mult in multipliers:
            mult = float(mult)
            entry["stress"].append({"multiplier": mult, **mean_r(mult)})
        report[market] = entry
    return report


# ----------------------------------------------------------- event clustering


@dataclass(frozen=True)
class Decision:
    """One OOS decision; pending/fill/legs/retry of one signal must pre-collapse here."""

    strategy_id: str
    strategy_version: str
    symbol: str
    side: int
    candle_close: int
    start: int
    end: int
    is_btc_beta: bool = None  # None = missing correlation -> BTC-beta cluster
    outcome: str = "closed"  # "closed" | "censored"
    costs_complete: bool = True
    r_multiple: float = None
    fold: int = None

    def __post_init__(self):
        if not self.strategy_id or not self.strategy_version or not self.symbol:
            raise ValueError("strategy_id, strategy_version and symbol are required")
        if self.side not in (-1, 1):
            raise ValueError("side must be +1 or -1")
        for name in ("candle_close", "start", "end"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be UTC Unix seconds")
        if self.end < self.start:
            raise ValueError("decision horizon must be finite and end >= start")
        if self.outcome not in ("closed", "censored"):
            raise ValueError("outcome must be closed|censored")
        if self.r_multiple is not None:
            _finite(self.r_multiple, "r_multiple")
        if self.fold is not None and (isinstance(self.fold, bool) or not isinstance(self.fold, int)):
            raise ValueError("fold must be int")
        if self.is_btc_beta is not None and not isinstance(self.is_btc_beta, bool):
            raise ValueError("is_btc_beta must be bool or None")


@dataclass(frozen=True)
class Cluster:
    members: tuple
    strategy_id: str
    side: int
    symbol: str  # "" = BTC-beta cluster event
    start: int
    end: int
    folds: tuple
    outcome: str
    r_multiple: float
    counts: bool


def _decision_class(d):
    return "beta" if d.is_btc_beta is not False else d.symbol


def _cluster_from(members, decisions):
    members = tuple(sorted(members, key=lambda i: (decisions[i].start, i)))
    ds = [decisions[i] for i in members]
    classes = {_decision_class(d) for d in ds}
    outcome = "closed" if all(d.outcome == "closed" for d in ds) else "censored"
    rs = [d.r_multiple for d in ds]
    r = mean(rs) if all(v is not None for v in rs) else None
    folds = tuple(sorted({d.fold for d in ds if d.fold is not None}))
    counts = outcome == "closed" and all(d.costs_complete for d in ds)
    return Cluster(
        members=members,
        strategy_id="|".join(sorted({d.strategy_id for d in ds})),
        side=ds[0].side,
        symbol="" if classes == {"beta"} else ds[0].symbol,
        start=min(d.start for d in ds),
        end=max(d.end for d in ds),
        folds=folds,
        outcome=outcome,
        r_multiple=r,
        counts=counts,
    )


def cluster_decisions(decisions, *, merge_strategies=False):
    """Collapse OOS decisions into independent event clusters per c0-decisions.

    Unit of counting is the decision cluster, never orders, legs or trees. At one
    candle close, same strategy/version/side: all BTC-beta signals (correlation
    missing counts as beta) form one event, non-beta signals one event per symbol.
    Clusters whose information/holding spans overlap merge transitively, across
    candles included; a cluster spanning folds is counted exactly once, in its
    earliest fold. Different strategies stay separate unless `merge_strategies`
    (sensitivity analysis only). Only closed, cost-complete clusters with an R
    multiple count toward the >= 100 gate; censored ones are reported apart.
    """
    decisions = list(decisions)
    if not all(isinstance(d, Decision) for d in decisions):
        raise ValueError("decisions must be Decision")

    def strategy_key(d):
        return () if merge_strategies else (d.strategy_id, d.strategy_version)

    # Step 1: one event per candle-close group.
    groups = {}
    for i, d in enumerate(decisions):
        key = strategy_key(d) + (d.side, d.candle_close, _decision_class(d))
        groups.setdefault(key, []).append(i)
    provisional = list(groups.values())

    # Step 2: transitively merge overlapping spans inside a compatibility class.
    buckets = {}
    for members in provisional:
        d = decisions[members[0]]
        key = strategy_key(d) + (d.side, _decision_class(d))
        buckets.setdefault(key, []).append(members)
    clusters = []
    for members_list in buckets.values():
        spans = sorted(
            ((min(decisions[i].start for i in m), max(decisions[i].end for i in m), m)
             for m in members_list),
            key=lambda s: (s[0], s[1]),
        )
        current = None
        for start, end, members in spans:
            if current is not None and start <= current[1]:
                current = (min(current[0], start), max(current[1], end), current[2] + members)
            else:
                if current is not None:
                    clusters.append(current[2])
                current = (start, end, list(members))
        if current is not None:
            clusters.append(current[2])
    return sorted(
        (_cluster_from(m, decisions) for m in clusters),
        key=lambda c: (c.start, c.members),
    )


def mean_r(clusters):
    """Mean cluster R after costs; insufficient when nothing counts."""
    values = [c.r_multiple for c in clusters if c.counts and c.r_multiple is not None]
    if not values:
        return {"status": "insufficient", "value": None, "n": 0}
    return {"status": "ok", "value": mean(values), "n": len(values)}


def max_drawdown_pct(equity_points):
    """Peak-to-trough percent on a mark-to-market equity series.

    Open positions must already be marked in the points. A missing mark makes the
    series unavailable: drawdown is never computed from a partial curve.
    """
    points = list(equity_points)
    if not points:
        return {"status": "insufficient", "value": None}
    values = []
    for point in points:
        value = point[1] if isinstance(point, (tuple, list)) else point
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return {"status": "unavailable", "value": None, "reason": "equity mark missing"}
        if value <= 0:
            return {"status": "unavailable", "value": None, "reason": "non-positive equity"}
        values.append(float(value))
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = (peak - value) / peak * 100.0
        worst = max(worst, drawdown)
    return {"status": "ok", "value": worst}


def time_block_ci(values, *, block_size):
    """Time-block CI for mean R; block means with a normal approximation.

    Fewer than two full blocks is insufficient: no dispersion estimate exists.
    """
    if isinstance(block_size, bool) or not isinstance(block_size, int) or block_size <= 0:
        raise ValueError("invalid block_size")
    values = [_finite(v, "value") for v in values]
    n_blocks = len(values) // block_size
    if n_blocks < 2:
        return {"status": "insufficient", "mean": None, "n_blocks": n_blocks}
    blocks = [values[i * block_size:(i + 1) * block_size] for i in range(n_blocks)]
    block_means = [mean(b) for b in blocks]
    half = 1.96 * stdev(block_means) / math.sqrt(n_blocks)
    return {"status": "ok", "mean": mean(block_means), "ci95_half": half, "n_blocks": n_blocks}


# ----------------------------------------------------------- holdout registry


class HoldoutRegistry:
    """Sealed chronological holdout: one seal, exactly one run, immutable results.

    States: unverified -> sealed -> consumed, or -> contaminated at any point.
    The seal freezes dataset/version/hash, universe, sources, cost profile, the
    calendar and the access log. `run` stores an immutable result record bound to
    the seal hash and refuses to run twice.
    """

    def __init__(self, directory):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, name):
        return self.dir / name

    @property
    def state(self):
        if self._path("contaminated.json").exists():
            return "contaminated"
        if self._path("result.json").exists():
            return "consumed"
        if self._path("seal.json").exists():
            return "sealed"
        return "unverified"

    def record_access(self, entry):
        record = {"at": datetime.now(timezone.utc).isoformat(), **entry}
        with self._path("access.jsonl").open("a") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
        return record

    def seal(self, *, dataset_version, dataset_hash, universe, sources, cost_profile, calendar):
        if self.state != "unverified":
            raise GateError(f"cannot seal from state {self.state}")
        if not dataset_version or not dataset_hash:
            raise ValueError("dataset_version and dataset_hash are required")
        payload = {
            "dataset_version": dataset_version,
            "dataset_hash": dataset_hash,
            "universe": universe,
            "sources": sources,
            "cost_profile": cost_profile,
            "calendar": calendar,
        }
        seal_hash = _sha(payload)
        self._path("seal.json").write_text(json.dumps(
            {"payload": payload, "seal_hash": seal_hash, "sealed_at": datetime.now(timezone.utc).isoformat()},
            sort_keys=True, indent=2) + "\n")
        self.record_access({"action": "seal", "seal_hash": seal_hash})
        return seal_hash

    def run(self, result):
        if self.state == "contaminated":
            raise GateError("holdout contaminated; results are void")
        if self._path("result.json").exists():
            raise HoldoutConsumedError("holdout already consumed; exactly one run is allowed")
        if self.state != "sealed":
            raise GateError(f"cannot run holdout from state {self.state}")
        seal = json.loads(self._path("seal.json").read_text())
        record = {"result": result, "seal_hash": seal["seal_hash"]}
        record["result_hash"] = _sha(record)
        self._path("result.json").write_text(json.dumps(
            {**record, "run_at": datetime.now(timezone.utc).isoformat()},
            sort_keys=True, indent=2) + "\n")
        self.record_access({"action": "run", "result_hash": record["result_hash"]})
        return {"status": "consumed", "seal_hash": record["seal_hash"], "result_hash": record["result_hash"]}

    def mark_contaminated(self, reason):
        if not reason:
            raise ValueError("reason is required")
        path = self._path("contaminated.json")
        if not path.exists():
            path.write_text(json.dumps(
                {"reason": reason, "at": datetime.now(timezone.utc).isoformat()},
                sort_keys=True, indent=2) + "\n")
        return self.state

    def verify(self):
        """Recompute seal and result hashes; False means the registry was tampered."""
        try:
            seal = json.loads(self._path("seal.json").read_text())
        except (OSError, ValueError):
            return False
        if _sha(seal["payload"]) != seal["seal_hash"]:
            return False
        result_path = self._path("result.json")
        if not result_path.exists():
            return True
        try:
            record = json.loads(result_path.read_text())
        except (OSError, ValueError):
            return False
        if record.get("seal_hash") != seal["seal_hash"]:
            return False
        return _sha({"result": record["result"], "seal_hash": record["seal_hash"]}) == record.get("result_hash")


# ------------------------------------------------------------- pre-locked gate


@dataclass(frozen=True)
class GateSpec:
    """Owner-approved gate, locked by version/hash before any result is viewed."""

    version: str = GATE_VERSION
    dsr_min: float = 0.90
    pbo_max: float = 0.20
    max_dd_pct: float = 20.0
    min_independent_events: int = 100
    mean_r_min: float = 0.0
    forward_days: int = 90
    early_live_days: int = 30
    holdout_runs: int = 1
    universe: str = ""
    data_version: str = ""
    cost_profile: str = ""
    calendar: str = ""
    trial_log_hash: str = ""
    holdout_seal_hash: str = ""

    def __post_init__(self):
        # Owner-locked floors: a spec may tighten, never loosen.
        if self.version != GATE_VERSION:
            raise ValueError("unknown gate version")
        if _finite(self.dsr_min, "dsr_min") < 0.90:
            raise ValueError("dsr_min locked at >= 0.90")
        if _finite(self.pbo_max, "pbo_max") > 0.20:
            raise ValueError("pbo_max locked at <= 0.20")
        if _finite(self.max_dd_pct, "max_dd_pct") > 20.0:
            raise ValueError("max_dd_pct locked at <= 20%")
        if isinstance(self.min_independent_events, bool) or self.min_independent_events < 100:
            raise ValueError("min_independent_events locked at >= 100")
        if _finite(self.mean_r_min, "mean_r_min") < 0:
            raise ValueError("mean_r_min locked at >= 0 (gate is mean R > 0)")
        if isinstance(self.forward_days, bool) or self.forward_days < 90:
            raise ValueError("forward_days locked at >= 90 consecutive days")
        if isinstance(self.early_live_days, bool) or not 30 <= self.early_live_days <= self.forward_days:
            raise ValueError("early_live_days locked in [30, forward_days]")
        if self.holdout_runs != 1:
            raise ValueError("holdout_runs locked at exactly 1")


def spec_hash(spec):
    if not isinstance(spec, GateSpec):
        raise ValueError("spec must be GateSpec")
    return _sha(asdict(spec))


def preregister(spec, directory):
    """Persist the gate before results exist; identical re-registration is idempotent."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "gate-registration.json"
    digest = spec_hash(spec)
    record = {"spec": asdict(spec), "spec_hash": digest, "registered_at": datetime.now(timezone.utc).isoformat()}
    if path.exists():
        existing = json.loads(path.read_text())
        if existing.get("spec_hash") != digest:
            raise GateError("a different gate spec is already registered; register new research elsewhere")
        return digest
    path.write_text(json.dumps(record, sort_keys=True, indent=2) + "\n")
    return digest


def _metric(status, observed, expected):
    return {"status": status, "observed": observed, "expected": expected}


def _worst(statuses):
    if "fail" in statuses:
        return "fail"
    if "unavailable" in statuses:
        return "unavailable"
    if "insufficient" in statuses:
        return "insufficient"
    return "pass"


def evaluate_gate(*, spec, locked_hash, results):
    """Score results against the pre-locked gate.

    Raises if the spec hash moved since registration: thresholds are locked
    before results and cannot be relaxed after seeing them. Every criterion
    resolves to pass|fail|insufficient|unavailable and overall is pass only when
    all pass; insufficient samples, missing cost provenance or uncomputable PBO
    never pass. The result never authorizes Live.
    """
    if spec_hash(spec) != locked_hash:
        raise GateError("spec hash mismatch: gate must be locked before results; register new research for a new hypothesis")
    criteria = {}

    def _status(payload, key):
        status = payload.get("status") or "insufficient"
        if status not in ("insufficient", "unavailable") and payload.get(key) is None:
            status = "insufficient"
        return status

    d = results.get("dsr") or {}
    dsr_status = _status(d, "dsr")
    if dsr_status == "ok":
        value = _finite(d["dsr"], "dsr")
        criteria["dsr"] = _metric("pass" if value >= spec.dsr_min else "fail", value, f">= {spec.dsr_min}")
    else:
        criteria["dsr"] = _metric(dsr_status, d.get("dsr"), f">= {spec.dsr_min}")

    p = results.get("pbo") or {}
    pbo_status = _status(p, "pbo")
    if pbo_status == "ok":
        value = _finite(p["pbo"], "pbo")
        criteria["pbo"] = _metric("pass" if value <= spec.pbo_max else "fail", value, f"<= {spec.pbo_max}")
    else:
        criteria["pbo"] = _metric(pbo_status, p.get("pbo"), f"<= {spec.pbo_max}")

    m = results.get("mean_r") or {}
    if not m.get("costs_provenance"):
        criteria["mean_r"] = _metric("unavailable", m.get("value"), "> 0 after costs with provenance")
    elif m.get("value") is None:
        criteria["mean_r"] = _metric("insufficient", None, "> 0 after costs with provenance")
    else:
        value = _finite(m["value"], "mean_r")
        criteria["mean_r"] = _metric("pass" if value > spec.mean_r_min else "fail", value, f"> {spec.mean_r_min}")

    e = results.get("independent_events") or {}
    count = e.get("count")
    if count is None:
        criteria["independent_events"] = _metric("insufficient", None, f">= {spec.min_independent_events}")
    elif isinstance(count, bool) or not isinstance(count, int):
        raise ValueError("independent_events.count must be int")
    else:
        criteria["independent_events"] = _metric(
            "pass" if count >= spec.min_independent_events else "insufficient",
            count, f">= {spec.min_independent_events}")

    phases = results.get("phases") or {}
    per_phase = {}
    statuses = []
    for name in ("walk_forward", "holdout", "forward"):
        phase = phases.get(name) or {}
        phase_status = _status(phase, "max_dd_pct")
        if phase_status == "ok":
            value = _finite(phase["max_dd_pct"], f"{name}.max_dd_pct")
            status = "pass" if value <= spec.max_dd_pct else "fail"
        else:
            status = phase_status
        per_phase[name] = _metric(status, phase.get("max_dd_pct"), f"<= {spec.max_dd_pct}%")
        statuses.append(status)
    criteria["max_dd"] = {
        "status": _worst(statuses),
        "observed": per_phase,
        "expected": f"each phase <= {spec.max_dd_pct}% when data is sufficient",
    }

    runs = results.get("holdout_runs")
    if runs is None:
        criteria["holdout_runs"] = _metric("insufficient", None, f"== {spec.holdout_runs}")
    elif isinstance(runs, bool) or not isinstance(runs, int):
        raise ValueError("holdout_runs must be int")
    elif runs == spec.holdout_runs:
        criteria["holdout_runs"] = _metric("pass", runs, f"== {spec.holdout_runs}")
    else:
        criteria["holdout_runs"] = _metric("fail" if runs > spec.holdout_runs else "insufficient",
                                           runs, f"== {spec.holdout_runs}")

    days = results.get("forward_days")
    if days is None:
        criteria["forward_days"] = _metric("insufficient", None, f">= {spec.forward_days} consecutive days")
    elif isinstance(days, bool) or not isinstance(days, int):
        raise ValueError("forward_days must be int")
    elif days >= spec.forward_days:
        criteria["forward_days"] = _metric("pass", days, f">= {spec.forward_days} consecutive days")
    else:
        criteria["forward_days"] = _metric("insufficient", days, f">= {spec.forward_days} consecutive days")

    # Early-live: every criterion except the 90d window must pass, plus >= early_live_days forward.
    core_ok = all(c["status"] == "pass" for n, c in criteria.items() if n != "forward_days")
    full_pass = core_ok and criteria["forward_days"]["status"] == "pass"
    early_live_eligible = core_ok and days is not None and days >= spec.early_live_days
    overall = "pass" if full_pass else "not_pass"
    reasons = [f"{name}: {c['status']}" for name, c in criteria.items() if c["status"] != "pass"]
    return {
        "spec_hash": locked_hash,
        "criteria": criteria,
        "overall": overall,
        "early_live_eligible": early_live_eligible,
        "full_pass": full_pass,
        "reasons": reasons,
        "execution_authorized": LIVE_ENABLED_BY_GATE,
    }
