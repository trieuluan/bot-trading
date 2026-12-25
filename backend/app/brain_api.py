"""Bot Brain live API endpoints: 21-pair evaluation overview and 4-plugin validation telemetry."""

import math
import time
from datetime import datetime, timezone
from urllib.parse import unquote

from fastapi import APIRouter
from sqlalchemy import case, select

from . import risk_caps, strategies
from .db import (
    EvaluationTrace,
    ExnessExecutionState,
    ForexInstrumentState,
    MarketCandle,
    PaperWallet,
    RiskCapEpoch,
    RiskCapEpochRuntime,
    RunnerEvaluation,
    RunnerPosition,
    Session,
    WorkspaceCandle,
)
from .execution_policy import leg_never_opened, policy_summary, take_profit_labels, take_profits
from .exness_feed import workspace_for_mode
from .exness_mode import active_account_id, active_mode, live_mode
from .exness_quotes import quotes
from .forex_symbols import SYMBOLS as FOREX_SYMBOLS
from .futures_symbols import SYMBOLS as FUTURES_SYMBOLS
from .mexc import SOURCE as MEXC_SOURCE
from .mexc import TIMEFRAME as MEXC_TIMEFRAME
from .paper import portfolio as mexc_portfolio

router = APIRouter(prefix="/api/brain", tags=["brain"])

STRATEGY_IDS = (
    "donchian_ts_momentum",
    "ema_pullback",
    "bb_squeeze_breakout",
    "rsi2_mean_reversion",
)

STRATEGY_DEFAULTS = {
    "donchian_ts_momentum": {
        "version": 1,
        "strategy": "donchian_ts_momentum",
        "entry_window": 20,
        "exit_window": 10,
        "atr_period": 14,
        "stop_atr": 2.0,
    },
    "ema_pullback": {
        "version": 1,
        "strategy": "ema_pullback",
        "fast": 50,
        "slow": 200,
        "atr_period": 14,
        "stop_atr": 2.0,
    },
    "bb_squeeze_breakout": {
        "version": 1,
        "strategy": "bb_squeeze_breakout",
        "bb_period": 20,
        "bb_std": 2.0,
        "squeeze_lookback": 100,
        "stop_atr": 2.0,
    },
    "rsi2_mean_reversion": {
        "version": 1,
        "strategy": "rsi2_mean_reversion",
        "rsi_period": 2,
        "rsi_low": 10,
        "trend_sma": 200,
        "exit_sma": 5,
        "max_hold": 5,
        "atr_period": 14,
        "stop_atr": 2.0,
    },
}

STRATEGY_TIMEFRAMES = {
    "donchian_ts_momentum": "H4",
    "ema_pullback": "H4",
    "bb_squeeze_breakout": "H4",
    "rsi2_mean_reversion": "D1",
}


def _iso_utc(ts: int | None) -> str:
    if not ts:
        return "unavailable"
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _unwrap_features(raw_features: dict | None) -> dict:
    if not isinstance(raw_features, dict):
        return {}
    out = {}
    for k, item in raw_features.items():
        if isinstance(item, dict) and not item.get("missing"):
            out[k] = item.get("value")
        else:
            out[k] = None
    return out


def _mexc_market_info(session, symbol: str, now: int) -> dict:
    idx = FUTURES_SYMBOLS.index(symbol) + 1
    wallet = session.get(PaperWallet, idx)
    q = wallet.quote if wallet else None
    price = None
    spread = None
    funding = None
    if q:
        bid, ask = q.get("bid1"), q.get("ask1")
        price = q.get("lastPrice") or q.get("fairPrice") or bid
        if bid and ask and bid > 0 and ask >= bid:
            spread = ask - bid
        if q.get("fundingRate") is not None:
            funding = float(q["fundingRate"])

    mexc_sym = symbol.replace("_", "/") + ":USDT"
    recent = session.scalars(
        select(MarketCandle)
        .where(
            MarketCandle.source == MEXC_SOURCE,
            MarketCandle.symbol == mexc_sym,
            MarketCandle.timeframe == MEXC_TIMEFRAME,
        )
        .order_by(MarketCandle.time.desc())
        .limit(97)
    ).all()
    if price is None and recent:
        price = recent[0].close
    change_24h = None
    if recent and price and len(recent) >= 2 and recent[-1].close > 0:
        change_24h = (price - recent[-1].close) / recent[-1].close * 100.0
    return {
        "price": price,
        "change_24h_pct": change_24h,
        "spread": spread,
        "funding_rate": funding,
    }


def _exness_market_info(session, symbol: str, now: int, *, mode=None, account=None) -> dict:
    mode = mode or active_mode(session)
    workspace_id = workspace_for_mode(mode)
    account = active_account_id(mode) if account is None else account
    stream = quotes.snapshot(symbol) if account and quotes.active_account == account else {}
    if quotes.active_account != account:
        stream = {}
    tick = stream.get("quote")
    price = tick["bid"] if tick else None
    spread = (tick["ask"] - tick["bid"]) if tick and tick.get("ask") and tick.get("bid") else None

    recent = session.scalars(
        select(WorkspaceCandle)
        .where(
            WorkspaceCandle.workspace_id == workspace_id,
            WorkspaceCandle.symbol == symbol,
            WorkspaceCandle.timeframe == "15m",
            WorkspaceCandle.price_type == "bid",
        )
        .order_by(WorkspaceCandle.time.desc())
        .limit(97)
    ).all()
    if price is None and recent:
        price = recent[0].close
        ask_bar = session.scalar(
            select(WorkspaceCandle)
            .where(
                WorkspaceCandle.workspace_id == workspace_id,
                WorkspaceCandle.symbol == symbol,
                WorkspaceCandle.timeframe == "15m",
                WorkspaceCandle.price_type == "ask",
                WorkspaceCandle.time == recent[0].time,
            )
            .limit(1)
        )
        if ask_bar:
            spread = max(0.0, ask_bar.close - recent[0].close)

    change_24h = None
    if recent and price and len(recent) >= 2 and recent[-1].close > 0:
        change_24h = (price - recent[-1].close) / recent[-1].close * 100.0

    inst = session.get(ForexInstrumentState, (workspace_id, symbol))
    default_cs = (100.0 if symbol == "XAUUSD" else 100_000.0) if mode == "demo" else None
    inst_snap = inst.snapshot if (inst and isinstance(inst.snapshot, dict)) else {}
    raw_cs = inst_snap.get("contract_size") or (inst_snap.get("trading_conditions") or {}).get("contract_size")
    try:
        contract_size = float(raw_cs)
        if not math.isfinite(contract_size) or contract_size <= 0:
            raise ValueError
    except (TypeError, ValueError):
        contract_size = default_cs
    return {
        "price": price,
        "change_24h_pct": change_24h,
        "spread": spread,
        "funding_rate": None,
        "contract_size": contract_size,
    }


def _execution_view(pos: RunnerPosition | None, snap: dict) -> dict | None:
    planned = snap.get("planned") if isinstance(snap, dict) else None
    raw = (
        dict(pos.execution_plan)
        if pos is not None and isinstance(pos.execution_plan, dict)
        else dict(planned.get("execution_plan"))
        if isinstance(planned, dict) and isinstance(planned.get("execution_plan"), dict)
        else None
    )
    if not raw and pos is None:
        return None
    if pos is not None:
        raw = raw or {}
        raw["position_status"] = pos.status
        raw["position_id"] = pos.id
        raw["order_ticket"] = pos.broker_order_id or pos.order_id or pos.id[:8]
        raw["position_side"] = pos.side
        raw["current_stop"] = float(pos.stop)
        if pos.opened_at is not None and raw.get("fill_entry") is None:
            raw["fill_entry"] = float(pos.entry)
    entry = float(pos.entry) if pos is not None else raw.get("fill_entry") or raw.get("signal_entry")
    stop = raw.get("initial_stop")
    if stop is None and pos is not None:
        stop = pos.stop
    risk = abs(entry - stop) if isinstance(entry, (int, float)) and isinstance(stop, (int, float)) else 0
    side = pos.side if pos is not None else raw.get("side") or snap.get("side") or (planned.get("side") if isinstance(planned, dict) else None)
    direction = 1 if side == "long" else -1 if side == "short" else 0
    legs = raw.get("exness_legs") or {}
    parts = take_profits(raw)
    if legs:
        parts = [part for part in parts if part["name"] in legs]
        try:
            volumes = [float(legs[part["name"]]["request"]["volume"]) for part in parts]
        except (KeyError, TypeError, ValueError):
            volumes = []
        weights = volumes if len(volumes) == len(parts) and all(math.isfinite(value) and value > 0 for value in volumes) else [part.get("fraction", 0) for part in parts]
        total = sum(weights)
        if total:
            parts = [{**part, "fraction": weight / total} for part, weight in zip(parts, weights)]
    elif raw.get("single_leg_fallback") and parts:
        parts = [{**parts[-1], "fraction": 1.0}]
    labels = take_profit_labels(parts)
    raw["take_profits"] = [
        {**part, "label": labels[part["name"]], "done": bool(raw.get(f"{part['name']}_done")),
         "not_opened": leg_never_opened(legs.get(part["name"]) or {}),
         "r": direction * (part["price"] - entry) / risk
         if direction and risk and isinstance(part.get("price"), (int, float)) else None}
        for part in parts
    ]
    return raw


def _format_execution_badge(ev: dict, pos: RunnerPosition | None) -> str | None:
    ex = ev.get("execution")
    if isinstance(ex, dict):
        if pos is not None and pos.status == "staging":
            tf_lbl = "H1" if ex.get("entry_timeframe") == 3600 else "M15"
            return f"STAGING {tf_lbl} ({ex.get('bars_waited', 0)}/{ex.get('max_wait_bars', 6)})"
        if pos is not None and pos.status == "open":
            if ex.get("single_leg_fallback"):
                return "1 CHÂN (MIN LOT)"
            done = [part for part in ex.get("take_profits", []) if part.get("done")]
            if done and ex.get("trail_activated"):
                labels = ", ".join(part["label"] for part in done)
                fraction = sum(part.get("fraction") or 0 for part in done)
                return f"{labels} {fraction:.0%} · TRAIL"
            if ex.get("trail_activated"):
                return "TRAILING H4"
            if ex.get("fill_reason") and str(ex["fill_reason"]).startswith("market_fallback"):
                return "FALLBACK MKT"
            return "ĐANG GIỮ LỆNH"
        br = str(ev.get("blocked_reason") or ex.get("blocked_reason") or "")
        if br.startswith("room_to_run:"):
            r_val = ex.get("room_to_run_r")
            return f"BLOCKED: CẢN {r_val:.2f}R" if isinstance(r_val, (int, float)) else "BLOCKED: CẢN"
    return "ĐANG GIỮ LỆNH" if pos is not None and pos.status == "open" else None


def _serialize_strategy_eval(
    *,
    sid: str,
    rows: list[EvaluationTrace],
    act_pos: RunnerPosition | None,
    market: str,
    symbol: str,
    market_info: dict,
    registry: dict,
) -> dict:
    unit = symbol.split("_")[0] if market == "futures" else "lot"
    mod = registry.get(sid)
    version = f"v{mod.version}" if mod else "v1.0.0"
    cfg_hash = strategies.config_hash(STRATEGY_DEFAULTS[sid])[:12]
    tf = STRATEGY_TIMEFRAMES[sid]
    if not rows:
        return {
            "strategy_id": sid,
            "timeframe": tf,
            "state": "unavailable",
            "side": None,
            "entry": None,
            "stop": None,
            "target": None,
            "size": None,
            "size_unit": unit,
            "checklist": [],
            "would_block": [],
            "features": {},
            "blocked_reason": "Chưa có evaluation_trace từ runner",
            "summary": "Chưa có bản ghi evaluation_trace từ runner H4/D1",
            "traces": [],
            "execution": _execution_view(act_pos, {}),
            "execution_policy": policy_summary(sid),
            "baseline_2r_outcome": None,
        }
    latest = rows[0]
    snap = latest.snapshot or {}
    state = snap.get("state") or "unavailable"
    planned = snap.get("planned") or {}
    side = snap.get("side") or planned.get("side")
    entry = (
        float(act_pos.entry)
        if act_pos is not None
        else snap.get("entry")
        if snap.get("entry") is not None
        else planned.get("entry")
    )
    stop = (
        float(act_pos.stop)
        if act_pos is not None
        else snap.get("stop")
        if snap.get("stop") is not None
        else planned.get("stop")
    )
    target = (
        float(act_pos.target)
        if act_pos is not None and act_pos.target is not None
        else snap.get("target")
        if snap.get("target") is not None
        else planned.get("target")
    )
    would_block = list(snap.get("would_block") or [])
    feats = _unwrap_features(snap.get("features"))
    checklist = [
        {
            "id": blk.get("id", "check"),
            "passed": blk.get("passed"),
            "observed": str(blk.get("observed", "—")),
            "expected": str(blk.get("expected", "—")),
            "observed_raw": blk.get("observed"),
            "expected_raw": blk.get("expected"),
            "not_applicable": bool(act_pos is None and blk.get("id") in ("channel_exit", "sma_exit")),
            "reason": str(blk.get("reason", "—")),
            "as_of": _iso_utc(blk.get("as_of") or latest.as_of),
        }
        for blk in (snap.get("checklist") or [])
    ]
    raw_sz = float(act_pos.size) if act_pos is not None else snap.get("size")
    if isinstance(raw_sz, (int, float)) and not isinstance(raw_sz, bool) and raw_sz > 0:
        if market == "forex":
            cs = float(market_info.get("contract_size") or (100.0 if symbol == "XAUUSD" else 100_000.0))
            display_size = round(float(raw_sz) / cs, 4)
        else:
            display_size = round(float(raw_sz), 4)
    else:
        display_size = None
    blocked_reason = snap.get("blocked_reason")
    exec_view = _execution_view(act_pos, snap)
    if act_pos is not None and act_pos.status == "staging" and exec_view:
        summary = f"Canh vào ({exec_view.get('bars_waited', 0)}/{exec_view.get('max_wait_bars', 6)}) · Cản/TP {target or 'null'}"
    elif state == "ready":
        summary = f"{side.upper()} Entry {entry} · SL {stop}" if side and entry is not None else "READY"
    elif state == "blocked":
        summary = f"Bị chặn: {blocked_reason or ', '.join(would_block) or 'risk gate'}"
    elif state == "no_signal":
        summary = f"Nến {_iso_utc(latest.as_of)}: chưa có điểm vào ({len(checklist)} checks)"
    else:
        summary = blocked_reason or f"Trạng thái {state}"

    return {
        "strategy_id": sid,
        "timeframe": tf,
        "state": state,
        "side": side,
        "entry": entry,
        "stop": stop,
        "target": target,
        "size": display_size,
        "size_unit": unit,
        "checklist": checklist,
        "would_block": would_block,
        "features": feats,
        "blocked_reason": blocked_reason,
        "summary": summary,
        "execution": exec_view,
        "execution_policy": policy_summary(sid),
        "baseline_2r_outcome": snap.get("baseline_2r_outcome") if isinstance(snap, dict) else None,
        "traces": [
            {
                "evaluation_id": tr.id[:12],
                "trace_id": tr.id,
                "as_of": _iso_utc(tr.as_of),
                "as_of_ts": tr.as_of,
                "strategy": tr.strategy or sid,
                "strategy_version": tr.strategy_version or version,
                "config_hash": (tr.config_hash or cfg_hash)[:12],
                "state": (tr.snapshot or {}).get("state", "unavailable"),
                "blocked_reason": (tr.snapshot or {}).get("blocked_reason"),
                "order_id": tr.order_id,
                "would_block": list((tr.snapshot or {}).get("would_block") or []),
            }
            for tr in rows[:5]
        ],
    }


def _build_pair_entry(
    *,
    symbol: str,
    market: str,
    venue: str,
    env: str,
    market_info: dict,
    traces_by_strat: dict[str, list[EvaluationTrace]],
    active_positions: list[RunnerPosition],
    caps: risk_caps.RiskCaps,
    risk_used_pct: float | None,
    registry: dict,
) -> dict:
    evaluations = {}
    pos_by_strat = {p.strategy: p for p in active_positions}
    for sid in STRATEGY_IDS:
        evaluations[sid] = _serialize_strategy_eval(
            sid=sid,
            rows=traces_by_strat.get(sid, []),
            act_pos=pos_by_strat.get(sid),
            market=market,
            symbol=symbol,
            market_info=market_info,
            registry=registry,
        )

    # Priority: staging/open active position > ready > blocked > no_signal > donchian
    open_strats = set(pos_by_strat)
    primary = (
        next((sid for sid in STRATEGY_IDS if sid in open_strats and pos_by_strat[sid].status == "staging"), None)
        or next((sid for sid in STRATEGY_IDS if evaluations[sid]["state"] == "ready"), None)
        or next((sid for sid in STRATEGY_IDS if sid in open_strats), None)
        or next((sid for sid in STRATEGY_IDS if evaluations[sid]["state"] == "blocked"), None)
        or next((sid for sid in STRATEGY_IDS if evaluations[sid]["state"] == "no_signal"), None)
        or "donchian_ts_momentum"
    )
    prim_eval = evaluations[primary]
    pending_order = next((p.broker_order_id or p.id[:8] for p in active_positions if p.strategy == primary), None)
    return {
        "symbol": symbol,
        "market": market,
        "venue": venue,
        "env": env,
        **{k: v for k, v in market_info.items() if k != "contract_size"},
        "primary_strategy_id": primary,
        "primary_timeframe": prim_eval["timeframe"],
        "eval_state": prim_eval["state"],
        "execution_badge": _format_execution_badge(prim_eval, pos_by_strat.get(primary)),
        "summary_text": prim_eval["summary"],
        "risk_used_pct": risk_used_pct,
        "risk_cap_pct": round(caps.risk_total * 100.0, 2),
        "order_risk_pct": round(caps.risk_per_trade * 100.0, 2),
        "pending_order_id": pending_order,
        "evaluations": evaluations,
    }


@router.get("/overview")
def brain_overview():
    now = int(time.time())
    registry = strategies.discover()
    with Session() as session:
        fut_ep = session.scalar(
            select(RiskCapEpoch)
            .where(RiskCapEpoch.environment == "futures_paper")
            .order_by(RiskCapEpoch.id.desc())
            .limit(1)
        )
        fut_caps = risk_caps.from_row(fut_ep) if fut_ep else risk_caps.defaults_for("futures_paper")
        is_fx_live = live_mode(session)
        fx_env = "forex_live" if is_fx_live else "forex_demo"
        fx_ep = session.scalar(
            select(RiskCapEpoch)
            .where(RiskCapEpoch.environment == fx_env)
            .order_by(RiskCapEpoch.id.desc())
            .limit(1)
        )
        fx_caps = risk_caps.from_row(fx_ep) if fx_ep else risk_caps.defaults_for(fx_env)

        try:
            cash, unrealized, _ = mexc_portfolio(session)
            mexc_equity = cash + unrealized
        except Exception:
            mexc_equity = 10000.0

        exness_acc = active_account_id("real" if is_fx_live else "demo")
        exness_state = session.get(ExnessExecutionState, exness_acc) if exness_acc else None
        exness_broker_eq = (
            (((exness_state.snapshot if exness_state else None) or {}).get("broker") or {}).get("account_state") or {}
        ).get("equity")
        try:
            exness_equity = float(exness_broker_eq) if exness_broker_eq else 10000.0
        except (TypeError, ValueError):
            exness_equity = 10000.0

        active_pos = session.scalars(
            select(RunnerPosition).where(RunnerPosition.status.in_(("staging", "pending", "open", "closing")))
        ).all()
        pos_by_key: dict[tuple[str, str], list[RunnerPosition]] = {}
        risk_sum_by_venue = {"mexc": 0.0, "exness": 0.0}
        for p in active_pos:
            if p.venue == "exness" and exness_acc and p.account != exness_acc:
                continue
            pos_by_key.setdefault((p.venue, p.symbol), []).append(p)
            if p.venue in risk_sum_by_venue and p.risk and math.isfinite(p.risk):
                risk_sum_by_venue[p.venue] += float(p.risk)

        mexc_risk_pct = (risk_sum_by_venue["mexc"] / mexc_equity * 100.0) if mexc_equity > 0 else None
        exness_risk_pct = (risk_sum_by_venue["exness"] / exness_equity * 100.0) if exness_equity > 0 else None

        trace_stmt = select(EvaluationTrace).where(EvaluationTrace.strategy.in_(STRATEGY_IDS))
        if exness_acc:
            trace_stmt = trace_stmt.outerjoin(
                RunnerEvaluation, RunnerEvaluation.id == EvaluationTrace.id
            ).order_by(
                EvaluationTrace.as_of.desc(),
                case((RunnerEvaluation.account == exness_acc, 1), else_=0).desc(),
            )
        else:
            trace_stmt = trace_stmt.order_by(EvaluationTrace.as_of.desc())
        all_traces = session.scalars(trace_stmt.limit(1200)).all()
        traces_map: dict[tuple[str, str, str], list[EvaluationTrace]] = {}
        for tr in all_traces:
            bucket = traces_map.setdefault((tr.market, tr.symbol, tr.strategy), [])
            if len(bucket) < 5:
                bucket.append(tr)

        pairs = []
        for sym in FUTURES_SYMBOLS:
            per_strat = {sid: traces_map.get(("mexc", sym, sid), []) for sid in STRATEGY_IDS}
            pairs.append(
                _build_pair_entry(
                    symbol=sym,
                    market="futures",
                    venue="MEXC",
                    env="paper",
                    market_info=_mexc_market_info(session, sym, now),
                    traces_by_strat=per_strat,
                    active_positions=pos_by_key.get(("mexc", sym), []),
                    caps=fut_caps,
                    risk_used_pct=round(mexc_risk_pct, 2) if mexc_risk_pct is not None else None,
                    registry=registry,
                )
            )
        for sym in FOREX_SYMBOLS:
            per_strat = {sid: traces_map.get(("exness", sym, sid), []) for sid in STRATEGY_IDS}
            pairs.append(
                _build_pair_entry(
                    symbol=sym,
                    market="forex",
                    venue="Exness",
                    env="live" if is_fx_live else "demo",
                    market_info=_exness_market_info(session, sym, now, mode="real" if is_fx_live else "demo", account=exness_acc),
                    traces_by_strat=per_strat,
                    active_positions=pos_by_key.get(("exness", sym), []),
                    caps=fx_caps,
                    risk_used_pct=round(exness_risk_pct, 2) if exness_risk_pct is not None else None,
                    registry=registry,
                )
            )
    return {"as_of": now, "pairs": pairs}


@router.get("/strategies")
def brain_strategies():
    registry = strategies.discover()
    with Session() as session:
        ep = session.scalar(
            select(RiskCapEpoch)
            .where(RiskCapEpoch.environment == "futures_paper")
            .order_by(RiskCapEpoch.id.desc())
            .limit(1)
        )
        epoch_id = ep.id if ep else 1
        runs = session.scalars(select(RiskCapEpochRuntime).where(RiskCapEpochRuntime.epoch_id == epoch_id)).all()
        run_sec = sum(max(0, r.ended_at - r.started_at) for r in runs)
        forward_days = round(run_sec / 86400.0, 2)

        positions = session.scalars(
            select(RunnerPosition).where(RunnerPosition.strategy.in_(STRATEGY_IDS))
        ).all()
        traces = session.scalars(
            select(EvaluationTrace).where(EvaluationTrace.strategy.in_(STRATEGY_IDS))
        ).all()

    items = []
    for sid in STRATEGY_IDS:
        mod = registry[sid]
        cfg = STRATEGY_DEFAULTS[sid]
        cfg_hash = strategies.config_hash(cfg)
        strat_pos = [p for p in positions if p.strategy == sid]
        strat_traces = [t for t in traces if t.strategy == sid]

        def _stats_for_positions(venue: str):
            closed = [p for p in strat_pos if p.venue == venue and p.status == "closed" and p.net_pnl is not None]
            rs = [float(p.net_pnl) / float(p.risk) for p in closed if p.risk and p.risk > 0]
            return {
                "trades": len(closed),
                "open": sum(1 for p in strat_pos if p.venue == venue and p.status in ("staging", "open", "pending", "closing")),
                "staging": sum(1 for p in strat_pos if p.venue == venue and p.status == "staging"),
                "win_rate": (sum(1 for p in closed if p.net_pnl > 0) / len(closed)) if closed else None,
                "mean_r": (sum(rs) / len(rs)) if rs else None,
            }

        shadow_labels = [
            t.label
            for t in strat_traces
            if isinstance(t.label, dict) and t.label.get("source") == "shadow_counterfactual" and t.label.get("r_multiple") is not None
        ]
        shadow_rs = [float(lbl["r_multiple"]) for lbl in shadow_labels]
        would_block_cnt = sum(
            1 for t in strat_traces if isinstance(t.snapshot, dict) and (t.snapshot.get("would_block") or [])
        )
        room_blocked_cnt = sum(
            1
            for t in strat_traces
            if isinstance(t.snapshot, dict) and str(t.snapshot.get("blocked_reason") or "").startswith("room_to_run:")
        )
        pos_by_trace = {p.trace_id: p for p in strat_pos if p.trace_id}
        dyn_rs: list[float] = []
        base_rs: list[float] = []
        for tr in strat_traces:
            snap = tr.snapshot if isinstance(tr.snapshot, dict) else {}
            b_out = snap.get("baseline_2r_outcome")
            if not isinstance(b_out, dict) or b_out.get("r_multiple") is None:
                continue
            b_r = float(b_out["r_multiple"])
            pos = pos_by_trace.get(tr.id)
            if pos is not None and pos.status == "closed" and pos.net_pnl is not None and pos.risk and pos.risk > 0:
                dyn_rs.append(float(pos.net_pnl) / float(pos.risk))
                base_rs.append(b_r)
            elif str(snap.get("blocked_reason") or "").startswith("room_to_run:"):
                dyn_rs.append(0.0)
                base_rs.append(b_r)

        items.append(
            {
                "id": sid,
                "version": mod.version,
                "config_hash": cfg_hash,
                "config_schema": mod.config_schema,
                "requires": list(mod.requires),
                "timeframe": STRATEGY_TIMEFRAMES[sid],
                "forward_days": forward_days,
                "execution_policy": policy_summary(sid),
                "paper": _stats_for_positions("mexc"),
                "demo": _stats_for_positions("exness"),
                "shadow_counterfactual": {
                    "trades": len(shadow_rs),
                    "win_rate": (sum(1 for r in shadow_rs if r > 0) / len(shadow_rs)) if shadow_rs else None,
                    "mean_r": (sum(shadow_rs) / len(shadow_rs)) if shadow_rs else None,
                },
                "would_block_count": would_block_cnt,
                "room_to_run_blocked_count": room_blocked_cnt,
                "baseline_2r_comparison": {
                    "samples": len(dyn_rs),
                    "dynamic_mean_r": (sum(dyn_rs) / len(dyn_rs)) if dyn_rs else None,
                    "baseline_mean_r": (sum(base_rs) / len(base_rs)) if base_rs else None,
                    "delta_r": ((sum(dyn_rs) - sum(base_rs)) / len(dyn_rs)) if dyn_rs else None,
                },
            }
        )
    return {"strategies": items}


@router.get("/trace")
def brain_trace_detail(
    trace_id: str | None = None,
    order_id: str | None = None,
    symbol: str | None = None,
    strategy: str | None = None,
    as_of: int | None = None,
):
    """Resolve full evaluation trace snapshot & position telemetry for a specific ticket or candle."""
    now = int(time.time())
    registry = strategies.discover()
    with Session() as session:
        target_trace: EvaluationTrace | None = None
        target_pos: RunnerPosition | None = None

        if order_id:
            parts = [unquote(p) for p in order_id.split(":")]
            source = parts[0] if parts else ""
            if source == "brain_shadow" and len(parts) >= 2:
                target_trace = session.get(EvaluationTrace, parts[1])
            elif source == "forex_demo_runner" and len(parts) >= 2:
                target_pos = session.get(RunnerPosition, parts[1])
            elif source == "futures_paper" and len(parts) >= 2:
                target_pos = session.scalar(
                    select(RunnerPosition)
                    .where(
                        RunnerPosition.venue == "mexc",
                        RunnerPosition.broker_order_id == parts[1],
                    )
                    .limit(1)
                )
            elif source == "forex_broker" and len(parts) >= 3:
                target_pos = session.scalar(
                    select(RunnerPosition)
                    .where(
                        RunnerPosition.venue == "exness",
                        RunnerPosition.account == parts[1],
                        RunnerPosition.broker_order_id == parts[2],
                    )
                    .limit(1)
                )

            if target_pos is not None and target_trace is None:
                if target_pos.trace_id:
                    target_trace = session.get(EvaluationTrace, target_pos.trace_id)
                if target_trace is None and target_pos.order_id:
                    target_trace = session.scalar(
                        select(EvaluationTrace)
                        .where(EvaluationTrace.order_id == target_pos.order_id)
                        .order_by(EvaluationTrace.as_of.desc())
                        .limit(1)
                    )
            if target_trace is None:
                target_trace = session.scalar(
                    select(EvaluationTrace)
                    .where(EvaluationTrace.order_id == order_id)
                    .order_by(EvaluationTrace.as_of.desc())
                    .limit(1)
                )

        if target_trace is None and trace_id:
            clean_tid = trace_id.strip()
            target_trace = session.get(EvaluationTrace, clean_tid)
            if target_trace is None and 4 <= len(clean_tid) < 36:
                target_trace = session.scalar(
                    select(EvaluationTrace)
                    .where(EvaluationTrace.id.startswith(clean_tid, autoescape=True))
                    .order_by(EvaluationTrace.as_of.desc())
                    .limit(1)
                )
            if target_trace is not None and target_pos is None:
                target_pos = session.scalar(
                    select(RunnerPosition).where(RunnerPosition.trace_id == target_trace.id).limit(1)
                )

        if target_trace is None and symbol and strategy in STRATEGY_IDS:
            stmt = select(EvaluationTrace).where(
                EvaluationTrace.symbol == symbol,
                EvaluationTrace.strategy == strategy,
            )
            if as_of is not None:
                candidates = session.scalars(
                    stmt.where(
                        EvaluationTrace.as_of >= as_of - 86400,
                        EvaluationTrace.as_of <= as_of + 14400,
                    )
                    .order_by(EvaluationTrace.as_of.desc())
                    .limit(20)
                ).all()
                if candidates:
                    target_trace = min(candidates, key=lambda tr: abs((tr.as_of or 0) - as_of))
            else:
                target_trace = session.scalar(stmt.order_by(EvaluationTrace.as_of.desc()).limit(1))

        if target_trace is None and target_pos is None:
            return {"found": False, "trace_id": trace_id, "order_id": order_id, "evaluation": None}

        sym = target_trace.symbol if target_trace is not None else target_pos.symbol
        raw_sid = target_trace.strategy if target_trace is not None else target_pos.strategy
        sid = raw_sid if raw_sid in STRATEGY_IDS else "donchian_ts_momentum"
        market = "futures" if sym in FUTURES_SYMBOLS else "forex"
        fx_mode = active_mode(session)
        if target_pos is not None and market == "forex":
            fx_mode = next((mode for mode in ("demo", "real") if active_account_id(mode) and active_account_id(mode) == target_pos.account), None)
        market_info = (
            _mexc_market_info(session, sym, now)
            if market == "futures"
            else _exness_market_info(session, sym, now, mode=fx_mode, account=target_pos.account if target_pos else None)
            if fx_mode else {"price": None, "change_24h_pct": None, "spread": None, "funding_rate": None, "contract_size": None}
        )

        # Never let an open position overwrite a pure shadow trace or an unrelated historical trace.
        pos_for_eval = (
            target_pos
            if (
                target_pos is not None
                and target_pos.status in ("staging", "pending", "open", "closing")
                and (
                    target_trace is None
                    or target_trace.order_id is not None
                    or target_pos.trace_id == target_trace.id
                )
            )
            else None
        )

        recent = session.scalars(
            select(EvaluationTrace)
            .where(EvaluationTrace.symbol == sym, EvaluationTrace.strategy == sid)
            .order_by(EvaluationTrace.as_of.desc())
            .limit(8)
        ).all()
        rows = (
            [target_trace] + [r for r in recent if r.id != target_trace.id][:4]
            if target_trace is not None
            else []
        )

        ev = _serialize_strategy_eval(
            sid=sid,
            rows=rows,
            act_pos=pos_for_eval,
            market=market,
            symbol=sym,
            market_info=market_info,
            registry=registry,
        )
        if not rows and target_pos is not None:
            ev["side"] = target_pos.side
            ev["entry"] = float(target_pos.entry)
            ev["stop"] = float(target_pos.stop)
            ev["target"] = float(target_pos.target) if target_pos.target is not None else None
            ev["state"] = "ready"
            ev["summary"] = f"{str(target_pos.side).upper()} Entry {target_pos.entry} · SL {target_pos.stop}"

        ref_ts = target_trace.as_of if target_trace is not None else target_pos.opened_at
        return {
            "found": True,
            "trace_id": target_trace.id if target_trace is not None else None,
            "evaluation_id": target_trace.id[:12] if target_trace is not None else target_pos.id[:12],
            "symbol": sym,
            "market": market,
            "strategy_id": sid,
            "as_of": _iso_utc(ref_ts),
            "as_of_ts": ref_ts,
            "mode": (
                target_trace.mode
                if target_trace is not None
                else ("paper" if market == "futures" else "demo")
            ),
            "order_id": (target_trace.order_id if target_trace is not None else target_pos.order_id),
            "label": target_trace.label if target_trace is not None else None,
            "evaluation": ev,
        }
