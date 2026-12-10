"""Paper-futures risk caps: defaults, absurd-value validation, epoch store. Defaults are NOT ceilings (UI1)."""
import hashlib
import json
import math
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class RiskCaps:
    risk_per_trade: float = 0.005
    risk_per_pair: float = 0.02
    risk_total: float = 0.04
    beta_max: int = 3
    gross_max: float = 2.0
    daily_loss: float = 0.05
    daily_loss_mode: str = "would_halt"  # would_halt (observe) | halt

DEFAULTS = RiskCaps()
ENV_DEFAULTS = {
    "futures_paper": DEFAULTS,
    "forex_demo": RiskCaps(gross_max=6.0),
    "forex_live": RiskCaps(
        risk_per_trade=0.005,
        risk_per_pair=0.015,
        risk_total=0.03,
        beta_max=2,
        gross_max=4.0,
        daily_loss=0.03,
        daily_loss_mode="halt",
    ),
}
CAPS_ENVIRONMENTS = tuple(ENV_DEFAULTS.keys())
MODES = ("would_halt", "halt")
# Raise-above-default fields; daily_loss counts only when raised (a lower loss limit is safer).
ABOVE_FIELDS = ("risk_per_trade", "risk_per_pair", "risk_total", "beta_max", "gross_max", "daily_loss")


def defaults_for(environment="futures_paper"):
    return ENV_DEFAULTS.get(environment, DEFAULTS)

def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0

def validate_limits(order, pair, total, beta, gross):
    """Absurd-value check shared by API, admission and simulator. Raises ValueError."""
    if not all(_num(v) for v in (order, total, gross)) or (pair is not None and not _num(pair)):
        raise ValueError("caps must be finite numbers > 0")
    if order > 1 or total > 1 or order > total:
        raise ValueError("risk per trade must be <= 100% and <= total risk")
    if pair is not None and not order <= pair <= total:
        raise ValueError("risk per pair must be between risk per trade and total risk")
    if isinstance(beta, bool) or not isinstance(beta, int) or beta < 1:
        raise ValueError("beta cap must be an integer >= 1")

def validate_caps(c):
    validate_limits(c.risk_per_trade, c.risk_per_pair, c.risk_total, c.beta_max, c.gross_max)
    if not _num(c.daily_loss) or c.daily_loss > 1:
        raise ValueError("daily loss must be in (0, 1]")
    if c.daily_loss_mode not in MODES:
        raise ValueError("daily_loss_mode must be would_halt or halt")
    return c

def above_default(c, defaults=None):
    base = defaults or DEFAULTS
    return [f for f in ABOVE_FIELDS if getattr(c, f) > getattr(base, f)]

def as_dict(c):
    return asdict(c)

def from_row(row):
    return RiskCaps(row.risk_per_trade, row.risk_per_pair, row.risk_total, row.beta_max, row.gross_max,
                    row.daily_loss, row.daily_loss_mode)


def study_spec_hash(*, configs, universe, timeframes, start_at, commit):
    """Study identity for the forward run: plugin params, universe, timeframes, FIRST start_at, commit code.

    NEVER includes caps/epochs (UI-editable, UI1): editing caps must not invalidate the study hash."""
    payload = {"configs": configs, "universe": universe, "timeframes": timeframes,
               "start_at": start_at, "commit": commit}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
