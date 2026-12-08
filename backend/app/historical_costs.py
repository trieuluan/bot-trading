"""Read-only historical cost observations; no database or execution access.

MEXC: https://mexcdevelop.github.io/apidocs/contract_v1_en/
Exness observations must be archived at the time they were actually obtained.
"""

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx

MEXC_HISTORY = "https://contract.mexc.com/api/v1/contract/funding_rate/history"


def mexc_funding_history(symbol, start_ms, end_ms, *, client=None, page_size=1000):
    """Fetch [start_ms, end_ms); unavailable means history cannot be trusted as complete."""
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]+_[A-Z0-9]+", symbol):
        raise ValueError("Invalid MEXC symbol")
    if any(isinstance(x, bool) or not isinstance(x, int) for x in (start_ms, end_ms, page_size)) or start_ms < 0 or end_ms <= start_ms or not 1 <= page_size <= 1000:
        raise ValueError("Invalid time range or page size")
    owned = client is None
    client = client or httpx.Client(timeout=15, follow_redirects=False)
    records = {}
    retrieved_at = datetime.now(timezone.utc).isoformat()
    try:
        page = 1
        expected_total = None
        while True:
            response = client.get(MEXC_HISTORY, params={"symbol": symbol, "page_num": page, "page_size": page_size})
            response.raise_for_status()
            payload = response.json()
            data = payload["data"]
            if payload.get("success") is not True or not isinstance(data, dict):
                raise ValueError("MEXC rejected request")
            rows, current, total = data["resultList"], data["currentPage"], data["totalPage"]
            if not isinstance(rows, list) or isinstance(current, bool) or isinstance(total, bool) or not isinstance(current, int) or not isinstance(total, int) or current != page or total < 0 or page > max(total, 1) or (not rows and page < total):
                raise ValueError("Invalid pagination")
            if expected_total is not None and total != expected_total:
                raise ValueError("Pagination changed during retrieval")
            expected_total = total
            for row in rows:
                timestamp = row["settleTime"]
                if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0 or row["symbol"] != symbol or isinstance(row["fundingRate"], bool):
                    raise ValueError("Invalid funding record")
                rate = Decimal(str(row["fundingRate"]))
                if not rate.is_finite():
                    raise ValueError("Invalid funding rate")
                if timestamp in records:
                    raise ValueError("Duplicate funding records; pagination may have shifted")
                records[timestamp] = rate
            if page >= total:
                break
            page += 1
        # Exhausting the published pages proves only what the API returned, not
        # that MEXC retains the whole requested historical interval.
        selected = [{"settle_time_ms": t, "funding_rate": str(rate)} for t, rate in sorted(records.items()) if start_ms <= t < end_ms]
        return {"status": "available" if selected else "unavailable", "records": selected,
                "coverage": "unverified", "source": MEXC_HISTORY, "symbol": symbol,
                "requested_start_ms": start_ms, "requested_end_ms": end_ms, "retrieved_at": retrieved_at}
    except (httpx.HTTPError, ValueError, TypeError, KeyError, InvalidOperation, OverflowError) as exc:
        return {"status": "unavailable", "records": [], "coverage": "unverified", "source": MEXC_HISTORY,
                "symbol": symbol, "requested_start_ms": start_ms, "requested_end_ms": end_ms,
                "retrieved_at": retrieved_at, "reason": type(exc).__name__}
    finally:
        if owned:
            client.close()


def exness_cost_observation(symbol, observed_at_ms, *, bid=None, ask=None, swap_long=None, swap_short=None,
                            swap_unit=None, source=None, account_scope=None):
    """Represent one timestamped observation, never extrapolate it into history."""
    if not isinstance(symbol, str) or not symbol.strip() or isinstance(observed_at_ms, bool) or not isinstance(observed_at_ms, int) or observed_at_ms < 0:
        raise ValueError("Invalid symbol or observation time")
    def number(value):
        if value is None or isinstance(value, bool):
            return None
        try:
            value = Decimal(str(value))
            return value if value.is_finite() else None
        except (InvalidOperation, ValueError):
            return None
    bid, ask, long, short = map(number, (bid, ask, swap_long, swap_short))
    provenance = bool(isinstance(source, str) and source.strip() and isinstance(account_scope, str) and account_scope.strip())
    spread_ok = provenance and bid is not None and ask is not None and bid > 0 and ask >= bid
    swap_ok = provenance and long is not None and short is not None and isinstance(swap_unit, str) and bool(swap_unit.strip())
    return {"symbol": symbol, "observed_at_ms": observed_at_ms, "source": source, "account_scope": account_scope,
            "spread": {"status": "available" if spread_ok else "unavailable", "value": str(ask - bid) if spread_ok else None, "unit": "price" if spread_ok else None},
            "swap": {"status": "available" if swap_ok else "unavailable", "long": str(long) if swap_ok else None,
                     "short": str(short) if swap_ok else None, "unit": swap_unit if swap_ok else None}}
