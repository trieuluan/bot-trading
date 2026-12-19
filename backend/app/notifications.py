"""Transactional paper alerts; uncertain deliveries require reconciliation."""

import asyncio
import hashlib
import html
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .alerts import send_alert
from .db import PaperNotification, RunnerPosition, Session

EXIT_LABELS = {
    "stop_loss": "Chạm SL", "take_profit": "Chạm TP", "manual": "Đóng thủ công",
    "liquidation": "Thanh lý Cross",
    "time_stop": "Time-stop (lệnh chết)", "ladder_complete": "Hoàn tất bậc chốt", "signal_invalidation": "Tín hiệu HTF bị phá", "funding_exit": "Funding quá cao", "recovered_stop_loss": "Chạm SL (đối soát nến)", "recovered_take_profit": "Chạm TP (đối soát nến)",
    "channel_exit": "Thoát kênh", "runner_channel_exit": "Thoát kênh", "weekend_flatten": "Đóng trước cuối tuần", "broker_stop_match": "Chạm SL (đối soát broker)", "broker_exit": "Broker đóng lệnh", "unknown": "Chưa rõ",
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

EXIT_ICONS = {"stop_loss": "🛑", "recovered_stop_loss": "🛑", "take_profit": "🎯", "recovered_take_profit": "🎯",
              "manual": "✋", "liquidation": "💥", "time_stop": "⏱", "ladder_complete": "🪜",
              "signal_invalidation": "⚠️", "funding_exit": "💸"}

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

def notify_open(session, trade, audit, balance, reason=None):
    notional = trade.entry * trade.quantity
    risk = abs(trade.entry - trade.stop) * trade.quantity
    reward = abs(trade.target - trade.entry) * trade.quantity
    icon, side = ("🟢 📈", "LONG") if trade.side == "long" else ("🔴 📉", "SHORT")
    queue(session, f"{trade.entry_time:010d}-{trade.symbol}-{trade.id}-0-open", "\n".join([
        f"{icon} <b>MỞ LỆNH {side}</b> · {esc(trade.symbol)} · #{trade.id} ({'AUTO' if trade.origin == 'auto' else 'THỦ CÔNG'})",
        f"🧠 {strategy_html(trade, audit, session)}",
        "",
        f"▫️ Entry <code>{price(trade.entry)}</code>",
        f"🛑 SL <code>{price(trade.stop)}</code>  <i>(-{risk:,.2f} USDT)</i>",
        f"🎯 TP <code>{price(trade.target)}</code>  <i>(+{reward:,.2f} USDT" + (f" · {reward / risk:.2f}R" if risk else "") + ")</i>",
        "",
        f"💰 Giá trị <b>{notional:,.2f}</b> USDT · KL {trade.quantity:g} ({trade.contracts:g} hợp đồng)",
        f"🔒 Ký quỹ {notional / (trade.leverage or 1):,.2f} USDT · x{trade.leverage} Cross · Phí mở {trade.entry_fee:.2f}",
        *([entry_line(audit)] if trade.origin == "auto" else []),
        f"🧭 Thoát: {esc(exit_text((audit or {}).get('exit_policy')))}",
        *([f"<blockquote expandable>Lý do: {esc(reason)}</blockquote>"] if reason else []),
        f"👛 Ví chung {balance:,.2f} USDT · {when(trade.entry_time)}",
        "<i>SL/TP ước tính gộp, chưa trừ phí/funding.</i>",
    ]))

def notify_partial(session, trade, fill, quantity, net, left, candle_time):
    audit = audit_of(session, trade)
    queue(session, f"{trade.entry_time:010d}-{trade.symbol}-{trade.id}-1-partial-{candle_time}", "\n".join([
        f"🟡 <b>CHỐT MỘT PHẦN {trade.side.upper()}</b> · {esc(trade.symbol)} · #{trade.id}",
        f"🧠 {strategy_html(trade, audit, session)}",
        "",
        f"💵 Chốt {quantity:g} tại <code>{price(fill)}</code> (entry <code>{price(trade.entry)}</code>)",
        f"{'✅' if net > 0 else '❌' if net < 0 else '➖'} PnL sau phí <b>{net:+,.2f} USDT</b> <i>(chưa phân bổ funding)</i>",
        f"📦 Còn giữ {left:g} · 🛑 SL <code>{price(trade.stop)}</code> · 🎯 TP <code>{price(trade.target)}</code>",
        f"🕒 Nến {when(candle_time + 900)}",
    ]))

def notify_stop_update(session, trade, old_stop, new_stop, candle_time, old_target=None, ref_price=None):
    """Một tin mỗi nến cho dời SL và/hoặc TP (trade.target đã là giá trị mới)."""
    audit = audit_of(session, trade)
    sign = 1 if trade.side == "long" else -1
    stop_moved = new_stop != old_stop
    target_moved = old_target is not None and trade.target != old_target
    if not stop_moved and not target_moved:
        return
    risk = (trade.monitoring or {}).get("risk")
    def level_r(level):
        return f"{sign * (level - trade.entry) / risk:+.2f}R" if risk and risk > 0 else "chưa có R gốc"

    def move_r(old, new, kind="sl"):
        if not risk or risk <= 0:
            return "chưa có R gốc"
        change = sign * (new - old) / risk
        verb = ("nâng" if change > 0 else "hạ") if kind == "sl" else ("nới thêm" if change > 0 else "thu hẹp")
        return f"{level_r(old)} → {level_r(new)} ({verb} {change:+.2f}R)"

    def distance(level, label):
        if ref_price is None or ref_price <= 0:
            return []
        gap = abs(level - ref_price)
        r_gap = f" · {gap / risk:.2f}R" if risk and risk > 0 else ""
        side = "phía trên" if level > ref_price else "phía dưới" if level < ref_price else "đúng tại"
        return [f"📏 Khoảng cách tới {label}: <b>{price(gap)}</b> "
                f"({gap / ref_price * 100:.2f}%{r_gap}), {side} close nến"]
    est_pnl = sign * (new_stop - trade.entry) * trade.quantity
    title = "SL/TP" if stop_moved and target_moved else "SL" if stop_moved else "TP"
    icon = "🎯" if not stop_moved else "🛡" if est_pnl >= 0 else "📍"
    lines = [
        f"{icon} <b>DỜI {title} {trade.side.upper()}</b> · {esc(trade.symbol)} · #{trade.id}",
        f"🧠 {strategy_html(trade, audit, session)}",
        "",
    ]
    if stop_moved:
        lines.append(
            f"🛑 SL: <code>{price(old_stop)}</code> → <code>{price(new_stop)}</code> "
            f"<i>(Δ giá {signed_price(new_stop - old_stop)})</i>"
        )
        lines.append(f"R tại SL: {move_r(old_stop, new_stop)}")
        if est_pnl > 0:
            sl_badge = f"✅ Khóa lãi gộp: <b>{est_pnl:+,.2f} USDT</b> ({level_r(new_stop)})"
        elif est_pnl == 0:
            sl_badge = "⚖️ Hòa vốn giá: <b>0.00 USDT</b> (chưa trừ chi phí)"
        else:
            sl_badge = f"🔻 PnL gộp tại SL: <b>{est_pnl:+,.2f} USDT</b> ({level_r(new_stop)})"
        lines.append(sl_badge)
        lines.extend(distance(new_stop, "SL"))
    if target_moved:
        delta_tp = sign * (trade.target - old_target)
        est_tp = sign * (trade.target - trade.entry) * trade.quantity
        tp_verb = "Tăng mục tiêu" if delta_tp > 0 else "Giảm mục tiêu"
        lines.append(
            f"🎯 TP: <code>{price(old_target)}</code> → <code>{price(trade.target)}</code> "
            f"<i>(Δ giá {signed_price(trade.target - old_target)})</i>"
        )
        lines.append(f"{tp_verb}: {move_r(old_target, trade.target, kind='tp')}")
        lines.append(f"🎯 PnL gộp tại TP: <b>{est_tp:+,.2f} USDT</b> ({level_r(trade.target)})")
        lines.extend(distance(trade.target, "TP"))
    lines.append("")
    lines.append(f"▫️ Entry <code>{price(trade.entry)}</code>"
                 + ("" if target_moved else f" · TP <code>{price(trade.target)}</code>")
                 + ("" if stop_moved else f" · SL <code>{price(new_stop)}</code>"))
    if ref_price is not None:
        lines.append(f"▫️ Close nến tham chiếu <code>{price(ref_price)}</code> (không phải giá live)")
    lines.append("<i>PnL gộp trên phần đang giữ, chưa trừ phí, funding và trượt giá. R theo rủi ro giá ban đầu.</i>")
    lines += [f"📦 Khối lượng giữ: {trade.quantity:g}", f"🕒 Nến {when(candle_time + 900)}"]
    queue(session, f"{trade.entry_time:010d}-{trade.symbol}-{trade.id}-1-stop-{candle_time}", "\n".join(lines))

def notify_close(session, trade):
    audit = audit_of(session, trade)
    net = trade.net_pnl or 0
    realized = (trade.monitoring or {}).get("realized_net", 0)
    risk = (trade.monitoring or {}).get("risk")
    original = (trade.monitoring or {}).get("original_quantity") or trade.quantity
    r_text = f" · {net / (risk * original):+.2f}R" if risk else ""
    icon, word = ("✅", "LÃI") if net > 0 else ("❌", "LỖ") if net < 0 else ("➖", "HÒA")
    reason = EXIT_LABELS.get(trade.exit_reason, trade.exit_reason)
    queue(session, f"{trade.entry_time:010d}-{trade.symbol}-{trade.id}-2-close", "\n".join([
        f"{icon} <b>ĐÓNG LỆNH {trade.side.upper()} · {word}</b> · {esc(trade.symbol)} · #{trade.id}",
        f"{EXIT_ICONS.get(trade.exit_reason, '🔔')} {esc(reason)}",
        f"🧠 {strategy_html(trade, audit, session)}",
        "",
        f"💰 PnL ròng <b>{net:+,.2f} USDT</b>{r_text}",
        f"▫️ <code>{price(trade.entry)}</code> → <code>{price(trade.exit)}</code> · Giữ {max(0, (trade.exit_time - trade.entry_time) // 60)} phút",
        f"🧾 Phí đóng {trade.exit_fee:.2f} · Funding {trade.funding_cost:.2f}"
        + (f" · Đã chốt từng phần {realized:+,.2f}" if realized else ""),
        f"🕒 {when(trade.exit_time)}",
    ]))

def notify_blocked(session, symbol, candle_time, setup, kind, detail, strategy=None):
    """Tín hiệu hợp lệ nhưng không vào được lệnh (hết ký quỹ / chạm trần rủi ro). Một tin mỗi cặp mỗi nến."""
    title = {"margin": "THIẾU KÝ QUỸ", "risk_cap": "CHẠM TRẦN RỦI RO", "daily_loss": "CHẠM TRẦN LỖ NGÀY"}[kind]
    queue(session, f"{candle_time:010d}-{symbol}-blocked-{kind}", "\n".join([
        f"⛔ <b>BỎ LỠ TÍN HIỆU {setup.side.upper()} · {title}</b> · {esc(symbol)}",
        *([f"🧠 {esc(strategy)}"] if strategy else []),
        "",
        f"▫️ Entry <code>{price(setup.entry)}</code> · 🛑 SL <code>{price(setup.stop)}</code> · 🎯 TP <code>{price(setup.target)}</code>",
        f"⚠️ {esc(detail)}",
        f"🕒 Nến {when(candle_time + 900)}",
    ]))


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
        if abs(new_r - 0.05) <= 0.005 and _is_finite_number(plan.get("be_activate_r")) and not plan.get("trail_activated") and not plan.get("tp1_done"):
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
    key = f"runner:{pos['id']}:tp1"
    lines = [f"💵 Chốt tại <code>{px_txt}</code> · PnL phần chốt <code>{pnl_txt}</code>"]
    for field, label in (("closed_size", "Đã chốt"), ("remaining_size", "Còn giữ")):
        if _is_finite_number(partial_res.get(field)):
            lines.append(f"📦 {label} <code>{esc(_runner_qty_text(pos['venue'], pos['symbol'], partial_res[field]))}</code>")
    if _is_finite_number(be_stop):
        lines.append(f"🛡 SL BE dự kiến <code>{price(be_stop)}</code> (chưa xác nhận)")
    queue(session, key, _runner_message(pos, f"💰 <b>CHỐT TP1 {esc(side)}</b>", lines, now))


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
    lines = [f"Leg <code>{esc(leg['id'])}</code>", *_runner_stop_lines({**pos, "size": None}, float(leg['old_stop']), float(leg['stop'])), "⚠️ Chưa xác nhận bảo vệ toàn vị thế"]
    queue(session, key, _runner_message(pos, f"🛡 <b>DỜI SL MỘT LEG {esc(side)}</b>", lines, now))


def notify_runner_stop_alert(session, pos, pid, kind, token_hash, now):
    identity = hashlib.sha256(f"{pos['id']}:{pid}:{kind}:{token_hash[:8]}".encode()).hexdigest()
    label = "Không nhận operation ID" if kind == "no_opid" else "Dời SL chưa xác nhận sau nến H4"
    queue(session, f"runner:stop-alert:{identity}", "\n".join([
        f"<b>CẢNH BÁO SL</b> · <code>{esc(pos['symbol'])}</code> · <b>[{esc(_runner_env_tag(pos['venue'], pos['account']))}]</b>",
        f"{label} · Leg <code>{esc(pid)}</code>",
        "Cần đối soát thủ công; chưa xác nhận thay đổi SL.",
        f"🕒 {when(now)}",
    ]))


def notify_runner_pending_alert(session, pos):
    queue(session, f"runner:pending-alert:{pos['id']}", "\n".join([
        f"<b>CẢNH BÁO EXNESS</b> · <code>{esc(pos['symbol'])}</code> · tài khoản <code>{esc(pos['account'])}</code>",
        f"Lệnh <code>{esc(pos['id'])}</code> đã gửi hoặc đang gửi, chưa xác nhận nối vị thế broker.",
        "Cần đối soát; không gửi lại lệnh.",
    ]))


def notify_runner_close_uncertain(session, pos, resolved=False):
    state = "resolved" if resolved else "unknown"
    message = "Đã đối soát đóng vị thế." if resolved else "Kết quả đóng chưa rõ quá 15 phút; cần đối soát, không gửi lại."
    queue(session, f"runner:close-{state}:{pos['id']}", "\n".join([
        f"<b>CẢNH BÁO EXNESS</b> · <code>{esc(pos['symbol'])}</code> · tài khoản <code>{esc(pos['account'])}</code>",
        f"Lệnh <code>{esc(pos['id'])}</code>: {message}",
    ]))


def notify_runner_unknown_position(session, account, position):
    pid = str(position["position_id"])
    identity = hashlib.sha256(f"{account}:{pid}".encode()).hexdigest()
    queue(session, f"runner:unknown-position:{identity}", "\n".join([
        f"<b>CẢNH BÁO EXNESS</b> · <code>{esc(position['instrument'])}</code> · tài khoản <code>{esc(account)}</code>",
        f"Vị thế broker <code>{esc(pid)}</code> chưa xác định nguồn. Cần đối soát.",
    ]))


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
    lines = [f"📌 Lý do: <code>{esc(label)}</code>", f"💵 Net PnL <code>{pnl_txt}</code>"]
    exit_px = pos.get("exit_price")
    if _is_finite_number(entry) and _is_finite_number(exit_px):
        lines.append(f"🎯 Entry → exit <code>{price(entry)} → {price(exit_px)}</code>")
        if risk_dist and side in ("LONG", "SHORT"):
            lines.append(f"📐 Giá đóng <code>{(1 if side == 'LONG' else -1) * (exit_px - entry) / risk_dist:+.2f}R</code> (risk gốc)")
    opened = pos.get("opened_at")
    closed = pos.get("closed_at") or now
    if _is_finite_number(opened) and _is_finite_number(closed) and closed >= opened:
        lines.append(f"⏱ Thời gian giữ <code>{int(closed - opened)} giây</code>")
    for field, label in (("close_fee", "Phí đóng"), ("funding", "Funding"), ("swap", "Swap")):
        value = pos.get(field)
        if _is_finite_number(value):
            lines.append(f"{label}: <code>{value:+.2f} {ccy}</code>")
    if plan.get("net_pnl_incomplete") or plan.get("missing_close_costs"):
        lines.append("⚠️ chưa đủ phí đóng/swap")
    queue(session, key, _runner_message(pos, f"{icon} <b>ĐÓNG LỆNH {esc(side)} · {tag}</b>", lines, now))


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
