"""Transactional paper alerts; uncertain deliveries require reconciliation."""

import asyncio
import hashlib
import html
import json
import logging
import math
import os
import re
import shlex
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .alerts import send_alert
from .db import PaperNotification, RunnerPosition, Session
from .execution_policy import leg_never_opened, take_profits

EXIT_LABELS = {
    "stop_loss": "Chạm SL", "take_profit": "Chạm TP", "manual": "Đóng tay",
    "liquidation": "Thanh lý Cross",
    "time_stop": "Time-stop (lệnh chết)", "ladder_complete": "Hoàn tất bậc chốt", "signal_invalidation": "Tín hiệu HTF bị phá", "funding_exit": "Funding quá cao", "recovered_stop_loss": "Chạm SL (đối soát nến)", "recovered_take_profit": "Chạm TP (đối soát nến)",
    "channel_exit": "Thoát kênh", "runner_channel_exit": "Thoát kênh", "weekend_flatten": "Đóng trước cuối tuần", "initial_sl_unconfirmed": "SL ban đầu chưa xác nhận", "broker_stop_match": "Chạm SL (đối soát broker)", "broker_exit": "Broker đóng lệnh", "unknown": "Chưa rõ",
}

def enabled():
    return bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))

def queue(session, key, message):
    if len(key) > 100:
        key = "sha256:" + hashlib.sha256(key.encode()).hexdigest()
    if len(message) > 4000:
        plain = html.unescape(re.sub(r"</?[a-z][^>]*>", "", message))
        prefix = "<b>Notification</b>\n"
        parts, length = [], len(prefix) + 1
        for char in plain:
            escaped = html.escape(char)
            if length + len(escaped) > 4000:
                break
            parts.append(escaped)
            length += len(escaped)
        message = prefix + "".join(parts) + "…"
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    session.execute(insert(PaperNotification).values(id=key, message=message).on_conflict_do_nothing(index_elements=["id"]))

def price(value):
    return f"{value:,.8f}".rstrip("0").rstrip(".")

def signed_price(value):
    formatted = f"{value:+,.8f}".rstrip("0").rstrip(".")
    return formatted if formatted not in ("+", "-", "") else "0"

def when(timestamp):
    return datetime.fromtimestamp(timestamp, timezone(timedelta(hours=7))).strftime("%d/%m/%Y %H:%M:%S UTC+7")

def audit_of(session, trade):
    return (trade.monitoring or {}).get("decision") if isinstance(getattr(trade, "monitoring", None), dict) else None

HTF_VN = {
    "htf_breakout": "Breakout HTF", "htf_ema_cross": "EMA cross HTF",
    "htf_pullback": "Pullback EMA HTF", "htf_squeeze": "Squeeze HTF",
    "htf_retest": "Retest HTF", "htf_swing": "Vùng swing HTF",
    "htf_fib": "Fibonacci thoái lui HTF", "htf_divergence": "Phân kỳ RSI HTF",
    "htf_fvg": "Fair Value Gap HTF", "htf_bos": "Phá vỡ cấu trúc BOS HTF",
    "htf_vwap": "VWAP phiên HTF", "htf_sweep": "Quét thanh khoản HTF",
    "htf_wedge": "Nêm HTF", "htf_bollinger": "Bollinger HTF",
    "htf_dryup": "Hồi cạn volume HTF", "htf_trend_align": "Đồng thuận Trend HTF",
    "htf_native_d1": "Breakout nén D1", "htf_native_h4": "Quét râu H4 cùng D1",
    "htf_other": "Trend + nến",
}

# Mirror of frontend htfProfile(): seed trees = H4 filter, H1 setup (child 1), M15 trigger.
PROFILE_RULES = (
    ("htf_retest", ("retest", "retest_seq")), ("htf_squeeze", ("compression", "compression_current")),
    ("htf_bollinger", ("bb_pierce",)), ("htf_dryup", ("volume_dryup",)), ("htf_breakout", ("breakout",)),
    ("htf_trend_align", ("trend",)), ("htf_sweep", ("wick_sweep", "sweep")),
    ("htf_pullback", ("ema_touch", "ema_bounce")), ("htf_ema_cross", ("ema_cross_n", "ema_cross")),
    ("htf_wedge", ("wedge",)), ("htf_swing", ("swing_zone",)), ("htf_fib", ("fib_retrace",)),
    ("htf_divergence", ("rsi_divergence",)), ("htf_fvg", ("fvg",)), ("htf_bos", ("bos",)),
    ("htf_vwap", ("session_vwap",)),
)

def leaf_features(rule):
    return [rule["feature"]] if "feature" in rule else [f for c in rule.get("children", []) for f in leaf_features(c)]

def profile_of(genome):
    profile = genome.get("exit_profile") or "default"
    if profile != "default":
        return profile
    if genome.get("signal_frame") == "D1":
        return "htf_native_d1"
    if genome.get("signal_frame") == "H4":
        return "htf_native_h4"
    rule = genome.get("rule") or {}
    if rule.get("op") != "all" or len(rule.get("children", [])) != 3:
        return "default"
    used = leaf_features(rule["children"][1])
    return next((name for name, names in PROFILE_RULES if any(f in used for f in names)), "htf_other")

def strategy_line(audit):
    if not audit:
        return "Chưa có snapshot chiến thuật"
    genome = audit.get("genome") or {}
    name = audit.get("strategy", "")
    code = name.split(":")[-1][:6]
    profile = profile_of(genome) if genome.get("family", "rule_tree") == "rule_tree" else genome.get("family", "rule_tree")
    label = "Cây tự sinh" if profile == "default" else HTF_VN.get(profile, profile.replace("_", " "))
    policy = audit.get("entry_policy") or genome.get("entry_policy") or "market"
    suffix = "" if policy == "market" else f" · {ENTRY_VN.get(policy, policy)}"
    return f"{label} #{code} · G{audit.get('generation', 0)}{suffix}"

ENTRY_VN = {
    "htf_close": "Xác nhận nến D1/H4 đóng, vào ngay sau xác nhận",
    "market": "Market",
    "body38": "Chờ 38% thân nến",
    "body50": "Chờ 50% thân nến",
    "ema20_m15": "Chờ EMA20 M15",
    "breakout_h1": "Chờ mức breakout H1",
    "retest_h1": "Retest M15",
    "sweep_h1": "Sweep M15",
    "pivot_retest_h1": "Retest Pivot H1",
    "pivot_sweep_h1": "Sweep Pivot H1",
    "micro_bos_m15": "Micro-BOS M15",
    "sweep_m15": "Sweep Swing M15",
    "body38_confirm": "Xác nhận 38% thân nến",
    "body50_confirm": "Xác nhận 50% thân nến",
    "ema20_m15_confirm": "Xác nhận EMA20 M15",
}

def entry_line(audit):
    policy = (audit or {}).get("entry_policy") or ((audit or {}).get("genome") or {}).get("entry_policy") or "market"
    level = (audit or {}).get("limit_level")
    return f"🎯 Vào: {esc(ENTRY_VN.get(policy, policy))}" + (f" @ <code>{price(level)}</code>" if level else "")

def exit_text(policy):
    return {"fixed": "SL/TP cố định", "breakeven": "Hòa vốn 1R", "trail": "Hòa vốn + trailing",
            "structure": "TP cấu trúc + hòa vốn",
            "adaptive": "SL/TP tự tính + chốt phần + trailing",
            "atr_chandelier": "Trailing Chandelier theo ATR H1",
            "time_stop": "Thoát theo thời gian",
            "scale_out_ladder": "Chốt theo bậc + trailing H1",
            "signal_invalidation": "Thoát khi tín hiệu HTF bị phá",
            "runner": "Giữ phần chạy theo xu hướng + trailing H1",
            "volatility_stop": "Thoát theo biến động",
            "funding_exit": "Thoát khi funding quá cao"}.get(policy or "fixed", policy or "fixed")

def esc(value):
    return html.escape(str(value), quote=False)

def _is_finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def strategy_html(trade, audit, session=None):
    if trade.origin == "auto":
        return esc(strategy_line(audit))
    if trade.origin == "runner":
        mon = trade.monitoring if isinstance(getattr(trade, "monitoring", None), dict) else {}
        strat = mon.get("runner_strategy")
        if not strat and session is not None and getattr(trade, "id", None) is not None:
            strat = session.scalar(
                select(RunnerPosition.strategy)
                .where(RunnerPosition.venue == "mexc", RunnerPosition.broker_order_id == str(trade.id))
                .limit(1)
            )
        label = _runner_strategy_label(str(strat)) if strat else "Runner Auto"
        return f"{esc(label)} · [PAPER · MEXC]"
    return "Thủ công"

def _paper_pos(trade):
    monitoring = trade.monitoring if isinstance(getattr(trade, "monitoring", None), dict) else {}
    risk = monitoring.get("risk")
    risk = float(risk) if _is_finite_number(risk) and risk > 0 else None
    sign = 1 if trade.side == "long" else -1
    return {"venue": "mexc", "account": "", "broker_order_id": trade.id, "symbol": trade.symbol,
            "side": trade.side, "entry": trade.entry, "stop": getattr(trade, "stop", None), "size": trade.quantity,
            "execution_plan": {"risk_dist": risk, "initial_stop": trade.entry - sign * risk if risk else None,
                               "trail_activated": monitoring.get("trail_activated", False)}}

def notify_open(session, trade, audit, balance, reason=None):
    notional = trade.entry * trade.quantity
    pos = _paper_pos(trade)
    risk_dist = _runner_risk_dist(pos)
    risk = risk_dist * trade.quantity if risk_dist else None
    reward = abs(trade.target - trade.entry) * trade.quantity if trade.target is not None else None
    icon, side = ("🟢 📈", "LONG") if trade.side == "long" else ("🔴 📉", "SHORT")
    lines = [
        f"🧠 {strategy_html(trade, audit, session)}",
        f"🎯 Entry <code>{price(trade.entry)}</code> · 🛑 SL <code>{price(trade.stop)}</code> · 🏁 TP <code>{price(trade.target) if trade.target is not None else 'Theo chiến thuật'}</code>",
        f"📦 Khối lượng <code>{esc(_runner_qty_text('mexc', trade.symbol, trade.quantity))}</code> · ⚠️ Rủi ro <code>{f'{risk:.2f} USDT' if risk else '—'}</code>",
        *([f"📐 R:R TP <code>1:{reward / risk:.2f}</code>"] if risk and reward is not None else []),
        *([f"🎯 PnL gộp tại TP: <code>+{reward:.2f} USDT</code>"] if reward is not None else []),
        f"💰 Giá trị <b>{notional:,.2f}</b> USDT · KL {trade.quantity:g} ({trade.contracts:g} hợp đồng)",
        f"🔒 Ký quỹ {notional / (trade.leverage or 1):,.2f} USDT · x{trade.leverage} Cross · Phí mở {trade.entry_fee:.2f}",
        *([entry_line(audit)] if trade.origin == "auto" else []),
        f"🧭 Thoát: {esc(exit_text((audit or {}).get('exit_policy')))}",
        *([f"<blockquote expandable>Lý do: {esc(reason)}</blockquote>"] if reason else []),
        f"👛 Ví chung {balance:,.2f} USDT",
        "<i>SL/TP ước tính gộp, chưa trừ phí/funding.</i>",
    ]
    queue(session, f"{trade.entry_time:010d}-{trade.symbol}-{trade.id}-0-open", _runner_message(pos, f"{icon} <b>MỞ LỆNH {side}</b>", lines, trade.entry_time))

def notify_close(session, trade):
    audit = audit_of(session, trade)
    net = trade.net_pnl or 0
    realized = (trade.monitoring or {}).get("realized_net", 0)
    pos = _paper_pos(trade)
    risk = _runner_risk_dist(pos)
    original = (trade.monitoring or {}).get("original_quantity")
    if not original and not realized:
        original = trade.quantity
    r_text = f" ({net / (risk * original):+.2f}R)" if risk and _is_finite_number(original) and original > 0 else ""
    icon, word = ("✅", "LÃI") if net > 0 else ("❌", "LỖ") if net < 0 else ("➖", "HÒA")
    reason = _close_label(pos, trade.exit_reason)
    lines = [
        f"📌 Lý do: <code>{esc(reason)}</code>",
        f"💵 Net PnL <code>{net:+.2f} USDT{r_text}</code>",
        f"🎯 Entry → exit <code>{price(trade.entry)} → {price(trade.exit)}</code>",
        *([f"📐 Giá đóng <code>{(1 if trade.side == 'long' else -1) * (trade.exit - trade.entry) / risk:+.2f}R</code> (risk gốc)"] if risk else []),
        f"⏱ Thời gian giữ <code>{_holding_time(max(0, trade.exit_time - trade.entry_time))}</code>",
        f"Phí đóng: <code>{trade.exit_fee:+.2f} USDT</code>",
        f"Funding: <code>{trade.funding_cost:+.2f} USDT</code>",
        *([f"Đã chốt từng phần <code>{realized:+.2f} USDT</code>"] if realized else []),
        f"🧠 {strategy_html(trade, audit, session)}",
    ]
    queue(session, f"{trade.entry_time:010d}-{trade.symbol}-{trade.id}-2-close", _runner_message(pos, f"{icon} <b>ĐÓNG LỆNH {esc(trade.side.upper())} · {word}</b>", lines, trade.exit_time))


def _runner_env_tag(venue: str, account: str) -> str:
    if venue == "mexc":
        return "PAPER · MEXC"
    from .exness_mode import live_account_id
    live_id = live_account_id()
    if live_id and account == live_id:
        return "LIVE · EXNESS"
    return "DEMO · EXNESS"


def _runner_strategy_label(strategy: str) -> str:
    return {
        "donchian_ts_momentum": "Donchian TS Momentum",
        "ema_pullback": "EMA 50/200 Pullback",
        "bb_squeeze_breakout": "Bollinger Squeeze Breakout",
        "rsi2_mean_reversion": "RSI-2 Mean Reversion",
    }.get(strategy, strategy)


def _runner_qty_text(venue: str, symbol: str, size: float) -> str:
    if venue == "exness":
        contract = 100.0 if symbol == "XAUUSD" else 100_000.0
        return f"{size / contract:.2f} lot"
    base = symbol.split("_")[0]
    return f"{price(size)} {base}"


def _runner_message(pos, title, lines, now):
    venue = pos.get("venue", "")
    identity = pos.get("broker_order_id")
    if not identity or str(identity).startswith("pending:"):
        identity = "chờ xác nhận"
    header = (f"{title} · <code>{esc(pos.get('symbol', '—'))}</code> · "
              f"#{esc(identity)} · <b>[{esc(_runner_env_tag(venue, pos.get('account', '')))}]</b>")
    message = "\n".join([header, *lines, f"🕒 {when(now)}"] if now is not None else [header, *lines])
    if len(message) >= 4000:
        plain = html.unescape(re.sub(r"</?[a-z][^>]*>", "", message))
        parts, length = [], 0
        for char in plain:
            escaped = html.escape(char)
            if length + len(escaped) > 3998:
                break
            parts.append(escaped)
            length += len(escaped)
        return "".join(parts) + "…"
    return message


def _runner_risk_dist(pos):
    plan = pos.get("execution_plan") or {}
    risk = plan.get("risk_dist")
    if _is_finite_number(risk) and risk > 0:
        return float(risk)
    entry, initial = pos.get("entry"), plan.get("initial_stop")
    if _is_finite_number(entry) and _is_finite_number(initial) and entry != initial:
        return abs(entry - initial)
    return None


def _runner_stop_lines(pos, old_stop, new_stop):
    lines = [f"🛑 SL <code>{price(old_stop)}</code> → <code>{price(new_stop)}</code> · Δ <code>{signed_price(new_stop - old_stop)}</code>"]
    risk, entry = _runner_risk_dist(pos), pos.get("entry")
    side = str(pos.get("side", "")).lower()
    if risk and _is_finite_number(entry) and side in ("long", "short"):
        direction = 1 if side == "long" else -1
        old_r = direction * (old_stop - entry) / risk
        new_r = direction * (new_stop - entry) / risk
        lines.append(f"📐 SL <code>{old_r:+.2f}R → {new_r:+.2f}R</code> · Nâng <code>{new_r - old_r:+.2f}R</code> (risk gốc)")
        plan = pos.get("execution_plan") or {}
        matched = [part for part in take_profits(plan) if re.fullmatch(r"tp\d+", part["name"]) and plan.get(f"{part['name']}_done")
                   and _is_finite_number(part.get("stop_r")) and abs(new_r - part["stop_r"]) <= 0.005]
        if matched:
            lines.append(f"📌 BE sau {max(matched, key=lambda part: int(part['name'][2:]))['name'].upper()}")
        elif abs(new_r - 0.05) <= 0.005 and _is_finite_number(plan.get("be_activate_r")) and not plan.get("trail_activated") and not plan.get("tp1_done"):
            lines.append(f"📌 BE (ngưỡng {plan['be_activate_r']:.2f}R)")
        elif plan.get("tp1_done") and abs(new_r - 0.10) <= 0.005:
            lines.append("📌 BE sau TP1")
        elif (plan.get("trail_activated") or plan.get("tp1_done")) and new_r > 0.105 and _is_finite_number(plan.get("trail_activate_r")):
            lines.append(f"📌 Trail swing (ngưỡng {plan['trail_activate_r']:.2f}R)")
        size = pos.get("size")
        if new_r >= 0 and _is_finite_number(size):
            if pos.get("venue") == "mexc":
                lines.append(f"🔒 Lãi khóa ước tính (chưa phí) <code>{direction * (new_stop - entry) * size:+.2f} USDT</code>")
            elif pos.get("venue") == "exness" and str(pos.get("symbol", "")).endswith("USD"):
                lines.append(f"🔒 Lãi khóa ước tính (chưa phí) <code>{direction * (new_stop - entry) * size:+.2f} USD</code>")
    return lines


def notify_runner_open(session, pos, entry_px: float, stop_px: float, target_px: float | None, now: int):
    side = str(pos["side"]).upper()
    icon = "🟢 📈" if side == "LONG" else "🔴 📉"
    strat = _runner_strategy_label(str(pos.get("strategy") or ""))
    qty_txt = _runner_qty_text(pos["venue"], pos["symbol"], pos["size"]) if _is_finite_number(pos.get("size")) else "—"
    tp_txt = price(target_px) if target_px is not None else "Theo chiến thuật"
    ccy = "USDT" if pos["venue"] == "mexc" else "USD"
    risk_txt = f"{pos['risk']:.2f} {ccy}" if _is_finite_number(pos.get("risk")) else "—"
    key = f"runner:{pos['id']}:open"
    lines = [
        f"🧠 {esc(strat)}",
        f"🎯 Entry <code>{price(entry_px)}</code> · 🛑 SL <code>{price(stop_px)}</code> · 🏁 TP <code>{tp_txt}</code>",
        f"📦 Khối lượng <code>{esc(qty_txt)}</code> · ⚠️ Rủi ro <code>{risk_txt}</code>"]
    risk_dist = _runner_risk_dist({**pos, "entry": entry_px}) or abs(entry_px - stop_px)
    if risk_dist and _is_finite_number(target_px):
        lines.append(f"📐 R:R TP <code>1:{abs(target_px - entry_px) / risk_dist:.2f}</code>")
    plan = pos.get("execution_plan") or {}
    for field, label in (("entry_mode", "Kiểu vào"), ("fill_reason", "Lý do khớp")):
        if plan.get(field):
            lines.append(f"{label}: <code>{esc(plan[field])}</code>")
    for field, label in (("open_fee", "Phí mở"), ("equity", "Equity"), ("balance", "Số dư")):
        value = pos.get(field)
        if _is_finite_number(value):
            lines.append(f"{label}: <code>{value:.2f} {ccy}</code>")
    queue(session, key, _runner_message(pos, f"{icon} <b>MỞ LỆNH {esc(side)}</b>", lines, now))


def notify_runner_partial(session, pos, partial_res: dict, be_stop: float | None = None, now: int | None = None):
    if now is None and isinstance(be_stop, int) and not isinstance(be_stop, bool):
        now, be_stop = be_stop, None
    side = str(pos["side"]).upper()
    ccy = "USDT" if pos["venue"] == "mexc" else "USD"
    pnl = partial_res.get("realized_net")
    pnl_txt = f"{float(pnl):+.2f} {ccy}" if _is_finite_number(pnl) else "—"
    exit_px = partial_res.get("exit_price")
    px_txt = price(float(exit_px)) if _is_finite_number(exit_px) else "—"
    name = partial_res.get("tp_name", "tp1")
    key = f"runner:{pos['id']}:{name}"
    lines = [f"💵 Chốt tại <code>{px_txt}</code> · PnL phần chốt <code>{pnl_txt}</code>"]
    for field, label in (("closed_size", "Đã chốt"), ("remaining_size", "Còn giữ")):
        if _is_finite_number(partial_res.get(field)):
            lines.append(f"📦 {label} <code>{esc(_runner_qty_text(pos['venue'], pos['symbol'], partial_res[field]))}</code>")
    if _is_finite_number(be_stop):
        lines.append(f"🛡 SL BE dự kiến <code>{price(be_stop)}</code> (chưa xác nhận)")
    queue(session, key, _runner_message(pos, f"💰 <b>CHỐT {esc(name.upper())} {esc(side)}</b>", lines, now))


def notify_runner_stop_update(session, pos, old_stop: float, new_stop: float, now: int):
    side = str(pos["side"]).upper()
    key = f"runner:{pos['id']}:sl:{round(float(new_stop), 6)}"
    queue(session, key, _runner_message(pos, f"🛡 <b>DỜI SL {esc(side)}</b>", _runner_stop_lines(pos, old_stop, new_stop), now))


def notify_runner_leg_stop_update(session, pos, leg: dict, now: int):
    side = str(pos["side"]).upper()
    identity = hashlib.sha256(
        f"{pos['id']}:{leg['id']}:{round(float(leg['stop']), 6)}".encode()
    ).hexdigest()
    key = f"runner:leg-sl:{identity}"
    if pos.get("venue") != "exness":
        lines = [f"Leg <code>{esc(leg['id'])}</code>", *_runner_stop_lines({**pos, "size": None}, float(leg['old_stop']), float(leg['stop'])), "⚠️ Chưa xác nhận bảo vệ toàn vị thế"]
        queue(session, key, _runner_message(pos, f"🛡 <b>DỜI SL MỘT LEG {esc(side)}</b>", lines, now))
        return
    lines = [f"Phần lệnh <code>{esc(leg['id'])}</code>", *_runner_stop_lines({**pos, "size": None}, float(leg['old_stop']), float(leg['stop']))]
    message = _runner_message(pos, f"🛡 <b>DỜI SL MỘT PHẦN {esc(side)}</b>", lines, now)
    queue(session, key, "⚠️ Cần kiểm tra: chưa xác nhận SL bảo vệ toàn bộ vị thế. Mở Exness kiểm tra SL từng vị thế.\n" + message + f"\nMã lệnh: <code>{esc(pos['id'])}</code>")


def notify_runner_stop_alert(session, pos, pid, kind, token_hash, now):
    identity = hashlib.sha256(f"{pos['id']}:{pid}:{kind}:{token_hash[:8]}".encode()).hexdigest()
    label = "Exness chưa xác nhận yêu cầu dời SL" if kind == "no_opid" else "Yêu cầu dời SL chưa được xác nhận sau nến H4"
    queue(session, f"runner:stop-alert:{identity}", "\n".join([
        f"⚠️ Cần kiểm tra: {label}. Mở Exness kiểm tra SL của vị thế <code>{esc(pid)}</code>.",
        f"<code>{esc(pos['symbol'])}</code> · <b>[{esc(_runner_env_tag(pos['venue'], pos['account']))}]</b>",
        f"🕒 {when(now)}",
        f"Mã lệnh: <code>{esc(pos['id'])}</code>",
    ]))


def runner_approval_command(pos, name):
    args = (pos['id'], pos['account'], name)
    position, account, leg = (esc(shlex.quote(str(value))) for value in args)
    return f"docker compose exec api python -m backend.app.runner_approval {position} --account {account} --leg {leg}"


def notify_runner_pending_alert(session, pos):
    legs = ((pos.get("execution_plan") or {}).get("exness_legs") or {})
    unresolved = [name for name, leg in legs.items() if leg.get("state") != "unsent" and not leg.get("pid") and "before_ids" in leg]
    queue(session, f"runner:pending-alert:{pos['id']}", "\n".join([
        "⚠️ Cần kiểm tra: bot đã gửi hoặc đang gửi lệnh, nhưng chưa xác nhận được vị thế trên Exness. Mở Exness kiểm tra; bot không tự gửi lại lệnh.",
        f"<code>{esc(pos['symbol'])}</code> · tài khoản <code>{esc(pos['account'])}</code>",
        f"Mã lệnh: <code>{esc(pos['id'])}</code>",
        *[f"Kiểm tra phần {esc(name)}: <code>{runner_approval_command(pos, name)}</code>" for name in unresolved],
    ]))

def notify_runner_partial_submission(session, pos, missing):
    legs = ((pos.get("execution_plan") or {}).get("exness_legs") or {})
    unresolved = [name for name in missing if name in legs and legs[name].get("state") != "unsent"
                  and not legs[name].get("pid") and "before_ids" in legs[name]]
    queue(session, f"runner:partial-submission:{pos['id']}", "\n".join([
        "⚠️ Exness chỉ xác nhận một phần vị thế; bot không gửi lại phần thiếu.",
        f"Mã lệnh: <code>{esc(pos['id'])}</code> · Phần thiếu: <code>{esc(', '.join(missing))}</code>",
        *[f"Kiểm tra phần {esc(name)}: <code>{runner_approval_command(pos, name)}</code>" for name in unresolved],
    ]))


def notify_runner_close_uncertain(session, pos, resolved=False):
    state = "resolved" if resolved else "unknown"
    pid = pos.get("broker_order_id")
    position = f"vị thế <code>{esc(pid)}</code>" if pid and not str(pid).startswith("pending:") else "vị thế"
    message = ("✅ Đã xử lý xong: đã xác nhận vị thế đóng. Không cần làm gì." if resolved else
               f"⚠️ Cần kiểm tra: yêu cầu đóng đã chờ hơn 15 phút nhưng chưa rõ kết quả từ Exness. Vị thế có thể vẫn đang mở. Mở Exness kiểm tra {position}; nếu còn mở, bạn quyết định có đóng tay không. Bot không tự gửi lại.")
    queue(session, f"runner:close-{state}:{pos['id']}", "\n".join([
        message,
        f"Vị thế Exness: <code>{esc(pid)}</code>" if pid and not str(pid).startswith("pending:") else "Vị thế Exness: chưa rõ số",
        f"<code>{esc(pos['symbol'])}</code> · tài khoản <code>{esc(pos['account'])}</code>",
        f"Mã lệnh: <code>{esc(pos['id'])}</code>",
    ]))


def notify_runner_unknown_position(session, account, position):
    pid = str(position["position_id"])
    identity = hashlib.sha256(f"{account}:{pid}".encode()).hexdigest()
    queue(session, f"runner:unknown-position:{identity}", "\n".join([
        f"⚠️ Cần kiểm tra: chưa biết vị thế Exness <code>{esc(pid)}</code> được mở từ đâu. Mở Exness kiểm tra vị thế này.",
        f"<code>{esc(position['instrument'])}</code> · tài khoản <code>{esc(account)}</code>",
    ]))


def _holding_time(seconds):
    minutes = int(seconds) // 60
    days, hours = divmod(minutes // 60, 24)
    mins = minutes % 60
    if days:
        return f"{days} ngày {hours}h" + (f"{mins:02d}" if mins else "")
    return f"{hours}h{mins:02d}"


def _close_label(pos, reason):
    side = str(pos["side"]).upper()
    plan = pos.get("execution_plan") or {}
    if reason in ("broker_exit", "unknown") and plan.get("inferred_close_reason") not in (None, "unknown"):
        reason = plan["inferred_close_reason"]
    label = EXIT_LABELS.get(reason, reason or "Chưa rõ")
    entry, stop, initial = pos.get("entry"), pos.get("stop"), plan.get("initial_stop")
    risk_dist = _runner_risk_dist(pos)
    if reason in ("stop_loss", "recovered_stop_loss", "broker_stop_match") and all(_is_finite_number(v) for v in (entry, stop, initial)) and risk_dist:
        stop_r = (1 if side == "LONG" else -1) * (stop - entry) / risk_dist
        if abs(stop - initial) <= risk_dist * 0.001:
            label = "Chạm SL gốc"
        elif 0 <= stop_r <= 0.105:
            label = "Chạm SL đã dời BE"
        elif plan.get("trail_activated"):
            label = "Chạm SL trail"
    return label


def notify_runner_leg_close(session, pos, name, leg, found, now):
    pnl = leg.get("pnl")
    risk = pos.get("risk")
    total = found.get("original_lots")
    pnl_text = f"{pnl:+.2f} USD" if _is_finite_number(pnl) else "thiếu dữ liệu"
    if _is_finite_number(pnl) and _is_finite_number(risk) and risk > 0 and total and leg["volume"] > 0:
        pnl_text += f" ({pnl / (risk * leg['volume'] / total):+.2f}R)"
    if leg.get("missing"):
        pnl_text += " (thiếu " + ", ".join({"commission": "phí đóng", "swap": "phí qua đêm"}.get(item, "phí chưa rõ") for item in leg["missing"]) + ")"
    is_exness = pos.get("venue") == "exness"
    label = name.upper() if re.fullmatch(r"tp\d+", name) else "Phần chính" if is_exness and name == "main" else name
    if is_exness:
        label = re.sub(r"\bleg\b", "phần", label, flags=re.IGNORECASE)
    reason = re.sub(r"\bleg\b", "phần lệnh", leg["reason"], flags=re.IGNORECASE) if is_exness else leg["reason"]
    part = "Phần lệnh" if is_exness else "Leg"
    count_label = "phần" if is_exness else "leg"
    remaining = found.get("open_lots")
    count = found.get("open_leg_count")
    lines = [f"📌 {part} <code>{esc(label)}</code> · Lý do: <code>{esc(reason)}</code>",
             f"🎯 Giá chốt <code>{price(leg['price']) if _is_finite_number(leg.get('price')) else 'thiếu dữ liệu'}</code>",
             f"📦 Đã đóng <code>{leg['volume']:.2f} lot</code>", f"💵 PnL <code>{esc(pnl_text)}</code>",
             f"Còn giữ {count if count is not None else 'chưa xác định'} {count_label} / {f'{remaining:.2f} lot' if count is not None and _is_finite_number(remaining) else 'thiếu dữ liệu lot'}"]
    title = "📉 <b>ĐÓNG MỘT PHẦN</b>" if is_exness else "📉 <b>ĐÓNG LEG</b>"
    message = _runner_message({**pos, "broker_order_id": leg["pid"]}, title, lines, now)
    if is_exness:
        message += f"\nMã lệnh: <code>{esc(pos['id'])}</code>"
    queue(session, f"runner:{pos['id']}:leg:{name}:close", message)


def notify_runner_close(session, pos, net_pnl: float | None, reason: str, now: int):
    side = str(pos["side"]).upper()
    ccy = "USDT" if pos["venue"] == "mexc" else "USD"
    risk = pos.get("risk") if _is_finite_number(pos.get("risk")) else 0.0
    if _is_finite_number(net_pnl):
        pnl_val = float(net_pnl)
        icon, tag = ("✅", "LÃI") if pnl_val > 0 else ("❌", "LỖ") if pnl_val < 0 else ("➖", "HÒA")
        r_str = f" ({pnl_val / risk:+.2f}R)" if risk > 0 else ""
        pnl_txt = f"{pnl_val:+.2f} {ccy}{r_str}"
    else:
        icon, tag, pnl_txt = "⚪", "ĐÓNG", "—"
    key = f"runner:{pos['id']}:close"
    plan = pos.get("execution_plan") or {}
    label = _close_label(pos, reason)
    entry = pos.get("entry")
    risk_dist = _runner_risk_dist(pos)
    lines = [f"📌 Lý do: <code>{esc(label)}</code>", f"💵 Net PnL <code>{pnl_txt}</code>"]
    exit_px = pos.get("exit_price")
    if _is_finite_number(entry) and _is_finite_number(exit_px):
        lines.append(f"🎯 Entry → exit <code>{price(entry)} → {price(exit_px)}</code>")
        if risk_dist and side in ("LONG", "SHORT"):
            lines.append(f"📐 Giá đóng <code>{(1 if side == 'LONG' else -1) * (exit_px - entry) / risk_dist:+.2f}R</code> (risk gốc)")
    opened = pos.get("opened_at")
    closed = pos.get("closed_at") or now
    if _is_finite_number(opened) and _is_finite_number(closed) and closed >= opened:
        lines.append(f"⏱ Thời gian giữ <code>{_holding_time(closed - opened)}</code>")
    for field, label in (("close_fee", "Phí đóng"), ("funding", "Funding"), ("swap", "Swap")):
        value = pos.get(field)
        if _is_finite_number(value):
            lines.append(f"{label}: <code>{value:+.2f} {ccy}</code>")
    warning = None
    if plan.get("net_pnl_incomplete") or plan.get("missing_close_costs"):
        if pos["venue"] != "exness":
            lines.append("⚠️ chưa đủ phí đóng/swap")
        elif plan.get("close_deals_complete") is True and plan.get("missing_close_costs"):
            costs = " và ".join({"commission": "phí đóng", "swap": "phí qua đêm (swap)"}.get(item, "phí chưa rõ") for item in plan["missing_close_costs"])
            net_note = "nên Net chưa gồm khoản này" if _is_finite_number(net_pnl) else "nên chưa có đủ dữ liệu tính Net"
            warning = f"ℹ️ Không phải lỗi: lệnh đã đóng xong. Exness chưa báo {costs} {net_note}. Không cần làm gì."
        else:
            pid = pos.get("broker_order_id")
            position = f"vị thế <code>{esc(pid)}</code>" if pid and not str(pid).startswith("pending:") else "vị thế"
            warning = f"⚠️ Cần kiểm tra: chưa xác nhận lệnh đã đóng hết. Mở Exness xem {position} còn không."
    summaries = pos.get("leg_summaries") or {}
    if len([leg for leg in (plan.get("exness_legs") or {}).values() if not leg_never_opened(leg)]) > 1 and summaries:
        lines.append("📊 PnL từng phần:" if pos["venue"] == "exness" else "📊 PnL từng leg:")
        for name, leg in summaries.items():
            value = leg.get("pnl")
            text = f"{value:+.2f} USD" if _is_finite_number(value) else "thiếu dữ liệu"
            if leg.get("missing"):
                text += " (thiếu " + ", ".join({"commission": "phí đóng", "swap": "phí qua đêm"}.get(item, "phí chưa rõ") for item in leg["missing"]) + ")"
            label = name.upper() if re.fullmatch(r"tp\d+", name) else "Phần chính" if pos["venue"] == "exness" and name == "main" else name
            if pos["venue"] == "exness":
                label = re.sub(r"\bleg\b", "phần", label, flags=re.IGNORECASE)
            lines.append(f"<code>{esc(label)}</code>: <code>{esc(text)}</code>")
    title = f"{icon} <b>ĐÓNG LỆNH {esc(side)} · {tag}</b>"
    if warning and warning.startswith("⚠️"):
        title = f"<b>KẾT QUẢ LỆNH {esc(side)}</b>"
        lines[0] = "📌 Tình trạng đóng: chưa xác nhận"
    message = _runner_message(pos, title, lines, now)
    if warning:
        message = warning + "\n" + message + f"\nMã lệnh: <code>{esc(pos['id'])}</code>"
    queue(session, key, message)


def unresolved_notifications():
    """List unresolved or in-flight rows. A missing claim time cannot be recovered."""
    with Session() as session:
        rows = session.execute(select(
            PaperNotification.id, PaperNotification.attempts, PaperNotification.retry_at,
        ).where(PaperNotification.sent_at.is_(None), PaperNotification.retry_at < 0)
            .order_by(PaperNotification.id)).all()
    return [{"id": row.id, "attempts": row.attempts,
             "status": "unknown" if row.retry_at == -1 else "rejected" if row.retry_at == -2 else "sending",
             "claimed_at": -row.retry_at if row.retry_at < -2 else None} for row in rows]


def deliver(now=None):
    """Claim before HTTP; stale claims become uncertain, never automatically retried."""
    real_time = now is None
    now = int(time.time() if real_time else now)
    if now >= 1803:
        with Session.begin() as session:
            stale = session.execute(update(PaperNotification).where(
                PaperNotification.sent_at.is_(None), PaperNotification.retry_at >= -(now - 1800),
                PaperNotification.retry_at <= -3,
            ).values(retry_at=-1).returning(PaperNotification.id)).scalars().all()
        for notification_id in stale:
            logging.error("Telegram notification %s claim expired; manual reconciliation required", notification_id)
    if not enabled():
        return
    for _ in range(5):
        with Session.begin() as session:
            candidate = select(PaperNotification.id).where(
                PaperNotification.sent_at.is_(None), PaperNotification.retry_at >= 0,
                PaperNotification.retry_at <= now,
            ).order_by(PaperNotification.retry_at, PaperNotification.id).limit(1).scalar_subquery()
            item = session.execute(update(PaperNotification).where(
                PaperNotification.id == candidate, PaperNotification.sent_at.is_(None),
                PaperNotification.retry_at >= 0, PaperNotification.retry_at <= now,
            ).values(retry_at=-max(now, 3), attempts=PaperNotification.attempts + 1)
                .returning(PaperNotification.id, PaperNotification.message, PaperNotification.attempts)).first()
        if item is None:
            return
        result = send_alert(item.message)
        with Session.begin() as session:
            row = session.get(PaperNotification, item.id)
            if result:
                row.sent_at = now
            elif result is False or result.status == "retry":
                delay = getattr(result, "retry_after", 0)
                finished = math.ceil(time.time()) if real_time else now
                row.retry_at = finished + max(delay, min(300, 5 * 2 ** min(item.attempts, 6)))
            else:
                row.retry_at = -2 if result.status == "rejected" else -1
                logging.error("Telegram notification %s %s; manual reconciliation required", item.id, result.status)

async def notifications_loop():
    while True:
        try:
            await asyncio.to_thread(deliver)
        except Exception:
            logging.error("Paper notification delivery unavailable; retrying")
        await asyncio.sleep(5)


if __name__ == "__main__":
    print(json.dumps(unresolved_notifications(), ensure_ascii=False, indent=2))
