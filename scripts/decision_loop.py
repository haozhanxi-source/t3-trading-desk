#!/usr/bin/env python3
"""Forward-looking Decision → Counterfactual Verification → Review → Memory Feedback Loop.

Treats TRADE, NO_TRADE, and WATCH decisions as first-class citizens from 2026-12-02 onward:
  1. `brief`     — Mandatory pre-decision recall of episodic memory + historical stats.
  2. `record`    — Freeze an immutable decision snapshot (auto-runs `brief` if omitted).
  3. `verify`    — Track real price paths (7d/30d/90d/180d + live) & triggers, classify
                   counterfactual outcomes, and populate the pending-review queue.
  4. `review`    — Record 2D attribution (thesis right/wrong × timing/execution right/wrong)
                   and automatically distill high-signal cases into `episodic_memory`.
  5. `scorecard` — Aggregate OOS metrics, 2D attribution matrix, recall impact, and pending queue.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import episodic_memory as emo
import evolution_engine as evo_engine
import evolution_proposals as evo_prop
import evolution_store as evo_store
import portfolio_manager as pm
import research_archive as ra

OOS_START_DATE = "2026-12-02"
DEFAULT_HORIZONS: tuple[tuple[str, int], ...] = (
    ("7d", 7),
    ("30d", 30),
    ("90d", 90),
    ("180d", 180),
)

VALID_DECISION_TYPES: tuple[str, ...] = ("TRADE", "NO_TRADE", "WATCH")
VALID_DIRECTIONS: tuple[str, ...] = ("long", "short", "neutral")
VALID_CONFIDENCES: tuple[str, ...] = ("low", "medium", "high")
VALID_THESIS_VERDICTS: tuple[str, ...] = ("right", "wrong", "partial", "unclear")
VALID_TIMING_VERDICTS: tuple[str, ...] = (
    "right",
    "too_early",
    "too_late",
    "shaken_out",
    "over_conservative",
    "disciplined_pass",
)

SUGGESTED_REASON_TAGS: tuple[str, ...] = (
    "thesis_aligned_entry",
    "l2_no_30m_trigger",
    "l2_daily_structure_unconfirmed",
    "l3_thesis_weak",
    "l3_thesis_falsified",
    "rr_below_2_5",
    "crowded_or_extended",
    "sector_leader_slot_full",
    "macro_headwind",
    "waiting_trigger",
    "event_risk_window",
    "other",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")  # noqa: UP017


def _parse_iso_date(raw: str | None) -> date:
    text = str(raw or "").strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    return datetime.now(timezone.utc).date()  # noqa: UP017


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _infer_market_and_asset_class(
    symbol: str,
    market: str | None = None,
    asset_class: str | None = None,
) -> tuple[str, str]:
    """Infer canonical (market, asset_class) for a symbol without network calls."""
    sym = str(symbol or "").strip().upper()
    norm_market = str(market or "").strip().upper()
    norm_ac = str(asset_class or "").strip().lower()

    if not norm_market:
        if sym.endswith("=F"):
            norm_market = "OVERSEAS_FUTURES"
        elif sym.endswith("=X") or sym in {"DXY", "DX-Y.NYB"}:
            norm_market = "FX"
        elif sym in {"BTC", "ETH", "SOL", "BTC-USD", "ETH-USD", "SOL-USD"}:
            norm_market = "CRYPTO"
        elif sym.endswith((".SS", ".SZ")) or (len(sym) == 6 and sym.isdigit()):
            norm_market = "A_SHARE"
        elif len(sym) in (2, 3) and sym.endswith("0") and sym[:-1].isalpha():
            norm_market = "CN_FUTURES"
        else:
            norm_market = "US_STOCK"

    if not norm_ac:
        market_to_ac = {
            "OVERSEAS_FUTURES": "commodity",
            "CN_FUTURES": "commodity",
            "COMMODITY": "commodity",
            "FX": "fx",
            "CRYPTO": "crypto",
            "A_SHARE": "a_share",
            "US_STOCK": "us_equity",
            "US_EQUITY": "us_equity",
        }
        norm_ac = market_to_ac.get(norm_market, "multi_asset")

    return norm_market, norm_ac


def _load_archive_context(
    symbol: str,
    market: str,
    research_root: str | None = None,
) -> tuple[dict[str, Any] | None, int | None]:
    """Best-effort load of existing research archive summary for snapshot freezing."""
    try:
        loaded = ra.load_archive(symbol, research_root=research_root, market_override=market)
    except Exception:  # noqa: BLE001
        return None, None
    if not isinstance(loaded, dict):
        return None, None
    state = loaded.get("state")
    if not isinstance(state, dict):
        return None, None
    rev = state.get("revision")
    triggers_raw = state.get("triggers")
    triggers: list[Any] = triggers_raw if isinstance(triggers_raw, list) else []
    summary = {
        "status": state.get("status"),
        "direction_bias": state.get("direction_bias"),
        "confidence": state.get("confidence"),
        "thesis_summary": state.get("thesis_summary"),
        "layer1_drivers": state.get("layer1_drivers"),
        "chanlun_anchors": state.get("chanlun_anchors"),
        "triggers_count": len(triggers),
        "armed_triggers": [
            {
                "id": t.get("id"),
                "metric": t.get("metric"),
                "description": t.get("description") or t.get("condition"),
                "severity": t.get("severity"),
            }
            for t in triggers[:8]
            if isinstance(t, dict)
        ],
    }
    return summary, int(rev) if rev is not None else None


def _fetch_live_chanlun_snapshot(symbol: str) -> dict[str, Any]:
    """Best-effort live dual-timeframe snapshot (daily + 30m) for decision freezing."""
    try:
        import chanlun as cl
        import market_snapshot as ms

        daily_snap = ms.get_snapshot(symbol)
        if not isinstance(daily_snap, dict):
            return {}
        tech_d_raw = daily_snap.get("technicals")
        tech_d: dict[str, Any] = tech_d_raw if isinstance(tech_d_raw, dict) else {}
        ch_d_raw = daily_snap.get("chanlun")
        ch_d: dict[str, Any] = ch_d_raw if isinstance(ch_d_raw, dict) else {}
        sig_d_raw = ch_d.get("signal_summary")
        sig_d: dict[str, Any] = sig_d_raw if isinstance(sig_d_raw, dict) else {}
        daily_body_raw = ch_d.get("daily")
        daily_body: dict[str, Any] = daily_body_raw if isinstance(daily_body_raw, dict) else {}

        m30_sig_summary = ""
        m30_zhongshu = None
        m30_close = None
        alignment_verdict = None
        alignment_summary = None
        try:
            m30_snap = ms.get_intraday_snapshot(symbol, interval="30m")
            if isinstance(m30_snap, dict):
                tech_m_raw = m30_snap.get("technicals")
                tech_m: dict[str, Any] = tech_m_raw if isinstance(tech_m_raw, dict) else {}
                ch_m_raw = m30_snap.get("chanlun")
                ch_m: dict[str, Any] = ch_m_raw if isinstance(ch_m_raw, dict) else {}
                sig_m_raw = ch_m.get("signal_summary")
                sig_m: dict[str, Any] = sig_m_raw if isinstance(sig_m_raw, dict) else {}
                m30_body = ch_m.get("intraday") or ch_m.get("m30") or {}
                m30_close = _safe_float(tech_m.get("last_close"))
                m30_sig_summary = str(sig_m.get("summary") or "")
                if isinstance(m30_body, dict):
                    m30_zhongshu = m30_body.get("latest_zhongshu")
                if daily_body and isinstance(m30_body, dict) and m30_body:
                    align = cl.assess_dual_timeframe_alignment(daily_body, m30_body)
                    if isinstance(align, dict):
                        alignment_verdict = align.get("alignment") or align.get("verdict")
                        alignment_summary = align.get("summary") or align.get("action_guidance")
        except Exception:  # noqa: BLE001
            m30_sig_summary = ""

        latest_price = m30_close if m30_close is not None else _safe_float(tech_d.get("last_close"))
        return {
            "latest_price": latest_price,
            "as_of_bar": tech_d.get("as_of_bar"),
            "daily_structure": daily_body.get("structure_type") or daily_body.get("structure_label"),
            "daily_signal": sig_d.get("summary"),
            "daily_signal_tier": sig_d.get("tier"),
            "daily_zhongshu": daily_body.get("latest_zhongshu"),
            "trigger_30m": m30_sig_summary,
            "m30_zhongshu": m30_zhongshu,
            "alignment_verdict": alignment_verdict,
            "alignment_summary": alignment_summary,
        }
    except Exception as exc:  # noqa: BLE001
        return {"live_fetch_error": str(exc)}


# ---------------------------------------------------------------------------
# 1. Pre-Decision Recall Brief
# ---------------------------------------------------------------------------

def build_pre_decision_brief(
    symbol: str,
    *,
    market: str | None = None,
    asset_class: str | None = None,
    sector_theme: str = "",
    direction: str = "neutral",
    structure_pattern: str = "",
    top_k: int = 5,
    record_recall: bool = True,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Retrieve relevant episodic memory + historical decision stats before committing a decision."""
    sym = str(symbol or "").strip().upper()
    norm_market, norm_ac = _infer_market_and_asset_class(sym, market=market, asset_class=asset_class)
    norm_dir = str(direction or "neutral").strip().lower()
    if norm_dir not in VALID_DIRECTIONS:
        norm_dir = "neutral"

    episodes = emo.retrieve_episodes_for_l4(
        asset_class=norm_ac,
        sector_theme=sector_theme,
        direction=norm_dir,
        structure_pattern=structure_pattern,
        symbol=sym,
        top_k=top_k,
        db_path=db_path,
        record_recall=record_recall,
        use_seed_fallback=True,
    )
    recalled_ids = [str(ep["episode_id"]) for ep in episodes if ep.get("episode_id")]

    store = evo_store.get_evolution_store(db_path=db_path)
    all_decisions = store.list_decisions(include_checkpoints=True, limit=500)

    def _matches_scope(d: dict[str, Any]) -> bool:
        if sym and str(d.get("symbol") or "").upper() == sym:
            return True
        if sector_theme and str(d.get("sector_theme") or "").strip().lower() == sector_theme.strip().lower():
            return True
        return str(d.get("asset_class") or "").lower() == norm_ac

    scoped = [d for d in all_decisions if _matches_scope(d)]
    symbol_exact = [d for d in scoped if str(d.get("symbol") or "").upper() == sym]

    trades = [d for d in scoped if d.get("decision_type") == "TRADE"]
    no_trades = [d for d in scoped if d.get("decision_type") == "NO_TRADE"]
    watches = [d for d in scoped if d.get("decision_type") == "WATCH"]

    trade_wins = sum(1 for d in trades if d.get("counterfactual_verdict") == "trade_win")
    trade_losses = sum(1 for d in trades if d.get("counterfactual_verdict") == "trade_loss")
    trade_resolved = trade_wins + trade_losses
    trade_win_rate = round(100.0 * trade_wins / trade_resolved, 1) if trade_resolved > 0 else None

    restraint_ok = sum(1 for d in no_trades if d.get("counterfactual_verdict") == "correct_restraint")
    missed_big = sum(1 for d in no_trades if d.get("counterfactual_verdict") == "missed_big_move")
    no_trade_resolved = restraint_ok + missed_big
    restraint_rate = round(100.0 * restraint_ok / no_trade_resolved, 1) if no_trade_resolved > 0 else None

    triggered_missed = sum(1 for d in watches if d.get("counterfactual_verdict") == "triggered_not_taken")

    failure_counts: dict[str, int] = {}
    for d in scoped:
        tv = d.get("thesis_verdict")
        ev = d.get("timing_execution_verdict")
        if tv == "wrong":
            failure_counts["thesis_wrong"] = failure_counts.get("thesis_wrong", 0) + 1
        if ev and ev not in {"right", "disciplined_pass"}:
            key = f"timing_{ev}"
            failure_counts[key] = failure_counts.get(key, 0) + 1

    warnings: list[str] = []
    if missed_big >= 2 and (restraint_rate is None or restraint_rate < 60.0):
        warnings.append(
            f"同类标的/板块历史 NO_TRADE 出现 {missed_big} 次错失大行情（克制准确率 {restraint_rate}%），警惕过度保守。"
        )
    if failure_counts.get("thesis_wrong", 0) >= 2:
        warnings.append(
            f"同类标的/板块历史已出现 {failure_counts['thesis_wrong']} 次逻辑证伪，需二次核验 L1/L2 证据与反方证伪线。"
        )
    if failure_counts.get("timing_too_early", 0) >= 2:
        warnings.append(
            f"同类标的/板块曾 {failure_counts['timing_too_early']} 次过早入场，请严格等待 30min 结构确认。"
        )
    if triggered_missed >= 1:
        warnings.append(
            f"存在 {triggered_missed} 次 WATCH 触发后未按计划执行的记录，请明确触发后的执行纪律。"
        )
    painful_eps = [ep for ep in episodes if ep.get("case_type") == "painful_postmortem"]
    if painful_eps:
        warnings.append(
            f"命中 {len(painful_eps)} 条高危错题经验，落决策前请逐条核对是否踩中历史坑位。"
        )

    historical_stats = {
        "scope_total_decisions": len(scoped),
        "symbol_exact_count": len(symbol_exact),
        "trade_count": len(trades),
        "trade_resolved_count": trade_resolved,
        "trade_win_rate_pct": trade_win_rate,
        "no_trade_count": len(no_trades),
        "correct_restraint_count": restraint_ok,
        "missed_big_move_count": missed_big,
        "restraint_accuracy_pct": restraint_rate,
        "watch_count": len(watches),
        "watch_triggered_not_taken_count": triggered_missed,
        "failure_modes": failure_counts,
    }

    recent_decisions = [
        {
            "decision_id": d["decision_id"],
            "decided_at_utc": d["decided_at_utc"],
            "symbol": d["symbol"],
            "decision_type": d["decision_type"],
            "direction": d["direction"],
            "reason_tag": d["reason_tag"],
            "counterfactual_verdict": d["counterfactual_verdict"],
            "thesis_verdict": d["thesis_verdict"],
            "timing_execution_verdict": d["timing_execution_verdict"],
        }
        for d in scoped[:5]
    ]

    gen_info = get_current_rule_generation(store)
    evolution_challenges = _build_evolution_challenges(store, oos_only=True)

    return {
        "generated_at_utc": utc_now_iso(),
        "current_rule_generation": gen_info["generation"],
        "target": {
            "symbol": sym,
            "market": norm_market,
            "asset_class": norm_ac,
            "sector_theme": sector_theme,
            "direction": norm_dir,
        },
        "recalled_episode_ids": recalled_ids,
        "episodes": episodes,
        "historical_stats": historical_stats,
        "recent_decisions": recent_decisions,
        "warnings": warnings,
        "evolution_challenges": evolution_challenges,
    }


# ---------------------------------------------------------------------------
# 2. Record Immutable Forward Decision
# ---------------------------------------------------------------------------

def record_decision(
    symbol: str,
    decision_type: str,
    *,
    direction: str = "neutral",
    market: str | None = None,
    asset_class: str | None = None,
    sector_theme: str = "",
    confidence: str = "medium",
    reason_tag: str = "",
    reason_summary: str = "",
    thesis_summary: str = "",
    anchor_price: float | None = None,
    planned_entry: float | None = None,
    planned_stop: float | None = None,
    planned_target: float | None = None,
    trigger_conditions: list[str] | None = None,
    invalidation_conditions: list[str] | None = None,
    macro_context: dict[str, Any] | None = None,
    chanlun_snapshot: dict[str, Any] | None = None,
    fetch_live: bool = False,
    recalled_episode_ids: list[str] | None = None,
    pre_decision_stats: dict[str, Any] | None = None,
    evolution_response: str = "",
    linked_position_id: str | None = None,
    parent_decision_id: str | None = None,
    decided_at_utc: str | None = None,
    decision_id: str | None = None,
    db_path: str | None = None,
    research_root: str | None = None,
) -> dict[str, Any]:
    """Freeze a TRADE / NO_TRADE / WATCH decision snapshot into decision_ledger.

    Enforces mandatory pre-decision recall: if `recalled_episode_ids` is None, automatically
    executes `build_pre_decision_brief(..., record_recall=True)` inline and persists the
    recalled episode IDs and baseline stats on the decision record.
    """
    sym = str(symbol or "").strip().upper()
    if not sym:
        raise ValueError("symbol is required")
    norm_type = str(decision_type or "").strip().upper()
    if norm_type not in VALID_DECISION_TYPES:
        raise ValueError(f"decision_type must be one of {VALID_DECISION_TYPES}, got {decision_type!r}")
    norm_dir = str(direction or "neutral").strip().lower()
    if norm_dir not in VALID_DIRECTIONS:
        raise ValueError(f"direction must be one of {VALID_DIRECTIONS}, got {direction!r}")
    norm_conf = str(confidence or "medium").strip().lower()
    if norm_conf not in VALID_CONFIDENCES:
        raise ValueError(f"confidence must be one of {VALID_CONFIDENCES}, got {confidence!r}")

    norm_market, norm_ac = _infer_market_and_asset_class(sym, market=market, asset_class=asset_class)
    decided_ts = str(decided_at_utc or utc_now_iso()).strip()
    sample_regime = "oos_forward" if decided_ts[:10] >= OOS_START_DATE else "pre_cutoff"

    archive_ctx, archive_rev = _load_archive_context(sym, norm_market, research_root=research_root)

    live_chanlun = dict(chanlun_snapshot or {})
    if fetch_live:
        fetched = _fetch_live_chanlun_snapshot(sym)
        for k, v in fetched.items():
            if k not in live_chanlun or live_chanlun[k] is None:
                live_chanlun[k] = v

    eff_anchor = _safe_float(anchor_price)
    if eff_anchor is None:
        eff_anchor = _safe_float(live_chanlun.get("latest_price"))
    eff_entry = _safe_float(planned_entry)
    eff_stop = _safe_float(planned_stop)
    eff_target = _safe_float(planned_target)

    # Compute unit_1r reference distance when stop + (entry or anchor) are known
    ref_base = eff_entry if eff_entry is not None else eff_anchor
    unit_1r: float | None = None
    if ref_base is not None and eff_stop is not None and abs(ref_base - eff_stop) > 1e-9:
        unit_1r = round(abs(ref_base - eff_stop), 6)

    # Mandatory pre-decision recall gate
    inline_brief: dict[str, Any] | None = None
    if recalled_episode_ids is None:
        inline_brief = build_pre_decision_brief(
            sym,
            market=norm_market,
            asset_class=norm_ac,
            sector_theme=sector_theme,
            direction=norm_dir,
            structure_pattern=str(live_chanlun.get("daily_signal") or ""),
            record_recall=True,
            db_path=db_path,
        )
        eff_recalled_ids = list(inline_brief.get("recalled_episode_ids") or [])
        eff_pre_stats = dict(pre_decision_stats or inline_brief.get("historical_stats") or {})
    else:
        eff_recalled_ids = [str(x).strip() for x in recalled_episode_ids if str(x).strip()]
        eff_pre_stats = dict(pre_decision_stats or {})

    eff_thesis = str(thesis_summary or "").strip()
    if not eff_thesis and isinstance(archive_ctx, dict):
        eff_thesis = str(archive_ctx.get("thesis_summary") or "").strip()

    store = evo_store.get_evolution_store(db_path=db_path)
    gen_info = get_current_rule_generation(store)
    challenges_seen = (
        list(inline_brief.get("evolution_challenges") or [])
        if inline_brief is not None
        else _build_evolution_challenges(store, oos_only=True)
    )

    frozen_snapshot: dict[str, Any] = {
        "schema_version": 1,
        "frozen_at_utc": decided_ts,
        "sample_regime": sample_regime,
        "rule_generation": gen_info["generation"],
        "symbol": sym,
        "market": norm_market,
        "asset_class": norm_ac,
        "sector_theme": sector_theme,
        "direction": norm_dir,
        "decision_type": norm_type,
        "confidence": norm_conf,
        "anchor_price": eff_anchor,
        "planned_entry": eff_entry,
        "planned_stop": eff_stop,
        "planned_target": eff_target,
        "unit_1r": unit_1r,
        "thesis_summary": eff_thesis,
        "reason_tag": str(reason_tag or "").strip(),
        "reason_summary": str(reason_summary or "").strip(),
        "trigger_conditions": [str(x).strip() for x in (trigger_conditions or []) if str(x).strip()],
        "invalidation_conditions": [str(x).strip() for x in (invalidation_conditions or []) if str(x).strip()],
        "chanlun": live_chanlun,
        "macro_context": dict(macro_context or {}),
        "research_archive": archive_ctx,
        "recalled_episodes_count": len(eff_recalled_ids),
        "evolution_challenges_seen": challenges_seen,
        "evolution_response": str(evolution_response or "").strip(),
    }

    created = store.insert_decision(
        {
            "decision_id": decision_id,
            "decided_at_utc": decided_ts,
            "sample_regime": sample_regime,
            "symbol": sym,
            "market": norm_market,
            "asset_class": norm_ac,
            "sector_theme": sector_theme,
            "direction": norm_dir,
            "decision_type": norm_type,
            "status": "tracking",
            "confidence": norm_conf,
            "reason_tag": str(reason_tag or "").strip(),
            "reason_summary": str(reason_summary or "").strip(),
            "frozen_snapshot": frozen_snapshot,
            "recalled_episode_ids": eff_recalled_ids,
            "pre_decision_stats": eff_pre_stats,
            "linked_position_id": linked_position_id,
            "linked_archive_rev": archive_rev,
            "parent_decision_id": parent_decision_id,
            "counterfactual_verdict": "pending",
            "needs_review": False,
            "needs_review_reason": "",
            "rule_generation": gen_info["generation"],
        }
    )

    # If promoting a parent WATCH decision into a TRADE, close out the parent WATCH cleanly
    if parent_decision_id and norm_type == "TRADE":
        parent = store.get_decision(parent_decision_id)
        if parent and parent.get("decision_type") == "WATCH" and parent.get("status") in {"tracking", "needs_review"}:
            store.update_decision(
                parent_decision_id,
                status="promoted_to_trade",
                counterfactual_verdict="watch_promoted",
                needs_review=False,
                needs_review_reason="",
            )

    if inline_brief is not None:
        created["pre_decision_brief"] = inline_brief
    return created


# ---------------------------------------------------------------------------
# 3. Counterfactual & Trigger Verification
# ---------------------------------------------------------------------------

def _extract_bars_after_date(
    bars: list[dict[str, Any]],
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for bar in bars:
        raw_d = str(
            bar.get("date") or bar.get("Date") or bar.get("time") or bar.get("label") or ""
        )[:10]
        if not raw_d:
            continue
        try:
            d = date.fromisoformat(raw_d)
        except ValueError:
            continue
        if start_date <= d <= end_date:
            out.append(
                {
                    "date": d,
                    "open": _safe_float(bar.get("open") or bar.get("Open")),
                    "high": _safe_float(bar.get("high") or bar.get("High")),
                    "low": _safe_float(bar.get("low") or bar.get("Low")),
                    "close": _safe_float(bar.get("close") or bar.get("Close")),
                }
            )
    out.sort(key=lambda x: x["date"])
    return out


def _evaluate_window_path(
    bars: list[dict[str, Any]],
    *,
    direction: str,
    anchor_price: float | None,
    planned_entry: float | None,
    planned_stop: float | None,
    planned_target: float | None,
    unit_1r: float | None,
) -> dict[str, Any]:
    """Chronologically evaluate MFE/MAE, R-multiples, and entry/stop/target hits."""
    if not bars or anchor_price is None or anchor_price <= 0:
        return {
            "price_at_check": None,
            "return_pct": None,
            "mfe_pct": None,
            "mae_pct": None,
            "mfe_r": None,
            "mae_r": None,
            "hit_entry": False,
            "hit_stop": False,
            "hit_target": False,
            "first_hit": None,
        }

    is_short = direction == "short"
    is_neutral = direction == "neutral"
    last_close = bars[-1]["close"]
    if last_close is None:
        last_close = bars[-1]["open"] or anchor_price

    if is_neutral:
        raw_ret = (last_close - anchor_price) / anchor_price
    else:
        raw_ret = (anchor_price - last_close) / anchor_price if is_short else (last_close - anchor_price) / anchor_price
    return_pct = round(raw_ret * 100.0, 2)

    mfe_abs = 0.0
    mae_abs = 0.0
    hit_entry = False
    hit_stop = False
    hit_target = False
    first_hit: str | None = None

    for b in bars:
        hi = b["high"] if b["high"] is not None else b["close"]
        lo = b["low"] if b["low"] is not None else b["close"]
        if hi is None or lo is None:
            continue

        if is_neutral:
            fav = max(abs(hi - anchor_price), abs(anchor_price - lo))
            adv = 0.0
        elif is_short:
            fav = anchor_price - lo
            adv = hi - anchor_price
        else:
            fav = hi - anchor_price
            adv = anchor_price - lo

        mfe_abs = max(mfe_abs, fav)
        mae_abs = max(mae_abs, adv)

        if planned_entry is not None and not hit_entry:
            if planned_entry < anchor_price:
                hit_entry = lo <= planned_entry
            elif planned_entry > anchor_price:
                hit_entry = hi >= planned_entry
            else:
                hit_entry = lo <= planned_entry <= hi

        if is_neutral:
            continue

        stop_now = False
        target_now = False
        if planned_stop is not None:
            stop_now = (hi >= planned_stop) if is_short else (lo <= planned_stop)
        if planned_target is not None:
            target_now = (lo <= planned_target) if is_short else (hi >= planned_target)

        if stop_now:
            hit_stop = True
            if first_hit is None:
                first_hit = "stop"
        if target_now:
            hit_target = True
            if first_hit is None:
                first_hit = "target"

    mfe_pct = round((mfe_abs / anchor_price) * 100.0, 2)
    mae_pct = round(-(mae_abs / anchor_price) * 100.0, 2)
    mfe_r = round(mfe_abs / unit_1r, 2) if unit_1r and unit_1r > 0 else None
    mae_r = round(-(mae_abs / unit_1r), 2) if unit_1r and unit_1r > 0 else None

    return {
        "price_at_check": round(last_close, 4),
        "return_pct": return_pct,
        "mfe_pct": mfe_pct,
        "mae_pct": mae_pct,
        "mfe_r": mfe_r,
        "mae_r": mae_r,
        "hit_entry": hit_entry,
        "hit_stop": hit_stop,
        "hit_target": hit_target,
        "first_hit": first_hit,
    }


def _check_archive_fired_triggers(
    symbol: str,
    market: str,
    decided_at_utc: str,
    research_root: str | None = None,
) -> dict[str, Any]:
    """Check whether linked research archive has fired triggers after decision time."""
    try:
        loaded = ra.load_archive(symbol, research_root=research_root, market_override=market)
    except Exception:  # noqa: BLE001
        return {"fired_count": 0, "fired_ids": []}
    if not isinstance(loaded, dict):
        return {"fired_count": 0, "fired_ids": []}
    state_raw = loaded.get("state")
    state: dict[str, Any] = state_raw if isinstance(state_raw, dict) else {}
    triggers_raw = state.get("triggers")
    triggers: list[Any] = triggers_raw if isinstance(triggers_raw, list) else []
    fired_ids: list[str] = []
    for t in triggers:
        if not isinstance(t, dict):
            continue
        ver_raw = t.get("verification")
        ver: dict[str, Any] = ver_raw if isinstance(ver_raw, dict) else {}
        t_status = str(t.get("status") or "").strip().lower()
        v_res = str(ver.get("result") or "").strip().lower()
        verified_at = str(ver.get("verified_at_utc") or t.get("last_checked_at") or "")
        if (t_status == "fired" or v_res == "fired") and (
            not verified_at or verified_at >= decided_at_utc[:10]
        ):
            fired_ids.append(str(t.get("id") or t.get("metric") or "trigger"))
    return {"fired_count": len(fired_ids), "fired_ids": fired_ids}


def _classify_counterfactual(
    decision_type: str,
    path: dict[str, Any],
    *,
    hit_invalidation: bool,
    resolved_30d_plus: bool,
    linked_closed_pos: dict[str, Any] | None = None,
    linked_open_pos: bool = False,
) -> str:
    """Classify counterfactual outcome for TRADE, NO_TRADE, or WATCH."""
    if decision_type == "TRADE":
        if linked_closed_pos is not None:
            r_val = _safe_float(
                linked_closed_pos.get("campaign_r_multiple")
                if linked_closed_pos.get("campaign_r_multiple") is not None
                else linked_closed_pos.get("r_multiple")
            )
            if r_val is not None:
                if r_val > 0.15:
                    return "trade_win"
                if r_val < -0.15:
                    return "trade_loss"
                return "trade_breakeven"
        if path.get("first_hit") == "target":
            return "trade_win"
        if path.get("first_hit") == "stop":
            return "trade_loss"
        # Do not prematurely declare an actively held live position settled just because unrealized MFE >= 2R.
        if (
            not linked_open_pos
            and path.get("mfe_r") is not None
            and path["mfe_r"] >= 2.0
            and not path.get("hit_stop")
        ):
            return "trade_win"
        return "pending"

    if decision_type == "NO_TRADE":
        mfe_r = path.get("mfe_r")
        mae_r = path.get("mae_r")
        mfe_pct = path.get("mfe_pct")
        mae_pct = path.get("mae_pct")
        if hit_invalidation or path.get("first_hit") == "stop":
            return "correct_restraint"
        if mae_r is not None and mae_r <= -1.0 and (mfe_r is None or mfe_r < 2.0):
            return "correct_restraint"
        if mfe_r is not None and mfe_r >= 2.0 and path.get("first_hit") != "stop":
            return "missed_big_move"
        # Fallback percentage thresholds when no unit_1r stop was specified
        if mfe_r is None and mae_r is None:
            if mae_pct is not None and mae_pct <= -5.0 and (mfe_pct is None or mfe_pct < 8.0):
                return "correct_restraint"
            if mfe_pct is not None and mfe_pct >= 8.0 and (mae_pct is None or mae_pct > -5.0):
                return "missed_big_move"
        if resolved_30d_plus:
            return "inconclusive"
        return "pending"

    # WATCH
    if path.get("hit_entry"):
        return "triggered_not_taken"
    if hit_invalidation or path.get("hit_stop"):
        return "watch_expired"
    return "pending"


def _load_linked_position(
    position_id: str | None,
    portfolio_dir: str | None = None,
) -> dict[str, Any] | None:
    if not position_id:
        return None
    try:
        positions = pm.load_positions(portfolio_dir=portfolio_dir)
    except Exception:  # noqa: BLE001
        return None
    for p in positions:
        if isinstance(p, dict) and str(p.get("position_id") or "") == str(position_id):
            return p
    return None


def verify_decisions(
    *,
    decision_id: str | None = None,
    as_of_date: str | date | None = None,
    db_path: str | None = None,
    portfolio_dir: str | None = None,
    research_root: str | None = None,
    price_fetcher: Callable[[str], Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run rolling price-path & trigger verification across active decisions and flag pending reviews."""
    store = evo_store.get_evolution_store(db_path=db_path)
    as_of = as_of_date if isinstance(as_of_date, date) else _parse_iso_date(as_of_date)
    fetcher = price_fetcher or evo_engine._default_price_fetcher

    if decision_id:
        one = store.get_decision(decision_id)
        targets = [one] if one is not None else []
    else:
        all_rows = store.list_decisions(include_checkpoints=True, limit=500)
        targets = [
            d
            for d in all_rows
            if d.get("status") not in {"reviewed", "expired", "promoted_to_trade"}
        ]

    bar_cache: dict[str, list[dict[str, Any]]] = {}
    errors: list[dict[str, str]] = []

    def _get_bars(sym: str) -> list[dict[str, Any]]:
        key = sym.upper()
        if key in bar_cache:
            return bar_cache[key]
        try:
            raw = fetcher(key)
            bars = evo_engine._extract_bars_from_fetcher_result(raw)
        except Exception as exc:  # noqa: BLE001
            errors.append({"symbol": key, "error": str(exc)})
            bars = []
        bar_cache[key] = bars
        return bars

    checked_count = 0
    updated_count = 0
    newly_flagged_review: list[dict[str, Any]] = []

    for dec in targets:
        checked_count += 1
        did = dec["decision_id"]
        sym = dec["symbol"]
        mkt = dec["market"]
        direction = dec["direction"]
        dec_type = dec["decision_type"]
        dec_date = _parse_iso_date(dec["decided_at_utc"])
        frozen_raw = dec.get("frozen_snapshot")
        frozen: dict[str, Any] = frozen_raw if isinstance(frozen_raw, dict) else {}

        anchor_price = _safe_float(frozen.get("anchor_price"))
        planned_entry = _safe_float(frozen.get("planned_entry"))
        planned_stop = _safe_float(frozen.get("planned_stop"))
        planned_target = _safe_float(frozen.get("planned_target"))
        unit_1r = _safe_float(frozen.get("unit_1r"))

        # Check linked live position if any
        linked_pos = _load_linked_position(dec.get("linked_position_id"), portfolio_dir=portfolio_dir)
        linked_closed_pos = (
            linked_pos if isinstance(linked_pos, dict) and str(linked_pos.get("status") or "") == "closed" else None
        )
        linked_open_pos = bool(
            isinstance(linked_pos, dict) and str(linked_pos.get("status") or "") == "open"
        )

        # Check archive triggers
        trig_info = _check_archive_fired_triggers(sym, mkt, dec["decided_at_utc"], research_root=research_root)
        hit_invalidation = trig_info["fired_count"] > 0

        raw_bars = _get_bars(sym)
        live_bars = _extract_bars_after_date(raw_bars, dec_date, as_of)
        if anchor_price is None and live_bars:
            anchor_price = live_bars[0]["close"] or live_bars[0]["open"]

        existing_ckpts = {
            c["horizon_key"]: c for c in (dec.get("checkpoints") or []) if isinstance(c, dict)
        }

        live_path = _evaluate_window_path(
            live_bars,
            direction=direction,
            anchor_price=anchor_price,
            planned_entry=planned_entry,
            planned_stop=planned_stop,
            planned_target=planned_target,
            unit_1r=unit_1r,
        )

        newly_resolved_horizons: list[str] = []
        resolved_30d_plus = False

        for h_key, h_days in DEFAULT_HORIZONS:
            target_d = dec_date + timedelta(days=h_days)
            is_due = as_of >= target_d
            h_bars = _extract_bars_after_date(raw_bars, dec_date, min(as_of, target_d))
            h_path = _evaluate_window_path(
                h_bars,
                direction=direction,
                anchor_price=anchor_price,
                planned_entry=planned_entry,
                planned_stop=planned_stop,
                planned_target=planned_target,
                unit_1r=unit_1r,
            )
            h_status = "resolved" if (is_due and bool(h_bars)) else "pending"
            if h_status == "resolved" and h_days >= 30:
                resolved_30d_plus = True

            prev_status = str((existing_ckpts.get(h_key) or {}).get("status") or "pending")
            if h_status == "resolved" and prev_status != "resolved":
                newly_resolved_horizons.append(h_key)

            h_cf = _classify_counterfactual(
                dec_type,
                h_path,
                hit_invalidation=hit_invalidation,
                resolved_30d_plus=(h_status == "resolved" and h_days >= 30),
                linked_closed_pos=linked_closed_pos,
                linked_open_pos=linked_open_pos,
            )
            if not dry_run:
                store.upsert_decision_checkpoint(
                    {
                        "decision_id": did,
                        "horizon_key": h_key,
                        "target_date": target_d.isoformat(),
                        "status": h_status,
                        "price_at_check": h_path["price_at_check"],
                        "return_pct": h_path["return_pct"],
                        "mfe_pct": h_path["mfe_pct"],
                        "mae_pct": h_path["mae_pct"],
                        "mfe_r": h_path["mfe_r"],
                        "mae_r": h_path["mae_r"],
                        "hit_entry": h_path["hit_entry"],
                        "hit_stop": h_path["hit_stop"],
                        "hit_target": h_path["hit_target"],
                        "hit_invalidation": hit_invalidation,
                        "trigger_status": trig_info,
                        "counterfactual_label": h_cf,
                        "notes": f"as_of={as_of.isoformat()}",
                    }
                )

        overall_cf = _classify_counterfactual(
            dec_type,
            live_path,
            hit_invalidation=hit_invalidation,
            resolved_30d_plus=resolved_30d_plus,
            linked_closed_pos=linked_closed_pos,
            linked_open_pos=linked_open_pos,
        )

        # Upsert live checkpoint
        if not dry_run:
            store.upsert_decision_checkpoint(
                {
                    "decision_id": did,
                    "horizon_key": "live",
                    "target_date": as_of.isoformat(),
                    "status": "triggered"
                    if (
                        live_path["hit_stop"]
                        or live_path["hit_target"]
                        or hit_invalidation
                        or (dec_type == "WATCH" and live_path["hit_entry"])
                    )
                    else "pending",
                    "price_at_check": live_path["price_at_check"],
                    "return_pct": live_path["return_pct"],
                    "mfe_pct": live_path["mfe_pct"],
                    "mae_pct": live_path["mae_pct"],
                    "mfe_r": live_path["mfe_r"],
                    "mae_r": live_path["mae_r"],
                    "hit_entry": live_path["hit_entry"],
                    "hit_stop": live_path["hit_stop"],
                    "hit_target": live_path["hit_target"],
                    "hit_invalidation": hit_invalidation,
                    "trigger_status": trig_info,
                    "counterfactual_label": overall_cf,
                    "notes": f"live_check as_of={as_of.isoformat()}",
                }
            )

        # Determine pending-review flagging
        review_reasons: list[str] = []
        if linked_closed_pos is not None:
            review_reasons.append("关联实盘持仓已平仓")
        if newly_resolved_horizons:
            review_reasons.append(f"到达核验窗口({','.join(newly_resolved_horizons)})")
        if live_path["hit_stop"]:
            review_reasons.append("触及计划止损位")
        if live_path["hit_target"]:
            review_reasons.append("触及计划目标位")
        if dec_type == "WATCH" and live_path["hit_entry"]:
            review_reasons.append("WATCH 触及预设入场触发位")
        if hit_invalidation:
            review_reasons.append(f"研报证伪触发器已激发({','.join(trig_info['fired_ids'][:2])})")
        if overall_cf != "pending" and dec.get("counterfactual_verdict") == "pending":
            review_reasons.append(f"反事实结论落定({overall_cf})")

        should_flag_review = bool(dec.get("needs_review")) or bool(review_reasons)
        merged_reason = "；".join(dict.fromkeys(review_reasons)) if review_reasons else str(dec.get("needs_review_reason") or "")
        next_status = "needs_review" if should_flag_review else str(dec.get("status") or "tracking")

        changed = (
            overall_cf != dec.get("counterfactual_verdict")
            or should_flag_review != bool(dec.get("needs_review"))
            or merged_reason != str(dec.get("needs_review_reason") or "")
            or next_status != dec.get("status")
        )
        if changed and not dry_run:
            store.update_decision(
                did,
                status=next_status,
                counterfactual_verdict=overall_cf,
                needs_review=should_flag_review,
                needs_review_reason=merged_reason,
            )
            updated_count += 1
        elif not dry_run and live_bars:
            updated_count += 1

        if review_reasons and not dec.get("needs_review"):
            newly_flagged_review.append(
                {
                    "decision_id": did,
                    "symbol": sym,
                    "decision_type": dec_type,
                    "direction": direction,
                    "counterfactual_verdict": overall_cf,
                    "reason": merged_reason,
                }
            )

    pending_queue = _build_pending_review_queue(store)
    auto_proposals = (
        _trigger_evolution_proposals_from_pressure(store, oos_only=True)
        if not dry_run
        else []
    )
    return {
        "verified_at_utc": utc_now_iso(),
        "as_of_date": as_of.isoformat(),
        "dry_run": dry_run,
        "checked_count": checked_count,
        "updated_count": updated_count,
        "newly_flagged_review": newly_flagged_review,
        "pending_review_count": len(pending_queue),
        "pending_review_queue": pending_queue,
        "auto_generated_proposals": auto_proposals,
        "errors": errors,
    }


def _build_pending_review_queue(
    store: evo_store.EvolutionStore,
    *,
    oos_only: bool = False,
) -> list[dict[str, Any]]:
    rows = store.list_decisions(needs_review=True, oos_only=oos_only, include_checkpoints=True, limit=100)
    queue: list[dict[str, Any]] = []
    for d in rows:
        if d.get("status") == "reviewed":
            continue
        live_ckpt = next(
            (c for c in (d.get("checkpoints") or []) if c.get("horizon_key") == "live"),
            None,
        )
        urgent = bool(
            live_ckpt
            and (
                live_ckpt.get("hit_stop")
                or live_ckpt.get("hit_target")
                or live_ckpt.get("hit_invalidation")
                or (d.get("decision_type") == "WATCH" and live_ckpt.get("hit_entry"))
            )
        )
        queue.append(
            {
                "decision_id": d["decision_id"],
                "decided_at_utc": d["decided_at_utc"],
                "symbol": d["symbol"],
                "market": d["market"],
                "sector_theme": d["sector_theme"],
                "decision_type": d["decision_type"],
                "direction": d["direction"],
                "counterfactual_verdict": d["counterfactual_verdict"],
                "needs_review_reason": d["needs_review_reason"],
                "urgent": urgent,
                "live_return_pct": live_ckpt.get("return_pct") if live_ckpt else None,
                "live_mfe_r": live_ckpt.get("mfe_r") if live_ckpt else None,
                "live_mae_r": live_ckpt.get("mae_r") if live_ckpt else None,
            }
        )
    queue.sort(key=lambda item: (0 if item["urgent"] else 1, item["decided_at_utc"]))
    return queue


# ---------------------------------------------------------------------------
# 4. Two-Dimensional Review & Episodic Memory Distillation
# ---------------------------------------------------------------------------

def review_decision(
    decision_id: str,
    *,
    thesis_verdict: str,
    timing_execution_verdict: str,
    review_note: str = "",
    realized_r: float | None = None,
    counterfactual_override: str | None = None,
    distill_episode: bool = True,
    lesson_override: str | None = None,
    close_status: str = "reviewed",
    db_path: str | None = None,
) -> dict[str, Any]:
    """Complete a 2D review (thesis × timing/execution), compute capture_ratio, distill memory, and trigger pressure-driven proposals."""
    tv = str(thesis_verdict or "").strip().lower()
    if tv not in VALID_THESIS_VERDICTS:
        raise ValueError(f"thesis_verdict must be one of {VALID_THESIS_VERDICTS}, got {thesis_verdict!r}")
    ev = str(timing_execution_verdict or "").strip().lower()
    if ev not in VALID_TIMING_VERDICTS:
        raise ValueError(
            f"timing_execution_verdict must be one of {VALID_TIMING_VERDICTS}, got {timing_execution_verdict!r}"
        )

    store = evo_store.get_evolution_store(db_path=db_path)
    existing = store.get_decision(decision_id)
    if existing is None:
        raise ValueError(f"Decision not found: {decision_id}")

    updates: dict[str, Any] = {
        "status": str(close_status or "reviewed").strip().lower(),
        "needs_review": False,
        "needs_review_reason": "",
        "thesis_verdict": tv,
        "timing_execution_verdict": ev,
        "review_note": str(review_note or "").strip(),
        "reviewed_at_utc": utc_now_iso(),
    }
    if counterfactual_override:
        updates["counterfactual_verdict"] = str(counterfactual_override).strip().lower()

    eff_realized_r = _safe_float(realized_r)
    if eff_realized_r is not None:
        updates["realized_r"] = round(eff_realized_r, 3)
        live_c = next(
            (c for c in (existing.get("checkpoints") or []) if c.get("horizon_key") == "live"),
            None,
        )
        mfe_r = _safe_float(live_c.get("mfe_r")) if isinstance(live_c, dict) else None
        if mfe_r is not None and mfe_r > 0 and eff_realized_r > 0:
            updates["capture_ratio"] = round(min(2.0, eff_realized_r / mfe_r), 3)
        else:
            updates["capture_ratio"] = None

    updated = store.update_decision(decision_id, **updates)
    assert updated is not None

    distilled: dict[str, Any] | None = None
    if distill_episode:
        distilled = emo.distill_episode_from_decision(
            updated,
            lesson_override=lesson_override,
            db_path=db_path,
        )
        updated = store.update_decision(
            decision_id,
            distilled_episode_id=str(distilled["episode_id"]),
        )
        assert updated is not None

    auto_proposals = _trigger_evolution_proposals_from_pressure(store, oos_only=True)

    return {
        "decision": updated,
        "distilled_episode": distilled,
        "auto_generated_proposals": auto_proposals,
    }


# ---------------------------------------------------------------------------
# 5. 3D Accountability, Pressure-Driven Evolution, Drift & Generation A/B
# ---------------------------------------------------------------------------

UNDER_CAPTURE_THRESHOLD = 0.45
DRIFT_RECENT_WINDOW = 5


def get_current_rule_generation(store: evo_store.EvolutionStore) -> dict[str, Any]:
    """Return monotonic rule generation label based on applied/rolled-back evolution proposals."""
    all_props = store.list_proposals(limit=500)
    applied = [p for p in all_props if p.get("status") == "applied"]
    ever_applied = [
        p for p in all_props if p.get("status") in ("applied", "rolled_back") or bool(p.get("applied_at_utc"))
    ]
    rolled_back = [p for p in all_props if p.get("status") == "rolled_back"]
    latest_at = None
    if applied:
        latest_at = max(
            (str(p.get("applied_at_utc") or p.get("updated_at_utc") or "") for p in applied),
            default=None,
        )
    gen_label = f"gen-{len(ever_applied)}"
    if rolled_back:
        gen_label = f"{gen_label}-rb{len(rolled_back)}"
    return {
        "generation": gen_label,
        "applied_count": len(applied),
        "ever_applied_count": len(ever_applied),
        "rolled_back_count": len(rolled_back),
        "latest_applied_at_utc": latest_at,
    }


def _extract_trade_r_and_capture(d: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    """Return (r_value, mfe_r, capture_ratio) for a TRADE decision."""
    live_c = next((c for c in (d.get("checkpoints") or []) if c.get("horizon_key") == "live"), None)
    mfe_r = _safe_float(live_c.get("mfe_r")) if isinstance(live_c, dict) else None

    r_val = _safe_float(d.get("realized_r"))
    if r_val is None and isinstance(live_c, dict):
        cf = d.get("counterfactual_verdict")
        snap_raw = d.get("frozen_snapshot")
        snap_d: dict[str, Any] = snap_raw if isinstance(snap_raw, dict) else {}
        anchor_p = _safe_float(snap_d.get("anchor_price"))
        unit_r = _safe_float(snap_d.get("unit_1r"))
        target_p = _safe_float(snap_d.get("planned_target"))
        if cf == "trade_win":
            if live_c.get("hit_target") and anchor_p is not None and target_p is not None and unit_r and unit_r > 0:
                r_val = round(abs(target_p - anchor_p) / unit_r, 2)
            elif live_c.get("return_pct") is not None and anchor_p and unit_r and unit_r > 0:
                r_val = round((float(live_c["return_pct"]) / 100.0) * anchor_p / unit_r, 2)
            elif mfe_r is not None:
                r_val = round(mfe_r, 2)
        elif cf == "trade_loss":
            if live_c.get("hit_stop"):
                r_val = -1.0
            elif live_c.get("return_pct") is not None and anchor_p and unit_r and unit_r > 0:
                r_val = round((float(live_c["return_pct"]) / 100.0) * anchor_p / unit_r, 2)
            elif live_c.get("mae_r") is not None:
                r_val = -abs(float(live_c["mae_r"]))

    cap = _safe_float(d.get("capture_ratio"))
    if cap is None and r_val is not None and r_val > 0 and mfe_r is not None and mfe_r > 0:
        cap = round(min(2.0, r_val / mfe_r), 3)
    return r_val, mfe_r, cap


def _compute_3d_accountability(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate 3D Hard Accountability: Loss, Idle/Opportunity Cost, and Under-Capture.

    Does NOT enforce mechanical deleveraging or circuit breakers; instead exposes hard
    diagnostics and defect counters to drive rule evolution proposals.
    """
    trade_r_vals: list[float] = []
    capture_ratios: list[float] = []
    under_capture_ids: list[str] = []
    repeated_mistake_ids: list[str] = []
    missed_big_ids: list[str] = []
    triggered_not_taken_ids: list[str] = []
    shaken_out_ids: list[str] = []
    thesis_wrong_ids: list[str] = []
    opportunity_cost_r = 0.0
    trade_count = 0

    for d in rows:
        did = str(d.get("decision_id") or "")
        dt = d.get("decision_type")
        cf = d.get("counterfactual_verdict")
        tv = d.get("thesis_verdict")
        ev = d.get("timing_execution_verdict")
        recalled = d.get("recalled_episode_ids") or []
        live_c = next((c for c in (d.get("checkpoints") or []) if c.get("horizon_key") == "live"), None)
        live_mfe_r = _safe_float(live_c.get("mfe_r")) if isinstance(live_c, dict) else None

        if ev == "shaken_out":
            shaken_out_ids.append(did)
        if tv == "wrong":
            thesis_wrong_ids.append(did)

        if dt == "TRADE":
            trade_count += 1
            r_val, _mfe, cap = _extract_trade_r_and_capture(d)
            if r_val is not None:
                trade_r_vals.append(r_val)
            is_loss = cf == "trade_loss" or (r_val is not None and r_val < -0.15)
            if recalled and (is_loss or tv == "wrong"):
                repeated_mistake_ids.append(did)
            if cap is not None and r_val is not None and r_val > 0:
                capture_ratios.append(cap)
                if cap < UNDER_CAPTURE_THRESHOLD:
                    under_capture_ids.append(did)
        elif dt == "NO_TRADE" and cf == "missed_big_move":
            missed_big_ids.append(did)
            if live_mfe_r is not None and live_mfe_r > 0:
                opportunity_cost_r += live_mfe_r
        elif dt == "WATCH" and cf == "triggered_not_taken":
            triggered_not_taken_ids.append(did)
            if live_mfe_r is not None and live_mfe_r > 0:
                opportunity_cost_r += live_mfe_r

    opportunity_cost_r = round(opportunity_cost_r, 2)
    cumulative_r = round(sum(trade_r_vals), 2) if trade_r_vals else 0.0
    expectancy_r = round(sum(trade_r_vals) / len(trade_r_vals), 2) if trade_r_vals else None
    avg_capture = round(sum(capture_ratios) / len(capture_ratios), 3) if capture_ratios else None

    # Dimension 1: Loss & Repeated Mistake
    if not trade_r_vals and not repeated_mistake_ids:
        loss_status = "warn" if not rows else "pass"
        loss_diag = "尚无已结算 TRADE 样本，需持续积累前瞻实证。" if not rows else "暂无已结算亏损或重复犯错记录。"
    elif cumulative_r < -2.0 or (expectancy_r is not None and expectancy_r < -0.2) or len(repeated_mistake_ids) >= 2:
        loss_status = "fail"
        exp_str = f"{expectancy_r:+.2f}R" if expectancy_r is not None else "—"
        loss_diag = (
            f"亏钱问责亮红灯：累计 {cumulative_r:+.2f}R（均值 {exp_str}），"
            f"事前已有经验提醒仍重复犯错 {len(repeated_mistake_ids)} 次。"
        )
    elif cumulative_r < 0 or len(repeated_mistake_ids) == 1:
        loss_status = "warn"
        loss_diag = (
            f"亏损警戒：累计 {cumulative_r:+.2f}R，重复犯错 {len(repeated_mistake_ids)} 次，需复盘校准。"
        )
    else:
        loss_status = "pass"
        exp_str = f"{expectancy_r:+.2f}R" if expectancy_r is not None else "—"
        loss_diag = f"盈亏健康：累计 {cumulative_r:+.2f}R（均值 {exp_str}），无重复犯错失控。"

    # Dimension 2: Idle & Opportunity Cost
    zero_output_warning = (len(rows) == 0) or (trade_count == 0 and len(rows) >= 2)
    missed_total = len(missed_big_ids) + len(triggered_not_taken_ids)
    if opportunity_cost_r >= 4.0 or missed_total >= 2:
        idle_status = "fail"
        idle_diag = (
            f"踏空/不作为亮红灯：累计机会成本 {opportunity_cost_r:.2f}R"
            f"（错失大行情 {len(missed_big_ids)} 次 + WATCH 触发未执行 {len(triggered_not_taken_ids)} 次）。"
        )
    elif zero_output_warning or opportunity_cost_r >= 2.0 or missed_total == 1:
        idle_status = "warn"
        if len(rows) == 0:
            idle_diag = "零产出警戒：账本为空，严禁把“什么都不做”当成通过。"
        elif trade_count == 0:
            idle_diag = f"零交易产出警戒：已记录 {len(rows)} 笔评估但 0 笔 TRADE，机会成本 {opportunity_cost_r:.2f}R。"
        else:
            idle_diag = f"踏空警戒：机会成本 {opportunity_cost_r:.2f}R（错失 {missed_total} 次），需检视过滤条件是否过严。"
    else:
        idle_status = "pass"
        idle_diag = f"出击效率正常：累计机会成本 {opportunity_cost_r:.2f}R，无系统性踏空。"

    # Dimension 3: Under-Capture ("赚少了")
    if not capture_ratios:
        cap_status = "warn" if trade_count == 0 else "pass"
        cap_diag = "尚无已结算盈利单捕获率数据（复盘盈利 TRADE 时请录入 realized_r 以核算主升捕获率）。"
    elif (avg_capture is not None and avg_capture < UNDER_CAPTURE_THRESHOLD) or len(under_capture_ids) >= 2:
        cap_status = "fail"
        cap_diag = (
            f"赚少了问责亮红灯：平均主升捕获率 {round((avg_capture or 0) * 100, 1)}%（红线 45%），"
            f"已有 {len(under_capture_ids)} 笔盈利单过早下车或被洗出。"
        )
    elif (avg_capture is not None and avg_capture < 0.60) or len(under_capture_ids) == 1:
        cap_status = "warn"
        cap_diag = (
            f"捕获率偏低：平均 {round((avg_capture or 0) * 100, 1)}%，{len(under_capture_ids)} 笔低于 45%，"
            "注意主升段勿过早保本或收紧 30m 止损。"
        )
    else:
        cap_status = "pass"
        cap_diag = f"盈利捕获良好：平均主升捕获率 {round((avg_capture or 0) * 100, 1)}%。"

    statuses = [loss_status, idle_status, cap_status]
    fail_cnt = statuses.count("fail")
    warn_cnt = statuses.count("warn")

    if fail_cnt >= 2:
        overall_status = "fail"
        overall_grade = "F"
    elif fail_cnt == 1:
        overall_status = "fail"
        overall_grade = "D"
    elif len(rows) == 0:
        overall_status = "warn"
        overall_grade = "D"
    elif warn_cnt >= 2:
        overall_status = "warn"
        overall_grade = "C"
    elif warn_cnt == 1:
        overall_status = "warn"
        overall_grade = "B"
    else:
        overall_status = "pass"
        overall_grade = "A" if (expectancy_r is not None and expectancy_r >= 0.5) else "B"

    diagnoses: list[str] = []
    if loss_status != "pass":
        diagnoses.append(loss_diag)
    if idle_status != "pass":
        diagnoses.append(idle_diag)
    if cap_status != "pass":
        diagnoses.append(cap_diag)

    return {
        "overall_grade": overall_grade,
        "overall_status": overall_status,
        "dimensions": {
            "loss": {
                "status": loss_status,
                "cumulative_r": cumulative_r,
                "expectancy_r": expectancy_r,
                "resolved_trades": len(trade_r_vals),
                "repeated_same_mistake_count": len(repeated_mistake_ids),
                "repeated_mistake_ids": repeated_mistake_ids,
                "diagnosis": loss_diag,
            },
            "idle_opportunity": {
                "status": idle_status,
                "opportunity_cost_r": opportunity_cost_r,
                "missed_big_move_count": len(missed_big_ids),
                "triggered_not_taken_count": len(triggered_not_taken_ids),
                "active_trades_count": trade_count,
                "zero_output_warning": zero_output_warning,
                "diagnosis": idle_diag,
            },
            "under_capture": {
                "status": cap_status,
                "avg_capture_ratio": avg_capture,
                "avg_capture_pct": round(avg_capture * 100.0, 1) if avg_capture is not None else None,
                "under_capture_threshold": UNDER_CAPTURE_THRESHOLD,
                "under_capture_count": len(under_capture_ids),
                "under_capture_ids": under_capture_ids,
                "winning_trades_evaluated": len(capture_ratios),
                "diagnosis": cap_diag,
            },
        },
        "diagnoses": diagnoses,
        "defect_counts": {
            "under_capture": len(under_capture_ids),
            "missed_big_move": len(missed_big_ids),
            "triggered_not_taken": len(triggered_not_taken_ids),
            "shaken_out": len(shaken_out_ids),
            "repeated_loss_or_thesis_wrong": len(set(repeated_mistake_ids) | set(thesis_wrong_ids)),
        },
        "evidence_ids": {
            "under_capture": under_capture_ids,
            "missed_big_move": missed_big_ids,
            "shaken_out": shaken_out_ids,
            "repeated_loss_or_thesis_wrong": sorted(set(repeated_mistake_ids) | set(thesis_wrong_ids)),
        },
    }


def _compute_regime_drift_warning(rows: list[dict[str, Any]], window_size: int = DRIFT_RECENT_WINDOW) -> dict[str, Any]:
    """Compare recent rolling window of resolved decisions against full OOS baseline to detect regime drift early."""
    resolved = [
        d
        for d in rows
        if d.get("counterfactual_verdict") not in (None, "", "pending", "watch_promoted")
        or d.get("realized_r") is not None
    ]
    resolved.sort(key=lambda d: str(d.get("decided_at_utc") or ""), reverse=True)

    def _window_stats(subset: list[dict[str, Any]]) -> dict[str, Any]:
        wins = 0
        losses = 0
        r_vals: list[float] = []
        caps: list[float] = []
        missed = 0
        restraint = 0
        for d in subset:
            dt = d.get("decision_type")
            cf = d.get("counterfactual_verdict")
            if dt == "TRADE":
                r_val, _mfe, cap = _extract_trade_r_and_capture(d)
                if r_val is not None:
                    r_vals.append(r_val)
                if cf == "trade_win" or (r_val is not None and r_val > 0.15):
                    wins += 1
                elif cf == "trade_loss" or (r_val is not None and r_val < -0.15):
                    losses += 1
                if cap is not None and r_val is not None and r_val > 0:
                    caps.append(cap)
            elif dt == "NO_TRADE":
                if cf == "missed_big_move":
                    missed += 1
                elif cf == "correct_restraint":
                    restraint += 1
        t_res = wins + losses
        nt_res = missed + restraint
        return {
            "sample_count": len(subset),
            "trade_win_rate_pct": round(100.0 * wins / t_res, 1) if t_res > 0 else None,
            "avg_r": round(sum(r_vals) / len(r_vals), 2) if r_vals else None,
            "avg_capture_pct": round(100.0 * sum(caps) / len(caps), 1) if caps else None,
            "missed_rate_pct": round(100.0 * missed / nt_res, 1) if nt_res > 0 else None,
        }

    if len(resolved) < 4:
        baseline = _window_stats(resolved)
        recent = _window_stats(resolved)
        return {
            "active": False,
            "severity": "none",
            "window_size": window_size,
            "resolved_count": len(resolved),
            "signals": [],
            "recent": recent,
            "baseline": baseline,
            "summary": "已结算样本不足 4 笔，暂不触发市场环境漂移对比。",
        }

    # Compare non-overlapping recent window against prior OOS baseline to avoid self-overlap dilution
    split_idx = window_size if len(resolved) >= window_size + 2 else max(2, len(resolved) // 2)
    recent_slice = resolved[:split_idx]
    prior_slice = resolved[split_idx:]
    recent = _window_stats(recent_slice)
    baseline = _window_stats(prior_slice)

    signals: list[str] = []
    if (
        recent["avg_r"] is not None
        and baseline["avg_r"] is not None
        and (baseline["avg_r"] - recent["avg_r"] >= 0.5 or (recent["avg_r"] < 0 <= baseline["avg_r"]))
    ):
        signals.append(f"近 {len(recent_slice)} 笔均值 R 滑落至 {recent['avg_r']:+.2f}R（基线 {baseline['avg_r']:+.2f}R）")
    if (
        recent["trade_win_rate_pct"] is not None
        and baseline["trade_win_rate_pct"] is not None
        and baseline["trade_win_rate_pct"] - recent["trade_win_rate_pct"] >= 15.0
    ):
        signals.append(
            f"近 {len(recent_slice)} 笔交易胜率降至 {recent['trade_win_rate_pct']}%（基线 {baseline['trade_win_rate_pct']}%）"
        )
    if (
        recent["missed_rate_pct"] is not None
        and baseline["missed_rate_pct"] is not None
        and recent["missed_rate_pct"] - baseline["missed_rate_pct"] >= 20.0
    ):
        signals.append(
            f"近期错失大行情比例升至 {recent['missed_rate_pct']}%（基线 {baseline['missed_rate_pct']}%）"
        )
    if (
        recent["avg_capture_pct"] is not None
        and baseline["avg_capture_pct"] is not None
        and baseline["avg_capture_pct"] - recent["avg_capture_pct"] >= 15.0
    ):
        signals.append(
            f"近期盈利捕获率降至 {recent['avg_capture_pct']}%（基线 {baseline['avg_capture_pct']}%）"
        )

    active = bool(signals)
    severity = "alert" if len(signals) >= 2 else ("warn" if len(signals) == 1 else "none")
    summary = "；".join(signals) if signals else "近期滚动窗口与历史 OOS 基线表现一致，未检测到显著环境漂移。"
    return {
        "active": active,
        "severity": severity,
        "window_size": window_size,
        "resolved_count": len(resolved),
        "signals": signals,
        "recent": recent,
        "baseline": baseline,
        "summary": summary,
    }


def _compute_generation_comparison(rows: list[dict[str, Any]], current_gen: str) -> dict[str, Any]:
    """Compare performance metrics across rule generations (Before vs After applied proposals)."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for d in rows:
        gen = str(d.get("rule_generation") or "gen-0").strip() or "gen-0"
        buckets.setdefault(gen, []).append(d)

    def _gen_sort_key(g: str) -> tuple[int, int, str]:
        if g.startswith("gen-"):
            rest = g[4:]
            if "-rb" in rest:
                base_s, rb_s = rest.split("-rb", 1)
                if base_s.isdigit() and rb_s.isdigit():
                    return (int(base_s), int(rb_s), g)
            elif rest.isdigit():
                return (int(rest), 0, g)
        return (999999, 0, g)

    generations: list[dict[str, Any]] = []
    for gen in sorted(buckets.keys(), key=_gen_sort_key):
        sub = buckets[gen]
        wins = 0
        losses = 0
        r_vals: list[float] = []
        caps: list[float] = []
        missed = 0
        opp_r = 0.0
        t_cnt = 0
        for d in sub:
            dt = d.get("decision_type")
            cf = d.get("counterfactual_verdict")
            live_c = next((c for c in (d.get("checkpoints") or []) if c.get("horizon_key") == "live"), None)
            mfe_r = _safe_float(live_c.get("mfe_r")) if isinstance(live_c, dict) else None
            if dt == "TRADE":
                t_cnt += 1
                r_val, _m, cap = _extract_trade_r_and_capture(d)
                if r_val is not None:
                    r_vals.append(r_val)
                if cf == "trade_win" or (r_val is not None and r_val > 0.15):
                    wins += 1
                elif cf == "trade_loss" or (r_val is not None and r_val < -0.15):
                    losses += 1
                if cap is not None and r_val is not None and r_val > 0:
                    caps.append(cap)
            elif cf in ("missed_big_move", "triggered_not_taken"):
                missed += 1
                if mfe_r is not None and mfe_r > 0:
                    opp_r += mfe_r
        t_res = wins + losses
        generations.append(
            {
                "generation": gen,
                "total_decisions": len(sub),
                "trade_count": t_cnt,
                "trade_win_rate_pct": round(100.0 * wins / t_res, 1) if t_res > 0 else None,
                "avg_r": round(sum(r_vals) / len(r_vals), 2) if r_vals else None,
                "avg_capture_pct": round(100.0 * sum(caps) / len(caps), 1) if caps else None,
                "missed_count": missed,
                "opportunity_cost_r": round(opp_r, 2),
            }
        )

    delta_vs_prev: dict[str, Any] | None = None
    if len(generations) >= 2:
        prev_g = generations[-2]
        curr_g = generations[-1]
        delta_vs_prev = {
            "from_generation": prev_g["generation"],
            "to_generation": curr_g["generation"],
            "delta_avg_r": round(curr_g["avg_r"] - prev_g["avg_r"], 2)
            if (curr_g["avg_r"] is not None and prev_g["avg_r"] is not None)
            else None,
            "delta_win_rate_pct": round(curr_g["trade_win_rate_pct"] - prev_g["trade_win_rate_pct"], 1)
            if (curr_g["trade_win_rate_pct"] is not None and prev_g["trade_win_rate_pct"] is not None)
            else None,
            "delta_capture_pct": round(curr_g["avg_capture_pct"] - prev_g["avg_capture_pct"], 1)
            if (curr_g["avg_capture_pct"] is not None and prev_g["avg_capture_pct"] is not None)
            else None,
            "delta_opportunity_cost_r": round(curr_g["opportunity_cost_r"] - prev_g["opportunity_cost_r"], 2),
        }

    return {
        "current_generation": current_gen,
        "generations": generations,
        "delta_vs_prev": delta_vs_prev,
    }


def _trigger_evolution_proposals_from_pressure(
    store: evo_store.EvolutionStore,
    *,
    oos_only: bool = True,
) -> list[dict[str, Any]]:
    """Auto-generate idempotent, L0-safe draft proposals when 3D accountability fails or recurring defects >= 2."""
    rows = store.list_decisions(oos_only=oos_only, include_checkpoints=True, limit=1000)
    if not rows:
        return []
    acc = _compute_3d_accountability(rows)
    dims = acc["dimensions"]
    defects = acc["defect_counts"]
    ev_ids = acc["evidence_ids"]

    all_props = store.list_proposals(limit=500)
    applied_map: dict[str, Any] = {}
    for p in reversed(all_props):
        if p.get("status") == "applied":
            applied_map[str(p.get("parameter_key") or "")] = p.get("proposed_value")
    rejected_pairs: set[tuple[str, str]] = set()
    for p in all_props:
        if p.get("status") == "gate_rejected":
            pk = str(p.get("parameter_key") or "")
            pv = p.get("proposed_value")
            rejected_pairs.add((pk, f"{float(pv):.6f}" if isinstance(pv, (int, float)) else str(pv)))

    def _active_val(key: str, default_val: Any) -> Any:
        return applied_map.get(key, default_val)

    candidates: list[dict[str, Any]] = []

    # 1. Under-capture ("赚少了") -> hand over to daily structure earlier & stop moving to breakeven too early
    if dims["under_capture"]["status"] == "fail" or defects["under_capture"] >= 2:
        spec_hw = evo_prop.EVOLVABLE_PARAMETER_BOUNDS["l4.main_wave_handover_r"]
        cur_hw = _active_val("l4.main_wave_handover_r", spec_hw["default_value"])
        candidates.append(
            {
                "target_layer": spec_hw["layer"],
                "category": spec_hw["category"],
                "parameter_key": "l4.main_wave_handover_r",
                "current_value": cur_hw,
                "proposed_value": 1.6,
                "title": "[战绩问责·赚少了] 提前至 1.6R 交接日线结构防守，避免主升浪过早下车",
                "rationale": (
                    f"三维问责检测到盈利单平均捕获率仅 {dims['under_capture']['avg_capture_pct']}%，"
                    f"共 {defects['under_capture']} 笔盈利单捕获率低于 45%。建议将主升浪日线交接门槛从 "
                    f"{cur_hw}R 下调至 1.6R，减少 30m 噪点截断主升段。"
                ),
                "evidence_sample_count": max(1, dims["under_capture"]["winning_trades_evaluated"]),
                "evidence_refs": ev_ids["under_capture"][:10],
            }
        )
        spec_be = evo_prop.EVOLVABLE_PARAMETER_BOUNDS["l4.be_lock_trigger_r"]
        cur_be = _active_val("l4.be_lock_trigger_r", spec_be["default_value"])
        candidates.append(
            {
                "target_layer": spec_be["layer"],
                "category": spec_be["category"],
                "parameter_key": "l4.be_lock_trigger_r",
                "current_value": cur_be,
                "proposed_value": 1.5,
                "title": "[战绩问责·赚少了] 推迟保本锁仓阈值至 1.5R，减少主升前夜被扫保本",
                "rationale": (
                    f"盈利捕获不足（{defects['under_capture']} 笔捕获率 < 45%），"
                    f"将保本移动阈值由 {cur_be}R 延后至 1.5R，为高赔率主升浪留出正常回踩空间。"
                ),
                "evidence_sample_count": max(1, dims["under_capture"]["winning_trades_evaluated"]),
                "evidence_refs": ev_ids["under_capture"][:10],
            }
        )

    # 2. Idle / Missed Big Move ("踏空") -> loosen overly rigid RR floor
    if dims["idle_opportunity"]["status"] == "fail" or defects["missed_big_move"] >= 2:
        spec_rr = evo_prop.EVOLVABLE_PARAMETER_BOUNDS["l4.min_rr_floor"]
        cur_rr = _active_val("l4.min_rr_floor", spec_rr["default_value"])
        candidates.append(
            {
                "target_layer": spec_rr["layer"],
                "category": spec_rr["category"],
                "parameter_key": "l4.min_rr_floor",
                "current_value": cur_rr,
                "proposed_value": 2.0,
                "title": "[战绩问责·踏空] 适度放宽入场盈亏比红线至 2.0x，减少高确定性主升踏空",
                "rationale": (
                    f"三维问责检测到累计机会成本 {dims['idle_opportunity']['opportunity_cost_r']:.2f}R"
                    f"（错失大行情 {defects['missed_big_move']} 次），建议在 L1/L3 强共振标的将最低盈亏比"
                    f"门槛由 {cur_rr}x 调整至 2.0x（人工审批后生效）。"
                ),
                "evidence_sample_count": max(1, defects["missed_big_move"] + defects["triggered_not_taken"]),
                "evidence_refs": ev_ids["missed_big_move"][:10],
            }
        )

    # 3. Shaken out repeatedly -> widen 30m stop ATR band
    if defects["shaken_out"] >= 2:
        spec_atr = evo_prop.EVOLVABLE_PARAMETER_BOUNDS["l4.stop_atr30m_min_band"]
        cur_atr = _active_val("l4.stop_atr30m_min_band", spec_atr["default_value"])
        candidates.append(
            {
                "target_layer": spec_atr["layer"],
                "category": spec_atr["category"],
                "parameter_key": "l4.stop_atr30m_min_band",
                "current_value": cur_atr,
                "proposed_value": 0.7,
                "title": "[战绩问责·被洗出] 放宽 30m 止损最小波动带宽至 0.7 ATR30m",
                "rationale": (
                    f"复盘归因中已出现 {defects['shaken_out']} 次 shaken_out（看对方向却被 30m 噪音洗出），"
                    f"建议将 30m 最小止损带宽由 {cur_atr} 提升至 0.7 ATR30m。"
                ),
                "evidence_sample_count": defects["shaken_out"],
                "evidence_refs": ev_ids["shaken_out"][:10],
            }
        )

    # 4. Repeated loss / thesis wrong -> calibrate L3 high-confidence anchor
    if dims["loss"]["status"] == "fail" or defects["repeated_loss_or_thesis_wrong"] >= 2:
        spec_l3 = evo_prop.EVOLVABLE_PARAMETER_BOUNDS["l3.high_confidence_prob_anchor"]
        cur_l3 = _active_val("l3.high_confidence_prob_anchor", spec_l3["default_value"])
        candidates.append(
            {
                "target_layer": spec_l3["layer"],
                "category": spec_l3["category"],
                "parameter_key": "l3.high_confidence_prob_anchor",
                "current_value": cur_l3,
                "proposed_value": 0.72,
                "title": "[战绩问责·亏损/错判] 下调 L3 高置信度主观概率锚至 0.72，抑制过度自信",
                "rationale": (
                    f"亏钱维度累计 {dims['loss']['cumulative_r']:+.2f}R，重复犯错/逻辑错判 "
                    f"{defects['repeated_loss_or_thesis_wrong']} 次。建议将 L3 高置信度校准锚点由 {cur_l3} 下调至 0.72，"
                    "提高反方证伪权重（保持既有风控边界，不采用机械停手）。"
                ),
                "evidence_sample_count": max(1, dims["loss"]["resolved_trades"]),
                "evidence_refs": ev_ids["repeated_loss_or_thesis_wrong"][:10],
            }
        )

    created_list: list[dict[str, Any]] = []
    for cand in candidates:
        pk = str(cand["parameter_key"])
        cv = cand["current_value"]
        pv = cand["proposed_value"]
        if isinstance(cv, (int, float)) and isinstance(pv, (int, float)) and abs(float(cv) - float(pv)) < 1e-6:
            continue
        pair_key = (pk, f"{float(pv):.6f}" if isinstance(pv, (int, float)) else str(pv))
        if pair_key in rejected_pairs:
            continue
        prop, inserted = store.save_proposal_dedup(
            {
                **cand,
                "status": "draft",
            }
        )
        if inserted:
            created_list.append(prop)
    return created_list


def _build_evolution_challenges(
    store: evo_store.EvolutionStore,
    *,
    oos_only: bool = True,
) -> list[dict[str, Any]]:
    """Build pre-decision accountability challenges from unresolved 3D red lights and open proposals."""
    rows = store.list_decisions(oos_only=oos_only, include_checkpoints=True, limit=1000)
    acc = _compute_3d_accountability(rows)
    dims = acc["dimensions"]
    open_props = [
        p
        for p in store.list_proposals(limit=100)
        if p.get("status") in ("draft", "verified", "approved")
    ]
    prop_by_key = {str(p.get("parameter_key") or ""): p for p in open_props}

    challenges: list[dict[str, Any]] = []
    if dims["loss"]["status"] == "fail":
        p = prop_by_key.get("l3.high_confidence_prob_anchor")
        challenges.append(
            {
                "id": "challenge_loss",
                "dimension": "loss",
                "severity": "fail",
                "title": "亏钱 / 重复犯错红灯质询",
                "prompt": (
                    f"{dims['loss']['diagnosis']} 本次决策与历史失败案例的本质区别是什么？"
                    "若逻辑证伪，明确哪一条 L1/L2 指标将第一时间推翻结论？"
                ),
                "linked_proposal_id": p["proposal_id"] if p else None,
            }
        )
    if dims["idle_opportunity"]["status"] == "fail":
        p = prop_by_key.get("l4.min_rr_floor")
        challenges.append(
            {
                "id": "challenge_idle",
                "dimension": "idle_opportunity",
                "severity": "fail",
                "title": "踏空 / 过度保守红灯质询",
                "prompt": (
                    f"{dims['idle_opportunity']['diagnosis']} 若本次准备选 NO_TRADE/WATCH，"
                    "请正面说明是真正的结构未确认，还是因恐高/过度苛求盈亏比导致的又一次踏空？"
                ),
                "linked_proposal_id": p["proposal_id"] if p else None,
            }
        )
    if dims["under_capture"]["status"] == "fail":
        p = prop_by_key.get("l4.main_wave_handover_r") or prop_by_key.get("l4.be_lock_trigger_r")
        challenges.append(
            {
                "id": "challenge_under_capture",
                "dimension": "under_capture",
                "severity": "fail",
                "title": "赚少了 / 主升捕获不足红灯质询",
                "prompt": (
                    f"{dims['under_capture']['diagnosis']} 本次若做 TRADE，"
                    "明确主升离开段何时交接给日线结构防守，避免 30m 波动再次洗掉大肉。"
                ),
                "linked_proposal_id": p["proposal_id"] if p else None,
            }
        )
    return challenges


# ---------------------------------------------------------------------------
# 6. Forward OOS Scorecard
# ---------------------------------------------------------------------------

def compute_decision_scorecard(
    *,
    oos_only: bool = True,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Compute forward-looking decision scorecard, 3D accountability, drift warning, generation A/B, and pending queue."""
    store = evo_store.get_evolution_store(db_path=db_path)
    rows = store.list_decisions(oos_only=oos_only, include_checkpoints=True, limit=1000)

    by_type = {"TRADE": 0, "NO_TRADE": 0, "WATCH": 0}
    by_status: dict[str, int] = {}
    cf_counts: dict[str, int] = {}
    matrix_2d: dict[str, dict[str, int]] = {}

    trade_r_values: list[float] = []
    with_recall = 0
    distilled_count = 0

    for d in rows:
        dt = d["decision_type"]
        if dt in by_type:
            by_type[dt] += 1
        st = d["status"]
        by_status[st] = by_status.get(st, 0) + 1
        cf = d["counterfactual_verdict"]
        cf_counts[cf] = cf_counts.get(cf, 0) + 1

        if d.get("recalled_episode_ids"):
            with_recall += 1
        if d.get("distilled_episode_id"):
            distilled_count += 1

        tv = d.get("thesis_verdict")
        ev = d.get("timing_execution_verdict")
        if tv and ev:
            matrix_2d.setdefault(tv, {})
            matrix_2d[tv][ev] = matrix_2d[tv].get(ev, 0) + 1

        if dt == "TRADE":
            r_val, _mfe, _cap = _extract_trade_r_and_capture(d)
            if r_val is not None:
                trade_r_values.append(r_val)

    trade_wins = cf_counts.get("trade_win", 0)
    trade_losses = cf_counts.get("trade_loss", 0)
    trade_resolved = trade_wins + trade_losses
    trade_win_rate = round(100.0 * trade_wins / trade_resolved, 1) if trade_resolved > 0 else None
    trade_avg_r = round(sum(trade_r_values) / len(trade_r_values), 2) if trade_r_values else None

    restraint_ok = cf_counts.get("correct_restraint", 0)
    missed_big = cf_counts.get("missed_big_move", 0)
    no_trade_resolved = restraint_ok + missed_big
    restraint_rate = round(100.0 * restraint_ok / no_trade_resolved, 1) if no_trade_resolved > 0 else None
    missed_rate = round(100.0 * missed_big / no_trade_resolved, 1) if no_trade_resolved > 0 else None

    pending_queue = _build_pending_review_queue(store, oos_only=oos_only)
    accountability_3d = _compute_3d_accountability(rows)
    regime_drift_warning = _compute_regime_drift_warning(rows)
    gen_info = get_current_rule_generation(store)
    generation_comparison = _compute_generation_comparison(rows, gen_info["generation"])
    open_proposals_count = sum(
        1
        for p in store.list_proposals(limit=200)
        if p.get("status") in ("draft", "verified", "approved")
    )

    return {
        "generated_at_utc": utc_now_iso(),
        "oos_start_date": OOS_START_DATE,
        "oos_only": oos_only,
        "current_rule_generation": gen_info["generation"],
        "open_evolution_proposals_count": open_proposals_count,
        "total_decisions": len(rows),
        "by_type": by_type,
        "by_status": by_status,
        "counterfactual_counts": cf_counts,
        "trade_metrics": {
            "total": by_type["TRADE"],
            "wins": trade_wins,
            "losses": trade_losses,
            "resolved": trade_resolved,
            "win_rate_pct": trade_win_rate,
            "avg_r": trade_avg_r,
        },
        "no_trade_metrics": {
            "total": by_type["NO_TRADE"],
            "correct_restraint": restraint_ok,
            "missed_big_move": missed_big,
            "inconclusive": cf_counts.get("inconclusive", 0),
            "resolved": no_trade_resolved,
            "restraint_accuracy_pct": restraint_rate,
            "missed_rate_pct": missed_rate,
        },
        "watch_metrics": {
            "total": by_type["WATCH"],
            "promoted": cf_counts.get("watch_promoted", 0),
            "triggered_not_taken": cf_counts.get("triggered_not_taken", 0),
            "expired": cf_counts.get("watch_expired", 0),
        },
        "accountability_3d": accountability_3d,
        "regime_drift_warning": regime_drift_warning,
        "generation_comparison": generation_comparison,
        "attribution_matrix_2d": matrix_2d,
        "feedback_loop_metrics": {
            "decisions_with_pre_recall": with_recall,
            "pre_recall_coverage_pct": round(100.0 * with_recall / len(rows), 1) if rows else 0.0,
            "distilled_episodes_count": distilled_count,
            "reviewed_count": by_status.get("reviewed", 0),
        },
        "pending_review_count": len(pending_queue),
        "pending_review_queue": pending_queue,
    }


def list_decisions(
    *,
    decision_type: str | None = None,
    status: str | None = None,
    symbol: str | None = None,
    sector_theme: str | None = None,
    needs_review: bool | None = None,
    oos_only: bool = False,
    limit: int = 100,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    store = evo_store.get_evolution_store(db_path=db_path)
    return store.list_decisions(
        decision_type=decision_type,
        status=status,
        symbol=symbol,
        sector_theme=sector_theme,
        needs_review=needs_review,
        oos_only=oos_only,
        include_checkpoints=True,
        limit=limit,
    )


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def _print_output(payload: Any, as_json: bool) -> None:
    indent = 2 if as_json else None
    print(json.dumps(payload, ensure_ascii=False, indent=indent, default=str))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Forward-looking Decision (TRADE/NO_TRADE/WATCH) -> Verify -> Review -> Memory Loop CLI"
    )
    parser.add_argument("--db-path", default=None, help="Override evolution.db path")
    sub = parser.add_subparsers(dest="command", required=True)

    # brief
    p_brief = sub.add_parser("brief", help="Pre-decision recall of episodic memory & historical stats")
    p_brief.add_argument("symbol", help="Target symbol, e.g. BZ=F, NVDA, I0")
    p_brief.add_argument("--market", default=None)
    p_brief.add_argument("--asset-class", default=None)
    p_brief.add_argument("--sector", default="")
    p_brief.add_argument("--direction", default="neutral", choices=list(VALID_DIRECTIONS))
    p_brief.add_argument("--structure", default="")
    p_brief.add_argument("--top-k", type=int, default=5)
    p_brief.add_argument("--no-record-recall", action="store_true")
    p_brief.add_argument("--json", action="store_true")

    # record
    p_rec = sub.add_parser("record", help="Freeze an immutable TRADE / NO_TRADE / WATCH decision")
    p_rec.add_argument("symbol")
    p_rec.add_argument("--type", required=True, choices=list(VALID_DECISION_TYPES), dest="decision_type")
    p_rec.add_argument("--direction", default="neutral", choices=list(VALID_DIRECTIONS))
    p_rec.add_argument("--market", default=None)
    p_rec.add_argument("--asset-class", default=None)
    p_rec.add_argument("--sector", default="")
    p_rec.add_argument("--confidence", default="medium", choices=list(VALID_CONFIDENCES))
    p_rec.add_argument("--reason-tag", default="")
    p_rec.add_argument("--reason", default="")
    p_rec.add_argument("--thesis", default="")
    p_rec.add_argument("--anchor-price", type=float, default=None)
    p_rec.add_argument("--planned-entry", type=float, default=None)
    p_rec.add_argument("--planned-stop", type=float, default=None)
    p_rec.add_argument("--planned-target", type=float, default=None)
    p_rec.add_argument("--trigger", action="append", default=[])
    p_rec.add_argument("--invalidation", action="append", default=[])
    p_rec.add_argument("--live", action="store_true", help="Fetch live dual-timeframe Chanlun snapshot")
    p_rec.add_argument("--evolution-response", default="", help="Response to unresolved pre-decision challenges")
    p_rec.add_argument("--linked-position-id", default=None)
    p_rec.add_argument("--parent-decision-id", default=None)
    p_rec.add_argument("--decided-at", default=None)
    p_rec.add_argument("--json", action="store_true")

    # verify
    p_ver = sub.add_parser("verify", help="Verify active decisions against real prices & triggers")
    p_ver.add_argument("--decision-id", default=None)
    p_ver.add_argument("--as-of", default=None, help="YYYY-MM-DD override")
    p_ver.add_argument("--dry-run", action="store_true")
    p_ver.add_argument("--json", action="store_true")

    # review
    p_rev = sub.add_parser("review", help="Submit 2D review and distill into episodic_memory")
    p_rev.add_argument("decision_id")
    p_rev.add_argument("--thesis", required=True, choices=list(VALID_THESIS_VERDICTS))
    p_rev.add_argument("--timing", required=True, choices=list(VALID_TIMING_VERDICTS))
    p_rev.add_argument("--note", default="")
    p_rev.add_argument("--realized-r", type=float, default=None, help="Actual realized R multiple (for capture_ratio)")
    p_rev.add_argument("--counterfactual", default=None)
    p_rev.add_argument("--no-distill", action="store_true")
    p_rev.add_argument("--json", action="store_true")

    # scorecard
    p_sc = sub.add_parser("scorecard", help="Show OOS decision scorecard & pending review queue")
    p_sc.add_argument("--all-samples", action="store_true", help="Include pre-2026-12-02 records")
    p_sc.add_argument("--json", action="store_true")

    # list
    p_ls = sub.add_parser("list", help="List decisions")
    p_ls.add_argument("--type", default=None, choices=list(VALID_DECISION_TYPES), dest="decision_type")
    p_ls.add_argument("--status", default=None)
    p_ls.add_argument("--symbol", default=None)
    p_ls.add_argument("--needs-review", action="store_true")
    p_ls.add_argument("--limit", type=int, default=50)
    p_ls.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    db_path = args.db_path

    if args.command == "brief":
        res = build_pre_decision_brief(
            args.symbol,
            market=args.market,
            asset_class=args.asset_class,
            sector_theme=args.sector,
            direction=args.direction,
            structure_pattern=args.structure,
            top_k=args.top_k,
            record_recall=not args.no_record_recall,
            db_path=db_path,
        )
        _print_output(res, args.json)
        return 0

    if args.command == "record":
        res = record_decision(
            args.symbol,
            args.decision_type,
            direction=args.direction,
            market=args.market,
            asset_class=args.asset_class,
            sector_theme=args.sector,
            confidence=args.confidence,
            reason_tag=args.reason_tag,
            reason_summary=args.reason,
            thesis_summary=args.thesis,
            anchor_price=args.anchor_price,
            planned_entry=args.planned_entry,
            planned_stop=args.planned_stop,
            planned_target=args.planned_target,
            trigger_conditions=args.trigger,
            invalidation_conditions=args.invalidation,
            fetch_live=args.live,
            evolution_response=args.evolution_response,
            linked_position_id=args.linked_position_id,
            parent_decision_id=args.parent_decision_id,
            decided_at_utc=args.decided_at,
            db_path=db_path,
        )
        _print_output(res, args.json)
        return 0

    if args.command == "verify":
        res = verify_decisions(
            decision_id=args.decision_id,
            as_of_date=args.as_of,
            db_path=db_path,
            dry_run=args.dry_run,
        )
        _print_output(res, args.json)
        return 0

    if args.command == "review":
        res = review_decision(
            args.decision_id,
            thesis_verdict=args.thesis,
            timing_execution_verdict=args.timing,
            review_note=args.note,
            realized_r=args.realized_r,
            counterfactual_override=args.counterfactual,
            distill_episode=not args.no_distill,
            db_path=db_path,
        )
        _print_output(res, args.json)
        return 0

    if args.command == "scorecard":
        res = compute_decision_scorecard(oos_only=not args.all_samples, db_path=db_path)
        _print_output(res, args.json)
        return 0

    if args.command == "list":
        res = list_decisions(
            decision_type=args.decision_type,
            status=args.status,
            symbol=args.symbol,
            needs_review=True if args.needs_review else None,
            limit=args.limit,
            db_path=db_path,
        )
        _print_output({"count": len(res), "decisions": res}, args.json)
        return 0

    return 1


__all__ = [
    "DEFAULT_HORIZONS",
    "OOS_START_DATE",
    "SUGGESTED_REASON_TAGS",
    "VALID_CONFIDENCES",
    "VALID_DECISION_TYPES",
    "VALID_DIRECTIONS",
    "VALID_THESIS_VERDICTS",
    "VALID_TIMING_VERDICTS",
    "build_pre_decision_brief",
    "compute_decision_scorecard",
    "list_decisions",
    "record_decision",
    "review_decision",
    "verify_decisions",
]

if __name__ == "__main__":
    raise SystemExit(main())
