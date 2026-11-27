"""Outer Ring: Blind-Spot Detector, Bounded Parameter Registry, L4 Verifier & Human-Gated Proposal Ledger.

Enforces three non-negotiable safety invariants:
  1. L0 constitutional invariants are strictly immutable and rejected on sight.
  2. Every tunable parameter is bounded within ``EVOLVABLE_PARAMETER_BOUNDS``.
  3. No proposal can ever auto-apply: ``draft -> verified -> approved -> applied``
     strictly requires human approval before application, and supports clean rollback.
"""
from __future__ import annotations

import math
import os
import random
import re
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

try:
    from scripts.evolution_store import (
        L0_CONSTITUTIONAL_INVARIANTS,
        EvolutionStore,
        get_evolution_store,
    )
except ImportError:
    from evolution_store import (  # type: ignore[no-redef]
        L0_CONSTITUTIONAL_INVARIANTS,
        EvolutionStore,
        get_evolution_store,
    )

try:
    from scripts import portfolio_manager
except ImportError:
    import portfolio_manager  # type: ignore[no-redef]

VALID_TARGET_LAYERS: tuple[str, ...] = ("L1", "L2", "L3", "L4")
VALID_CATEGORIES: tuple[str, ...] = (
    "l4_geometry",
    "l3_indicator",
    "l2_filter",
    "l1_diagnostic",
    "episodic_distillation",
)
VALID_PROPOSAL_STATUSES: tuple[str, ...] = (
    "draft",
    "verified",
    "gate_rejected",
    "approved",
    "applied",
    "rolled_back",
)
VALID_DECISION_ACTIONS: tuple[str, ...] = ("approve", "reject", "apply", "rollback")

FORBIDDEN_L0_KEYWORDS: tuple[str, ...] = (
    "a_share_short",
    "disable_stop_loss",
    "average_down_on_loss",
    "remove_max_dd_veto",
    "bypass_leader_exclusivity",
    "enable_rsi_mean_reversion",
)

L0_IMMUTABLE_ERROR_MSG = (
    "L0 constitutional invariants are immutable and cannot be modified by evolution proposals"
)

EVOLVABLE_PARAMETER_BOUNDS: dict[str, dict[str, Any]] = {
    "l4.be_lock_trigger_r": {
        "layer": "L4",
        "category": "l4_geometry",
        "label": "保本锁仓触发阈值",
        "unit": "x",
        "default_value": 1.0,
        "min_value": 0.8,
        "max_value": 100.0,
        "description": "浮盈达到该止损距倍数后触发止损移动至成本保本位（设为 99.0 表示关闭早保本，完全交由日线缠论结构防守）。",
    },
    "l4.pyramid_trigger_r": {
        "layer": "L4",
        "category": "l4_geometry",
        "label": "浮盈推仓触发阈值",
        "unit": "R",
        "default_value": 1.5,
        "min_value": 1.2,
        "max_value": 2.2,
        "description": "保本确认后允许发起首次浮盈加仓的最小 R 倍数门槛。",
    },
    "l4.pyramid_cushion_giveback_cap": {
        "layer": "L4",
        "category": "l4_geometry",
        "label": "推仓利润垫回吐上限",
        "unit": "ratio",
        "default_value": 0.65,
        "min_value": 0.45,
        "max_value": 0.75,
        "description": "传统保守模式下浮盈加仓允许消耗已有浮动利润垫的最大比例上限。",
    },
    "l4.pyramid_max_units": {
        "layer": "L4",
        "category": "l4_geometry",
        "label": "主升分档推仓上限倍数",
        "unit": "x",
        "default_value": 1.0,
        "min_value": 1.0,
        "max_value": 3.5,
        "description": "纯日线中枢(ZD/ZG)护航主升推仓的仓位上限倍数（1.0=不额外推仓；2.0=1x→2x；3.0=1x→2x→3x；3.5=1x→2x→3.5x）。推仓全程严禁收紧结构止损。",
    },
    "l4.main_wave_handover_r": {
        "layer": "L4",
        "category": "l4_geometry",
        "label": "主升浪日线防线交接阈值",
        "unit": "R",
        "default_value": 2.0,
        "min_value": 1.5,
        "max_value": 2.8,
        "description": "账面浮盈达到该 R 倍数且日线趋势完好时，防线由 30m 切换至日线结构止损。",
    },
    "l4.min_rr_floor": {
        "layer": "L4",
        "category": "l4_geometry",
        "label": "入场最低盈亏比红线",
        "unit": "x",
        "default_value": 2.5,
        "min_value": 1.5,
        "max_value": 3.2,
        "description": "第四层放行开仓所要求的紧凑止损下最小预期盈亏比。",
    },
    "l4.stop_atr30m_min_band": {
        "layer": "L4",
        "category": "l4_geometry",
        "label": "30m 战术止损最小波动带宽",
        "unit": "ATR30m",
        "default_value": 0.5,
        "min_value": 0.4,
        "max_value": 0.9,
        "description": "30m 战术止损距离入场位所需的最小 ATR30m 倍数，防止被日内噪音洗出。",
    },
    "l3.high_confidence_prob_anchor": {
        "layer": "L3",
        "category": "l3_indicator",
        "label": "L3 高置信度主观概率锚",
        "unit": "prob",
        "default_value": 0.80,
        "min_value": 0.70,
        "max_value": 0.85,
        "description": "第三层高置信度研究裁决对应的基准胜率/实现概率校准锚。",
    },
    "l3.medium_confidence_prob_anchor": {
        "layer": "L3",
        "category": "l3_indicator",
        "label": "L3 中置信度主观概率锚",
        "unit": "prob",
        "default_value": 0.65,
        "min_value": 0.55,
        "max_value": 0.75,
        "description": "第三层中置信度研究裁决对应的基准胜率/实现概率校准锚。",
    },
    "l1.inflection_2y_3m_bps_threshold": {
        "layer": "L1",
        "category": "l1_diagnostic",
        "label": "L1 2Y利率3M拐点冲击阈值",
        "unit": "bps",
        "default_value": 40.0,
        "min_value": 25.0,
        "max_value": 65.0,
        "description": "触发宏观二阶拐点雷达(tightening_2y_shock / easing)的 2Y 利率 3 个月变动基点阈值。",
    },
    "l2.leader_alpha_min_lookback_days": {
        "layer": "L2",
        "category": "l2_filter",
        "label": "L2 龙头相对收益最短回看窗口",
        "unit": "days",
        "default_value": 90,
        "min_value": 30,
        "max_value": 180,
        "description": "第二层筛选板块真龙头时校验相对强弱与定价权的最短交易日回看窗口。",
    },
}

_BLIND_SPOT_SPECS: dict[str, dict[str, str]] = {
    "shaken_out_30m_noise": {
        "target_layer": "L4",
        "recommended_parameter_key": "l4.stop_atr30m_min_band",
        "recommended_action": (
            "审查 l4.stop_atr30m_min_band 与 l4.main_wave_handover_r，减少 30m 正常波动导致的过早洗出。"
        ),
    },
    "premature_profit_taking": {
        "target_layer": "L4",
        "recommended_parameter_key": "l4.main_wave_handover_r",
        "recommended_action": (
            "审查 l4.main_wave_handover_r，在日线离开段未背驰时更早交接至日线结构防线以守住主升浪。"
        ),
    },
    "l3_thesis_falsified": {
        "target_layer": "L3",
        "recommended_parameter_key": "custom.l3_leading_indicator",
        "recommended_action": (
            "为反复出现逻辑证伪的板块补充可量化的 L3 领先证伪指标与红队 Pre-Mortem 核验项。"
        ),
    },
    "l1_regime_headwind": {
        "target_layer": "L1",
        "recommended_parameter_key": "l1.inflection_2y_3m_bps_threshold",
        "recommended_action": (
            "沉淀 L1 宏观逆风情景记忆案例，并复核 L1 利率/信贷拐点预警阈值。"
        ),
    },
    "l4_chased_extended": {
        "target_layer": "L4",
        "recommended_parameter_key": "l4.min_rr_floor",
        "recommended_action": (
            "复核 l4.min_rr_floor 与远离中枢追高约束，拒绝在 30m 结构未成型时硬追日线噪点。"
        ),
    },
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")  # noqa: UP017


def _normalize_guard_text(text: str) -> str:
    return re.sub(r"[\s\-]+", "_", str(text or "").strip().lower())


def _assert_l0_immutable(
    *,
    target_layer: str,
    parameter_key: str = "",
    title: str = "",
    rationale: str = "",
) -> None:
    """Reject any proposal attempting to touch L0 or L0 constitutional invariants."""
    if str(target_layer or "").strip().upper() == "L0":
        raise ValueError(L0_IMMUTABLE_ERROR_MSG)

    forbidden_tokens: set[str] = {_normalize_guard_text(k) for k in FORBIDDEN_L0_KEYWORDS}
    if isinstance(L0_CONSTITUTIONAL_INVARIANTS, (dict, list, tuple, set, frozenset)):
        for k in L0_CONSTITUTIONAL_INVARIANTS:
            norm_k = _normalize_guard_text(str(k))
            if norm_k:
                forbidden_tokens.add(norm_k)

    combined = " ".join(
        [
            _normalize_guard_text(parameter_key),
            _normalize_guard_text(title),
            _normalize_guard_text(rationale),
        ]
    )
    for kw in forbidden_tokens:
        if kw and kw in combined:
            raise ValueError(L0_IMMUTABLE_ERROR_MSG)


def _validate_parameter_and_value(
    *,
    target_layer: str,
    category: str,
    parameter_key: str,
    proposed_value: Any,
) -> Any:
    key = str(parameter_key or "").strip()
    if not key:
        raise ValueError("parameter_key must be a non-empty string")

    if key in EVOLVABLE_PARAMETER_BOUNDS:
        spec = EVOLVABLE_PARAMETER_BOUNDS[key]
        if target_layer != spec["layer"]:
            raise ValueError(
                f"parameter_key {key!r} belongs to layer {spec['layer']!r}, got target_layer={target_layer!r}"
            )
        if isinstance(proposed_value, bool) or not isinstance(proposed_value, (int, float)):
            raise ValueError(
                f"proposed_value for bounded parameter {key!r} must be numeric, got {proposed_value!r}"
            )
        val = float(proposed_value)
        lo = float(spec["min_value"])
        hi = float(spec["max_value"])
        if val < lo or val > hi:
            raise ValueError(
                f"proposed_value={val} for {key!r} is outside allowed bounds [{lo}, {hi}]"
            )
        return round(val) if isinstance(spec["default_value"], int) else round(val, 6)

    if key.startswith("custom.") and category in {"l3_indicator", "episodic_distillation"}:
        if proposed_value is None or (isinstance(proposed_value, str) and not proposed_value.strip()):
            raise ValueError(f"proposed_value for qualitative key {key!r} cannot be empty")
        return proposed_value

    raise ValueError(
        f"Unknown or unbounded parameter_key {key!r}; must be in EVOLVABLE_PARAMETER_BOUNDS "
        "or a 'custom.*' key with category in ('l3_indicator', 'episodic_distillation')"
    )


def _load_all_positions_safe(portfolio_dir: str | None) -> list[dict[str, Any]]:
    try:
        return portfolio_manager.load_positions(portfolio_dir=portfolio_dir)
    except (OSError, ValueError, RuntimeError, portfolio_manager.PortfolioError):
        return []


def _load_closed_positions_safe(portfolio_dir: str | None) -> list[dict[str, Any]]:
    try:
        return portfolio_manager.load_positions(portfolio_dir=portfolio_dir, status="closed")
    except (OSError, ValueError, RuntimeError, portfolio_manager.PortfolioError):
        return []


def _load_opportunities_safe(portfolio_dir: str | None, limit: int = 2000) -> list[dict[str, Any]]:
    try:
        return portfolio_manager.load_opportunities(portfolio_dir=portfolio_dir, limit=limit)
    except (OSError, ValueError, RuntimeError, portfolio_manager.PortfolioError):
        return []


def detect_recurring_blind_spots(
    *,
    portfolio_dir: str | None = None,
    db_path: str | None = None,
    min_occurrences: int = 3,
    min_distinct_symbols: int = 2,
) -> list[dict[str, Any]]:
    """Scan closed trades and shadow opportunities for recurring cross-symbol failure modes.

    Read-only detector: never creates or applies proposals automatically.
    """
    _ = db_path  # Reserved for future cross-referencing against evolution_store.
    closed_positions = _load_closed_positions_safe(portfolio_dir)
    opportunities = _load_opportunities_safe(portfolio_dir)

    buckets: dict[str, dict[str, Any]] = {}

    def _record_hit(
        pattern_key: str,
        symbol: str,
        r_impact: float,
        evidence_ref: str,
    ) -> None:
        if pattern_key not in _BLIND_SPOT_SPECS:
            return
        bucket = buckets.setdefault(
            pattern_key,
            {
                "occurrences": 0,
                "symbols": set(),
                "total_r_impact": 0.0,
                "evidence_refs": [],
            },
        )
        bucket["occurrences"] += 1
        norm_sym = str(symbol or "").strip().upper()
        if norm_sym:
            bucket["symbols"].add(norm_sym)
        bucket["total_r_impact"] += float(r_impact)
        if evidence_ref:
            bucket["evidence_refs"].append(evidence_ref)

    for pos in closed_positions:
        tag = str(pos.get("attribution_tag") or "").strip().lower()
        if tag in _BLIND_SPOT_SPECS:
            raw_r = pos.get("campaign_r_multiple")
            if raw_r is None:
                raw_r = pos.get("r_multiple")
            r_val = float(raw_r) if raw_r is not None else 0.0
            pos_id = str(pos.get("position_id") or pos.get("id") or "").strip()
            ref = f"position:{pos_id}" if pos_id else f"symbol:{pos.get('symbol', '')}"
            _record_hit(tag, str(pos.get("symbol") or ""), r_val, ref)

    opp_kind_map = {
        "shaken_out": "shaken_out_30m_noise",
        "premature_exit": "premature_profit_taking",
    }
    for opp in opportunities:
        kind = str(opp.get("kind") or "").strip().lower()
        mapped = opp_kind_map.get(kind)
        if not mapped:
            continue
        raw_missed_r = opp.get("hypothetical_r")
        if raw_missed_r is None:
            raw_missed_r = opp.get("missed_r")
        if raw_missed_r is None:
            raw_missed_r = opp.get("r_multiple")
        # Opportunity cost is represented as negative R drag if positive missed R was recorded.
        r_drag = -abs(float(raw_missed_r)) if raw_missed_r is not None else 0.0
        opp_id = str(opp.get("opportunity_id") or opp.get("id") or "").strip()
        ref = f"opportunity:{opp_id}" if opp_id else f"opportunity_symbol:{opp.get('symbol', '')}"
        _record_hit(mapped, str(opp.get("symbol") or ""), r_drag, ref)

    findings: list[dict[str, Any]] = []
    for pattern_key, bucket in buckets.items():
        spec = _BLIND_SPOT_SPECS[pattern_key]
        occ = int(bucket["occurrences"])
        syms = sorted(bucket["symbols"])
        distinct_cnt = len(syms)
        meets = occ >= int(min_occurrences) and distinct_cnt >= int(min_distinct_symbols)
        findings.append(
            {
                "pattern_key": pattern_key,
                "target_layer": spec["target_layer"],
                "occurrences": occ,
                "distinct_symbols": distinct_cnt,
                "symbols": syms,
                "total_r_impact": round(float(bucket["total_r_impact"]), 4),
                "recommended_parameter_key": spec["recommended_parameter_key"],
                "recommended_action": spec["recommended_action"],
                "evidence_refs": list(bucket["evidence_refs"]),
                "meets_threshold": meets,
            }
        )

    findings.sort(key=lambda item: (not item["meets_threshold"], -item["occurrences"], item["total_r_impact"]))
    return findings


def get_applied_overrides_only(db_path: str | None = None) -> dict[str, dict[str, Any]]:
    """Return ONLY validated, explicitly approved & applied parameter overrides."""
    store: EvolutionStore = get_evolution_store(db_path)
    applied = store.list_proposals(status="applied", limit=500)
    applied.sort(
        key=lambda p: (
            str(p.get("applied_at_utc") or ""),
            str(p.get("updated_at_utc") or ""),
            str(p.get("proposal_id") or ""),
        )
    )
    overrides: dict[str, dict[str, Any]] = {}
    for prop in applied:
        if str(prop.get("status") or "").strip().lower() != "applied":
            continue
        approved_at = str(prop.get("approved_at_utc") or "").strip()
        if not approved_at:
            continue
        key = str(prop.get("parameter_key") or "").strip()
        if key not in EVOLVABLE_PARAMETER_BOUNDS:
            continue
        spec = EVOLVABLE_PARAMETER_BOUNDS[key]
        raw_val = prop.get("proposed_value")
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            continue
        fval = float(raw_val)
        if not math.isfinite(fval):
            continue
        lo = float(spec["min_value"])
        hi = float(spec["max_value"])
        if fval < lo or fval > hi:
            continue
        val: int | float = round(fval) if isinstance(spec["default_value"], int) else round(fval, 6)
        overrides[key] = {
            "value": val,
            "proposal_id": str(prop.get("proposal_id") or ""),
            "applied_at_utc": prop.get("applied_at_utc"),
            "approved_at_utc": approved_at,
            "source": "applied_proposal",
        }
    return overrides


def get_active_parameter_overrides(db_path: str | None = None) -> dict[str, Any]:
    """Return effective parameter map combining registry defaults with validated applied proposals."""
    effective: dict[str, Any] = {
        key: spec["default_value"] for key, spec in EVOLVABLE_PARAMETER_BOUNDS.items()
    }
    applied = get_applied_overrides_only(db_path=db_path)
    for key, entry in applied.items():
        effective[key] = entry["value"]
    return effective


def get_effective_parameter_profile(db_path: str | None = None) -> dict[str, dict[str, Any]]:
    """Return full parameter profile with defaults, bounds, source, and active proposal_id."""
    applied = get_applied_overrides_only(db_path=db_path)
    profile: dict[str, dict[str, Any]] = {}
    for key, spec in EVOLVABLE_PARAMETER_BOUNDS.items():
        applied_entry = applied.get(key)
        profile[key] = {
            "value": applied_entry["value"] if applied_entry is not None else spec["default_value"],
            "default_value": spec["default_value"],
            "min_value": spec["min_value"],
            "max_value": spec["max_value"],
            "label": spec["label"],
            "layer": spec["layer"],
            "source": "applied_proposal" if applied_entry is not None else "default",
            "proposal_id": applied_entry["proposal_id"] if applied_entry is not None else None,
        }
    return profile


def create_proposal(
    *,
    target_layer: str,
    category: str,
    title: str,
    rationale: str,
    parameter_key: str,
    proposed_value: Any,
    current_value: Any = None,
    evidence_refs: list[str] | tuple[str, ...] | None = None,
    evidence_sample_count: int = 0,
    db_path: str | None = None,
    deduplicate_open: bool = False,
) -> dict[str, Any]:
    """Validate L0 immutability and parameter bounds, then save a draft proposal."""
    _assert_l0_immutable(
        target_layer=target_layer,
        parameter_key=parameter_key,
        title=title,
        rationale=rationale,
    )

    norm_layer = str(target_layer or "").strip().upper()
    if norm_layer not in VALID_TARGET_LAYERS:
        raise ValueError(
            f"Invalid target_layer={target_layer!r}; must be one of {list(VALID_TARGET_LAYERS)}"
        )
    norm_category = str(category or "").strip().lower()
    if norm_category not in VALID_CATEGORIES:
        raise ValueError(
            f"Invalid category={category!r}; must be one of {list(VALID_CATEGORIES)}"
        )
    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("title must be a non-empty string")
    clean_rationale = str(rationale or "").strip()
    if not clean_rationale:
        raise ValueError("rationale must be a non-empty string")

    clean_key = str(parameter_key or "").strip()
    validated_proposed = _validate_parameter_and_value(
        target_layer=norm_layer,
        category=norm_category,
        parameter_key=clean_key,
        proposed_value=proposed_value,
    )

    if current_value is None:
        overrides = get_active_parameter_overrides(db_path=db_path)
        if clean_key in overrides:
            current_value = overrides[clean_key]
        elif clean_key in EVOLVABLE_PARAMETER_BOUNDS:
            current_value = EVOLVABLE_PARAMETER_BOUNDS[clean_key]["default_value"]

    refs = [str(x).strip() for x in (evidence_refs or []) if str(x).strip()]
    sample_cnt = max(0, int(evidence_sample_count or 0), len(refs))
    now = _utc_now_iso()
    proposal_id = f"prop-{norm_layer.lower()}-{uuid.uuid4().hex[:10]}"

    record: dict[str, Any] = {
        "proposal_id": proposal_id,
        "target_layer": norm_layer,
        "category": norm_category,
        "title": clean_title,
        "rationale": clean_rationale,
        "parameter_key": clean_key,
        "current_value": current_value,
        "proposed_value": validated_proposed,
        "status": "draft",
        "evidence_sample_count": sample_cnt,
        "evidence_refs": refs,
        "verification_report": {},
        "gate_passed": False,
        "reviewer_note": "",
        "created_at_utc": now,
        "updated_at_utc": now,
        "approved_at_utc": None,
        "applied_at_utc": None,
    }
    store = get_evolution_store(db_path)
    if deduplicate_open:
        saved, created = store.save_proposal_dedup(record)
        if not created:
            saved = dict(saved)
            saved["deduplicated"] = True
        return saved
    return store.upsert_proposal(record)


def _compute_max_drawdown_r(r_series: list[float]) -> float:
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in r_series:
        cum += float(r)
        peak = max(peak, cum)
        dd = peak - cum
        max_dd = max(max_dd, dd)
    return round(max_dd, 4)


def _collect_resolvable_evidence_ids(
    portfolio_dir: str | None,
    store: EvolutionStore,
) -> set[str]:
    """Collect real resolvable record identifiers across portfolio and evolution stores."""
    resolvable: set[str] = set()
    for pos in _load_all_positions_safe(portfolio_dir):
        pos_id = str(pos.get("position_id") or pos.get("id") or "").strip()
        if pos_id:
            resolvable.add(pos_id)
            resolvable.add(f"position:{pos_id}")
    for opp in _load_opportunities_safe(portfolio_dir, limit=2000):
        opp_id = str(opp.get("opportunity_id") or opp.get("id") or "").strip()
        if opp_id:
            resolvable.add(opp_id)
            resolvable.add(f"opportunity:{opp_id}")
    for ep in store.list_episodes(active_only=False, limit=2000):
        ep_id = str(ep.get("episode_id") or "").strip()
        if ep_id:
            resolvable.add(ep_id)
            resolvable.add(f"episode:{ep_id}")
    for pred in store.list_l3_predictions(limit=2000):
        pred_id = str(pred.get("prediction_id") or "").strip()
        if pred_id:
            resolvable.add(pred_id)
            resolvable.add(f"prediction:{pred_id}")
            resolvable.add(f"l3_prediction:{pred_id}")
    return resolvable


def _resolve_evidence_refs(
    raw_refs: list[Any] | tuple[Any, ...] | None,
    resolvable_ids: set[str],
) -> tuple[list[str], list[str]]:
    seen: set[str] = set()
    resolved: list[str] = []
    unresolved: list[str] = []
    for raw in raw_refs or []:
        ref = str(raw).strip()
        if not ref or ref in seen:
            continue
        seen.add(ref)
        if ref in resolvable_ids:
            resolved.append(ref)
        else:
            unresolved.append(ref)
    return resolved, unresolved


def _safe_optional_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        fv = float(val)
        return fv if math.isfinite(fv) else None
    except (TypeError, ValueError):
        return None


def _compute_position_planned_rr(pos: dict[str, Any]) -> float | None:
    explicit = _safe_optional_float(pos.get("planned_rr"))
    if explicit is not None and explicit > 0:
        return explicit
    entry = _safe_optional_float(pos.get("initial_entry_price")) or _safe_optional_float(
        pos.get("avg_entry_price")
    )
    stop = _safe_optional_float(pos.get("initial_stop_30m")) or _safe_optional_float(
        pos.get("tactical_stop_30m")
    )
    target = _safe_optional_float(pos.get("target_price"))
    direction = str(pos.get("direction") or "").strip().lower()
    if entry is None or stop is None or target is None or direction not in {"long", "short"}:
        return None
    if direction == "long":
        risk = entry - stop
        reward = target - entry
    else:
        risk = stop - entry
        reward = entry - target
    if risk <= 0 or reward <= 0:
        return None
    return round(reward / risk, 4)


def _build_l4_chronological_records(
    closed_positions: list[dict[str, Any]],
    opportunities: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build chronologically ordered objective R & price-path telemetry records for L4 holdout."""
    records: list[dict[str, Any]] = []

    for pos in closed_positions:
        raw_r = pos.get("campaign_r_multiple")
        if raw_r is None:
            raw_r = pos.get("r_multiple")
        r_val = _safe_optional_float(raw_r)
        if r_val is None:
            continue
        ts = str(
            pos.get("closed_at_utc")
            or pos.get("updated_at_utc")
            or pos.get("opened_at_utc")
            or ""
        ).strip()
        rec_id = str(pos.get("position_id") or pos.get("id") or "")
        records.append(
            {
                "id": f"position:{rec_id}",
                "timestamp": ts,
                "r_multiple": r_val,
                "mfe_r": _safe_optional_float(pos.get("mfe_r")),
                "mae_r": _safe_optional_float(pos.get("mae_r")),
                "planned_rr": _compute_position_planned_rr(pos),
                "source": "position",
            }
        )

    for opp in opportunities:
        bf = opp.get("backfill")
        if not isinstance(bf, dict):
            continue
        horizons = bf.get("horizons")
        if not isinstance(horizons, dict):
            continue
        chosen: dict[str, Any] | None = None
        for h_key in ("90d", "30d"):
            cand = horizons.get(h_key)
            if (
                isinstance(cand, dict)
                and str(cand.get("status") or "").lower() == "resolved"
                and _safe_optional_float(cand.get("r_multiple")) is not None
            ):
                chosen = cand
                break
        if chosen is None:
            continue
        r_val = _safe_optional_float(chosen.get("r_multiple"))
        if r_val is None:
            continue
        raw_prov = opp.get("provenance")
        prov: dict[str, Any] = raw_prov if isinstance(raw_prov, dict) else {}
        ts = str(
            prov.get("anchor_date")
            or opp.get("created_at_utc")
            or opp.get("updated_at_utc")
            or ""
        ).strip()
        opp_id = str(opp.get("opportunity_id") or opp.get("id") or "")
        mfe_r = _safe_optional_float(chosen.get("mfe_r"))
        mae_r = _safe_optional_float(chosen.get("mae_r"))
        planned_rr = _safe_optional_float(opp.get("planned_rr"))
        if planned_rr is None and mfe_r is not None and mfe_r > 0:
            planned_rr = mfe_r
        records.append(
            {
                "id": f"opportunity:{opp_id}",
                "timestamp": ts,
                "r_multiple": r_val,
                "mfe_r": mfe_r,
                "mae_r": mae_r,
                "planned_rr": planned_rr,
                "source": "opportunity",
            }
        )

    records.sort(key=lambda item: (item["timestamp"], item["id"]))
    return records


def _evaluate_l4_holdout_objective(
    holdout_records: list[dict[str, Any]],
    parameter_key: str,
    current_value: float,
    proposed_value: float,
) -> tuple[list[float], list[float], float]:
    """Evaluate L4 parameter change strictly on objective holdout price-path/R telemetry.

    Never fabricates synthetic R gains from post-hoc attribution_tag strings.
    Returns ``(baseline_r, projected_r, telemetry_coverage_pct)``.
    """
    baseline_r: list[float] = []
    projected_r: list[float] = []
    telemetry_hits = 0

    for rec in holdout_records:
        r = float(rec["r_multiple"])
        mfe_r = rec.get("mfe_r")
        mae_r = rec.get("mae_r")
        planned_rr = rec.get("planned_rr")
        proj_r = r

        if parameter_key == "l4.min_rr_floor":
            if planned_rr is not None:
                telemetry_hits += 1
                if planned_rr < proposed_value:
                    proj_r = 0.0
        elif parameter_key == "l4.be_lock_trigger_r":
            if mfe_r is not None:
                telemetry_hits += 1
                # Only apply objective breakeven cap when MFE reached proposed trigger and trade ended negative.
                if mfe_r >= proposed_value and r < 0.0:
                    proj_r = 0.0
        elif parameter_key == "l4.main_wave_handover_r":
            if mfe_r is not None:
                telemetry_hits += 1
                # Without bar-by-bar 30m/daily path telemetry, do not fabricate synthetic gains.
                proj_r = r
        elif parameter_key == "l4.stop_atr30m_min_band":
            if mfe_r is not None and mae_r is not None:
                telemetry_hits += 1
                # Tightening stop below current band can conservatively convert surviving trades into -1R stops;
                # widening stop does NOT fabricate synthetic gains without intraday bar replay.
                if proposed_value < current_value and current_value > 0:
                    tightened_ratio = proposed_value / current_value
                    if mae_r <= -tightened_ratio and r > -1.0:
                        proj_r = min(r, -1.0)
        elif (
            parameter_key in {"l4.pyramid_trigger_r", "l4.pyramid_cushion_giveback_cap"}
            and mfe_r is not None
            and mae_r is not None
        ):
            telemetry_hits += 1
            # Without intraday tranche-addition bar replay, remain conservative (0 synthetic boost).
            proj_r = r

        baseline_r.append(round(r, 4))
        projected_r.append(round(proj_r, 4))

    coverage_pct = (
        round((telemetry_hits / len(holdout_records)) * 100.0, 2) if holdout_records else 0.0
    )
    return baseline_r, projected_r, coverage_pct


def _bootstrap_win_prob(
    baseline_r: list[float],
    projected_r: list[float],
    n_boot: int = 200,
    seed: int = 42,
) -> float:
    n = min(len(baseline_r), len(projected_r))
    if n == 0:
        return 0.0
    diffs = [projected_r[i] - baseline_r[i] for i in range(n)]
    rng = random.Random(seed)
    wins = 0
    for _ in range(n_boot):
        sample_sum = sum(diffs[rng.randrange(n)] for _ in range(n))
        if sample_sum >= 0.0:
            wins += 1
    return round(wins / float(n_boot), 4)


def _resolve_walkforward_desk_db(desk_db_path: str | None) -> str | None:
    """Resolve desk.db path for historical walk-forward fallback without leaking into unit tests."""
    if desk_db_path:
        resolved = os.path.abspath(str(desk_db_path))
        return resolved if os.path.exists(resolved) else None
    if "PYTEST_CURRENT_TEST" in os.environ:
        return None
    try:
        from scripts import data_store
    except ImportError:
        import data_store  # type: ignore[no-redef]
    resolved = data_store.resolve_db_path(None)
    return resolved if resolved and os.path.exists(resolved) else None


def verify_proposal(
    proposal_id: str,
    *,
    portfolio_dir: str | None = None,
    db_path: str | None = None,
    desk_db_path: str | None = None,
    min_sample_floor: int = 10,
) -> dict[str, Any]:
    """Run deterministic verification & survival gates on a proposal and update its status."""
    store = get_evolution_store(db_path)
    prop = store.get_proposal(str(proposal_id).strip())
    if prop is None:
        raise ValueError(f"Proposal not found: {proposal_id!r}")

    allowed_verify_statuses = ("draft", "gate_rejected", "verified")
    cur_status = str(prop.get("status") or "").strip().lower()
    if cur_status not in allowed_verify_statuses:
        raise ValueError(
            f"Cannot verify proposal in status {cur_status!r}; allowed statuses are {allowed_verify_statuses}"
        )

    _assert_l0_immutable(
        target_layer=str(prop.get("target_layer") or ""),
        parameter_key=str(prop.get("parameter_key") or ""),
        title=str(prop.get("title") or ""),
        rationale=str(prop.get("rationale") or ""),
    )

    now = _utc_now_iso()
    eff_floor = max(1, int(min_sample_floor))
    target_layer = str(prop.get("target_layer") or "")
    category = str(prop.get("category") or "").strip().lower()
    param_key = str(prop.get("parameter_key") or "")

    resolvable_ids = _collect_resolvable_evidence_ids(portfolio_dir, store)
    resolved_refs, unresolved_refs = _resolve_evidence_refs(
        prop.get("evidence_refs"), resolvable_ids
    )
    verified_evidence_count = len(resolved_refs)

    gate_checks: list[dict[str, Any]] = []
    gate_passed = False
    report: dict[str, Any] = {}

    if target_layer == "L4" and param_key in EVOLVABLE_PARAMETER_BOUNDS:
        closed_positions = _load_closed_positions_safe(portfolio_dir)
        opportunities = _load_opportunities_safe(portfolio_dir, limit=2000)
        all_records = _build_l4_chronological_records(closed_positions, opportunities)

        total_count = len(all_records)
        split_idx = int(total_count * 0.6)
        in_sample = all_records[:split_idx]
        holdout = all_records[split_idx:]
        min_holdout_floor = max(4, eff_floor // 3)
        sample_sufficient = total_count >= eff_floor and len(holdout) >= min_holdout_floor

        cur_val = float(
            prop.get("current_value")
            if prop.get("current_value") is not None
            else EVOLVABLE_PARAMETER_BOUNDS[param_key]["default_value"]
        )
        prop_val = float(prop["proposed_value"])

        used_walkforward = False
        wf_desk_db = _resolve_walkforward_desk_db(desk_db_path) if (
            category == "l4_geometry" and total_count < eff_floor
        ) else None

        if wf_desk_db is not None:
            try:
                from scripts import evolution_walkforward
            except ImportError:
                import evolution_walkforward  # type: ignore[no-redef]

            symbols_count, _, cached_signals = evolution_walkforward.get_cached_desk_signals(
                desk_db_path=wf_desk_db
            )
            if symbols_count > 0 and cached_signals:
                active_overrides = get_active_parameter_overrides(db_path=db_path)
                base_l4_params = {
                    k: float(active_overrides.get(k, EVOLVABLE_PARAMETER_BOUNDS[k]["default_value"]))
                    for k in evolution_walkforward.DEFAULT_L4_PARAMS
                }
                wf_res = evolution_walkforward.evaluate_l4_parameter_walkforward(
                    param_key,
                    prop_val,
                    signals=cached_signals,
                    base_params=base_l4_params,
                )
                used_walkforward = True
                gate_passed = bool(wf_res["gate_passed"])
                gate_checks = list(wf_res["gate_checks"])
                oos_m = wf_res["oos_metrics"]
                is_m = wf_res["is_metrics"]
                b_oos_m = wf_res["baseline_oos_metrics"]
                oos_trades = int(oos_m["trades_taken"])
                is_trades = int(is_m["trades_taken"])
                oos_delta_exp = float(wf_res["oos_delta_expectancy_r"])
                oos_delta_dd = float(wf_res["oos_delta_max_dd_r"])
                boot_win_prob = float(wf_res["oos_bootstrap_win_prob"])
                overfit_flag = bool(wf_res["overfit_flag"])
                summary = (
                    f"L4 historical walk-forward OOS verification {'PASSED' if gate_passed else 'REJECTED'}: "
                    f"symbols={symbols_count}, signals={wf_res['total_signals']}, "
                    f"IS={is_trades}, OOS={oos_trades}, "
                    f"OOS_delta_E={oos_delta_exp:+.4f}R, "
                    f"OOS_DD={b_oos_m['max_drawdown_r']:.2f}R->{oos_m['max_drawdown_r']:.2f}R, "
                    f"bootstrap_win={boot_win_prob:.1%}, overfit={overfit_flag}"
                )
                report = {
                    "verified_at_utc": now,
                    "method": "historical_walkforward_oos",
                    "verification_source": "historical_walkforward_oos",
                    "desk_db_path": wf_desk_db,
                    "symbols_count": symbols_count,
                    "split_cutoff_date": wf_res["split_cutoff_date"],
                    "sample_count": is_trades + oos_trades,
                    "in_sample_count": is_trades,
                    "holdout_sample_count": oos_trades,
                    "min_sample_floor": eff_floor,
                    "min_holdout_floor": 15,
                    "sample_sufficient": oos_trades >= 15,
                    "is_metrics": is_m,
                    "oos_metrics": oos_m,
                    "baseline_is_metrics": wf_res["baseline_is_metrics"],
                    "baseline_oos_metrics": b_oos_m,
                    "is_delta_expectancy_r": wf_res["is_delta_expectancy_r"],
                    "oos_delta_expectancy_r": oos_delta_exp,
                    "oos_bootstrap_win_prob": boot_win_prob,
                    "overfit_flag": overfit_flag,
                    "baseline_expectancy_r": b_oos_m["expectancy_r"],
                    "projected_expectancy_r": oos_m["expectancy_r"],
                    "delta_expectancy_r": oos_delta_exp,
                    "holdout_delta_expectancy_r": oos_delta_exp,
                    "baseline_max_dd_r": b_oos_m["max_drawdown_r"],
                    "projected_max_dd_r": oos_m["max_drawdown_r"],
                    "holdout_delta_max_dd_r": oos_delta_dd,
                    "bootstrap_win_prob": boot_win_prob,
                    "resolved_evidence_refs": resolved_refs,
                    "unresolved_evidence_refs": unresolved_refs,
                    "verified_evidence_count": verified_evidence_count,
                    "gate_checks": gate_checks,
                    "summary": summary,
                }

        if not used_walkforward:
            baseline_r, projected_r, telemetry_coverage_pct = _evaluate_l4_holdout_objective(
                holdout, param_key, cur_val, prop_val
            )
            holdout_count = len(holdout)
            baseline_exp = round(sum(baseline_r) / holdout_count, 4) if holdout_count > 0 else 0.0
            projected_exp = round(sum(projected_r) / holdout_count, 4) if holdout_count > 0 else 0.0
            delta_exp = round(projected_exp - baseline_exp, 4)

            baseline_dd = _compute_max_drawdown_r(baseline_r)
            projected_dd = _compute_max_drawdown_r(projected_r)
            delta_dd = round(projected_dd - baseline_dd, 4)
            dd_limit = round(baseline_dd * 1.15, 4) if baseline_dd > 0 else 0.0
            survival_ok = (projected_dd <= dd_limit) if baseline_dd > 0 else (projected_dd <= 0.0)
            expectancy_ok = delta_exp >= 0.0
            boot_win_prob = _bootstrap_win_prob(baseline_r, projected_r) if holdout_count > 0 else 0.0

            gate_checks = [
                {
                    "name": "sample_floor",
                    "passed": sample_sufficient,
                    "detail": (
                        f"total={total_count} (required>={eff_floor}), "
                        f"holdout={holdout_count} (required>={min_holdout_floor})"
                    ),
                },
                {
                    "name": "survival_max_dd_guard",
                    "passed": survival_ok,
                    "detail": f"projected_max_dd_r={projected_dd} vs limit={dd_limit} (baseline={baseline_dd})",
                },
                {
                    "name": "expectancy_non_regression",
                    "passed": expectancy_ok,
                    "detail": (
                        f"holdout_delta_expectancy_r={delta_exp:+.4f} "
                        f"(baseline={baseline_exp:+.4f} -> projected={projected_exp:+.4f})"
                    ),
                },
            ]
            gate_passed = all(c["passed"] for c in gate_checks)
            summary = (
                f"L4 chronological holdout verification {'PASSED' if gate_passed else 'REJECTED'}: "
                f"total={total_count}/{eff_floor}, holdout={holdout_count}/{min_holdout_floor}, "
                f"delta_E={delta_exp:+.4f}R, DD={baseline_dd:.2f}R->{projected_dd:.2f}R, "
                f"telemetry_cov={telemetry_coverage_pct:.1f}%, bootstrap_win={boot_win_prob:.1%}"
            )
            report = {
                "verified_at_utc": now,
                "method": "chronological_holdout_bootstrap",
                "verification_source": "live_portfolio_holdout",
                "sample_count": total_count,
                "in_sample_count": len(in_sample),
                "holdout_sample_count": holdout_count,
                "min_sample_floor": eff_floor,
                "min_holdout_floor": min_holdout_floor,
                "sample_sufficient": sample_sufficient,
                "telemetry_coverage_pct": telemetry_coverage_pct,
                "baseline_expectancy_r": baseline_exp,
                "projected_expectancy_r": projected_exp,
                "delta_expectancy_r": delta_exp,
                "holdout_delta_expectancy_r": delta_exp,
                "baseline_max_dd_r": baseline_dd,
                "projected_max_dd_r": projected_dd,
                "holdout_delta_max_dd_r": delta_dd,
                "bootstrap_win_prob": boot_win_prob,
                "resolved_evidence_refs": resolved_refs,
                "unresolved_evidence_refs": unresolved_refs,
                "verified_evidence_count": verified_evidence_count,
                "gate_checks": gate_checks,
                "summary": summary,
            }
    else:
        sample_count = verified_evidence_count
        sample_sufficient = verified_evidence_count >= eff_floor
        refs_ok = verified_evidence_count >= 1 and len(unresolved_refs) == 0
        rationale_ok = len(str(prop.get("rationale") or "").strip()) >= 20

        gate_checks = [
            {
                "name": "sample_floor",
                "passed": sample_sufficient,
                "detail": f"verified_evidence_count={verified_evidence_count}, required>={eff_floor}",
            },
            {
                "name": "evidence_refs_resolved",
                "passed": refs_ok,
                "detail": (
                    f"resolved={verified_evidence_count}, unresolved={len(unresolved_refs)} "
                    "(all refs must resolve to real records)"
                ),
            },
            {
                "name": "rationale_depth",
                "passed": rationale_ok,
                "detail": f"rationale_chars={len(str(prop.get('rationale') or '').strip())} (required>=20)",
            },
        ]
        gate_passed = all(c["passed"] for c in gate_checks)
        summary = (
            f"{target_layer} evidence-resolution audit {'PASSED' if gate_passed else 'REJECTED'}: "
            f"verified={verified_evidence_count}/{eff_floor}, unresolved={len(unresolved_refs)}"
        )
        report = {
            "verified_at_utc": now,
            "method": "evidence_resolution_audit",
            "sample_count": sample_count,
            "min_sample_floor": eff_floor,
            "sample_sufficient": sample_sufficient,
            "resolved_evidence_refs": resolved_refs,
            "unresolved_evidence_refs": unresolved_refs,
            "verified_evidence_count": verified_evidence_count,
            "baseline_expectancy_r": 0.0,
            "projected_expectancy_r": 0.0,
            "delta_expectancy_r": 0.0,
            "baseline_max_dd_r": 0.0,
            "projected_max_dd_r": 0.0,
            "bootstrap_win_prob": 1.0 if gate_passed else 0.0,
            "gate_checks": gate_checks,
            "summary": summary,
        }

    new_status = "verified" if gate_passed else "gate_rejected"
    return store.transition_proposal(
        str(prop["proposal_id"]),
        expected_statuses=allowed_verify_statuses,
        new_status=new_status,
        patch={
            "gate_passed": gate_passed,
            "evidence_sample_count": report["sample_count"],
            "verification_report": report,
            "updated_at_utc": now,
        },
    )


def decide_proposal(
    proposal_id: str,
    *,
    action: str,
    reviewer_note: str = "",
    force_override: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Advance a proposal through the strict atomic human-gated state machine.

    Allowed actions:
      - ``approve``: requires ``status == "verified"`` (or ``force_override=True`` with a
        non-empty ``reviewer_note`` when reviewing ``gate_rejected``).
      - ``reject``: allowed from ``draft | verified | gate_rejected | approved``.
      - ``apply``: STRICTLY requires ``status == "approved"`` and non-empty ``approved_at_utc``.
      - ``rollback``: STRICTLY requires ``status == "applied"``.
    """
    norm_action = str(action or "").strip().lower()
    if norm_action not in VALID_DECISION_ACTIONS:
        raise ValueError(
            f"Invalid action={action!r}; must be one of {list(VALID_DECISION_ACTIONS)}"
        )

    store = get_evolution_store(db_path)
    pid = str(proposal_id).strip()
    prop = store.get_proposal(pid)
    if prop is None:
        raise ValueError(f"Proposal not found: {proposal_id!r}")

    note = str(reviewer_note or "").strip()
    now = _utc_now_iso()

    if norm_action == "approve":
        if force_override:
            if not note:
                raise ValueError("force_override approval requires a non-empty reviewer_note")
            expected: tuple[str, ...] = ("verified", "gate_rejected")
        else:
            expected = ("verified",)
        patch: dict[str, Any] = {
            "approved_at_utc": now,
            "updated_at_utc": now,
        }
        if note:
            patch["reviewer_note"] = note
        return store.transition_proposal(
            pid,
            expected_statuses=expected,
            new_status="approved",
            patch=patch,
        )

    if norm_action == "reject":
        patch = {
            "updated_at_utc": now,
        }
        if note:
            patch["reviewer_note"] = note
        return store.transition_proposal(
            pid,
            expected_statuses=("draft", "verified", "gate_rejected", "approved"),
            new_status="gate_rejected",
            patch=patch,
        )

    if norm_action == "apply":
        if not str(prop.get("approved_at_utc") or "").strip():
            raise ValueError(
                f"Cannot apply proposal {pid!r}; explicit human approval timestamp ('approved_at_utc') is required"
            )
        _assert_l0_immutable(
            target_layer=str(prop.get("target_layer") or ""),
            parameter_key=str(prop.get("parameter_key") or ""),
            title=str(prop.get("title") or ""),
            rationale=str(prop.get("rationale") or ""),
        )
        patch = {
            "applied_at_utc": now,
            "updated_at_utc": now,
        }
        if note:
            patch["reviewer_note"] = note
        return store.transition_proposal(
            pid,
            expected_statuses=("approved",),
            new_status="applied",
            patch=patch,
        )

    # norm_action == "rollback"
    patch = {
        "updated_at_utc": now,
    }
    if note:
        patch["reviewer_note"] = note
    return store.transition_proposal(
        pid,
        expected_statuses=("applied",),
        new_status="rolled_back",
        patch=patch,
    )


__all__ = [
    "EVOLVABLE_PARAMETER_BOUNDS",
    "FORBIDDEN_L0_KEYWORDS",
    "L0_CONSTITUTIONAL_INVARIANTS",
    "L0_IMMUTABLE_ERROR_MSG",
    "VALID_CATEGORIES",
    "VALID_DECISION_ACTIONS",
    "VALID_PROPOSAL_STATUSES",
    "VALID_TARGET_LAYERS",
    "create_proposal",
    "decide_proposal",
    "detect_recurring_blind_spots",
    "get_active_parameter_overrides",
    "get_applied_overrides_only",
    "get_effective_parameter_profile",
    "verify_proposal",
]
