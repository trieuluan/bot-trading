"""Audit deal costs without changing runtime PnL."""

import math


def _field(raw):
    if isinstance(raw, dict):
        raw = raw.get("amount")
    if raw is None:
        return None, "missing"
    if isinstance(raw, bool):
        return None, "invalid"
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None, "invalid"
    return (value, "ok") if math.isfinite(value) else (None, "invalid")


def deal_cost_audit(deals):
    deals = list(deals or [])
    kinds = [deal.get("type") for deal in deals]
    missing = [f"{kind}_deal" for kind in ("open", "close") if kind not in kinds]
    total = 0.0
    for deal in deals:
        kind = deal.get("type")
        if kind not in ("open", "close"):
            missing.append(f"{kind}.type:unsupported")
            continue
        for name in ("commission", "swap", "profit"):
            value, state = _field(deal.get(name))
            if state == "missing" and name == "profit" and kind == "open":
                continue
            if state == "ok":
                total += value
            else:
                missing.append(f"{kind}.{name}:{state}")
    return {"cost_complete": not missing, "cost_missing": sorted(set(missing)),
            "net_pnl_strict": None if missing else total}
