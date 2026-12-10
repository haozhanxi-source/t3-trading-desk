#!/usr/bin/env python3
# ruff: noqa: E501
"""Daily actionable investment briefing email for T3 Trading Desk.

Aggregates high-signal daily trading intelligence:
  1. Today's action items (holding alerts, fired watchlist triggers, imminent catalysts, pending reviews)
  2. Holdings & watchlist live tape (price, distance to nearest key level, Daily/30m Chanlun state)
  3. Upcoming 14-day catalyst calendar across all tracked assets
  4. Live macro anchors (US10Y / DXY / VIX) + L1 Macro Compass regime, top themes & avoid list
  5. OOS accountability & evolution deltas (expanded only when actionable; 1-line footer otherwise)

Credentials are loaded from environment variables or `~/.config/t3-trading-desk-mail.env`:
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, MAIL_TO
"""

from __future__ import annotations

import argparse
import html
import json
import os
import pathlib
import smtplib
import sqlite3
import ssl
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import macro_compass  # noqa: E402
from scripts import daily_sentinel, decision_loop, market_snapshot, portfolio_manager  # noqa: E402
from scripts import evolution_store as evo_store  # noqa: E402

CST = timezone(timedelta(hours=8))
DEFAULT_ENV_FILE = pathlib.Path.home() / ".config" / "t3-trading-desk-mail.env"
DEFAULT_REFRESH_STATUS_FILE = pathlib.Path("/tmp/trading-desk-refresh-latest.json")
DEFAULT_DESK_DB_PATH = REPO_ROOT / "data" / "desk.db"

_NON_URGENT_YELLOW_CODES = {"price_predates_stop_effective_ts", "event_imminent"}


def _fmt_utc_to_cst(ts_str: Any) -> str:
    raw = str(ts_str or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CST).strftime("%m-%d %H:%M CST")
    except ValueError:
        return raw[:16].replace("T", " ")


def _collect_market_radar(
    desk_db_path: pathlib.Path = DEFAULT_DESK_DB_PATH,
    lookback_hours: int = 48,
    max_per_group: int = 3,
) -> list[dict[str, Any]]:
    """Aggregate recent confirmed Chanlun buy/sell signals grouped by asset class from desk.db."""
    if not desk_db_path.is_file():
        return []
    cutoff_utc = (datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).strftime("%Y-%m-%dT%H:%M:%S")
    group_specs = [
        ("commodities", "大宗商品", {"commodity", "cn_future"}),
        ("fx", "外汇", {"fx", "macro"}),
        ("us", "美股", {"us_stock_or_etf"}),
        ("cn", "A股", {"a_share"}),
        ("crypto", "加密", {"crypto"}),
    ]
    cn_index_syms = {"IF0", "IH0", "IC0", "IM0"}
    try:
        conn = sqlite3.connect(str(desk_db_path))
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT r.symbol, r.asset_class, r.close, r.ret_20d_pct,
                   r.signal_direction, r.signal_type, r.daily_structure,
                   r.quality_grade, s.finished_at_utc
            FROM scan_rows r
            JOIN scan_runs s ON s.run_id = r.run_id
            WHERE s.status = 'completed'
              AND s.finished_at_utc >= ?
              AND r.signal_tier = '买卖点信号'
              AND COALESCE(r.quality_grade, 'good') != 'degraded'
              AND r.signal_direction IN ('long', 'short')
            ORDER BY s.finished_at_utc DESC, r.row_index ASC
            """,
            (cutoff_utc,),
        ).fetchall()
        conn.close()
    except Exception:  # noqa: BLE001
        return []

    seen: set[str] = set()
    buckets: dict[str, list[dict[str, Any]]] = {k: [] for k, _, _ in group_specs}
    for row in rows:
        sym = str(row["symbol"] or "")
        if not sym or sym in seen:
            continue
        seen.add(sym)
        ac = str(row["asset_class"] or "")
        if sym in cn_index_syms:
            target_group = "cn"
        else:
            target_group = ""
            for key, _, ac_set in group_specs:
                if ac in ac_set:
                    target_group = key
                    break
        if not target_group:
            continue
        buckets[target_group].append(
            {
                "symbol": sym,
                "direction": str(row["signal_direction"] or ""),
                "close": row["close"],
                "ret_20d_pct": row["ret_20d_pct"],
                "daily_structure": str(row["daily_structure"] or ""),
                "as_of_utc": str(row["finished_at_utc"] or ""),
            }
        )

    result: list[dict[str, Any]] = []
    for key, label, _ in group_specs:
        items = buckets[key]
        if items:
            result.append(
                {
                    "group": key,
                    "label": label,
                    "total_count": len(items),
                    "items": items[:max_per_group],
                }
            )
    return result


def _load_env_file(path: pathlib.Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def _fmt_price(val: Any) -> str:
    if val is None:
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(num) >= 1000:
        return f"{num:,.1f}"
    if abs(num) >= 10:
        return f"{num:.2f}"
    return f"{num:.4f}"


def _fmt_pct(val: Any, signed: bool = True) -> str:
    if val is None:
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    return f"{num:+.2f}%" if signed else f"{num:.2f}%"


def _fmt_r(val: Any, signed: bool = True) -> str:
    if val is None:
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    return f"{num:+.2f}R" if signed else f"{num:.2f}R"


def _short_signal(sig: Any, max_len: int = 44) -> str:
    text = str(sig or "").strip()
    if not text:
        return "—"
    parts = [p.strip() for p in text.split("|") if p.strip()]
    # Prefer the primary Chanlun trigger (parts[1], right after the tier summary) over trailing extension notes.
    best = parts[1] if len(parts) > 1 else parts[0]
    return best if len(best) <= max_len else best[: max_len - 1] + "…"


def _holding_alert_level(h: dict[str, Any]) -> str:
    """Normalize holding alert level from daily_sentinel status/alerts schema."""
    status = str(h.get("status") or h.get("level") or "").upper()
    if status.startswith("RED") or (h.get("red_alerts") or []):
        return "RED"
    if status.startswith("YELLOW") or (h.get("yellow_alerts") or []):
        return "YELLOW"
    if status.startswith("GREEN"):
        return "GREEN"
    return "UNKNOWN"


def _holding_is_pending_bar_only(h: dict[str, Any]) -> bool:
    """True when the sole non-event yellow notice is waiting for the first post-entry bar."""
    if _holding_alert_level(h) != "YELLOW":
        return False
    yellows = h.get("yellow_alerts") or []
    codes = {str(a.get("code") or "") for a in yellows if isinstance(a, dict)}
    return bool(codes) and "price_predates_stop_effective_ts" in codes and codes.issubset(_NON_URGENT_YELLOW_CODES)


def _holding_is_event_only(h: dict[str, Any]) -> bool:
    """True when a YELLOW holding only has imminent event reminders (already shown in catalyst section)."""
    if _holding_alert_level(h) != "YELLOW":
        return False
    yellows = h.get("yellow_alerts") or []
    codes = {str(a.get("code") or "") for a in yellows if isinstance(a, dict)}
    return codes == {"event_imminent"}


def _holding_headline(h: dict[str, Any]) -> str:
    if h.get("action_headline"):
        return str(h["action_headline"])
    for key in ("red_alerts", "yellow_alerts"):
        alerts = [a for a in (h.get(key) or []) if isinstance(a, dict) and a.get("message")]
        if not alerts:
            continue
        prioritized = [a for a in alerts if str(a.get("code") or "") != "price_predates_stop_effective_ts"]
        chosen = prioritized[0] if prioritized else alerts[0]
        return str(chosen["message"])
    return str(h.get("summary") or h.get("action_hint") or "需复核")


def _holding_signals(h: dict[str, Any]) -> tuple[str, str]:
    obs = h.get("observations_summary") or {}
    daily = obs.get("daily_signal") or h.get("daily_signal") or ""
    m30 = obs.get("intraday_30m_signal") or h.get("intraday_30m_signal") or ""
    return str(daily), str(m30)


def _holding_stop_summary(h: dict[str, Any]) -> str:
    stop = h.get("tactical_stop_30m") or (h.get("campaign_status") or {}).get("effective_stop_price")
    px = h.get("last_price")
    if stop is None:
        return "—"
    try:
        stop_f = float(stop)
        if px is not None and float(px) > 0:
            dist = (stop_f - float(px)) / float(px) * 100.0
            return f"止损 {_fmt_price(stop_f)} ({dist:+.1f}%)"
    except (TypeError, ValueError):
        pass
    return f"止损 {_fmt_price(stop)}"


def _nearest_price_trigger(item: dict[str, Any]) -> str:
    """Summarize the nearest armed price trigger and percentage distance from last_price."""
    last_price = item.get("last_price")
    fired = item.get("fired_triggers") or []
    if fired:
        t = fired[0]
        op = t.get("operator", "")
        thr = t.get("threshold")
        return f"已触发 {op}{_fmt_price(thr)}"

    if last_price is None:
        return "—"
    try:
        px = float(last_price)
        if px <= 0:
            return "—"
    except (TypeError, ValueError):
        return "—"

    best_dist: float | None = None
    best_label = "—"
    for t in item.get("trigger_results") or []:
        metric = str(t.get("metric") or "").lower()
        if not (metric == "close" or metric.endswith("_close") or metric in {"price", "last_price"}):
            continue
        if t.get("threshold") is None:
            continue
        try:
            thr = float(t["threshold"])
        except (TypeError, ValueError):
            continue
        dist_pct = (thr - px) / px * 100.0
        if best_dist is None or abs(dist_pct) < abs(best_dist):
            best_dist = dist_pct
            best_label = f"{t.get('operator', '')}{_fmt_price(thr)} ({dist_pct:+.1f}%)"
    return best_label


def _collect_upcoming_events(sentinel: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for group_key in ("holdings", "watchlist"):
        for item in sentinel.get(group_key) or []:
            sym = str(item.get("symbol") or "")
            name = str(item.get("name") or sym)
            for ev in item.get("upcoming_events") or []:
                date_s = str(ev.get("date") or "")
                title = str(ev.get("title") or "").strip()
                if not date_s or not title:
                    continue
                dedup_key = (date_s, title[:32])
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                rows.append(
                    {
                        "date": date_s,
                        "days_until": int(ev.get("days_until") or 99),
                        "imminent": bool(ev.get("imminent")) or int(ev.get("days_until") or 99) <= 3,
                        "symbol": sym,
                        "name": name,
                        "title": title,
                    }
                )
    rows.sort(key=lambda x: (x["days_until"], x["date"], x["symbol"]))
    return rows


def _load_refresh_status(path: pathlib.Path = DEFAULT_REFRESH_STATUS_FILE) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _extract_decision_summary(d: dict[str, Any]) -> dict[str, Any]:
    frozen = d.get("frozen_snapshot") if isinstance(d.get("frozen_snapshot"), dict) else {}
    if not frozen and isinstance(d.get("frozen_snapshot_json"), str):
        try:
            frozen = json.loads(d["frozen_snapshot_json"]) or {}
        except Exception:  # noqa: BLE001
            frozen = {}
    live_ckpt: dict[str, Any] = {}
    for c in d.get("checkpoints") or []:
        if isinstance(c, dict) and str(c.get("horizon_key") or "") == "live":
            live_ckpt = c
            break
    return {
        "decision_id": str(d.get("decision_id") or ""),
        "symbol": str(d.get("symbol") or ""),
        "decision_type": str(d.get("decision_type") or ""),
        "direction": str(d.get("direction") or ""),
        "decided_date": str(d.get("decided_at_utc") or "")[:10],
        "decided_at_utc": str(d.get("decided_at_utc") or ""),
        "anchor_price": frozen.get("anchor_price"),
        "planned_entry": frozen.get("planned_entry"),
        "planned_stop": frozen.get("planned_stop"),
        "planned_target": frozen.get("planned_target"),
        "live_price": live_ckpt.get("price_at_check"),
        "live_return_pct": live_ckpt.get("return_pct"),
        "hit_entry": bool(live_ckpt.get("hit_entry")),
        "hit_stop": bool(live_ckpt.get("hit_stop")),
        "hit_target": bool(live_ckpt.get("hit_target")),
        "needs_review": bool(d.get("needs_review")),
        "counterfactual_verdict": str(d.get("counterfactual_verdict") or "pending"),
    }


def collect_daily_intelligence(
    *,
    skip_verify: bool = False,
    db_path: str | None = None,
    refresh_status_path: pathlib.Path = DEFAULT_REFRESH_STATUS_FILE,
) -> dict[str, Any]:
    errors: list[str] = []

    verify_result: dict[str, Any] | None = None
    if not skip_verify:
        try:
            verify_result = decision_loop.verify_decisions(db_path=db_path)
        except Exception as exc:
            errors.append(f"verify_decisions: {exc}")

    sentinel_data: dict[str, Any] = {}
    try:
        sentinel_data = daily_sentinel.run_daily_sentinel(
            include_watchlist=True,
            skip_research=True,
            update_archive=False,
            event_window_days=14,
            evolution_db_path=db_path,
        )
    except Exception as exc:
        errors.append(f"daily_sentinel: {exc}")

    macro_ctx: dict[str, Any] = {}
    try:
        macro_ctx = market_snapshot.fetch_macro_context() or {}
    except Exception as exc:
        errors.append(f"macro_context: {exc}")

    compass_latest: dict[str, Any] | None = None
    try:
        compass_latest = macro_compass.get_latest_compass_run()
    except Exception as exc:
        errors.append(f"macro_compass: {exc}")

    scorecard: dict[str, Any] = {}
    active_decisions: list[dict[str, Any]] = []
    try:
        scorecard = decision_loop.compute_decision_scorecard(db_path=db_path, oos_only=True)
        store = evo_store.get_evolution_store(db_path)
        all_recent = store.list_decisions(include_checkpoints=True, limit=100)
        active_decisions = [
            d
            for d in all_recent
            if str(d.get("status") or "") in {"open", "tracking", "verified", "needs_review", "pending_review"}
            or bool(d.get("needs_review"))
        ]
    except Exception as exc:
        errors.append(f"decision_ledger: {exc}")

    portfolio_summary: dict[str, Any] = {}
    try:
        if portfolio_manager.is_initialized():
            portfolio_summary = portfolio_manager.summarize_portfolio() or {}
    except Exception as exc:  # noqa: BLE001
        errors.append(f"portfolio_summary: {exc}")

    refresh_status = _load_refresh_status(refresh_status_path)
    market_radar = _collect_market_radar()

    return {
        "verify_result": verify_result,
        "sentinel": sentinel_data,
        "macro_context": macro_ctx,
        "compass_latest": compass_latest,
        "scorecard": scorecard,
        "active_decisions": active_decisions,
        "portfolio_summary": portfolio_summary,
        "refresh_status": refresh_status,
        "market_radar": market_radar,
        "collection_errors": errors,
    }


def _has_actionable_evolution_delta(scorecard: dict[str, Any]) -> bool:
    if not scorecard:
        return False
    pending_count = int(scorecard.get("pending_review_count") or 0)
    open_proposals = int(scorecard.get("open_evolution_proposals_count") or 0)
    drift = scorecard.get("regime_drift_warning") or {}
    trade_m = scorecard.get("trade_metrics") or {}
    acc = scorecard.get("accountability_3d") or {}
    dims = acc.get("dimensions") or {}
    has_closed = int(trade_m.get("closed_count") or 0) > 0
    has_fail = any((dims.get(k) or {}).get("status") == "fail" for k in ("loss", "idle_opportunity", "under_capture"))
    return bool(pending_count > 0 or open_proposals > 0 or drift.get("active") or has_closed or has_fail)


def build_digest_content(
    intel: dict[str, Any],
    now_cst: datetime | None = None,
) -> tuple[str, str, str]:
    """Return (subject, plain_text, html_body)."""
    now = now_cst or datetime.now(CST)
    date_str = now.strftime("%Y-%m-%d")

    sentinel = intel.get("sentinel") or {}
    holdings = sentinel.get("holdings") or []
    watchlist = sentinel.get("watchlist") or []
    macro_ctx = intel.get("macro_context") or {}
    compass_latest = intel.get("compass_latest") or {}
    compass_res = compass_latest.get("result") or {}
    scorecard = intel.get("scorecard") or {}
    active_decisions = intel.get("active_decisions") or []
    portfolio_summary = intel.get("portfolio_summary") or {}
    refresh_status = intel.get("refresh_status") or {}
    market_radar = intel.get("market_radar") or []
    collection_errors = intel.get("collection_errors") or []

    # Build a unified latest price map from sentinel so decision tracking & tape never contradict each other.
    sentinel_price_map: dict[str, float] = {}
    for group in (holdings, watchlist):
        for item in group:
            sym = str(item.get("symbol") or "")
            px = item.get("last_price")
            if sym and px is not None:
                try:
                    sentinel_price_map[sym] = float(px)
                except (TypeError, ValueError):
                    pass

    decision_rows: list[dict[str, Any]] = []
    for d in active_decisions[:8]:
        row = _extract_decision_summary(d)
        sym = row["symbol"]
        if row["live_price"] is not None and sym in sentinel_price_map:
            unified_px = sentinel_price_map[sym]
            row["live_price"] = unified_px
            if row["anchor_price"] is not None:
                try:
                    anc = float(row["anchor_price"])
                    if anc > 0:
                        raw_ret = (unified_px - anc) / anc * 100.0
                        row["live_return_pct"] = -raw_ret if row["direction"] == "short" else raw_ret
                except (TypeError, ValueError):
                    pass
        decision_rows.append(row)

    # 1. Extract action items (exclude non-urgent pending-bar / event-only yellow notices from red-flag alarms)
    holding_alerts = [
        h
        for h in holdings
        if _holding_alert_level(h) in {"RED", "YELLOW"}
        and not _holding_is_pending_bar_only(h)
        and not _holding_is_event_only(h)
    ]
    fired_watch: list[dict[str, Any]] = []
    for w in watchlist:
        for ft in w.get("fired_triggers") or []:
            fired_watch.append(
                {
                    "symbol": w.get("symbol"),
                    "name": w.get("name"),
                    "bias": w.get("direction_bias"),
                    "price": w.get("last_price"),
                    "action": ft.get("action"),
                    "operator": ft.get("operator"),
                    "threshold": ft.get("threshold"),
                    "description": ft.get("description") or "",
                }
            )
    upcoming_events = _collect_upcoming_events(sentinel)
    imminent_events = [e for e in upcoming_events if e["imminent"]]
    pending_queue = scorecard.get("pending_review_queue") or []
    drift = scorecard.get("regime_drift_warning") or {}

    # Dynamic subject line
    subj_parts: list[str] = []
    if holding_alerts:
        subj_parts.append(f"🚨持仓警报{len(holding_alerts)}条")
    if fired_watch:
        syms = "/".join(dict.fromkeys(str(x["symbol"]) for x in fired_watch))
        subj_parts.append(f"⚡{len(fired_watch)}条信号触发({syms})")
    if imminent_events:
        ev0 = imminent_events[0]
        subj_parts.append(f"📅{ev0['days_until']}天后 {ev0['symbol']}催化")
    if not subj_parts:
        subj_parts.append("盘面跟踪与宏观早报")

    us10y = macro_ctx.get("US10Y_Yield") or {}
    if us10y.get("last") is not None:
        subj_parts.append(f"US10Y {float(us10y['last']):.2f}%({_fmt_pct(us10y.get('chg_1d_pct'))})")

    subject = f"[投研早报 {date_str}] " + " · ".join(subj_parts)

    # Build concise 30-second executive takeaway
    summary_items: list[str] = []
    if holding_alerts:
        al_syms = "、".join(str(h.get("symbol") or "") for h in holding_alerts)
        summary_items.append(f"优先核查持仓警报（{al_syms}）")
    if fired_watch:
        fw_syms = "、".join(dict.fromkeys(str(fw.get("symbol") or "") for fw in fired_watch))
        summary_items.append(f"观察位触发（{fw_syms}），按 30m 结构评估")
    if pending_queue:
        summary_items.append(f"{len(pending_queue)} 笔决策待录复盘")
    if not summary_items:
        if holdings:
            summary_items.append("今日无紧急操作，在手持仓按原止损计划观察")
        else:
            summary_items.append("今日无紧急操作，耐心等待结构确认")
    if imminent_events:
        ev_brief = " / ".join(
            f"{ev['days_until']}天后 {ev['symbol']}"
            for ev in imminent_events[:3]
        )
        summary_items.append(f"近期催化：{ev_brief}")
    if market_radar:
        radar_brief = " · ".join(f"{g['label']}{g['total_count']}" for g in market_radar)
        summary_items.append(f"新出日线买卖点：{radar_brief}")
    exec_summary_line = "今日30秒结论: " + "；".join(summary_items)

    # ---------- Plain text ----------
    lines: list[str] = [
        f"T3 中低频投研早报 · {date_str} {now.strftime('%H:%M')} CST",
        exec_summary_line,
    ]
    if portfolio_summary.get("equity") is not None:
        eq = float(portfolio_summary["equity"])
        dd = float(portfolio_summary.get("drawdown_pct") or 0.0)
        open_risk = float(portfolio_summary.get("total_open_risk_pct") or 0.0)
        open_cnt = int(portfolio_summary.get("open_positions_count") or 0)
        closed_cnt = int(portfolio_summary.get("closed_positions_count") or 0)
        ccy = str(portfolio_summary.get("base_currency") or "USD")
        lines.append(
            f"模拟盘权益: {ccy} {eq:,.2f} | 回撤 {dd:.2f}% | 敞口风险 {open_risk:.2f}% | 持仓 {open_cnt} / 已平 {closed_cnt}"
        )
    lines.extend([
        "",
        "【一、今日优先关注 / 行动清单】",
    ])
    action_count = 0
    for h in holding_alerts:
        action_count += 1
        lvl = _holding_alert_level(h)
        lines.append(
            f"- [持仓 {lvl}] {h.get('symbol')} {h.get('name')} 现价 {_fmt_price(h.get('last_price'))} | {_holding_headline(h)}"
        )
    for fw in fired_watch:
        action_count += 1
        tag = "止损/否决" if str(fw.get("action") or "") in {"trim_or_exit", "exit_review", "stop"} else "触发观察"
        bias_cn = {"long": "偏多", "short": "偏空", "neutral": "中性"}.get(str(fw.get("bias") or ""), "观察")
        lines.append(
            f"- [{tag}] {fw['symbol']} ({fw['name']} · {bias_cn}) 现价 {_fmt_price(fw['price'])} 已触发 {fw['operator']}{_fmt_price(fw['threshold'])}"
        )
        if fw["description"]:
            lines.append(f"  → {fw['description']}")
    if pending_queue:
        action_count += 1
        pq_syms = "、".join(
            f"{q.get('symbol')}({q.get('counterfactual_verdict') or '待核'})"
            for q in pending_queue[:4]
            if isinstance(q, dict)
        )
        lines.append(f"- [待复盘] {len(pending_queue)} 笔决策到期/触发（{pq_syms}），需录入复盘结论。")
    if drift.get("active"):
        action_count += 1
        lines.append(f"- [市场漂移 {str(drift.get('severity', '')).upper()}] {drift.get('summary', '')}")
    if action_count == 0:
        lines.append("- 今日无触发警报或待办复盘，维持现有观察计划（近期催化见下方日程）。")

    # Section 2: Holdings & Watchlist live tape
    lines.append("")
    lines.append(f"【二、持仓({len(holdings)}) & 重点观察标的({len(watchlist)})盘面】")
    for h in holdings:
        dir_cn = "做多" if h.get("direction") == "long" else "做空"
        lvl = "待新K线" if _holding_is_pending_bar_only(h) else _holding_alert_level(h)
        entry_s = _fmt_price(h.get("entry_price"))
        pnl_pct = _fmt_pct(h.get("unrealized_pnl_pct"))
        unr_r = (h.get("campaign_status") or {}).get("unrealized_r")
        r_str = f" / {_fmt_r(unr_r)}" if unr_r is not None else ""
        d_sig, m30_sig = _holding_signals(h)
        lines.append(
            f"- [持仓·{lvl}] {h.get('symbol')} {h.get('name')} ({dir_cn}) | 成本 {entry_s} → 现价 {_fmt_price(h.get('last_price'))} ({pnl_pct}{r_str}) | {_holding_stop_summary(h)}"
        )
        lines.append(
            f"  日线: {_short_signal(d_sig, 56)} | 30m: {_short_signal(m30_sig, 48)}"
        )
    for w in watchlist:
        bias_cn = {"long": "偏多", "short": "偏空", "neutral": "中性"}.get(str(w.get("direction_bias") or ""), "观察")
        nearest = _nearest_price_trigger(w)
        lines.append(
            f"- {w.get('symbol')} {w.get('name')} ({bias_cn}) | 现价 {_fmt_price(w.get('last_price'))} | 关键位: {nearest}"
        )
        lines.append(
            f"  日线: {_short_signal(w.get('daily_signal'), 56)} | 30m: {_short_signal(w.get('intraday_30m_signal'), 48)}"
        )

    # Active forward decisions summary (TRADE / WATCH / NO_TRADE)
    if decision_rows:
        lines.append("")
        lines.append(f"【活跃前瞻决策追踪 ({len(active_decisions)} 笔)】")
        for dr in decision_rows:
            dir_cn = "做多" if dr["direction"] == "long" else "做空"
            px_str = (
                f"{_fmt_price(dr['anchor_price'])} → {_fmt_price(dr['live_price'])} ({_fmt_pct(dr['live_return_pct'])})"
                if dr["live_price"] is not None
                else f"锚 {_fmt_price(dr['anchor_price'])} (待新K线)"
            )
            plan_str = f"入 {_fmt_price(dr['planned_entry'])} / 损 {_fmt_price(dr['planned_stop'])} / 标 {_fmt_price(dr['planned_target'])}"
            st = "⚡已触价待复盘" if dr["needs_review"] else ("⚡已触入场" if dr["hit_entry"] else "追踪中")
            lines.append(f"- [{dr['decision_type']}·{dir_cn}] {dr['symbol']} ({dr['decided_date']}) | {px_str} | {plan_str} | {st}")

    # Cross-asset new confirmed signals radar (plain text)
    if market_radar:
        lines.append("")
        lines.append("【跨资产新出日线买卖点雷达（近48h）】")
        for grp in market_radar:
            parts_str = []
            for it in grp["items"]:
                d_cn = "多" if it["direction"] == "long" else "空"
                ret_s = _fmt_pct(it.get("ret_20d_pct")) if it.get("ret_20d_pct") is not None else "—"
                parts_str.append(f"{it['symbol']}({d_cn} · {_fmt_price(it.get('close'))} · 20日{ret_s})")
            extra = f" 等共{grp['total_count']}只" if grp["total_count"] > len(grp["items"]) else ""
            lines.append(f"- {grp['label']}({grp['total_count']}): " + " | ".join(parts_str) + extra)

    # Section 3: Upcoming 14-day catalysts
    if upcoming_events:
        lines.append("")
        lines.append("【三、未来14天催化日程】")
        for ev in upcoming_events[:8]:
            mark = "🔥 " if ev["imminent"] else ""
            lines.append(f"- {mark}{ev['date']} ({ev['days_until']}天) | {ev['symbol']} | {ev['title']}")

    # Section 4: Macro anchors + L1 Compass
    lines.append("")
    lines.append("【四、宏观三锚与主线风向】")
    anchor_labels = [("US10Y_Yield", "美债10Y", "%"), ("DXY_USD_Index", "美元DXY", ""), ("VIX", "VIX恐慌", "")]
    anchor_strs = []
    for key, label, unit in anchor_labels:
        item = macro_ctx.get(key) or {}
        if item.get("last") is not None:
            v_str = f"{float(item['last']):.2f}" if unit == "%" else _fmt_price(item["last"])
            anchor_strs.append(f"{label} {v_str}{unit} ({_fmt_pct(item.get('chg_1d_pct'))})")
    if anchor_strs:
        lines.append("- 实时宏观: " + " | ".join(anchor_strs))

    compass_stale = False
    compass_age_days = 0
    if compass_res:
        compass_dt = str(compass_latest.get("created_at_utc") or "")[:10]
        stale_tag = ""
        if compass_dt:
            try:
                compass_age_days = (now.date() - datetime.strptime(compass_dt, "%Y-%m-%d").date()).days
                if compass_age_days > 3:
                    compass_stale = True
                    stale_tag = f" · 已滞后{compass_age_days}天，建议刷新"
            except ValueError:
                pass
        posture = compass_res.get("macro_offense_posture") or ""
        lines.append(f"- L1罗盘({compass_dt} · {posture}{stale_tag}): {compass_res.get('regime_title', '')}")
        if not compass_stale:
            if compass_res.get("regime_summary"):
                lines.append(f"  {compass_res['regime_summary']}")
            for d in (compass_res.get("directions") or [])[:3]:
                dir_cn = "做多" if d.get("direction") == "long" else "做空"
                drv = (d.get("primary_driver") or {}).get("summary") or ""
                lines.append(f"  • 主线#{d.get('rank', '')} [{dir_cn}] {d.get('title', '')} ({d.get('horizon', '')}) — {drv[:85]}")
            avoids = compass_res.get("avoid_sectors") or []
            if avoids:
                avoid_names = "、".join(str(a.get("sector") or "") for a in avoids[:4] if a.get("sector"))
                lines.append(f"  • 明确规避: {avoid_names}")

    # Section 5: Accountability & Evolution (only expanded when meaningful)
    show_evo = _has_actionable_evolution_delta(scorecard)
    gen = scorecard.get("current_rule_generation") or "gen-0"
    if show_evo:
        acc = scorecard.get("accountability_3d") or {}
        dims = acc.get("dimensions") or {}
        lines.append("")
        lines.append(f"【五、战绩与进化异动 ({gen} · 评级 {acc.get('overall_grade', '—')})】")
        loss_d = dims.get("loss") or {}
        idle_d = dims.get("idle_opportunity") or {}
        cap_d = dims.get("under_capture") or {}
        lines.append(
            f"- 亏钱 {_fmt_r(loss_d.get('cumulative_r'))} ({loss_d.get('status')}) | "
            f"踏空成本 {_fmt_r(idle_d.get('opportunity_cost_r'), signed=False)} ({idle_d.get('status')}) | "
            f"捕获率 {_fmt_pct(cap_d.get('avg_capture_pct'), signed=False)} ({cap_d.get('status')})"
        )
        if int(scorecard.get("open_evolution_proposals_count") or 0) > 0:
            lines.append(f"- 待审批进化提案: {scorecard['open_evolution_proposals_count']} 条")
    else:
        active_syms = "/".join(dict.fromkeys(str(d.get("symbol") or "") for d in active_decisions)) or "无"
        lines.append("")
        lines.append(
            f"[样本外账本 {gen}] 活跃追踪 {len(active_decisions)} 笔({active_syms}) · 待复盘 0 · 待批提案 0 · 漂移正常"
        )

    # Automation heartbeat (plain text + HTML)
    hb_parts: list[str] = []
    hb_warn = False
    if refresh_status.get("completed_at_utc"):
        ok_n = int(refresh_status.get("ok_count") or 0)
        tot_n = int(refresh_status.get("total_targets") or 0)
        fail_n = int(refresh_status.get("failed_count") or 0)
        ts_short = _fmt_utc_to_cst(refresh_status["completed_at_utc"])
        hb_parts.append(f"全池刷新 {ok_n}/{tot_n} ({ts_short})")
        if tot_n > 0 and fail_n > max(2, int(tot_n * 0.1)):
            hb_warn = True
        try:
            ref_dt = datetime.fromisoformat(str(refresh_status["completed_at_utc"]).replace("Z", "+00:00"))
            age_h = (now.astimezone(timezone.utc) - ref_dt).total_seconds() / 3600.0
            if age_h > 36.0:
                hb_warn = True
                hb_parts.append(f"⚠️刷新滞后 {age_h:.0f}h")
        except ValueError:
            pass
    else:
        hb_parts.append("全池刷新记录缺失")
        hb_warn = True
    if decision_rows:
        latest_dec = max((r["decided_at_utc"] for r in decision_rows if r["decided_at_utc"]), default="")
        if latest_dec:
            hb_parts.append(f"最近决策 {_fmt_utc_to_cst(latest_dec)}")
    hb_line = "自动化心跳: " + " · ".join(hb_parts)
    lines.append(hb_line)

    if collection_errors:
        lines.append(f"[数据提示] 部分源拉取异常: {'; '.join(collection_errors)}")

    plain_text = "\n".join(lines)

    # ---------- HTML ----------
    action_blocks: list[str] = []
    for h in holding_alerts:
        lvl = _holding_alert_level(h)
        bg = "#fef2f2" if lvl == "RED" else "#fffbeb"
        bd = "#ef4444" if lvl == "RED" else "#f59e0b"
        badge_bg = "#fee2e2;color:#991b1b" if lvl == "RED" else "#fef3c7;color:#92400e"
        action_blocks.append(
            f"<div style='background:{bg};border-left:4px solid {bd};padding:10px 12px;border-radius:6px;margin-bottom:8px;'>"
            f"<div style='font-weight:700;font-size:13px;'>"
            f"<span style='display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;margin-right:6px;background:{badge_bg};'>持仓 {lvl}</span>"
            f"{_esc(h.get('symbol'))} {_esc(h.get('name'))}（现价 {_esc(_fmt_price(h.get('last_price')))}）</div>"
            f"<div style='font-size:12px;color:#374151;margin-top:4px;'>{_esc(_holding_headline(h))}</div>"
            "</div>"
        )

    for fw in fired_watch:
        is_stop = str(fw.get("action") or "") in {"trim_or_exit", "exit_review", "stop"} or "止损" in str(fw.get("description") or "")
        bg = "#fef2f2" if is_stop else "#eff6ff"
        bd = "#dc2626" if is_stop else "#2563eb"
        badge_txt = "止损 / 否决" if is_stop else "触发观察"
        badge_bg = "#fee2e2;color:#991b1b" if is_stop else "#dbeafe;color:#1e40af"
        bias_cn = {"long": "偏多", "short": "偏空"}.get(str(fw.get("bias") or ""), "观察")
        action_blocks.append(
            f"<div style='background:{bg};border-left:4px solid {bd};padding:10px 12px;border-radius:6px;margin-bottom:8px;'>"
            f"<div style='font-weight:700;font-size:13px;'>"
            f"<span style='display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;margin-right:6px;background:{badge_bg};'>{badge_txt}</span>"
            f"{_esc(fw['symbol'])} {_esc(fw['name'])}（{bias_cn}）· 现价 <b>{_esc(_fmt_price(fw['price']))}</b> "
            f"<span style='color:#4b5563;font-weight:500;'>已触发 {_esc(fw['operator'])}{_esc(_fmt_price(fw['threshold']))}</span>"
            f"</div>"
            f"<div style='font-size:12px;color:#374151;margin-top:4px;line-height:1.5;'>{_esc(fw['description'])}</div>"
            "</div>"
        )

    if pending_queue:
        pq_syms = "、".join(
            f"{q.get('symbol')}({q.get('counterfactual_verdict') or '待核'})"
            for q in pending_queue[:4]
            if isinstance(q, dict)
        )
        action_blocks.append(
            "<div style='background:#f5f3ff;border-left:4px solid #7c3aed;padding:9px 12px;border-radius:6px;margin-bottom:8px;font-size:13px;'>"
            f"<span style='display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;margin-right:6px;background:#ede9fe;color:#6d28d9;font-weight:700;'>待复盘</span>"
            f"{len(pending_queue)} 笔前瞻决策已到期/触发（{_esc(pq_syms)}），需完成复盘。"
            "</div>"
        )

    if drift.get("active"):
        action_blocks.append(
            "<div style='background:#fef2f2;border-left:4px solid #b91c1c;padding:9px 12px;border-radius:6px;margin-bottom:8px;font-size:13px;'>"
            f"<b>⚠️ 市场漂移预警（{_esc(str(drift.get('severity', '')).upper())}）：</b>{_esc(drift.get('summary', ''))}"
            "</div>"
        )

    if not action_blocks:
        action_blocks.append(
            "<div style='background:#f0fdf4;border-left:4px solid #16a34a;padding:10px 12px;border-radius:6px;font-size:13px;color:#166534;'>"
            "今日无触发警报或 3 天内重大催化，维持现有观察计划，耐心等待结构确认。"
            "</div>"
        )

    # Watchlist + Holdings table rows
    tape_rows = ""
    for h in holdings:
        dir_cn = "做多" if h.get("direction") == "long" else "做空"
        dir_color = "#15803d" if h.get("direction") == "long" else "#b91c1c"
        lvl = _holding_alert_level(h)
        pending_bar = _holding_is_pending_bar_only(h)
        badge_txt = "持仓·待新K线" if pending_bar else f"持仓·{lvl}"
        badge_style = (
            "background:#fee2e2;color:#991b1b;"
            if lvl == "RED"
            else ("background:#e0f2fe;color:#0369a1;" if pending_bar else ("background:#fef3c7;color:#92400e;" if lvl == "YELLOW" else "background:#dcfce7;color:#166534;"))
        )
        pnl_pct = _fmt_pct(h.get("unrealized_pnl_pct"))
        unr_r = (h.get("campaign_status") or {}).get("unrealized_r")
        pnl_sub = f"成本 {_fmt_price(h.get('entry_price'))} · {pnl_pct}" + (f" / {_fmt_r(unr_r)}" if unr_r is not None else "")
        d_sig, m30_sig = _holding_signals(h)
        tape_rows += (
            "<tr style='background:#f8fafc;'>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;vertical-align:top;word-break:break-word;'>"
            f"<div style='font-weight:700;'>{_esc(h.get('symbol'))} <span style='display:inline-block;padding:1px 5px;border-radius:4px;font-size:10px;{badge_style}'>{badge_txt}</span></div>"
            f"<div style='font-size:11px;color:#6b7280;margin-top:2px;'>{_esc(h.get('name'))}</div>"
            "</td>"
            f"<td style='padding:8px 4px;border-bottom:1px solid #e5e7eb;text-align:center;vertical-align:top;font-weight:600;color:{dir_color};white-space:nowrap;'>{dir_cn}</td>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;text-align:right;vertical-align:top;font-family:monospace;'>"
            f"<div style='font-weight:700;'>{_esc(_fmt_price(h.get('last_price')))}</div>"
            f"<div style='font-size:10px;color:#6b7280;margin-top:2px;'>{_esc(pnl_sub)}</div>"
            "</td>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;vertical-align:top;font-family:monospace;font-size:11px;color:#1f2937;'>{_esc(_holding_stop_summary(h))}</td>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;vertical-align:top;font-size:12px;color:#374151;line-height:1.45;word-break:break-word;'>"
            f"<div><b>日线：</b>{_esc(_short_signal(d_sig, 46))}</div>"
            f"<div style='color:#6b7280;margin-top:2px;'><b>30m：</b>{_esc(_short_signal(m30_sig, 46))}</div>"
            "</td>"
            "</tr>"
        )
    for w in watchlist:
        bias_cn = {"long": "偏多", "short": "偏空", "neutral": "中性"}.get(str(w.get("direction_bias") or ""), "观察")
        bias_color = "#15803d" if w.get("direction_bias") == "long" else ("#b91c1c" if w.get("direction_bias") == "short" else "#4b5563")
        nearest = _nearest_price_trigger(w)
        has_fired = bool(w.get("fired_triggers"))
        nearest_style = "color:#b91c1c;font-weight:700;" if has_fired else "color:#1f2937;"
        tape_rows += (
            "<tr>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;vertical-align:top;word-break:break-word;'>"
            f"<div style='font-weight:700;'>{_esc(w.get('symbol'))}</div>"
            f"<div style='font-size:11px;color:#6b7280;margin-top:2px;'>{_esc(w.get('name'))}</div>"
            "</td>"
            f"<td style='padding:8px 4px;border-bottom:1px solid #e5e7eb;text-align:center;vertical-align:top;font-weight:600;color:{bias_color};white-space:nowrap;'>{bias_cn}</td>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;text-align:right;vertical-align:top;font-family:monospace;font-weight:600;white-space:nowrap;'>{_esc(_fmt_price(w.get('last_price')))}</td>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;vertical-align:top;font-family:monospace;font-size:11px;{nearest_style}'>{_esc(nearest)}</td>"
            f"<td style='padding:8px 6px;border-bottom:1px solid #e5e7eb;vertical-align:top;font-size:12px;color:#374151;line-height:1.45;word-break:break-word;'>"
            f"<div><b>日线：</b>{_esc(_short_signal(w.get('daily_signal'), 46))}</div>"
            f"<div style='color:#6b7280;margin-top:2px;'><b>30m：</b>{_esc(_short_signal(w.get('intraday_30m_signal'), 46))}</div>"
            "</td>"
            "</tr>"
        )
    if not tape_rows:
        tape_rows = "<tr><td colspan='5' style='padding:10px;color:#6b7280;'>暂无观察标的档案。</td></tr>"

    # Active forward decisions HTML table
    decisions_html = ""
    if decision_rows:
        dec_trs = ""
        for dr in decision_rows:
            dir_cn = "做多" if dr["direction"] == "long" else "做空"
            dt = dr["decision_type"]
            type_style = (
                "background:#dbeafe;color:#1e40af;"
                if dt == "TRADE"
                else ("background:#f3f4f6;color:#374151;" if dt == "NO_TRADE" else "background:#fef3c7;color:#92400e;")
            )
            if dr["live_price"] is not None:
                if dr["anchor_price"] is not None:
                    px_cell = (
                        f"{_esc(_fmt_price(dr['anchor_price']))} → <b>{_esc(_fmt_price(dr['live_price']))}</b> "
                        f"<span style='color:#4b5563;'>({_esc(_fmt_pct(dr['live_return_pct']))})</span>"
                    )
                else:
                    px_cell = (
                        f"现 <b>{_esc(_fmt_price(dr['live_price']))}</b> "
                        f"<span style='color:#4b5563;'>({_esc(_fmt_pct(dr['live_return_pct']))})</span>"
                    )
            else:
                px_cell = f"锚 {_esc(_fmt_price(dr['anchor_price']))} <span style='color:#6b7280;'>(待新K线)</span>"
            plan_cell = f"{_esc(_fmt_price(dr['planned_entry']))}/{_esc(_fmt_price(dr['planned_stop']))}/{_esc(_fmt_price(dr['planned_target']))}"
            if dr["needs_review"]:
                st_html = "<span style='display:inline-block;padding:1px 5px;border-radius:4px;font-size:10px;background:#ede9fe;color:#6d28d9;font-weight:700;'>触价待复盘</span>"
            elif dr["hit_entry"]:
                st_html = "<span style='display:inline-block;padding:1px 5px;border-radius:4px;font-size:10px;background:#dbeafe;color:#1e40af;font-weight:700;'>已触入场</span>"
            else:
                st_html = "<span style='color:#6b7280;'>追踪中</span>"
            dec_trs += (
                "<tr>"
                f"<td style='padding:6px 5px;border-bottom:1px solid #e5e7eb;white-space:nowrap;'><b>{_esc(dr['symbol'])}</b> <span style='font-size:10px;color:#6b7280;'>{_esc(dr['decided_date'][5:])}</span></td>"
                f"<td style='padding:6px 4px;border-bottom:1px solid #e5e7eb;white-space:nowrap;'><span style='display:inline-block;padding:1px 5px;border-radius:4px;font-size:10px;font-weight:600;{type_style}'>{_esc(dt)}·{dir_cn}</span></td>"
                f"<td style='padding:6px 5px;border-bottom:1px solid #e5e7eb;font-family:monospace;font-size:11px;white-space:nowrap;'>{px_cell}</td>"
                f"<td style='padding:6px 5px;border-bottom:1px solid #e5e7eb;font-family:monospace;font-size:11px;color:#4b5563;white-space:nowrap;'>{plan_cell}</td>"
                f"<td style='padding:6px 5px;border-bottom:1px solid #e5e7eb;font-size:11px;white-space:nowrap;text-align:right;'>{st_html}</td>"
                "</tr>"
            )
        decisions_html = (
            f"<div style='font-size:14px;font-weight:700;margin:18px 0 8px;'>活跃前瞻决策追踪（{len(active_decisions)} 笔）</div>"
            "<table style='width:100%;border-collapse:collapse;font-size:12px;'>"
            "<thead><tr style='background:#f9fafb;text-align:left;color:#6b7280;font-size:11px;'>"
            "<th style='padding:5px 5px;border-bottom:1px solid #e5e7eb;'>标的 / 日期</th>"
            "<th style='padding:5px 4px;border-bottom:1px solid #e5e7eb;'>类型</th>"
            "<th style='padding:5px 5px;border-bottom:1px solid #e5e7eb;'>锚定 → 实时</th>"
            "<th style='padding:5px 5px;border-bottom:1px solid #e5e7eb;'>入场/止损/目标</th>"
            "<th style='padding:5px 5px;border-bottom:1px solid #e5e7eb;text-align:right;'>状态</th>"
            "</tr></thead>"
            f"<tbody>{dec_trs}</tbody></table>"
        )

    # Cross-asset new confirmed signals radar HTML
    radar_html = ""
    if market_radar:
        radar_rows = ""
        for grp in market_radar:
            pills = ""
            for it in grp["items"]:
                is_long = it["direction"] == "long"
                d_txt = "多" if is_long else "空"
                pill_bg = "#dcfce7;color:#166534" if is_long else "#fee2e2;color:#991b1b"
                ret_s = _fmt_pct(it.get("ret_20d_pct")) if it.get("ret_20d_pct") is not None else "—"
                pills += (
                    f"<span style='display:inline-block;margin:2px 6px 2px 0;padding:2px 7px;border-radius:4px;font-size:11px;background:{pill_bg};'>"
                    f"<b>{_esc(it['symbol'])}</b> {d_txt} · {_esc(_fmt_price(it.get('close')))} ({_esc(ret_s)})</span>"
                )
            extra = f"<span style='font-size:11px;color:#6b7280;'>等共 {grp['total_count']} 只</span>" if grp["total_count"] > len(grp["items"]) else ""
            radar_rows += (
                "<tr>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;font-weight:700;white-space:nowrap;width:18%;'>{_esc(grp['label'])} ({grp['total_count']})</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;'>{pills}{extra}</td>"
                "</tr>"
            )
        radar_html = (
            "<div style='font-size:14px;font-weight:700;margin:18px 0 8px;'>跨资产新出日线买卖点雷达（近 48h）</div>"
            "<table style='width:100%;border-collapse:collapse;font-size:12px;'>"
            f"<tbody>{radar_rows}</tbody></table>"
        )

    # Catalyst calendar rows
    catalyst_html = ""
    if upcoming_events:
        cat_rows = ""
        for ev in upcoming_events[:8]:
            row_bg = "background:#fffbeb;" if ev["imminent"] else ""
            day_badge = f"<b style='color:#b45309;'>{ev['days_until']}天后</b>" if ev["imminent"] else f"{ev['days_until']}天"
            cat_rows += (
                f"<tr style='{row_bg}'>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;font-family:monospace;white-space:nowrap;'>{_esc(ev['date'])} ({day_badge})</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;font-weight:600;white-space:nowrap;'>{_esc(ev['symbol'])}</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;color:#374151;'>{_esc(ev['title'])}</td>"
                "</tr>"
            )
        catalyst_html = (
            "<div style='font-size:14px;font-weight:700;margin:18px 0 8px;'>三、未来 14 天催化日程</div>"
            "<table style='width:100%;border-collapse:collapse;font-size:12px;'>"
            f"<tbody>{cat_rows}</tbody></table>"
        )

    # Macro cards
    macro_cards = ""
    for key, label, unit in [("US10Y_Yield", "美债 10Y 收益率", "%"), ("DXY_USD_Index", "美元指数 DXY", ""), ("VIX", "VIX 波动率", "")]:
        item = macro_ctx.get(key) or {}
        if item.get("last") is not None:
            val_s = f"{float(item['last']):.2f}{unit}" if unit == "%" else f"{_fmt_price(item.get('last'))}{unit}"
        else:
            val_s = "—"
        chg = item.get("chg_1d_pct")
        chg_color = "#dc2626" if (isinstance(chg, (int, float)) and chg > 0) else "#16a34a"
        macro_cards += (
            "<td style='width:33%;padding:8px 10px;border:1px solid #e5e7eb;border-radius:6px;background:#f9fafb;'>"
            f"<div style='font-size:11px;color:#6b7280;'>{label}</div>"
            f"<div style='font-size:16px;font-weight:700;font-family:monospace;margin-top:2px;'>{_esc(val_s)} "
            f"<span style='font-size:12px;color:{chg_color};font-weight:600;'>{_esc(_fmt_pct(chg))}</span></div>"
            "</td>"
        )

    # Compass section (collapse to 1-line summary when stale > 3 days)
    compass_html = ""
    if compass_res:
        compass_dt = str(compass_latest.get("created_at_utc") or "")[:10]
        if compass_stale:
            compass_html = (
                "<div style='margin-top:10px;padding:8px 12px;border:1px solid #fde68a;border-radius:8px;background:#fffbeb;font-size:12px;color:#92400e;'>"
                f"<b>L1 宏观主线（已滞后 {compass_age_days} 天，已折叠）：</b>{_esc(compass_res.get('regime_title'))} "
                f"（更新 {_esc(compass_dt)} · 姿态 {_esc(compass_res.get('macro_offense_posture'))}，建议刷新罗盘）"
                "</div>"
            )
        else:
            dir_items = ""
            for d in (compass_res.get("directions") or [])[:3]:
                is_long = d.get("direction") == "long"
                tag_style = "background:#dcfce7;color:#166534;" if is_long else "background:#fee2e2;color:#991b1b;"
                tag_txt = "做多" if is_long else "做空"
                drv = (d.get("primary_driver") or {}).get("summary") or ""
                dir_items += (
                    "<div style='padding:7px 0;border-bottom:1px dashed #e5e7eb;font-size:12px;line-height:1.5;'>"
                    f"<span style='display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600;margin-right:6px;{tag_style}'>{tag_txt}</span>"
                    f"<b>{_esc(d.get('title'))}</b> <span style='color:#6b7280;'>（{_esc(d.get('horizon'))}）</span>"
                    f"<div style='color:#4b5563;margin-top:2px;'>{_esc(drv[:110])}</div>"
                    "</div>"
                )
            avoids = compass_res.get("avoid_sectors") or []
            avoid_txt = "、".join(str(a.get("sector") or "") for a in avoids[:4] if a.get("sector"))
            compass_html = (
                "<div style='margin-top:10px;padding:10px 12px;border:1px solid #e5e7eb;border-radius:8px;background:#ffffff;'>"
                f"<div style='font-size:13px;font-weight:700;'>L1 宏观主线：{_esc(compass_res.get('regime_title'))} "
                f"<span style='font-size:11px;font-weight:500;color:#6b7280;'>（更新 {_esc(compass_dt)} · 姿态 {_esc(compass_res.get('macro_offense_posture'))}）</span></div>"
                f"<div style='font-size:12px;color:#4b5563;margin:5px 0 6px;line-height:1.5;'>{_esc(compass_res.get('regime_summary'))}</div>"
                f"{dir_items}"
                + (
                    f"<div style='font-size:12px;color:#991b1b;margin-top:6px;'><b>明确规避：</b>{_esc(avoid_txt)}</div>"
                    if avoid_txt
                    else ""
                )
                + "</div>"
            )

    # Evolution footer (expanded only if actionable)
    if show_evo:
        acc = scorecard.get("accountability_3d") or {}
        dims = acc.get("dimensions") or {}
        loss_d = dims.get("loss") or {}
        idle_d = dims.get("idle_opportunity") or {}
        cap_d = dims.get("under_capture") or {}
        evo_html = (
            f"<div style='margin-top:16px;padding:10px 12px;background:#f3f4f6;border-radius:8px;font-size:12px;color:#1f2937;'>"
            f"<div style='font-weight:700;margin-bottom:4px;'>五、战绩与进化异动（{_esc(gen)} · 评级 {_esc(acc.get('overall_grade', '—'))}）</div>"
            f"<div>亏钱 {_esc(_fmt_r(loss_d.get('cumulative_r')))} · 踏空成本 {_esc(_fmt_r(idle_d.get('opportunity_cost_r'), signed=False))} · 捕获率 {_esc(_fmt_pct(cap_d.get('avg_capture_pct'), signed=False))} · 待复盘 {len(pending_queue)} · 待批提案 {int(scorecard.get('open_evolution_proposals_count') or 0)}</div>"
            "</div>"
        )
    else:
        active_syms = "/".join(dict.fromkeys(str(d.get("symbol") or "") for d in active_decisions)) or "无"
        evo_html = (
            "<div style='margin-top:16px;padding-top:10px;border-top:1px solid #e5e7eb;font-size:11px;color:#6b7280;'>"
            f"样本外账本（{_esc(gen)}）：活跃追踪 {len(active_decisions)} 笔（{_esc(active_syms)}）· 待复盘 0 · 待批进化提案 0 · 市场漂移正常"
            "</div>"
        )

    portfolio_html = ""
    if portfolio_summary.get("equity") is not None:
        eq = float(portfolio_summary["equity"])
        dd = float(portfolio_summary.get("drawdown_pct") or 0.0)
        open_risk = float(portfolio_summary.get("total_open_risk_pct") or 0.0)
        open_cnt = int(portfolio_summary.get("open_positions_count") or 0)
        closed_cnt = int(portfolio_summary.get("closed_positions_count") or 0)
        ccy = str(portfolio_summary.get("base_currency") or "USD")
        portfolio_html = (
            "<div style='background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px 12px;margin-bottom:14px;font-size:12px;color:#1e293b;'>"
            f"<b>模拟盘净值：</b>{_esc(ccy)} <b>{eq:,.2f}</b> · 回撤 {dd:.2f}% · 在途风险 {open_risk:.2f}% · 持仓 {open_cnt} 笔 / 已平 {closed_cnt} 笔"
            "</div>"
        )

    hb_color = "#b45309" if hb_warn else "#6b7280"
    hb_html = (
        f"<div style='margin-top:8px;font-size:11px;color:{hb_color};'>{_esc(hb_line)}</div>"
    )

    exec_summary_html = (
        "<div style='background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;padding:10px 12px;margin-bottom:10px;font-size:12px;color:#1e3a8a;line-height:1.55;'>"
        f"<b>今日 30 秒结论：</b>{_esc('；'.join(summary_items))}"
        "</div>"
    )

    html_body = f"""<!doctype html>
<html lang="zh-CN">
<body style="margin:0;padding:16px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#111827;">
  <div style="max-width:720px;margin:0 auto;background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:20px;">
    <div style="border-bottom:1px solid #e5e7eb;padding-bottom:10px;margin-bottom:14px;">
      <div style="font-size:18px;font-weight:700;">T3 中低频投研早报</div>
      <div style="font-size:12px;color:#6b7280;margin-top:3px;">{_esc(date_str)} {_esc(now.strftime('%H:%M'))} CST · 持仓 {len(holdings)} · 观察池 {len(watchlist)} · 已触发信号 {len(fired_watch)}</div>
    </div>
    {exec_summary_html}
    {portfolio_html}

    <div style="font-size:14px;font-weight:700;margin:0 0 8px;">一、今日优先关注 / 行动清单</div>
    {''.join(action_blocks)}

    <div style="font-size:14px;font-weight:700;margin:18px 0 8px;">二、持仓与重点观察标的盘面</div>
    <table style="width:100%;border-collapse:collapse;table-layout:fixed;font-size:13px;">
      <thead>
        <tr style="background:#f9fafb;text-align:left;color:#6b7280;font-size:11px;">
          <th style="width:20%;padding:6px 6px;border-bottom:1px solid #e5e7eb;">标的</th>
          <th style="width:8%;padding:6px 4px;border-bottom:1px solid #e5e7eb;text-align:center;">方向</th>
          <th style="width:17%;padding:6px 6px;border-bottom:1px solid #e5e7eb;text-align:right;">现价</th>
          <th style="width:17%;padding:6px 6px;border-bottom:1px solid #e5e7eb;">最近关键位</th>
          <th style="width:38%;padding:6px 6px;border-bottom:1px solid #e5e7eb;">日线 / 30m 结构</th>
        </tr>
      </thead>
      <tbody>{tape_rows}</tbody>
    </table>

    {decisions_html}

    {radar_html}

    {catalyst_html}

    <div style="font-size:14px;font-weight:700;margin:18px 0 8px;">四、宏观三锚与主线风向</div>
    <table style="width:100%;border-collapse:separate;border-spacing:6px 0;margin:0 -6px;">
      <tr>{macro_cards}</tr>
    </table>
    {compass_html}

    {evo_html}
    {hb_html}
  </div>
</body>
</html>"""

    return subject, plain_text, html_body


def send_email(subject: str, plain_text: str, html_body: str) -> dict[str, Any]:
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
    port = int(os.environ.get("SMTP_PORT", "465").strip())
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    mail_to = os.environ.get("MAIL_TO", user).strip()

    if not user or not password or not mail_to:
        raise RuntimeError("Missing SMTP_USER / SMTP_PASS / MAIL_TO configuration")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"T3 Trading Desk <{user}>"
    msg["To"] = mail_to
    msg.set_content(plain_text)
    msg.add_alternative(html_body, subtype="html")

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as srv:
        srv.login(user, password)
        srv.send_message(msg)

    return {"sent": True, "to": mail_to, "subject": subject}


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect daily trading intelligence and email briefing.")
    parser.add_argument("--skip-verify", action="store_true", help="Skip decision_loop.verify_decisions.")
    parser.add_argument("--dry-run", action="store_true", help="Print briefing without sending email.")
    parser.add_argument("--html-out", default=None, help="Optional path to save rendered HTML briefing.")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Path to SMTP env file.")
    parser.add_argument("--db-path", default=None, help="Optional evolution.db path override.")
    args = parser.parse_args()

    _load_env_file(pathlib.Path(args.env_file))

    intel = collect_daily_intelligence(skip_verify=args.skip_verify, db_path=args.db_path)
    subject, plain_text, html_body = build_digest_content(intel=intel)

    if args.html_out:
        pathlib.Path(args.html_out).write_text(html_body, encoding="utf-8")

    if args.dry_run:
        print(f"SUBJECT: {subject}\n")
        print(plain_text)
        return 0

    result = send_email(subject, plain_text, html_body)
    print(
        json.dumps(
            {
                "ok": True,
                "verify_checked": (intel.get("verify_result") or {}).get("checked_count"),
                "collection_errors": intel.get("collection_errors") or [],
                "email": result,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
