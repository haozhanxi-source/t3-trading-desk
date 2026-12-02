"""FastAPI gateway for the T3 Trading Desk 4-screen workbench (thin wrapper over ``scripts/``)."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import os
import re
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import Any, Literal

import data_health_check
import data_store
import decision_loop as dl
import episodic_memory as emo
import evolution_engine as evo_engine
import evolution_proposals as evo_prop
import evolution_store as evo_store
import l1_compass_scorecard
import market_snapshot
import portfolio_manager as pm
import research_archive as ra
import research_data
import scan_opportunities as so
import trade_planner as tp
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from starlette.types import ASGIApp, Receive, Scope, Send

from . import ROOT_DIR, __version__, deep_research, macro_compass
from .cache import (
    CACHE,
    TTL_MARKET_SECONDS,
    TTL_RESEARCH_SECONDS,
    TTL_SENTINEL_SECONDS,
)
from .cf_access import CloudflareAccessMiddleware
from .serializers import SafeJSONResponse, sanitize
from .symbols import search_symbols
from .tasks import (
    TERMINAL_EVENT_TYPES,
    TaskManager,
    TaskStoppingConflictError,
    compute_current_sentinel_fingerprint,
    research_cache_key,
    run_sentinel_sync,
    sentinel_cache_key,
)

logger = logging.getLogger(__name__)

CORS_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:8055",
    "http://localhost:8055",
]
SSE_HEARTBEAT_SECONDS = 15.0
TTL_FX_REFERENCE_SECONDS = 3600.0
FRONTEND_DIST = os.path.join(ROOT_DIR, "frontend", "dist")
PERIOD_PATTERN = r"^(\d+(d|wk|mo|y)|ytd|max)$"
_USD_BASE_FX_CCYS = {"CNY", "CNH", "HKD", "JPY", "CAD", "CHF", "SGD", "KRW", "TWD", "MXN", "INR"}
_CCY_BASE_FX_CCYS = {"EUR", "GBP", "AUD", "NZD"}

Direction = Literal["long", "short"]

# CLI flag names embedded in trade_planner input errors -> API field names
_PLAN_FLAG_FIELDS = {
    "--alignment-status": "alignment_status",
    "--entry": "entry_price",
    "--daily-stop": "structural_stop_daily",
    "--stop": "tactical_stop_30m",
    "--live": "live",
}


# ---------------------------------------------------------------------------
# Request models (extra="forbid": a typo'd optional risk field must fail loudly, not be ignored)
# ---------------------------------------------------------------------------
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PortfolioInitReq(_Strict):
    equity: float = 1_000_000.0
    base_currency: str = "USD"
    default_risk_per_trade_pct: float = 1.0
    max_total_open_risk_pct: float = 6.0
    max_macro_factor_risk_pct: float = 3.0
    drawdown_steps: list[dict[str, float]] | None = None
    overwrite: bool = False


class OpenPositionReq(_Strict):
    symbol: str
    direction: Direction
    sector_theme: str
    entry_price: float
    tactical_stop_30m: float
    quantity: float
    structural_stop_daily: float | None = None
    target_price: float | None = None
    leader_role: str = "sole_leader"
    co_leader_reason: str = ""
    macro_factors: list[str] | None = None
    exit_red_lines: list[str] | None = None
    contract_symbol: str | None = None
    multiplier: float | None = None
    margin_rate: float | None = None
    fx_to_account: float | None = None
    asset_class: str | None = None
    notes: str = ""
    reason: str = "initial_entry"
    enforce_macro_cap: bool = True
    allow_equity_margin: bool = False
    campaign_1r_amount: float | None = Field(default=None, gt=0)
    idempotency_key: str | None = None


class TrailStopReq(_Strict):
    new_stop_30m: float
    new_structural_stop_daily: float | None = None
    current_price: float | None = None
    reason: str = "trail_stop"
    idempotency_key: str | None = None


class TrimReq(_Strict):
    trim_price: float
    trim_quantity: float
    reason: str = "partial_take_profit"
    attribution_tag: str | None = None
    lesson_note: str = ""
    idempotency_key: str | None = None


class ScaleInPositionRequest(_Strict):
    add_quantity: float
    add_price: float
    new_stop_loss: float | None = Field(
        None, validation_alias=AliasChoices("new_stop_loss", "new_stop_30m")
    )
    fx_rate_to_base: float | None = Field(
        None, validation_alias=AliasChoices("fx_rate_to_base", "fx_to_account")
    )
    note: str = ""
    enforce_macro_cap: bool = True
    require_breakeven_lock: bool = False
    max_profit_cushion_ratio: float = Field(default=0.65, gt=0, le=1.0)
    new_daily_stop: float | None = Field(default=None, gt=0)
    max_leverage: float | None = Field(default=None, gt=0)
    idempotency_key: str | None = None


class SetStopRegimeReq(_Strict):
    regime: Literal["daily_structure", "tactical_30m"]
    new_daily_stop: float | None = Field(default=None, gt=0)
    new_stop_30m: float | None = Field(default=None, gt=0)
    current_price: float | None = Field(default=None, gt=0)
    reason: str = ""
    idempotency_key: str | None = None


class CloseReq(_Strict):
    exit_price: float
    exit_reason: str
    exit_category: str = "manual"
    update_account_equity: bool = True
    attribution_tag: str | None = None
    lesson_note: str = ""
    idempotency_key: str | None = None


class VoidReq(_Strict):
    reason: str = "误录作废"
    idempotency_key: str | None = None


class RotateNewPositionReq(_Strict):
    symbol: str
    direction: Direction
    sector_theme: str
    entry_price: float
    tactical_stop_30m: float
    quantity: float
    structural_stop_daily: float | None = None
    target_price: float | None = None
    leader_role: str = "sole_leader"
    co_leader_reason: str = ""
    macro_factors: list[str] | None = None
    exit_red_lines: list[str] | None = None
    contract_symbol: str | None = None
    multiplier: float | None = None
    margin_rate: float | None = None
    fx_to_account: float | None = None
    asset_class: str | None = None
    notes: str = ""
    reason: str = "leader_rotation_entry"
    allow_equity_margin: bool = False
    campaign_1r_amount: float | None = Field(default=None, gt=0)


class RotateReq(_Strict):
    exit_price: float
    exit_reason: str
    new_position: RotateNewPositionReq
    exit_category: str = "leader_rotation"
    enforce_macro_cap: bool = True
    attribution_tag: str | None = None
    lesson_note: str = ""
    idempotency_key: str | None = None


class LogOpportunityReq(_Strict):
    symbol: str
    market: str
    sector_theme: str
    direction: Direction
    kind: Literal["missed_entry", "shaken_out", "premature_exit", "l1_direction_call", "l1_abstention"]
    anchor_price: float = Field(gt=0)
    planned_stop_price: float = Field(gt=0)
    subsequent_extreme_price: float | None = Field(default=None, gt=0)
    root_cause_tag: str | None = None
    lesson_note: str = ""
    linked_position_id: str | None = None
    status: Literal["tracking", "reviewed"] = "tracking"
    idempotency_key: str | None = None


class CompassLogOpportunityReq(_Strict):
    kind: Literal["l1_direction_call", "l1_abstention"] = "l1_direction_call"
    card_id: str | None = None
    symbol: str | None = None
    direction: Direction | None = None
    anchor_price: float | None = Field(default=None, gt=0)
    planned_stop_price: float | None = Field(default=None, gt=0)
    note: str = ""


class UpdateOpportunityReq(_Strict):
    subsequent_extreme_price: float | None = Field(default=None, gt=0)
    status: Literal["tracking", "reviewed"] | None = None
    root_cause_tag: str | None = None
    lesson_note: str | None = None
    idempotency_key: str | None = None


class TradePlanReq(_Strict):
    symbol: str
    direction: Direction
    entry_price: float | None = None
    tactical_stop_30m: float | None = None
    structural_stop_daily: float | None = None
    target_price: float | None = None
    account_equity: float | None = None
    account_currency: str | None = None
    risk_budget_pct: float | None = None
    slot_risk_share: float = 1.0
    max_margin_pct: float = 100.0
    max_leverage: float | None = None
    tranche_weights: list[float] | str | None = None
    atr14_30m: float | None = None
    atr14_daily: float | None = None
    multiplier: float | None = None
    margin_rate: float | None = None
    allow_equity_margin: bool = False
    fx_to_account: float | None = None
    asset_class: str | None = None
    horizon_days: int = Field(90, validation_alias=AliasChoices("holding_horizon_days", "horizon_days"))
    curve_structure: str | None = None
    roll_yield_pct: float | None = None
    near_roll_yield_pct: float | None = None
    rate_diff_pct: float | None = None
    funding_ann_pct: float | None = None
    has_l1_l2: bool = Field(False, validation_alias=AliasChoices("has_l1_l2_evidence", "has_l1_l2"))
    pending_verifications: int = Field(0, validation_alias=AliasChoices("pending_verifications_count", "pending_verifications"))
    thesis_falsified: bool = False
    hedge_only: bool = False
    pair_trade: bool = Field(False, validation_alias=AliasChoices("is_pair_trade", "pair_trade"))
    pair_leg_verified: bool = False
    pair_leg_symbol: str | None = None
    min_rr: float = 2.5
    alignment_status: str | None = None
    live: bool = False
    research_direction_bias: Literal["long", "short", "neutral", "pair"] | None = Field(
        None,
        validation_alias=AliasChoices("research_direction", "research_direction_bias", "direction_bias"),
    )
    archive_market: str | None = Field(
        None, validation_alias=AliasChoices("archive_market", "market", "market_override")
    )
    l1_conviction: Literal["high", "medium"] | None = None
    l1_cycle_stage: Literal["stage1_inflection", "stage2_continuation", "stage3_crowded"] | None = None
    macro_offense_posture: Literal["offensive", "selective", "defensive_wait"] | None = None
    base_position_pct: float | None = Field(None, gt=0.0, le=100.0)
    max_position_pct: float | None = Field(None, gt=0.0, le=100.0)
    margin_of_safety: Literal["high", "medium", "low"] | None = None


class _ArchiveMarketReq(_Strict):
    market: str | None = None
    market_override: str | None = None

    def resolved_market(self) -> str | None:
        if (
            self.market is not None
            and self.market_override is not None
            and self.market.strip().upper() != self.market_override.strip().upper()
        ):
            raise HTTPException(status_code=422, detail="Conflicting market and market_override fields")
        return self.market if self.market is not None else self.market_override


class ArchiveInitReq(_ArchiveMarketReq):
    symbol: str
    name: str = ""
    subtype: str = ""
    thesis_summary: str = ""
    primary_driver: str = ""
    secondary_driver: str = ""
    layer1_primary: str | None = None
    layer1_secondary: str | None = None
    direction_bias: Literal["long", "short", "neutral", "pair"] | None = None
    confidence: str | float | None = None
    cik: str | None = None
    overwrite: bool = False


class ArchiveEvidenceReq(_ArchiveMarketReq):
    symbol: str
    items: list[dict[str, Any]]


class ArchiveStateReq(_ArchiveMarketReq):
    symbol: str
    patch: dict[str, Any] | None = None
    expected_revision: int | None = None
    direction_bias: str | None = None
    thesis_summary: str | None = None
    layer1_primary: str | None = None
    layer1_secondary: str | None = None
    layer1_drivers: dict[str, Any] | None = None
    expectation_gap: dict[str, Any] | None = None
    status: str | None = None
    confidence: str | float | None = None


class ArchiveLogReq(_ArchiveMarketReq):
    symbol: str
    entry: str


class ArchiveThesisReq(_ArchiveMarketReq):
    symbol: str = Field(..., min_length=1)
    body_md: str = Field(..., min_length=1)
    expected_revision: int = Field(..., ge=1)
    note: str = ""


class UniverseReq(_Strict):
    name: str
    description: str = ""
    symbols: list[str]
    overwrite: bool = True


class CompassScanContextReq(_Strict):
    run_id: str = ""
    direction_id: str = ""
    direction_title: str = ""
    direction: Literal["long", "short", "pair"] = "long"
    value_chain_focus: str = ""
    expected_directions: dict[str, Direction] = Field(default_factory=dict)


class ScanTaskReq(_Strict):
    universes: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    period: str = Field("3y", pattern=PERIOD_PATTERN)
    sort: Literal["tier", "none"] = Field("tier", validation_alias=AliasChoices("sort_mode", "sort"))
    refresh: bool = False
    compass_context: CompassScanContextReq | None = None


class DataHealthCheckReq(_Strict):
    universes: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    refresh: bool = False


class ResearchRefreshTaskReq(_ArchiveMarketReq):
    symbol: str
    include_macro: bool = True


class DeepResearchTaskReq(_ArchiveMarketReq):
    symbol: str = Field(..., min_length=1)
    mode: Literal["standard", "adversarial"] = "standard"
    engine: Literal["claude", "codex"] = "claude"
    focus_prompt: str = Field("", max_length=1200)
    include_macro: bool = True


class SentinelTaskReq(_Strict):
    include_watchlist: bool = False
    skip_research: bool = False
    event_window_days: int = Field(14, ge=1, le=90)


class TriggerManualVerifyReq(_ArchiveMarketReq):
    symbol: str = Field(..., min_length=1)
    trigger_id: str = Field(..., min_length=1)
    status: Literal["clear", "fired", "uncertain"]
    observed: Any = None
    observed_text: str = Field("", max_length=300)
    summary: str = Field(..., min_length=1, max_length=400)
    source_title: str = Field("", max_length=200)
    source_url: str = Field("", max_length=500)
    evidence_tier: Literal["L1", "L2", "L3", "L4"] = "L2"
    ttl_days: int = Field(7, ge=1, le=90)


class EvolutionBackfillReq(_Strict):
    dry_run: bool = False
    max_items: int = Field(default=100, ge=1, le=500)


class WalkforwardRunReq(_Strict):
    distill_episodes: bool = False
    propose_winners: bool = False


class DecisionBriefReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    symbol: str
    market: str | None = None
    asset_class: str | None = None
    sector_theme: str = ""
    direction: str = "neutral"
    structure_pattern: str = ""
    top_k: int = Field(default=5, ge=1, le=20)
    record_recall: bool = False


class RecordDecisionReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    symbol: str
    decision_type: str
    direction: str = "neutral"
    market: str | None = None
    asset_class: str | None = None
    sector_theme: str = ""
    confidence: str = "medium"
    reason_tag: str = ""
    reason_summary: str = ""
    thesis_summary: str = ""
    anchor_price: float | None = None
    planned_entry: float | None = None
    planned_stop: float | None = None
    planned_target: float | None = None
    trigger_conditions: list[str] | None = None
    invalidation_conditions: list[str] | None = None
    fetch_live: bool = False
    recalled_episode_ids: list[str] | None = None
    pre_decision_stats: dict[str, Any] | None = None
    evolution_response: str = ""
    linked_position_id: str | None = None
    parent_decision_id: str | None = None


class VerifyDecisionsReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    decision_id: str | None = None
    as_of_date: str | None = None
    dry_run: bool = False


class ReviewDecisionReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    thesis_verdict: str
    timing_execution_verdict: str
    review_note: str = ""
    realized_r: float | None = None
    counterfactual_override: str | None = None
    distill_episode: bool = True
    lesson_override: str | None = None


class CreateEpisodeReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    layer: str
    case_type: str
    title: str
    asset_class: str = "multi_asset"
    sector_theme: str = ""
    direction_bias: str | None = None
    direction: str | None = None
    regime_tags: list[str] | None = None
    regime_signature: list[str] | None = None
    pattern_summary: str | None = None
    core_pattern: str | None = None
    lesson_rule: str | None = None
    decision_rule: str | None = None
    anti_pattern: str | None = None
    falsification_signal: str | None = None
    leading_indicators: list[str] | None = None
    source_symbol: str | None = None
    source_ref: str | None = None
    source_trade_ids: list[str] | None = None
    active: bool = True


class UpdateEpisodeReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    active: bool | None = None
    title: str | None = None
    asset_class: str | None = None
    sector_theme: str | None = None
    direction_bias: str | None = None
    direction: str | None = None
    pattern_summary: str | None = None
    core_pattern: str | None = None
    lesson_rule: str | None = None
    decision_rule: str | None = None
    anti_pattern: str | None = None
    falsification_signal: str | None = None
    leading_indicators: list[str] | None = None
    regime_tags: list[str] | None = None
    regime_signature: list[str] | None = None


class RetrieveEpisodesReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["l1", "l3"] = "l1"
    asset_class: str | None = None
    sector_theme: str | None = None
    direction_bias: str | None = None
    regime_preset: str | None = None
    constitutional_diagnostics: dict[str, Any] | None = None
    top_k: int = Field(default=4, ge=1, le=20)


class CreateProposalReq(BaseModel):
    model_config = ConfigDict(extra="ignore")
    target_layer: str
    category: str | None = None
    proposal_type: str | None = None
    title: str
    rationale: str
    parameter_key: str | None = None
    proposed_value: Any = None
    current_value: Any = None
    expected_impact: str | None = None
    evidence_refs: list[str] | None = None
    evidence_sample_count: int = 0


class ProposalDecisionReq(_Strict):
    action: Literal["approve", "reject", "apply", "rollback"]
    reviewer_note: str = ""
    force_override: bool = False


_EPISODE_CASE_TYPE_ALIAS: dict[str, str] = {
    "trap_warning": "trap_avoided",
    "regime_trap": "trap_avoided",
    "trap_avoided": "trap_avoided",
    "cycle_peak": "trap_avoided",
    "b_structure_squeeze": "trap_avoided",
    "big_move_playbook": "big_move_win",
    "big_move_win": "big_move_win",
    "regime_shift": "leading_indicator",
    "leading_indicator": "leading_indicator",
    "thesis_falsification": "painful_postmortem",
    "execution_lesson": "painful_postmortem",
    "painful_postmortem": "painful_postmortem",
}

_EPISODE_ASSET_CLASS_ALIAS: dict[str, str] = {
    "general": "multi_asset",
    "all": "multi_asset",
    "multi_asset": "multi_asset",
    "macro": "macro",
    "us_equity": "us_equity",
    "a_share": "a_share",
    "commodity": "commodity",
    "cn_future": "commodity",
    "cn_futures": "commodity",
    "fx": "fx",
    "crypto": "crypto",
}

_PROPOSAL_LAYER_DEFAULT_CATEGORY: dict[str, str] = {
    "L1": "l1_diagnostic",
    "L2": "l2_filter",
    "L3": "l3_indicator",
    "L4": "l4_geometry",
}


def _flatten_opportunity_backfill(opp: dict[str, Any]) -> dict[str, Any]:
    """Attach flattened 30/90/180d backfill fields onto a Track C ShadowOpportunity."""
    out = dict(opp)
    bf = opp.get("backfill")
    if not isinstance(bf, dict):
        return out
    horizons = bf.get("horizons") if isinstance(bf.get("horizons"), dict) else {}
    h30 = horizons.get("30d") if isinstance(horizons.get("30d"), dict) else {}
    h90 = horizons.get("90d") if isinstance(horizons.get("90d"), dict) else {}
    h180 = horizons.get("180d") if isinstance(horizons.get("180d"), dict) else {}
    primary_h = h90 if h90.get("status") == "resolved" else (h30 if h30.get("status") == "resolved" else h180)

    def _pick(h: dict[str, Any], key: str) -> Any:
        return h.get(key) if h.get("status") == "resolved" else None

    out.setdefault("return_30d_pct", _pick(h30, "return_pct"))
    out.setdefault("return_90d_pct", _pick(h90, "return_pct"))
    out.setdefault("return_180d_pct", _pick(h180, "return_pct"))
    out.setdefault("r_30d", _pick(h30, "r_multiple"))
    out.setdefault("r_90d", _pick(h90, "r_multiple"))
    out.setdefault("r_180d", _pick(h180, "r_multiple"))
    out.setdefault("mfe_pct", primary_h.get("mfe_pct") if isinstance(primary_h, dict) else None)
    out.setdefault("mae_pct", primary_h.get("mae_pct") if isinstance(primary_h, dict) else None)
    if isinstance(primary_h, dict):
        stop_hit = (
            primary_h.get("stop_hit_first")
            if "stop_hit_first" in primary_h
            else primary_h.get("stop_hit_before_mfe")
        )
    else:
        stop_hit = None
    out.setdefault("stop_hit_first", stop_hit)
    out.setdefault("leader_alpha_30d_pct", _pick(h30, "leader_alpha_pct"))
    out.setdefault("leader_alpha_90d_pct", _pick(h90, "leader_alpha_pct"))
    statuses = [str(h.get("status") or "") for h in (h30, h90, h180) if h]
    if any(s == "resolved" for s in statuses):
        out.setdefault("backfill_status", "resolved" if all(s == "resolved" for s in statuses) else "partial")
    elif statuses:
        out.setdefault("backfill_status", statuses[0])
    out.setdefault("resolved_at_utc", bf.get("backfilled_at_utc"))
    return out


def _format_backfill_run(run: dict[str, Any]) -> dict[str, Any]:
    """Normalize a backfill run record to match BackfillRunRecord in types.ts."""
    raw_summary = run.get("summary")
    summary_dict = raw_summary if isinstance(raw_summary, dict) else {}
    errors = list(run.get("errors") or summary_dict.get("errors") or [])
    dry_run = bool(run.get("dry_run") if "dry_run" in run else summary_dict.get("dry_run", False))
    opp_scanned = int(run.get("opportunities_checked", run.get("opportunities_scanned", 0)) or 0)
    opp_updated = int(run.get("opportunities_updated", 0) or 0)
    pred_scanned = int(run.get("predictions_checked", run.get("l3_predictions_scanned", 0)) or 0)
    pred_updated = int(run.get("predictions_updated", run.get("l3_predictions_updated", 0)) or 0)
    if isinstance(raw_summary, str):
        summary_str = raw_summary
    else:
        mode_lbl = "演练" if dry_run else "实盘回填"
        summary_str = (
            f"{mode_lbl}: 机会 {opp_updated}/{opp_scanned}, L3预测 {pred_updated}/{pred_scanned}"
            + (f", 异常 {len(errors)}" if errors else "")
        )
    return {
        **run,
        "run_id": str(run.get("run_id") or ""),
        "started_at_utc": run.get("started_at_utc"),
        "finished_at_utc": run.get("completed_at_utc") or run.get("finished_at_utc"),
        "created_at_utc": run.get("started_at_utc") or run.get("completed_at_utc"),
        "dry_run": dry_run,
        "status": "completed_with_errors" if errors else "completed",
        "opportunities_scanned": opp_scanned,
        "opportunities_updated": opp_updated,
        "l3_predictions_scanned": pred_scanned,
        "l3_predictions_updated": pred_updated,
        "errors_count": len(errors),
        "errors": errors,
        "summary": summary_str,
    }


def _format_l3_prediction(pred: dict[str, Any]) -> dict[str, Any]:
    """Normalize an L3 prediction row to match L3PredictionRecord in types.ts."""
    ho = pred.get("horizon_outcomes") if isinstance(pred.get("horizon_outcomes"), dict) else {}
    horizons = ho.get("horizons") if isinstance(ho.get("horizons"), dict) else {}
    h30 = horizons.get("30d") if isinstance(horizons.get("30d"), dict) else {}
    h90 = horizons.get("90d") if isinstance(horizons.get("90d"), dict) else {}
    h180 = horizons.get("180d") if isinstance(horizons.get("180d"), dict) else {}
    ret30 = h30.get("return_pct") if h30.get("status") == "resolved" else None
    ret90 = h90.get("return_pct") if h90.get("status") == "resolved" else None
    ret180 = h180.get("return_pct") if h180.get("status") == "resolved" else None
    hit90 = (float(ret90) > 0.0) if ret90 is not None else None
    return {
        **pred,
        "confidence_tier": pred.get("confidence"),
        "created_at_utc": pred.get("recorded_at_utc") or pred.get("created_at_utc"),
        "return_30d_pct": ret30,
        "return_90d_pct": ret90,
        "return_180d_pct": ret180,
        "outcome_hit_90d": hit90,
        "resolved_at_utc": ho.get("backfilled_at_utc"),
    }


def _format_episode(ep: dict[str, Any]) -> dict[str, Any]:
    """Return both canonical episodic_memory fields and frontend EpisodicMemoryCase aliases."""
    evidence_refs = ep.get("evidence_refs") if isinstance(ep.get("evidence_refs"), list) else []
    raw_regime = ep.get("regime_signature")
    if isinstance(raw_regime, dict):
        regime_tags = (
            [str(x) for x in raw_regime["tags"] if str(x).strip()]
            if isinstance(raw_regime.get("tags"), list)
            else [f"{k}={v}" for k, v in raw_regime.items() if v not in (None, "", False)]
        )
    elif isinstance(raw_regime, list):
        regime_tags = [str(x) for x in raw_regime if str(x).strip()]
    else:
        regime_tags = []
    return {
        **ep,
        "pattern_summary": ep.get("structure_pattern") or ep.get("pattern_summary") or "",
        "lesson_rule": ep.get("lesson_summary") or ep.get("lesson_rule") or "",
        "anti_pattern": ep.get("failure_mode") or ep.get("anti_pattern") or "",
        "direction_bias": ep.get("direction") or ep.get("direction_bias") or "both",
        "regime_tags": regime_tags,
        "recall_count": int(ep.get("times_recalled") or 0),
        "source_ref": ep.get("source_ref") or (", ".join(str(x) for x in evidence_refs) if evidence_refs else None),
    }


def _format_proposal(prop: dict[str, Any]) -> dict[str, Any]:
    """Normalize an outer-ring proposal to match EvolutionProposal in types.ts."""
    ver_rep = prop.get("verification_report")
    has_rep = isinstance(ver_rep, dict) and bool(ver_rep)
    if prop.get("gate_passed"):
        ver_status = "passed"
    elif has_rep:
        ver_status = "failed"
    else:
        ver_status = "pending"
    return {
        **prop,
        "proposal_type": prop.get("category"),
        "verification_status": ver_status,
    }


def _format_blind_spot(bs: dict[str, Any], idx: int) -> dict[str, Any]:
    """Normalize a blind-spot detector row to match BlindSpotCandidate in types.ts."""
    bs_id = str(bs.get("blind_spot_id") or bs.get("id") or f"bs-{idx + 1}")
    sample_cnt = int(bs.get("sample_count") or 0)
    severity = str(bs.get("severity") or ("high" if sample_cnt >= 5 else "medium"))
    param_key = bs.get("suggested_parameter_key") or bs.get("suggested_parameter")
    title = str(bs.get("title") or bs.get("blind_spot_type") or f"盲区候选 #{idx + 1}")
    evidence_summary = str(bs.get("evidence_summary") or bs.get("description") or "")
    suggested_action = str(
        bs.get("suggested_action")
        or (f"建议围绕 `{param_key}` 生成有界调参提案并走确定性门禁验证" if param_key else "建议沉淀为中环情景记忆并复盘")
    )
    return {
        **bs,
        "id": bs_id,
        "blind_spot_id": bs_id,
        "target_layer": str(bs.get("target_layer") or "L4"),
        "severity": severity,
        "title": title,
        "evidence_summary": evidence_summary,
        "suggested_parameter": param_key,
        "suggested_value": bs.get("suggested_value"),
        "suggested_action": suggested_action,
    }


def _format_parameter_bounds() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for key, spec in evo_prop.EVOLVABLE_PARAMETER_BOUNDS.items():
        out[key] = {
            **spec,
            "key": key,
            "target_layer": spec.get("layer", "L4"),
        }
    return out


def _get_effective_parameter_profile() -> dict[str, dict[str, Any]]:
    profile_fn = getattr(evo_prop, "get_effective_parameter_profile", None)
    if callable(profile_fn):
        res = profile_fn()
        if isinstance(res, dict):
            return res

    applied_only_fn = getattr(evo_prop, "get_applied_overrides_only", None)
    applied_map: dict[str, dict[str, Any]] = {}
    if callable(applied_only_fn):
        raw_applied = applied_only_fn()
        if isinstance(raw_applied, dict):
            applied_map = raw_applied
    else:
        store = evo_store.get_evolution_store()
        for prop in store.list_proposals(status="applied", limit=500):
            pk = str(prop.get("parameter_key") or "").strip()
            if pk and prop.get("approved_at_utc") and pk not in applied_map:
                applied_map[pk] = {
                    "value": prop.get("proposed_value"),
                    "proposal_id": prop.get("proposal_id"),
                }

    out: dict[str, dict[str, Any]] = {}
    for key, spec in evo_prop.EVOLVABLE_PARAMETER_BOUNDS.items():
        applied_entry = applied_map.get(key)
        if isinstance(applied_entry, dict) and applied_entry.get("value") is not None:
            eff_val = applied_entry["value"]
            eff_source = "applied_proposal"
            eff_pid = applied_entry.get("proposal_id")
        else:
            eff_val = spec.get("default_value")
            eff_source = "default"
            eff_pid = None
        out[key] = {
            "value": eff_val,
            "default_value": spec.get("default_value"),
            "min_value": spec.get("min_value"),
            "max_value": spec.get("max_value"),
            "label": spec.get("label", key),
            "layer": spec.get("layer", "L4"),
            "source": eff_source,
            "proposal_id": eff_pid,
        }
    return out


def _build_scorecard_payload() -> dict[str, Any]:
    scorecard = evo_engine.compute_evolution_scorecard(
        portfolio_dir=pm.DEFAULT_PORTFOLIO_DIR,
        research_root=ra.DEFAULT_RESEARCH_DIR,
    )
    scorecard["active_parameter_overrides"] = _get_effective_parameter_profile()
    return scorecard


def _regime_preset_to_diagnostics(preset: str | None) -> dict[str, Any]:
    p = str(preset or "").strip().lower()
    if p in ("stagflation", "inflation_unanchored", "high_inflation"):
        return {
            "article1_denominator": {"inflation_unanchored": True, "regime": "stagflation_shock"},
            "article2_credit_and_crowding": {"credit_stress_elevated": False, "crowding_extreme": False},
            "article3_panic_gate": {"vix_panic": False},
        }
    if p in ("easing_steepening", "easing", "steepening"):
        return {
            "article1_denominator": {"inflation_unanchored": False, "regime": "benign_easing"},
            "macro_inflection_radar": {"easing_or_steepening_active": True},
        }
    if p in ("credit_stress", "credit_crisis", "recession"):
        return {
            "article2_credit_and_crowding": {"credit_stress_elevated": True, "hy_oas_stress": True},
            "article3_panic_gate": {"vix_panic": True},
        }
    if p in ("crowded_top", "crowding", "cftc_extreme"):
        return {
            "article2_credit_and_crowding": {"crowding_extreme": True, "cftc_crowded_count": 3},
        }
    if p in ("post_boom_breakdown", "zd_breakdown"):
        return {
            "offensive_structure_signals": {"post_boom_zd_breakdown_alerts": [{"symbol": "ANCHOR"}]},
        }
    return {
        "article1_denominator": {"inflation_unanchored": False},
        "article2_credit_and_crowding": {"credit_stress_elevated": False, "crowding_extreme": False},
        "article3_panic_gate": {"vix_panic": False},
    }


class TriggerVerifyTaskReq(_ArchiveMarketReq):
    symbol: str = ""
    trigger_ids: list[str] = Field(default_factory=list)
    engine: Literal["claude", "codex", ""] = ""
    force: bool = False
    ttl_days: int = Field(7, ge=1, le=90)


class MacroCompassTaskReq(_Strict):
    engine: Literal["claude", "codex", ""] = ""
    effort: Literal["low", "medium", "high"] = "medium"
    pipeline_mode: Literal["v2_multi_agent", "v1_single"] = "v2_multi_agent"
    judge_engine: Literal["claude", "codex", ""] = ""
    focus_scopes: list[str] = Field(default_factory=list, max_length=12)
    focus_prompt: str = Field("", max_length=1200)
    refresh_macro: bool = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def ok(data: Any, status_code: int = 200, headers: dict[str, str] | None = None) -> SafeJSONResponse:
    return SafeJSONResponse(data, status_code=status_code, headers=headers)


def _cache_headers(hit: bool) -> dict[str, str]:
    return {"X-Cache": "HIT" if hit else "MISS"}


def _get_fx_usd_leg(currency: str, *, refresh: bool = False) -> dict[str, Any]:
    """Return USD value per 1 unit of ``currency`` from cached daily FX bars."""
    ccy = currency.strip().upper()
    if ccy == "USD":
        return {
            "currency": "USD",
            "available": True,
            "usd_per_unit": 1.0,
            "units_per_usd": 1.0,
            "as_of_date": None,
            "pair_symbol": "USD",
            "source": "identity",
        }

    key = ("fx_usd_leg", ccy)
    if not refresh:
        hit, cached = CACHE.get(key)
        if hit and isinstance(cached, dict):
            return cached

    if ccy in _USD_BASE_FX_CCYS:
        pair_symbol = f"USD{ccy}=X"
        invert = True
    elif ccy in _CCY_BASE_FX_CCYS:
        pair_symbol = f"{ccy}USD=X"
        invert = False
    else:
        return {"currency": ccy, "available": False, "error": f"Unsupported FX reference currency: {ccy}"}

    snap_kw: dict[str, Any] = {
        "period": "1mo",
        "include_macro": False,
        "include_fundamentals": False,
        "full_chanlun": False,
        "include_intraday": False,
    }
    if refresh and "refresh" in inspect.signature(market_snapshot.get_snapshot).parameters:
        snap_kw["refresh"] = True

    snap = market_snapshot.get_snapshot(pair_symbol, **snap_kw)
    tech = snap.get("technicals") if isinstance(snap, dict) else None
    raw_close = tech.get("last_close") if isinstance(tech, dict) else None
    try:
        spot = float(raw_close) if raw_close is not None else float("nan")
    except (TypeError, ValueError):
        spot = float("nan")

    if not math.isfinite(spot) or spot <= 0:
        err_msg = snap.get("error") if isinstance(snap, dict) else None
        out = {
            "currency": ccy,
            "available": False,
            "pair_symbol": pair_symbol,
            "error": str(err_msg or f"Unavailable spot quote for {pair_symbol}"),
        }
        CACHE.set(key, out, 15.0)
        return out

    usd_per_unit = (1.0 / spot) if invert else spot
    units_per_usd = spot if invert else (1.0 / spot)
    as_of = str(tech.get("as_of_bar") or "").strip()[:10] or None
    source_raw = str(snap.get("data_source") or "market_snapshot")
    out = {
        "currency": ccy,
        "available": True,
        "usd_per_unit": usd_per_unit,
        "units_per_usd": units_per_usd,
        "as_of_date": as_of,
        "pair_symbol": pair_symbol,
        "source": f"{source_raw} ({pair_symbol})",
    }
    CACHE.set(key, out, TTL_FX_REFERENCE_SECONDS)
    return out


def _build_fx_reference(quote_currency: str, account_currency: str, *, refresh: bool = False) -> dict[str, Any]:
    q = (quote_currency or "CNY").strip().upper()
    a = (account_currency or "USD").strip().upper()
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    cny_leg = _get_fx_usd_leg("CNY", refresh=refresh)
    usd_cny = round(float(cny_leg["units_per_usd"]), 4) if cny_leg.get("available") else None
    cny_usd = round(float(cny_leg["usd_per_unit"]), 6) if cny_leg.get("available") else None
    usd_cny_date = cny_leg.get("as_of_date")

    if q == a:
        return {
            "quote_currency": q,
            "account_currency": a,
            "available": True,
            "fx_to_account": 1.0,
            "account_to_quote": 1.0,
            "usd_cny": usd_cny,
            "cny_usd": cny_usd,
            "as_of_date": usd_cny_date,
            "source": "identity",
            "fetched_at_utc": now_iso,
        }

    q_leg = cny_leg if q == "CNY" else _get_fx_usd_leg(q, refresh=refresh)
    a_leg = cny_leg if a == "CNY" else _get_fx_usd_leg(a, refresh=refresh)
    if not q_leg.get("available") or not a_leg.get("available"):
        return {
            "quote_currency": q,
            "account_currency": a,
            "available": False,
            "fx_to_account": None,
            "account_to_quote": None,
            "usd_cny": usd_cny,
            "cny_usd": cny_usd,
            "as_of_date": usd_cny_date,
            "source": cny_leg.get("source") if cny_leg.get("available") else None,
            "error": q_leg.get("error") or a_leg.get("error") or "FX reference unavailable",
            "fetched_at_utc": now_iso,
        }

    raw_fx = float(q_leg["usd_per_unit"]) / float(a_leg["usd_per_unit"])
    raw_inv = float(a_leg["usd_per_unit"]) / float(q_leg["usd_per_unit"])
    dates = [d for d in (q_leg.get("as_of_date"), a_leg.get("as_of_date"), usd_cny_date) if d]
    sources = [
        str(s)
        for s in (q_leg.get("source"), a_leg.get("source"))
        if s and s != "identity"
    ]
    return {
        "quote_currency": q,
        "account_currency": a,
        "available": True,
        "fx_to_account": round(raw_fx, 6),
        "account_to_quote": round(raw_inv, 4),
        "usd_cny": usd_cny,
        "cny_usd": cny_usd,
        "as_of_date": max(dates) if dates else None,
        "source": " / ".join(dict.fromkeys(sources)) if sources else "identity",
        "fetched_at_utc": now_iso,
    }


def portfolio_initialized() -> bool:
    try:
        pm.load_account()
        return True
    except FileNotFoundError:
        return False


def _is_idempotency_conflict(msg: str) -> bool:
    low = msg.lower()
    return "idempotency_key_conflict" in low or (
        "idempotency" in low and ("conflict" in low or "different" in low or "already used" in low)
    )


def portfolio_call(fn: Callable[..., Any], **kwargs: Any) -> SafeJSONResponse:
    """Run a portfolio_manager mutation and map its domain errors onto HTTP status codes."""
    try:
        result = fn(**kwargs)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (pm.PortfolioError, ValueError) as exc:
        msg = str(exc)
        if _is_idempotency_conflict(msg):
            raise HTTPException(status_code=409, detail=msg) from exc
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 422, detail=msg) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    CACHE.invalidate_prefix("sentinel")
    return ok(result)


def _portfolio_op(fn: Callable[..., Any], **kwargs: Any) -> Any:
    """Run a portfolio_manager operation, mapping ValueError/PortfolioError to 400/404/409 and IO/Runtime to 409."""
    try:
        return fn(**kwargs)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (pm.PortfolioError, ValueError) as exc:
        msg = str(exc)
        if _is_idempotency_conflict(msg):
            raise HTTPException(status_code=409, detail=msg) from exc
        raise HTTPException(status_code=404 if "not found" in msg.lower() else 400, detail=msg) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _safe_attribution_refresh() -> dict[str, Any]:
    """Refresh attribution analytics after a committed write without failing the response."""
    try:
        return {"attribution": pm.compute_attribution_analytics()}
    except Exception as exc:  # noqa: BLE001
        return {"attribution": None, "attribution_warning": str(exc)}


def archive_call(fn: Callable[..., Any], *, invalidate_sentinel: bool = False, **kwargs: Any) -> Any:
    try:
        res = fn(**kwargs)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        msg = str(exc)
        raise HTTPException(status_code=409 if "revision conflict" in msg.lower() else 422, detail=msg) from exc
    if invalidate_sentinel:
        CACHE.invalidate_prefix("sentinel")
    return res


def _plan_args(req: TradePlanReq) -> tuple[Any, str, dict[str, Any]]:
    # Validate request-level invariants BEFORE consulting portfolio state so invalid payloads always return 422.
    if req.pair_leg_verified:
        if not req.pair_trade:
            raise HTTPException(
                status_code=422,
                detail="pair_leg_verified=true 仅可在 pair_trade=true 时使用。",
            )
        opp_raw = (req.pair_leg_symbol or "").strip()
        if not opp_raw:
            raise HTTPException(
                status_code=422,
                detail="配对核验放行 (pair_leg_verified=true) 必须提供有效的反向对冲腿标的代码 (pair_leg_symbol)。",
            )
        primary_norm, _ = market_snapshot.normalize_symbol(req.symbol)
        opp_norm, _ = market_snapshot.normalize_symbol(opp_raw)
        if primary_norm.upper() == opp_norm.upper() or req.symbol.strip().upper() == opp_raw.upper():
            raise HTTPException(
                status_code=422,
                detail=f"配对反向对冲腿 ({opp_norm}) 不能与当前主标的 ({primary_norm}) 相同。",
            )

    parser = tp.build_parser()
    args = parser.parse_args([f"--symbol={req.symbol}", f"--direction={req.direction}"])

    equity = req.account_equity
    currency = req.account_currency
    risk_pct = req.risk_budget_pct
    if equity is None:
        try:
            account = pm.load_account()
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=409,
                detail="本地持仓账本尚未初始化，请先初始化账本或显式传入模拟账户净值 (account_equity)。",
            ) from exc
        ledger_ccy = str(account.get("base_currency") or "").strip().upper()
        if currency is not None and ledger_ccy and currency.strip().upper() != ledger_ccy:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"请求的账户币种 ({currency.strip().upper()}) 与本地持仓账本本位币 ({ledger_ccy}) 不一致，"
                    "请刷新账本状态并按账本本位币重新确认折算汇率。"
                ),
            )
        equity = float(account["equity"])
        currency = ledger_ccy or currency
        if risk_pct is None:
            risk_pct = account.get("default_risk_per_trade_pct")
        equity_source = "portfolio_ledger"
    else:
        equity_source = "manual_simulation"
    args.equity = equity
    if currency:
        args.account_currency = currency
    if risk_pct is not None:
        args.risk_pct = float(risk_pct)

    tranches = req.tranche_weights
    if isinstance(tranches, list):
        tranches = ",".join(str(w) for w in tranches)
    if tranches:
        args.tranches = tranches

    optional_map = {
        "entry": req.entry_price,
        "stop": req.tactical_stop_30m,
        "daily_stop": req.structural_stop_daily,
        "target": req.target_price,
        "max_leverage": req.max_leverage,
        "atr30m": req.atr14_30m,
        "atr_daily": req.atr14_daily,
        "multiplier": req.multiplier,
        "margin_rate": req.margin_rate,
        "fx_to_account": req.fx_to_account,
        "asset_class": req.asset_class,
        "curve_structure": req.curve_structure,
        "roll_yield": req.roll_yield_pct,
        "near_roll_yield": req.near_roll_yield_pct,
        "rate_diff_pct": req.rate_diff_pct,
        "funding_ann_pct": req.funding_ann_pct,
        "alignment_status": req.alignment_status,
        "l1_conviction": req.l1_conviction,
        "l1_cycle_stage": req.l1_cycle_stage,
        "macro_offense_posture": req.macro_offense_posture,
        "base_position_pct": req.base_position_pct,
        "max_position_pct": req.max_position_pct,
        "margin_of_safety": req.margin_of_safety,
    }
    for name, value in optional_map.items():
        if value is not None:
            setattr(args, name, value)
    args.slot_risk_share = req.slot_risk_share
    args.max_margin_pct = req.max_margin_pct
    args.allow_equity_margin = req.allow_equity_margin
    args.horizon_days = req.horizon_days
    # Server-side research archive on disk is the authoritative source of truth for L1/L2 gate, US-short verdict & direction_bias
    archive_ctx: dict[str, Any] = {
        "exists": False,
        "market": None,
        "status": None,
        "direction_bias": req.research_direction_bias,
        "layer1_drivers": None,
        "expectation_gap": None,
        "has_l1_l2": False,
    }
    arch_state_for_plan: dict[str, Any] | None = None
    try:
        arch = ra.load_archive(req.symbol, market_override=req.archive_market, evidence_limit=0)
        has_l1_l2 = any(
            isinstance(ev, dict) and ev.get("level") in ("L1", "L2")
            for ev in (arch.get("recent_evidence") or [])
        )
        args.has_l1_l2 = has_l1_l2
        arch_state = arch.get("state") if isinstance(arch, dict) else None
        if isinstance(arch_state, dict):
            arch_state_for_plan = arch_state
        raw_bias = (
            str(arch_state.get("direction_bias") or "").strip().lower()
            if isinstance(arch_state, dict)
            else ""
        )
        args.us_short_thesis_verified = bool(has_l1_l2 and raw_bias == "short")
        eff_bias = raw_bias if raw_bias in ra.VALID_DIRECTIONS else req.research_direction_bias
        archive_ctx = {
            "exists": True,
            "market": arch.get("market"),
            "status": arch_state.get("status") if isinstance(arch_state, dict) else None,
            "direction_bias": eff_bias,
            "layer1_drivers": arch_state.get("layer1_drivers") if isinstance(arch_state, dict) else None,
            "expectation_gap": arch_state.get("expectation_gap") if isinstance(arch_state, dict) else None,
            "has_l1_l2": has_l1_l2,
        }
    except (FileNotFoundError, ValueError, OSError):
        args.has_l1_l2 = False
        args.us_short_thesis_verified = False

    eff_direction_bias = archive_ctx["direction_bias"]
    args.research_direction = eff_direction_bias
    args.research_root = ra.DEFAULT_RESEARCH_DIR
    args.archive_state = arch_state_for_plan
    for attr in ("research_direction_bias", "direction_bias", "archive_direction_bias", "thesis_direction_bias"):
        if hasattr(args, attr) or attr in ("research_direction_bias", "direction_bias"):
            setattr(args, attr, eff_direction_bias)
    args.pending_verifications = req.pending_verifications
    args.thesis_falsified = req.thesis_falsified
    args.hedge_only = req.hedge_only
    args.pair_trade = req.pair_trade
    args.pair_leg_verified = req.pair_leg_verified
    args.pair_leg_asset_class = None
    args.pair_leg_short_thesis_verified = None
    opp_raw_leg = (req.pair_leg_symbol or "").strip()
    if req.pair_trade and opp_raw_leg:
        try:
            args.pair_leg_asset_class = tp.get_contract_spec(opp_raw_leg)["asset_class"]
        except ValueError:
            _, inferred_opp_ac = market_snapshot.normalize_symbol(opp_raw_leg)
            args.pair_leg_asset_class = inferred_opp_ac
        try:
            opp_arch = ra.load_archive(opp_raw_leg, evidence_limit=0)
            opp_has_l1_l2 = any(
                isinstance(ev, dict) and ev.get("level") in ("L1", "L2")
                for ev in (opp_arch.get("recent_evidence") or [])
            )
            opp_state = opp_arch.get("state") if isinstance(opp_arch, dict) else None
            opp_bias = (
                str(opp_state.get("direction_bias") or "").strip().lower()
                if isinstance(opp_state, dict)
                else ""
            )
            args.pair_leg_short_thesis_verified = bool(opp_has_l1_l2 and opp_bias == "short")
        except (FileNotFoundError, ValueError, OSError):
            args.pair_leg_short_thesis_verified = False
    args.min_rr = req.min_rr
    args.live = req.live
    return args, equity_source, archive_ctx


def _sse(event: dict[str, Any]) -> str:
    payload = json.dumps(event, ensure_ascii=False, allow_nan=False)
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {payload}\n\n"


def _safe_static_path(root: str, rel: str) -> str | None:
    root_real = os.path.realpath(root)
    cand = os.path.realpath(os.path.join(root_real, rel))
    if os.path.commonpath([root_real, cand]) != root_real:
        return None
    return cand if os.path.isfile(cand) else None


# ---------------------------------------------------------------------------
# Compression & static caching helpers
# ---------------------------------------------------------------------------
class _SafeGZipMiddleware:
    """GZip HTTP responses while bypassing SSE endpoints so streams never buffer."""

    def __init__(self, app: ASGIApp, minimum_size: int = 500, compresslevel: int = 6) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path", "").endswith("/events"):
            await self.app(scope, receive, send)
            return
        await self.gzip(scope, receive, send)


class _ImmutableStaticFiles(StaticFiles):
    """Serve Vite content-hashed /assets/* with immutable long-term caching."""

    async def get_response(self, path: str, scope: Scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------
def create_app(task_manager: TaskManager | None = None, frontend_dist: str | None = None) -> FastAPI:
    app = FastAPI(title="T3 Trading Desk API", version=__version__, default_response_class=SafeJSONResponse)
    cf_team = os.environ.get("TRADING_DESK_CF_ACCESS_TEAM", "").strip()
    if cf_team:
        cf_hosts = {
            h.strip()
            for h in os.environ.get("TRADING_DESK_CF_ACCESS_HOSTS", "").split(",")
            if h.strip()
        }
        cf_aud = os.environ.get("TRADING_DESK_CF_ACCESS_AUD", "").strip() or None
        app.add_middleware(
            CloudflareAccessMiddleware,
            team_domain=cf_team,
            protected_hosts=cf_hosts,
            audience=cf_aud,
        )
    app.add_middleware(_SafeGZipMiddleware, minimum_size=500, compresslevel=6)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Cache"],
    )
    tasks = task_manager or TaskManager()
    app.state.tasks = tasks

    # ----------------------------------------------------------------- health & search
    @app.get("/api/health")
    def health():
        try:
            universe_count = len(so.load_universes())
        except (OSError, ValueError):
            universe_count = 0
        return ok({
            "status": "ok",
            "version": __version__,
            "portfolio_initialized": portfolio_initialized(),
            "archive_count": len(ra.list_archives()),
            "universe_count": universe_count,
            "now_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })

    @app.get("/api/symbols/search")
    def symbols_search(q: str = "", limit: int = Query(30, ge=1, le=200)):
        return ok({"items": search_symbols(q, limit)})

    @app.get("/api/macro/snapshot")
    def macro_snapshot(refresh: bool = False):
        def fetch_bundle() -> dict[str, Any]:
            ctx = market_snapshot.fetch_macro_context()
            return {
                "macro_context": ctx,
                "fetched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }

        key = ("macro_context",)
        if not refresh:
            hit, cached = CACHE.get(key)
            if hit:
                return ok(cached, headers=_cache_headers(True))

        bundle = fetch_bundle()
        ctx_dict = bundle.get("macro_context")
        has_values = isinstance(ctx_dict, dict) and len(ctx_dict) > 0
        ttl = TTL_MARKET_SECONDS if has_values else 15.0
        CACHE.set(key, bundle, ttl)
        return ok(bundle, headers=_cache_headers(False))

    @app.get("/api/fx/reference")
    def fx_reference(
        quote: str = Query("CNY", min_length=3, max_length=6),
        account: str = Query("USD", min_length=3, max_length=6),
        refresh: bool = False,
    ):
        q_ccy = quote.strip().upper()
        a_ccy = account.strip().upper()
        key = ("fx_reference", q_ccy, a_ccy)
        if not refresh:
            hit, cached = CACHE.get(key)
            if hit:
                return ok(cached, headers=_cache_headers(True))

        bundle = _build_fx_reference(q_ccy, a_ccy, refresh=refresh)
        ttl = TTL_FX_REFERENCE_SECONDS if bundle.get("available") else 15.0
        CACHE.set(key, bundle, ttl)
        return ok(bundle, headers=_cache_headers(False))

    # ----------------------------------------------------------------- screen 1: portfolio & sentinel
    @app.get("/api/portfolio/summary")
    def portfolio_summary():
        try:
            summary = pm.summarize_portfolio()
            positions = pm.load_positions()
            journal = pm.load_journal(limit=50)
        except FileNotFoundError:
            return ok({"initialized": False, "summary": None, "positions": [], "journal": []})
        return ok({"initialized": True, "summary": summary, "positions": positions, "journal": journal})

    @app.post("/api/portfolio/init")
    def portfolio_init(req: PortfolioInitReq):
        return portfolio_call(pm.init_portfolio, **req.model_dump(exclude_none=True))

    @app.post("/api/portfolio/positions/open")
    def portfolio_open(req: OpenPositionReq):
        return portfolio_call(
            pm.open_position,
            research_dir=ra.DEFAULT_RESEARCH_DIR,
            **req.model_dump(exclude_none=True),
        )

    @app.post("/api/portfolio/positions/{position_id}/scale-in")
    def portfolio_scale_in(position_id: str, req: ScaleInPositionRequest):
        result = _portfolio_op(
            pm.scale_in_position,
            position_id=position_id,
            add_quantity=req.add_quantity,
            add_price=req.add_price,
            new_stop_loss=req.new_stop_loss,
            fx_rate_to_base=req.fx_rate_to_base,
            note=req.note,
            enforce_macro_cap=req.enforce_macro_cap,
            idempotency_key=req.idempotency_key,
            require_breakeven_lock=req.require_breakeven_lock,
            max_profit_cushion_ratio=req.max_profit_cushion_ratio,
            new_daily_stop=req.new_daily_stop,
            max_leverage=req.max_leverage,
        )
        CACHE.invalidate_prefix("sentinel")
        summary = _portfolio_op(pm.summarize_portfolio)
        return ok({**result, "summary": summary})

    @app.post("/api/portfolio/positions/{position_id}/stop-regime")
    def portfolio_set_stop_regime(position_id: str, req: SetStopRegimeReq):
        result = _portfolio_op(
            pm.set_stop_regime,
            position_id=position_id,
            regime=req.regime,
            new_daily_stop=req.new_daily_stop,
            new_stop_30m=req.new_stop_30m,
            current_price=req.current_price,
            reason=req.reason,
            idempotency_key=req.idempotency_key,
        )
        CACHE.invalidate_prefix("sentinel")
        summary = _portfolio_op(pm.summarize_portfolio)
        return ok({**result, "summary": summary})

    @app.post("/api/portfolio/positions/{position_id}/trail-stop")
    def portfolio_trail_stop(position_id: str, req: TrailStopReq):
        return portfolio_call(pm.trail_stop, position_id=position_id, **req.model_dump(exclude_none=True))

    @app.post("/api/portfolio/positions/{position_id}/trim")
    def portfolio_trim(position_id: str, req: TrimReq):
        return portfolio_call(pm.trim_position, position_id=position_id, **req.model_dump(exclude_none=True))

    @app.post("/api/portfolio/positions/{position_id}/close")
    def portfolio_close(position_id: str, req: CloseReq):
        return portfolio_call(
            pm.close_position,
            position_id=position_id,
            research_dir=ra.DEFAULT_RESEARCH_DIR,
            **req.model_dump(exclude_none=True),
        )

    @app.post("/api/portfolio/positions/{position_id}/void")
    def portfolio_void(position_id: str, req: VoidReq):
        return portfolio_call(
            pm.void_position,
            position_id=position_id,
            research_dir=ra.DEFAULT_RESEARCH_DIR,
            **req.model_dump(exclude_none=True),
        )

    @app.post("/api/portfolio/positions/{position_id}/rotate")
    def portfolio_rotate(position_id: str, req: RotateReq):
        return portfolio_call(
            pm.rotate_leader,
            old_position_id=position_id,
            exit_price=req.exit_price,
            exit_reason=req.exit_reason,
            new_position_kwargs=req.new_position.model_dump(exclude_none=True),
            exit_category=req.exit_category,
            enforce_macro_cap=req.enforce_macro_cap,
            idempotency_key=req.idempotency_key,
            research_dir=ra.DEFAULT_RESEARCH_DIR,
            attribution_tag=req.attribution_tag,
            lesson_note=req.lesson_note,
        )

    @app.get("/api/portfolio/attribution")
    def portfolio_attribution():
        return ok(_portfolio_op(pm.compute_attribution_analytics))

    @app.get("/api/portfolio/opportunities")
    def portfolio_opportunities_list(
        status: str | None = None,
        kind: str | None = None,
        limit: int = Query(default=200, ge=1, le=500),
    ):
        items = _portfolio_op(pm.load_opportunities, status=status, kind=kind, limit=limit)
        flattened = [_flatten_opportunity_backfill(it) for it in items]
        return ok({"opportunities": flattened})

    @app.post("/api/portfolio/opportunities")
    def portfolio_opportunities_log(req: LogOpportunityReq):
        result = _portfolio_op(pm.log_opportunity, **req.model_dump())
        return ok({**result, **_safe_attribution_refresh()})

    @app.patch("/api/portfolio/opportunities/{opportunity_id}")
    def portfolio_opportunity_update(opportunity_id: str, req: UpdateOpportunityReq):
        update_kwargs: dict[str, Any] = {}
        if "subsequent_extreme_price" in req.model_fields_set:
            update_kwargs["subsequent_extreme_price"] = req.subsequent_extreme_price
        if "status" in req.model_fields_set:
            if req.status is None:
                raise HTTPException(status_code=422, detail="status cannot be null")
            update_kwargs["status"] = req.status
        if "root_cause_tag" in req.model_fields_set:
            update_kwargs["root_cause_tag"] = req.root_cause_tag
        if "lesson_note" in req.model_fields_set:
            update_kwargs["lesson_note"] = req.lesson_note
        if "idempotency_key" in req.model_fields_set:
            update_kwargs["idempotency_key"] = req.idempotency_key
        result = _portfolio_op(pm.update_opportunity, opportunity_id=opportunity_id, **update_kwargs)
        return ok({**result, **_safe_attribution_refresh()})

    @app.get("/api/sentinel/run")
    def sentinel_run(
        include_watchlist: bool = False,
        skip_research: bool = False,
        event_window_days: int = Query(14, ge=1, le=90),
        refresh: bool = False,
    ):
        store_on = data_store.is_store_enabled()
        fp = (
            compute_current_sentinel_fingerprint(include_watchlist, skip_research, event_window_days)
            if store_on
            else None
        )
        base_key = sentinel_cache_key(include_watchlist, skip_research, event_window_days)
        key = (*base_key, fp) if fp is not None else base_key

        if not refresh:
            mem_hit, mem_val = CACHE.get(key)
            if mem_hit:
                return ok(mem_val, headers=_cache_headers(True))
            if store_on and fp is not None:
                captured_epoch = CACHE.get_epoch("sentinel")
                persisted = data_store.get_store().get_fresh_sentinel_run(
                    input_fingerprint=fp,
                    max_age_seconds=TTL_SENTINEL_SECONDS,
                )
                if persisted is not None:
                    fp_after = compute_current_sentinel_fingerprint(
                        include_watchlist, skip_research, event_window_days
                    )
                    if fp_after == fp:
                        CACHE.set(
                            key,
                            persisted,
                            TTL_SENTINEL_SECONDS,
                            expected_epoch=captured_epoch,
                            namespace="sentinel",
                        )
                        return ok(persisted, headers=_cache_headers(True))

        try:
            result, hit = CACHE.get_or_compute(
                key,
                TTL_SENTINEL_SECONDS,
                lambda: run_sentinel_sync(include_watchlist, skip_research, event_window_days),
                refresh=refresh,
                namespace="sentinel",
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ok(result, headers=_cache_headers(hit))

    # ----------------------------------------------------------------- screen 2: dual war room & planner
    @app.get("/api/market/dual")
    def market_dual(
        symbol: str = Query(..., min_length=1),
        period: str = Query("3y", pattern=PERIOD_PATTERN),
        intraday_interval: Literal["15m", "30m", "60m"] = "30m",
        include_macro: bool = True,
        refresh: bool = False,
    ):
        def fetch() -> dict[str, Any]:
            snap_kw: dict[str, Any] = {
                "period": period,
                "include_macro": include_macro,
                "include_fundamentals": True,
                "full_chanlun": True,
                "include_intraday": True,
                "intraday_interval": intraday_interval,
                "include_ohlcv": True,
            }
            if refresh and "refresh" in inspect.signature(market_snapshot.get_snapshot).parameters:
                snap_kw["refresh"] = True
            snap = market_snapshot.get_snapshot(symbol, **snap_kw)
            if "error" in snap:
                raise HTTPException(
                    status_code=502,
                    detail={"code": "snapshot_error", "message": snap["error"], "symbol": symbol},
                )
            try:
                snap["contract_spec"] = tp.get_contract_spec(
                    snap.get("symbol") or symbol,
                    snap.get("asset_class"),
                )
            except ValueError:
                snap["contract_spec"] = None
            return snap

        key = ("dual", symbol.strip(), period, intraday_interval, include_macro)
        snap, hit = CACHE.get_or_compute(
            key,
            TTL_MARKET_SECONDS,
            fetch,
            refresh=refresh,
            ttl_for_value=lambda v: 0.0 if isinstance(v, dict) and v.get("intraday_error") else TTL_MARKET_SECONDS,
        )
        return ok(snap, headers=_cache_headers(hit))

    @app.post("/api/trade/plan")
    def trade_plan(req: TradePlanReq):
        args, equity_source, archive_ctx = _plan_args(req)
        try:
            output = tp.build_trade_plan(args)
        except tp.PlanInputError as exc:
            msg = str(exc)
            for flag, field in _PLAN_FLAG_FIELDS.items():
                msg = msg.replace(flag, field)
            raise HTTPException(status_code=422, detail=msg) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        output["equity_source"] = equity_source
        output["research_direction_bias"] = archive_ctx["direction_bias"]
        output["archive_context"] = archive_ctx
        output.setdefault("live_warnings", [])
        return ok(output)

    # ----------------------------------------------------------------- screen 3: research archive & data
    @app.get("/api/research/archives")
    def research_archives():
        return ok({"archives": ra.list_archives()})

    @app.get("/api/research/archive")
    def research_archive_get(
        symbol: str = Query(..., min_length=1),
        market: str | None = Query(None),
        market_override: str | None = Query(None),
    ):
        if (
            market is not None
            and market_override is not None
            and market.strip().upper() != market_override.strip().upper()
        ):
            raise HTTPException(status_code=422, detail="Conflicting market and market_override query parameters")
        resolved_market = market if market is not None else market_override
        loaded = archive_call(
            ra.load_archive,
            raw_symbol=symbol,
            market_override=resolved_market,
            evidence_limit=0,
        )
        # Attach authoritative server-side verification evaluation per trigger ID
        state_obj = loaded.get("state") if isinstance(loaded, dict) else None
        triggers = state_obj.get("triggers") if isinstance(state_obj, dict) else None
        trig_evals: dict[str, dict[str, Any]] = {}
        if isinstance(triggers, list):
            now_dt = datetime.now(timezone.utc)
            for item in ra.evaluate_triggers({"triggers": triggers}, {}, now_utc=now_dt):
                tid = str(item.get("id") or "").strip()
                if not tid:
                    continue
                trig_evals[tid] = {
                    "is_auto": ra.is_trigger_auto_metric(item),
                    "evaluated": bool(item.get("evaluated")),
                    "fired": bool(item.get("fired")),
                    "verification_stale": bool(item.get("verification_stale")),
                    "verification_status": item.get("verification_status"),
                    "error": item.get("error"),
                }
        if isinstance(loaded, dict):
            loaded = {**loaded, "trigger_evaluations": trig_evals}
        return ok(loaded)

    @app.post("/api/research/archive/init")
    def research_archive_init(req: ArchiveInitReq):
        resolved_market = req.resolved_market()
        p_legacy = req.primary_driver.strip()
        p_alias = req.layer1_primary.strip() if req.layer1_primary is not None else ""
        if p_legacy and p_alias and p_legacy != p_alias:
            raise HTTPException(
                status_code=422,
                detail="Conflicting primary_driver and layer1_primary fields",
            )
        eff_primary = p_alias or p_legacy

        s_legacy = req.secondary_driver.strip()
        s_alias = req.layer1_secondary.strip() if req.layer1_secondary is not None else ""
        if s_legacy and s_alias and s_legacy != s_alias:
            raise HTTPException(
                status_code=422,
                detail="Conflicting secondary_driver and layer1_secondary fields",
            )
        eff_secondary = s_alias or s_legacy

        init_params = inspect.signature(ra.init_archive).parameters
        init_kwargs: dict[str, Any] = {
            "raw_symbol": req.symbol,
            "name": req.name,
            "subtype": req.subtype,
            "thesis_summary": req.thesis_summary,
            "primary_driver": eff_primary,
            "secondary_driver": eff_secondary,
            "overwrite": req.overwrite,
        }
        if "layer1_primary" in init_params:
            init_kwargs["layer1_primary"] = eff_primary
        if "layer1_secondary" in init_params:
            init_kwargs["layer1_secondary"] = eff_secondary
        if req.cik is not None:
            init_kwargs["cik"] = req.cik
        if resolved_market is not None:
            init_kwargs["market_override"] = resolved_market
        if req.direction_bias is not None and "direction_bias" in init_params:
            init_kwargs["direction_bias"] = req.direction_bias
        if req.confidence is not None and "confidence" in init_params:
            init_kwargs["confidence"] = (
                req.confidence.strip() if isinstance(req.confidence, str) else req.confidence
            )

        res = archive_call(ra.init_archive, invalidate_sentinel=True, **init_kwargs)
        return ok(res)

    @app.post("/api/research/archive/evidence")
    def research_archive_evidence(req: ArchiveEvidenceReq):
        return ok(archive_call(
            ra.append_evidence,
            invalidate_sentinel=True,
            raw_symbol=req.symbol,
            items=req.items,
            market_override=req.resolved_market(),
        ))

    @app.patch("/api/research/archive/state")
    def research_archive_state(req: ArchiveStateReq):
        merged_patch: dict[str, Any] = dict(req.patch) if req.patch is not None else {}

        # Extract & reconcile top-level convenience fields with nested patch keys
        def _merge_scalar(field: str, top_val: Any) -> None:
            if top_val is None:
                return
            if field in merged_patch and merged_patch[field] is not None and merged_patch[field] != top_val:
                raise HTTPException(
                    status_code=422,
                    detail=f"Conflicting top-level {field} and patch.{field}",
                )
            merged_patch[field] = top_val

        _merge_scalar("direction_bias", req.direction_bias)
        _merge_scalar("thesis_summary", req.thesis_summary)
        _merge_scalar("status", req.status)
        _merge_scalar("confidence", req.confidence)

        if "expectation_gap" in req.model_fields_set:
            if (
                "expectation_gap" in merged_patch
                and merged_patch["expectation_gap"] != req.expectation_gap
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Conflicting top-level expectation_gap and patch.expectation_gap",
                )
            merged_patch["expectation_gap"] = req.expectation_gap

        # Reconcile layer1_primary / layer1_secondary / layer1_drivers into canonical state.layer1_drivers
        patch_l1_primary = merged_patch.pop("layer1_primary", None)
        patch_l1_secondary = merged_patch.pop("layer1_secondary", None)
        if patch_l1_primary is not None and not isinstance(patch_l1_primary, str):
            raise HTTPException(status_code=422, detail="layer1_primary 必须为字符串")
        if patch_l1_secondary is not None and not isinstance(patch_l1_secondary, str):
            raise HTTPException(status_code=422, detail="layer1_secondary 必须为字符串")
        if (
            req.layer1_primary is not None
            and patch_l1_primary is not None
            and req.layer1_primary.strip() != patch_l1_primary.strip()
        ):
            raise HTTPException(
                status_code=422,
                detail="Conflicting top-level layer1_primary and patch.layer1_primary",
            )
        if (
            req.layer1_secondary is not None
            and patch_l1_secondary is not None
            and req.layer1_secondary.strip() != patch_l1_secondary.strip()
        ):
            raise HTTPException(
                status_code=422,
                detail="Conflicting top-level layer1_secondary and patch.layer1_secondary",
            )
        eff_l1_primary = req.layer1_primary if req.layer1_primary is not None else patch_l1_primary
        eff_l1_secondary = req.layer1_secondary if req.layer1_secondary is not None else patch_l1_secondary

        if req.layer1_drivers is not None or eff_l1_primary is not None or eff_l1_secondary is not None:
            raw_drivers = merged_patch.get("layer1_drivers")
            if raw_drivers is not None and not isinstance(raw_drivers, dict):
                raise HTTPException(status_code=422, detail="layer1_drivers 必须为对象")
            drivers = dict(raw_drivers or {})
            if req.layer1_drivers is not None:
                drivers.update(req.layer1_drivers)
            if eff_l1_primary is not None:
                drivers["primary"] = eff_l1_primary.strip()
            if eff_l1_secondary is not None:
                drivers["secondary"] = eff_l1_secondary.strip()
            merged_patch["layer1_drivers"] = drivers

        if not merged_patch:
            raise HTTPException(status_code=422, detail="patch 不能为空，请至少提供一个可更新字段")

        # Explicit normalization & clear validation for key thesis metadata fields
        if "direction_bias" in merged_patch:
            if not isinstance(merged_patch["direction_bias"], str):
                raise HTTPException(status_code=422, detail="direction_bias 必须为字符串（long/short/neutral/pair）")
            norm_bias = merged_patch["direction_bias"].strip().lower()
            if norm_bias not in ra.VALID_DIRECTIONS:
                raise HTTPException(
                    status_code=422,
                    detail=f"无效的 direction_bias {merged_patch['direction_bias']!r}，仅允许 {sorted(ra.VALID_DIRECTIONS)}",
                )
            merged_patch["direction_bias"] = norm_bias

        if "status" in merged_patch:
            if not isinstance(merged_patch["status"], str):
                raise HTTPException(status_code=422, detail="status 必须为字符串")
            norm_status = merged_patch["status"].strip().lower()
            if norm_status not in ra.VALID_STATUSES:
                raise HTTPException(
                    status_code=422,
                    detail=f"无效的 status {merged_patch['status']!r}，仅允许 {sorted(ra.VALID_STATUSES)}",
                )
            merged_patch["status"] = norm_status

        if "thesis_summary" in merged_patch:
            if not isinstance(merged_patch["thesis_summary"], str):
                raise HTTPException(status_code=422, detail="thesis_summary 必须为字符串")
            merged_patch["thesis_summary"] = merged_patch["thesis_summary"].strip()

        if "confidence" in merged_patch and merged_patch["confidence"] is not None:
            conf_val = merged_patch["confidence"]
            if isinstance(conf_val, str):
                merged_patch["confidence"] = conf_val.strip().lower()
            elif isinstance(conf_val, bool) or not isinstance(conf_val, (int, float)):
                raise HTTPException(
                    status_code=422,
                    detail="confidence 必须为 'low'/'medium'/'high' 或 [0.0, 1.0] 数值",
                )

        return ok(archive_call(
            ra.update_state,
            invalidate_sentinel=True,
            raw_symbol=req.symbol,
            patch=merged_patch,
            expected_revision=req.expected_revision,
            market_override=req.resolved_market(),
        ))

    @app.post("/api/research/archive/log")
    def research_archive_log(req: ArchiveLogReq):
        line = archive_call(
            ra.append_log,
            invalidate_sentinel=True,
            raw_symbol=req.symbol,
            entry=req.entry,
            market_override=req.resolved_market(),
        )
        return ok({"appended": line})

    @app.put("/api/research/archive/thesis")
    def research_archive_thesis_put(req: ArchiveThesisReq):
        res = archive_call(
            ra.update_thesis_body,
            invalidate_sentinel=False,
            raw_symbol=req.symbol,
            body_md=req.body_md,
            expected_revision=req.expected_revision,
            note=req.note,
            market_override=req.resolved_market(),
        )
        return ok(res)

    @app.post("/api/research/archive/trigger-verify-manual")
    def research_archive_trigger_verify_manual(req: TriggerManualVerifyReq):
        src_url = req.source_url.strip()
        if src_url and not ra.is_valid_http_url(src_url):
            raise HTTPException(
                status_code=422,
                detail="source_url must be a valid http:// or https:// URL with a hostname",
            )
        summary_clean = req.summary.strip()
        if not summary_clean:
            raise HTTPException(status_code=422, detail="summary must be non-empty")
        ver_payload: dict[str, Any] = {
            "method": "manual",
            "status": req.status,
            "verified_at_utc": ra.utc_now_iso_seconds(),
            "ttl_days": req.ttl_days,
            "evidence_tier": req.evidence_tier,
            "summary": summary_clean,
        }
        if req.observed is not None and req.observed != "":
            ver_payload["observed"] = req.observed
        if req.observed_text.strip():
            ver_payload["observed_text"] = req.observed_text.strip()
        if req.source_title.strip():
            ver_payload["source_title"] = req.source_title.strip()
        if src_url:
            ver_payload["source_url"] = src_url

        res = archive_call(
            ra.record_trigger_verifications,
            invalidate_sentinel=True,
            raw_symbol=req.symbol.strip(),
            verifications={req.trigger_id.strip(): ver_payload},
            market_override=req.resolved_market(),
            reject_auto_metrics=True,
            enforce_clear_gate=True,
        )
        if not res.get("updated_ids"):
            conflicts = res.get("skipped_conflicts") or []
            reason = conflicts[0].get("reason") if conflicts else "未找到可更新的目标触发器"
            raise HTTPException(status_code=422, detail=reason)
        return ok(res)

    @app.get("/api/research/engines")
    def research_engines_get():
        return ok(deep_research.detect_available_engines())

    @app.get("/api/research/data")
    def research_data_get(symbol: str = Query(..., min_length=1), include_macro: bool = True, refresh: bool = False):
        def fetch() -> dict[str, Any]:
            rd_kw: dict[str, Any] = {"include_macro": include_macro}
            if refresh and "refresh" in inspect.signature(research_data.collect_research_data).parameters:
                rd_kw["refresh"] = True
            return research_data.collect_research_data(symbol, **rd_kw)

        try:
            bundle, hit = CACHE.get_or_compute(
                research_cache_key(symbol, include_macro), TTL_RESEARCH_SECONDS, fetch, refresh=refresh
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ok(bundle, headers=_cache_headers(hit))

    # ----------------------------------------------------------------- screen 4: universes & tasks
    @app.get("/api/universes")
    def universes_get():
        try:
            return ok({"universes": so.load_universes()})
        except FileNotFoundError:
            return ok({"universes": {}})

    @app.post("/api/universes")
    def universes_save(req: UniverseReq):
        try:
            saved = so.save_universe(
                req.name,
                req.symbols,
                description=req.description,
                allow_overwrite=req.overwrite,
            )
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ok({"name": req.name.strip(), **saved})

    @app.get("/api/compass/macro-overview")
    async def compass_macro_overview(refresh: bool = False):
        bundle = await asyncio.to_thread(macro_compass.collect_macro_overview, refresh=refresh)
        return ok(bundle, headers=_cache_headers(bool(bundle.get("cache_hit"))))

    def _hydrate_compass_logged_opportunities(run_id: str) -> dict[str, Any]:
        """Read-only hydration of persisted Track C shadow-opportunity logs for a compass run."""
        abstention_id: str | None = None
        cards_map: dict[str, str] = {}
        try:
            abstain_rows = _portfolio_op(
                pm.list_idempotent_results_by_prefix,
                key_prefix=f"l1-abstain:{run_id}:",
                expected_operation="log_opportunity",
            )
            for _k, payload in abstain_rows:
                opp_id = str(payload.get("opportunity_id") or "").strip()
                if opp_id:
                    abstention_id = opp_id
                    break
            call_rows = _portfolio_op(
                pm.list_idempotent_results_by_prefix,
                key_prefix=f"l1-call:{run_id}:",
                expected_operation="log_opportunity",
            )
            prefix = f"l1-call:{run_id}:"
            for k, payload in call_rows:
                opp_id = str(payload.get("opportunity_id") or "").strip()
                if not opp_id or not k.startswith(prefix):
                    continue
                rest = k[len(prefix) :]
                card_id = rest.split(":", 1)[0].strip()
                if card_id and card_id not in cards_map:
                    cards_map[card_id] = opp_id
        except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
            logger.debug("Hydrate compass logged opportunities skipped for %s: %s", run_id, exc)
        return {
            "abstention_id": abstention_id,
            "cards": cards_map,
        }

    @app.get("/api/compass/latest")
    def compass_latest():
        latest = macro_compass.get_latest_compass_run()
        if isinstance(latest, dict) and latest.get("run_id"):
            latest = {
                **latest,
                "logged_opportunities": _hydrate_compass_logged_opportunities(str(latest["run_id"])),
            }
        history = macro_compass.list_compass_runs(limit=15)
        active = tasks.get_active_macro_compass()
        return ok(
            {
                "latest": latest,
                "history": history,
                "active_task": active,
            }
        )

    @app.get("/api/compass/history")
    def compass_history(limit: int = Query(20, ge=1, le=60)):
        return ok({"runs": macro_compass.list_compass_runs(limit=limit)})

    @app.get("/api/compass/scorecard")
    async def compass_scorecard(limit_runs: int = Query(50, ge=1, le=200)):
        data = await asyncio.to_thread(
            l1_compass_scorecard.compute_compass_forward_scorecard,
            limit_runs=limit_runs,
        )
        return ok(data)

    @app.get("/api/compass/history/{run_id}")
    def compass_history_detail(run_id: str):
        detail = macro_compass.get_compass_run(run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Compass run not found: {run_id}")
        return ok(
            {
                **detail,
                "logged_opportunities": _hydrate_compass_logged_opportunities(run_id),
            }
        )

    @app.post("/api/compass/history/{run_id}/log-opportunity")
    async def compass_log_opportunity(run_id: str, req: CompassLogOpportunityReq):
        detail = macro_compass.get_compass_run(run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Compass run not found: {run_id}")

        res_obj = detail.get("result") if isinstance(detail.get("result"), dict) else {}
        anchor_map: dict[str, dict[str, Any]] = {}
        snap_sum = res_obj.get("macro_snapshot_summary") if isinstance(res_obj.get("macro_snapshot_summary"), dict) else {}
        for it in snap_sum.get("anchors_items") or []:
            if isinstance(it, dict) and it.get("symbol"):
                anchor_map[str(it["symbol"]).strip().upper()] = it
        hit_ov, cached_ov = macro_compass.CACHE.get(("compass_macro_overview",))
        if hit_ov and isinstance(cached_ov, dict):
            for it in (cached_ov.get("anchors") or {}).get("items") or []:
                if isinstance(it, dict) and it.get("symbol"):
                    anchor_map.setdefault(str(it["symbol"]).strip().upper(), it)

        asset_class_to_market = {
            "us_stock_or_etf": "US_STOCK",
            "a_share": "A_SHARE",
            "commodity": "US_FUTURES",
            "overseas_commodity": "US_FUTURES",
            "cn_future": "CN_FUTURES",
            "cn_futures": "CN_FUTURES",
            "fx": "FX",
            "crypto": "CRYPTO",
            "macro": "MACRO",
        }
        scope_default_symbol = {
            "a_shares": "510300.SS",
            "us_equities": "SPY",
            "commodities": "HG=F",
            "fx": "EURUSD=X",
            "crypto": "BTC-USD",
            "cross_asset": "SPY",
        }

        if req.kind == "l1_abstention":
            if not res_obj.get("abstained"):
                raise HTTPException(
                    status_code=422,
                    detail="该推演记录未触发宪法第 4 条战略留白（abstained=false），无法记为 l1_abstention",
                )
            scopes = res_obj.get("focus_scopes") if isinstance(res_obj.get("focus_scopes"), list) else []
            default_sym = "510300.SS" if scopes == ["a_shares"] else "SPY"
            raw_sym = (req.symbol or "").strip() or default_sym
            direction = req.direction or "long"
            sector_theme = "l1_strategic_abstention"
            idem_prefix = f"l1-abstain:{run_id}"
            root_cause_tag = "l1_constitutional_abstention"
            abstain_rsn = str(res_obj.get("abstain_reason") or "").strip()
            regime_ttl = str(res_obj.get("regime_title") or "").strip()
            base_note = f"[L1战略留白 {run_id}] {regime_ttl} | {abstain_rsn}"
            if req.note.strip():
                base_note = f"{base_note} | 备注: {req.note.strip()}"
        else:
            if not (req.card_id and req.card_id.strip()):
                raise HTTPException(status_code=422, detail="记入 l1_direction_call 必须指定 card_id")
            cards = res_obj.get("directions") if isinstance(res_obj.get("directions"), list) else []
            card = next(
                (c for c in cards if isinstance(c, dict) and str(c.get("id") or "") == req.card_id.strip()),
                None,
            )
            if card is None:
                raise HTTPException(status_code=404, detail=f"Compass direction card not found: {req.card_id}")
            card_dir = str(card.get("direction") or "long").lower()
            direction = req.direction or ("long" if card_dir == "pair" else card_dir)
            if direction not in ("long", "short"):
                direction = "long"

            ref_anchors = [str(s).strip() for s in (card.get("reference_anchors") or []) if str(s or "").strip()]
            leaders = [
                str(ld.get("symbol") or "").strip()
                for ld in (card.get("leaders") or [])
                if isinstance(ld, dict) and str(ld.get("symbol") or "").strip()
            ]
            fallback_sym = scope_default_symbol.get(str(card.get("asset_scope") or ""), "SPY")
            raw_sym = (req.symbol or "").strip() or (ref_anchors[0] if ref_anchors else (leaders[0] if leaders else fallback_sym))
            sector_theme = str(card.get("id") or card.get("title") or "l1_direction")
            idem_prefix = f"l1-call:{run_id}:{card['id']}"
            root_cause_tag = f"l1_{card.get('conviction') or 'medium'}_{card_dir}"
            p_dim = str((card.get("primary_driver") or {}).get("dimension") or "")
            s_dim = str((card.get("secondary_driver") or {}).get("dimension") or "")
            gap = str(card.get("unpriced_gap") or card.get("thesis") or "").strip()
            base_note = (
                f"[L1方向调用 {run_id}] {card.get('title') or card['id']} ({card.get('horizon') or '1Q~2Q'}) | "
                f"{p_dim}+{s_dim} | 预期差: {gap}"
            )
            if req.note.strip():
                base_note = f"{base_note} | 备注: {req.note.strip()}"

        try:
            canon_sym, asset_class = market_snapshot.normalize_symbol(raw_sym)
        except Exception:  # noqa: BLE001
            canon_sym, asset_class = raw_sym.strip().upper(), "us_stock_or_etf"
        market = asset_class_to_market.get(asset_class, "US_STOCK")
        idem_key = f"{idem_prefix}:{canon_sym.upper()}:{direction}"

        # Fast-path idempotent replay for default auto-priced clicks: prevents live-price or
        # cache-TTL drift from triggering HTTP 409 request_hash conflicts on page refresh/retry.
        if req.anchor_price is None and req.planned_stop_price is None and not req.note.strip():
            existing_logged = _portfolio_op(
                pm.lookup_idempotent_result,
                idempotency_key=idem_key,
                expected_operation="log_opportunity",
            )
            if isinstance(existing_logged, dict) and existing_logged.get("opportunity_id"):
                existing_note = str(existing_logged.get("lesson_note") or "")
                return ok(
                    {
                        **existing_logged,
                        "opportunity": dict(existing_logged),
                        "idempotent_replay": True,
                        "run_id": run_id,
                        "card_id": req.card_id,
                        "stop_is_proxy": "[止损采用L1 8%结构代理]" in existing_note,
                        **_safe_attribution_refresh(),
                    }
                )

        anchor_item = anchor_map.get(canon_sym.upper()) or anchor_map.get(raw_sym.strip().upper())
        anchor_price = req.anchor_price
        if anchor_price is None and isinstance(anchor_item, dict):
            raw_last = anchor_item.get("last")
            if isinstance(raw_last, (int, float)) and raw_last > 0:
                anchor_price = float(raw_last)
        if anchor_price is None:
            try:
                snap = await asyncio.to_thread(
                    market_snapshot.get_snapshot,
                    canon_sym,
                    period="3mo",
                    include_macro=False,
                    include_fundamentals=False,
                )
                snap_price = (
                    (snap.get("technicals") or {}).get("last_close")
                    or snap.get("latest_price")
                    or (snap.get("quote") or {}).get("last")
                )
                if isinstance(snap_price, (int, float)) and snap_price > 0:
                    anchor_price = float(snap_price)
            except Exception:  # noqa: BLE001
                anchor_price = None

        if anchor_price is None or anchor_price <= 0:
            raise HTTPException(
                status_code=422,
                detail=f"未能自动获取 {canon_sym} 的有效参考价，请手动传入 anchor_price 后再记入影子机会账本",
            )

        planned_stop = req.planned_stop_price
        stop_is_proxy = False
        if planned_stop is None and isinstance(anchor_item, dict):
            cl_hint = anchor_item.get("chanlun_hint") if isinstance(anchor_item.get("chanlun_hint"), dict) else {}
            if direction == "long":
                zd = cl_hint.get("latest_zd")
                if isinstance(zd, (int, float)) and 0 < float(zd) < anchor_price:
                    planned_stop = float(zd)
            else:
                zg = cl_hint.get("latest_zg")
                if isinstance(zg, (int, float)) and float(zg) > anchor_price:
                    planned_stop = float(zg)
        if planned_stop is None:
            planned_stop = round(anchor_price * (0.92 if direction == "long" else 1.08), 6)
            stop_is_proxy = True

        lesson_note = f"{base_note} [止损采用L1 8%结构代理]" if stop_is_proxy else base_note
        logged = _portfolio_op(
            pm.log_opportunity,
            symbol=canon_sym,
            market=market,
            sector_theme=sector_theme,
            direction=direction,
            kind=req.kind,
            anchor_price=anchor_price,
            planned_stop_price=planned_stop,
            root_cause_tag=root_cause_tag,
            lesson_note=lesson_note[:500],
            status="tracking",
            idempotency_key=idem_key,
        )
        return ok(
            {
                **logged,
                "idempotent_replay": bool(logged.get("idempotent_replay", False)),
                "run_id": run_id,
                "card_id": req.card_id,
                "stop_is_proxy": stop_is_proxy,
                **_safe_attribution_refresh(),
            }
        )

    @app.post("/api/tasks/macro-compass", status_code=202)
    async def task_macro_compass(req: MacroCompassTaskReq):
        eng_info = deep_research.detect_available_engines()
        chosen_engine = req.engine or (eng_info.get("default_engine") or "")
        if not chosen_engine or not deep_research.resolve_engine_binary(chosen_engine):
            raise HTTPException(
                status_code=503,
                detail="本机未检测到可用 AI 推演引擎（Claude Code 或 Codex CLI），请检查 CLI 安装与登录状态。",
            )
        params = {
            "engine": chosen_engine,
            "effort": req.effort,
            "pipeline_mode": req.pipeline_mode,
            "judge_engine": req.judge_engine,
            "focus_scopes": macro_compass.normalize_focus_scopes(req.focus_scopes),
            "focus_prompt": req.focus_prompt.strip(),
            "refresh_macro": req.refresh_macro,
        }
        try:
            task, already_running = tasks.start_macro_compass(params)
        except TaskStoppingConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        summary = {**task.summary(), "already_running": already_running}
        return ok(summary, status_code=202)

    @app.post("/api/tasks/scan", status_code=202)
    async def task_scan(req: ScanTaskReq):
        try:
            targets = await asyncio.to_thread(so.resolve_targets, universe_names=req.universes, symbols=req.symbols)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not targets:
            raise HTTPException(status_code=422, detail="No scan targets resolved")
        dumped = req.model_dump()
        if req.compass_context is not None:
            # Canonicalize expected_directions keys and strictly enforce A-share short ban on explicit & implicit short legs
            norm_expected: dict[str, str] = {}
            forbidden_a_share_shorts: list[str] = []
            for raw_sym, exp_dir in req.compass_context.expected_directions.items():
                s = str(raw_sym or "").strip()
                if not s:
                    continue
                norm_expected[s.upper()] = exp_dir
                try:
                    canon_sym, ac = market_snapshot.normalize_symbol(s)
                    norm_expected[canon_sym.upper()] = exp_dir
                    if exp_dir == "short" and ac == "a_share" and canon_sym not in forbidden_a_share_shorts:
                        forbidden_a_share_shorts.append(canon_sym)
                except Exception:
                    pass
            # Also check implicit short targets when the Compass card direction itself is "short"
            if req.compass_context.direction == "short":
                for _mkt, tgt_sym in targets:
                    try:
                        canon_sym, ac = market_snapshot.normalize_symbol(str(tgt_sym))
                        explicit_dir = norm_expected.get(canon_sym.upper()) or norm_expected.get(str(tgt_sym).upper())
                        if ac == "a_share" and explicit_dir != "long" and canon_sym not in forbidden_a_share_shorts:
                            forbidden_a_share_shorts.append(canon_sym)
                    except Exception:
                        pass
            if forbidden_a_share_shorts:
                raise HTTPException(
                    status_code=422,
                    detail=f"A 股严禁作为做空标的（请改用美股/ETF、商品期货或外汇空头代理）：{', '.join(forbidden_a_share_shorts)}",
                )
            dumped["compass_context"] = {
                **req.compass_context.model_dump(),
                "expected_directions": norm_expected,
            }
        params = {**dumped, "targets": [list(t) for t in targets]}
        return ok(tasks.start("scan", params).summary(), status_code=202)

    @app.post("/api/tasks/research-refresh", status_code=202)
    async def task_research_refresh(req: ResearchRefreshTaskReq):
        if not req.symbol.strip():
            raise HTTPException(status_code=422, detail="symbol must be non-empty")
        params = {
            "symbol": req.symbol.strip(),
            "include_macro": req.include_macro,
            "market": req.resolved_market(),
        }
        return ok(tasks.start("research_refresh", params).summary(), status_code=202)

    @app.post("/api/tasks/deep-research", status_code=202)
    async def task_deep_research(req: DeepResearchTaskReq):
        if not req.symbol.strip():
            raise HTTPException(status_code=422, detail="symbol must be non-empty")
        try:
            _, resolved_market, norm_symbol, _ = ra.resolve_archive_dir(
                req.symbol.strip(),
                market_override=req.resolved_market(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if not deep_research.resolve_engine_binary(req.engine):
            raise HTTPException(
                status_code=503,
                detail=f"本机未检测到可用的 `{req.engine}` 研究引擎，请在弹窗中切换其他可用引擎或检查 CLI 安装。",
            )

        params = {
            "symbol": norm_symbol,
            "market": resolved_market,
            "mode": req.mode,
            "engine": req.engine,
            "focus_prompt": req.focus_prompt.strip(),
            "include_macro": req.include_macro,
        }
        task, already_running = tasks.start_deep_research(params)
        summary = {**task.summary(), "already_running": already_running}
        return ok(summary, status_code=202)

    @app.post("/api/tasks/sentinel", status_code=202)
    async def task_sentinel(req: SentinelTaskReq):
        return ok(tasks.start("sentinel", req.model_dump()).summary(), status_code=202)

    @app.post("/api/tasks/verify-triggers", status_code=202)
    async def task_verify_triggers(req: TriggerVerifyTaskReq):
        eng_info = deep_research.detect_available_engines()
        chosen_engine = req.engine or (eng_info.get("default_engine") or "")
        if not chosen_engine or not deep_research.resolve_engine_binary(chosen_engine):
            raise HTTPException(
                status_code=503,
                detail="本机未检测到可用 AI 核验引擎（Claude Code 或 Codex CLI），请先检查 CLI 安装或使用手动核验。",
            )
        norm_symbol = ""
        resolved_market = req.resolved_market()
        if req.symbol.strip():
            try:
                _, resolved_market, norm_symbol, _ = ra.resolve_archive_dir(
                    req.symbol.strip(),
                    market_override=resolved_market,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        params = {
            "symbol": norm_symbol,
            "market": resolved_market,
            "trigger_ids": [t.strip() for t in req.trigger_ids if t.strip()],
            "engine": chosen_engine,
            "force": req.force,
            "ttl_days": req.ttl_days,
        }
        return ok(tasks.start("trigger_verify", params).summary(), status_code=202)

    @app.get("/api/tasks")
    def task_list():
        return ok({"tasks": tasks.list()})

    @app.get("/api/tasks/{task_id}")
    def task_detail(task_id: str):
        detail = tasks.detail(task_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
        return ok(detail)

    @app.post("/api/tasks/{task_id}/cancel")
    def task_cancel(task_id: str):
        cancelled = tasks.cancel(task_id)
        if cancelled is None:
            raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
        return ok(cancelled)

    # ----------------------------------------------------------------- local SQLite warehouse & history
    @app.get("/api/data/warehouse")
    def data_warehouse():
        return ok(data_store.get_store().warehouse_summary())

    @app.post("/api/data/health-check")
    async def data_health_check_post(req: DataHealthCheckReq):
        try:
            report = await asyncio.to_thread(
                data_health_check.run_data_health_check,
                universes=req.universes or None,
                symbols=req.symbols or None,
                refresh=req.refresh,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ok(report)

    @app.get("/api/history/scans")
    def history_scans_list(limit: int = Query(30, ge=1, le=200)):
        return ok({"runs": data_store.get_store().list_scan_runs(limit=limit)})

    @app.get("/api/history/scans/{run_id}")
    def history_scan_detail(run_id: str):
        rec = data_store.get_store().get_scan_run(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Scan run not found: {run_id}")
        return ok(rec)

    @app.get("/api/history/sentinel")
    def history_sentinel_list(limit: int = Query(20, ge=1, le=100)):
        return ok({"runs": data_store.get_store().list_sentinel_runs(limit=limit)})

    @app.get("/api/history/sentinel/{run_id}")
    def history_sentinel_detail(run_id: str):
        rec = data_store.get_store().get_sentinel_run(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Sentinel run not found: {run_id}")
        return ok(rec)

    @app.get("/api/tasks/{task_id}/events")
    async def task_events(task_id: str, request: Request):
        task = tasks.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
        try:
            last_id = int(request.headers.get("last-event-id", "0"))
        except ValueError:
            last_id = 0

        async def stream() -> AsyncIterator[str]:
            queue, replay = tasks.subscribe(task)
            try:
                last_seq = last_id
                for ev in replay:
                    if ev["seq"] > last_seq:
                        last_seq = ev["seq"]
                        yield _sse(ev)
                if queue is None:
                    return
                while True:
                    try:
                        ev = await asyncio.wait_for(queue.get(), timeout=SSE_HEARTBEAT_SECONDS)
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": ping\n\n"
                        continue
                    if ev["seq"] <= last_seq:
                        continue
                    last_seq = ev["seq"]
                    yield _sse(ev)
                    if ev["type"] in TERMINAL_EVENT_TYPES:
                        return
            finally:
                tasks.unsubscribe(task, queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
        )

    # ----------------------------------------------------------------- evolution (Three-Ring Self-Evolving System)
    @app.get("/api/evolution/scorecard")
    def evolution_scorecard():
        return ok(_build_scorecard_payload())

    @app.post("/api/evolution/backfill")
    def evolution_run_backfill(req: EvolutionBackfillReq | None = None):
        body = req or EvolutionBackfillReq()
        run_res = evo_engine.run_outcome_backfill(
            portfolio_dir=pm.DEFAULT_PORTFOLIO_DIR,
            dry_run=body.dry_run,
            max_items=body.max_items,
        )
        scorecard = _build_scorecard_payload()
        return ok({"run": _format_backfill_run(run_res), "scorecard": scorecard})

    @app.get("/api/evolution/backfill-history")
    def evolution_backfill_history(limit: int = Query(default=30, ge=1, le=200)):
        store = evo_store.get_evolution_store()
        runs = [_format_backfill_run(r) for r in store.list_backfill_runs(limit=limit)]
        preds = [_format_l3_prediction(p) for p in store.list_l3_predictions(limit=100)]
        return ok({"runs": runs, "l3_predictions": preds})

    @app.get("/api/evolution/episodes")
    def evolution_list_episodes(
        layer: str | None = None,
        case_type: str | None = None,
        asset_class: str | None = None,
        active_only: bool = False,
        limit: int = Query(default=200, ge=1, le=500),
    ):
        norm_case_type = _EPISODE_CASE_TYPE_ALIAS.get(case_type.strip().lower(), case_type) if case_type else None
        rows = emo.list_episodes(
            layer=layer,
            case_type=norm_case_type,
            asset_class=asset_class,
            active_only=active_only,
            limit=limit,
        )
        return ok({"episodes": [_format_episode(r) for r in rows]})

    @app.post("/api/evolution/episodes")
    def evolution_create_episode(req: CreateEpisodeReq):
        norm_case_type = _EPISODE_CASE_TYPE_ALIAS.get(req.case_type.strip().lower(), req.case_type.strip().lower())
        norm_asset_class = _EPISODE_ASSET_CLASS_ALIAS.get(
            (req.asset_class or "multi_asset").strip().lower(),
            (req.asset_class or "multi_asset").strip().lower(),
        )
        raw_dir = (req.direction or req.direction_bias or "both").strip().lower()
        if raw_dir == "pair":
            raw_dir = "both"
        structure_pattern = (req.core_pattern or req.pattern_summary or "").strip()
        lesson_summary = (req.decision_rule or req.lesson_rule or "").strip()
        failure_mode = (req.falsification_signal or req.anti_pattern or "").strip()
        raw_tags = req.regime_signature if req.regime_signature is not None else (req.regime_tags or [])
        regime_sig: dict[str, Any] = {"tags": [str(x).strip() for x in raw_tags if str(x).strip()]} if raw_tags else {}
        evidence_refs = list(req.source_trade_ids or [])
        if req.source_ref and req.source_ref.strip() and req.source_ref.strip() not in evidence_refs:
            evidence_refs.append(req.source_ref.strip())
        if req.source_symbol and req.source_symbol.strip() and req.source_symbol.strip() not in evidence_refs:
            evidence_refs.append(req.source_symbol.strip())
        try:
            created = emo.add_episode(
                layer=req.layer,
                case_type=norm_case_type,
                title=req.title,
                lesson_summary=lesson_summary,
                asset_class=norm_asset_class,
                sector_theme=req.sector_theme,
                direction=raw_dir,
                regime_signature=regime_sig,
                structure_pattern=structure_pattern,
                failure_mode=failure_mode,
                leading_indicators=req.leading_indicators or [],
                evidence_refs=evidence_refs,
                active=req.active,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ok({"episode": _format_episode(created)})

    @app.patch("/api/evolution/episodes/{episode_id}")
    def evolution_update_episode(episode_id: str, req: UpdateEpisodeReq):
        patch: dict[str, Any] = {}
        if req.active is not None:
            patch["active"] = req.active
        if req.title is not None:
            patch["title"] = req.title
        if req.asset_class is not None:
            patch["asset_class"] = req.asset_class
        if req.sector_theme is not None:
            patch["sector_theme"] = req.sector_theme
        if req.direction is not None or req.direction_bias is not None:
            raw_dir = (req.direction or req.direction_bias or "both").strip().lower()
            patch["direction"] = "both" if raw_dir == "pair" else raw_dir
        if req.core_pattern is not None or req.pattern_summary is not None:
            patch["structure_pattern"] = req.core_pattern if req.core_pattern is not None else req.pattern_summary
        if req.decision_rule is not None or req.lesson_rule is not None:
            patch["lesson_summary"] = req.decision_rule if req.decision_rule is not None else req.lesson_rule
        if req.falsification_signal is not None or req.anti_pattern is not None:
            patch["failure_mode"] = (
                req.falsification_signal if req.falsification_signal is not None else req.anti_pattern
            )
        if req.leading_indicators is not None:
            patch["leading_indicators"] = req.leading_indicators
        if req.regime_signature is not None or req.regime_tags is not None:
            raw_tags = req.regime_signature if req.regime_signature is not None else (req.regime_tags or [])
            patch["regime_signature"] = {"tags": [str(x).strip() for x in raw_tags if str(x).strip()]}
        try:
            updated = emo.update_episode(episode_id, patch)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ok({"episode": _format_episode(updated)})

    @app.post("/api/evolution/episodes/seed")
    def evolution_seed_episodes():
        seed_res = emo.seed_default_episodes()
        active_rows = emo.list_episodes(active_only=True, limit=500)
        return ok(
            {
                "seeded_count": int(seed_res.get("seeded_count", 0)),
                "total_active": len(active_rows),
                "episodes": [_format_episode(r) for r in active_rows],
            }
        )

    @app.post("/api/evolution/episodes/retrieve")
    def evolution_retrieve_episodes(req: RetrieveEpisodesReq):
        if req.mode == "l1":
            diag = req.constitutional_diagnostics or _regime_preset_to_diagnostics(req.regime_preset)
            raw_cases = emo.retrieve_episodes_for_l1(
                diag,
                top_k=req.top_k,
                record_recall=False,
            )
            cases = [
                {
                    **c,
                    "layer": "L1",
                    "lesson_rule": c.get("lesson_summary") or c.get("decision_rule") or "",
                    "warning_text": c.get("structure_pattern") or c.get("lesson_summary") or "",
                }
                for c in raw_cases
            ]
            return ok({"mode": "l1", "cases": cases})
        raw_cases = emo.retrieve_episodes_for_l3(
            asset_class=req.asset_class or "general",
            sector_theme=req.sector_theme or "",
            direction_bias=req.direction_bias or "neutral",
            top_k=req.top_k,
            record_recall=False,
        )
        cases = [
            {
                **c,
                "layer": c.get("layer") or "L3",
                "lesson_rule": c.get("lesson_summary") or c.get("decision_rule") or "",
                "warning_text": c.get("structure_pattern") or c.get("lesson_summary") or "",
            }
            for c in raw_cases
        ]
        return ok({"mode": "l3", "cases": cases})

    @app.get("/api/evolution/proposals")
    def evolution_list_proposals(
        status: str | None = None,
        target_layer: str | None = None,
        limit: int = Query(default=200, ge=1, le=500),
    ):
        store = evo_store.get_evolution_store()
        proposals = [
            _format_proposal(p)
            for p in store.list_proposals(status=status, target_layer=target_layer, limit=limit)
        ]
        blind_spots = [
            _format_blind_spot(b, i)
            for i, b in enumerate(evo_prop.detect_recurring_blind_spots(portfolio_dir=pm.DEFAULT_PORTFOLIO_DIR))
        ]
        return ok(
            {
                "proposals": proposals,
                "parameter_bounds": _format_parameter_bounds(),
                "active_overrides": _get_effective_parameter_profile(),
                "blind_spots": blind_spots,
            }
        )

    @app.post("/api/evolution/proposals")
    def evolution_create_proposal(req: CreateProposalReq):
        norm_layer = str(req.target_layer or "").strip().upper()
        raw_category = str(req.category or "").strip().lower()
        raw_pt = str(req.proposal_type or "").strip().lower()
        param_key = str(req.parameter_key or "").strip()

        if raw_category:
            if raw_category not in evo_prop.VALID_CATEGORIES:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unsupported category {raw_category!r}; must be one of {list(evo_prop.VALID_CATEGORIES)}",
                )
            category = raw_category
        elif raw_pt:
            if raw_pt in evo_prop.VALID_CATEGORIES:
                category = raw_pt
            elif raw_pt == "parameter_tuning" and param_key in evo_prop.EVOLVABLE_PARAMETER_BOUNDS:
                category = str(evo_prop.EVOLVABLE_PARAMETER_BOUNDS[param_key].get("category") or "l4_geometry")
            else:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Unsupported proposal category {raw_pt!r}; "
                        f"must be one of {list(evo_prop.VALID_CATEGORIES)}"
                    ),
                )
        elif param_key in evo_prop.EVOLVABLE_PARAMETER_BOUNDS:
            category = str(evo_prop.EVOLVABLE_PARAMETER_BOUNDS[param_key].get("category") or "l4_geometry")
        elif norm_layer in _PROPOSAL_LAYER_DEFAULT_CATEGORY:
            category = _PROPOSAL_LAYER_DEFAULT_CATEGORY[norm_layer]
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Missing valid category or target_layer; valid categories: {list(evo_prop.VALID_CATEGORIES)}",
            )

        if not param_key:
            if category in ("l3_indicator", "episodic_distillation"):
                slug = re.sub(r"[^a-z0-9]+", "_", f"{norm_layer.lower()}_{category}").strip("_")
                param_key = f"custom.{slug or category}"
            else:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"parameter_key is required for category {category!r}; "
                        f"choose a bounded key from EVOLVABLE_PARAMETER_BOUNDS or use category "
                        f"'l3_indicator' / 'episodic_distillation' with a 'custom.<slug>' key."
                    ),
                )
        proposed_val = req.proposed_value if req.proposed_value is not None else (req.expected_impact or "enabled")
        try:
            created = evo_prop.create_proposal(
                target_layer=req.target_layer,
                category=category,
                title=req.title,
                rationale=req.rationale,
                parameter_key=param_key,
                proposed_value=proposed_val,
                current_value=req.current_value,
                evidence_refs=req.evidence_refs,
                evidence_sample_count=req.evidence_sample_count,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ok({"proposal": _format_proposal(created)})

    @app.post("/api/evolution/proposals/detect")
    def evolution_detect_blind_spots():
        raw_spots = evo_prop.detect_recurring_blind_spots(portfolio_dir=pm.DEFAULT_PORTFOLIO_DIR)
        return ok({"blind_spots": [_format_blind_spot(b, i) for i, b in enumerate(raw_spots)]})

    @app.post("/api/evolution/proposals/{proposal_id}/verify")
    def evolution_verify_proposal(proposal_id: str):
        try:
            verified = evo_prop.verify_proposal(
                proposal_id,
                portfolio_dir=pm.DEFAULT_PORTFOLIO_DIR,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ok({"proposal": _format_proposal(verified)})

    @app.post("/api/evolution/proposals/{proposal_id}/decision")
    def evolution_decide_proposal(proposal_id: str, req: ProposalDecisionReq):
        try:
            updated = evo_prop.decide_proposal(
                proposal_id,
                action=req.action,
                reviewer_note=req.reviewer_note,
                force_override=req.force_override,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ok(
            {
                "proposal": _format_proposal(updated),
                "active_overrides": _get_effective_parameter_profile(),
            }
        )

    @app.post("/api/evolution/sync-compass")
    def evolution_sync_compass():
        sync_res = evo_engine.sync_historical_compass_runs(
            portfolio_dir=pm.DEFAULT_PORTFOLIO_DIR,
        )
        return ok(
            {
                "sync": sync_res,
                "scorecard": _build_scorecard_payload(),
            }
        )

    def _canonicalize_walkforward_report(raw: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        embedded = raw.get("report")
        if isinstance(embedded, dict) and embedded:
            report = dict(embedded)
            for fallback_key in (
                "run_id",
                "started_at_utc",
                "completed_at_utc",
                "desk_db_path",
                "symbols_count",
                "signals_count",
                "split_cutoff_date",
                "candidates_tested",
                "proposals_created",
                "runtime_seconds",
            ):
                if report.get(fallback_key) is None and raw.get(fallback_key) is not None:
                    report[fallback_key] = raw[fallback_key]
            if report.get("episodes_persisted") is None and raw.get("episodes_distilled") is not None:
                report["episodes_persisted"] = raw["episodes_distilled"]
        else:
            report = dict(raw)

        winners = list(report.get("winners") or [])
        overfit_or_rejected = list(report.get("overfit_or_rejected") or [])
        report["winners"] = winners
        report["overfit_or_rejected"] = overfit_or_rejected
        if not isinstance(report.get("candidates"), list):
            report["candidates"] = winners + overfit_or_rejected
        report.setdefault("created_proposal_ids", [])
        report.setdefault("episodes_persisted", 0)
        report.setdefault("proposals_created", len(report["created_proposal_ids"]))
        return report

    @app.get("/api/evolution/walkforward/latest")
    def evolution_walkforward_latest():
        store = evo_store.get_evolution_store()
        canonical_run = _canonicalize_walkforward_report(store.get_latest_walkforward_run())
        return ok(
            {
                "status": "ok",
                "has_run": canonical_run is not None,
                "run": canonical_run,
            }
        )

    @app.post("/api/evolution/walkforward/run")
    def evolution_walkforward_run(req: WalkforwardRunReq | None = None):
        body = req or WalkforwardRunReq()
        import evolution_walkforward as evo_wf

        result = evo_wf.run_walkforward_evolution_lab(
            distill_episodes=body.distill_episodes,
            propose_winners=body.propose_winners,
        )
        canonical_run = _canonicalize_walkforward_report(result)
        return ok(
            {
                "status": "ok",
                "has_run": True,
                "run": canonical_run,
                "scorecard": _build_scorecard_payload(),
            }
        )

    # ----------------------------------------------------------------- forward decisions (TRADE / NO_TRADE / WATCH)
    @app.get("/api/decisions")
    def decisions_list(
        decision_type: str | None = None,
        status: str | None = None,
        symbol: str | None = None,
        sector_theme: str | None = None,
        needs_review: bool | None = None,
        oos_only: bool = False,
        limit: int = Query(default=100, ge=1, le=500),
    ):
        rows = dl.list_decisions(
            decision_type=decision_type,
            status=status,
            symbol=symbol,
            sector_theme=sector_theme,
            needs_review=needs_review,
            oos_only=oos_only,
            limit=limit,
        )
        return ok({"count": len(rows), "decisions": rows})

    @app.get("/api/decisions/scorecard")
    def decisions_scorecard(oos_only: bool = True):
        return ok(dl.compute_decision_scorecard(oos_only=oos_only))

    @app.post("/api/decisions/brief")
    def decisions_brief(req: DecisionBriefReq):
        try:
            brief = dl.build_pre_decision_brief(
                req.symbol,
                market=req.market,
                asset_class=req.asset_class,
                sector_theme=req.sector_theme,
                direction=req.direction,
                structure_pattern=req.structure_pattern,
                top_k=req.top_k,
                record_recall=req.record_recall,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ok(brief)

    @app.post("/api/decisions")
    def decisions_record(req: RecordDecisionReq):
        try:
            created = dl.record_decision(
                req.symbol,
                req.decision_type,
                direction=req.direction,
                market=req.market,
                asset_class=req.asset_class,
                sector_theme=req.sector_theme,
                confidence=req.confidence,
                reason_tag=req.reason_tag,
                reason_summary=req.reason_summary,
                thesis_summary=req.thesis_summary,
                anchor_price=req.anchor_price,
                planned_entry=req.planned_entry,
                planned_stop=req.planned_stop,
                planned_target=req.planned_target,
                trigger_conditions=req.trigger_conditions,
                invalidation_conditions=req.invalidation_conditions,
                fetch_live=req.fetch_live,
                recalled_episode_ids=req.recalled_episode_ids,
                pre_decision_stats=req.pre_decision_stats,
                evolution_response=req.evolution_response,
                linked_position_id=req.linked_position_id,
                parent_decision_id=req.parent_decision_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ok({"decision": created, "scorecard": dl.compute_decision_scorecard(oos_only=True)})

    @app.post("/api/decisions/verify")
    def decisions_verify(req: VerifyDecisionsReq | None = None):
        body = req or VerifyDecisionsReq()
        res = dl.verify_decisions(
            decision_id=body.decision_id,
            as_of_date=body.as_of_date,
            portfolio_dir=pm.DEFAULT_PORTFOLIO_DIR,
            dry_run=body.dry_run,
        )
        return ok({"verification": res, "scorecard": dl.compute_decision_scorecard(oos_only=True)})

    @app.post("/api/decisions/{decision_id}/review")
    def decisions_review(decision_id: str, req: ReviewDecisionReq):
        try:
            res = dl.review_decision(
                decision_id,
                thesis_verdict=req.thesis_verdict,
                timing_execution_verdict=req.timing_execution_verdict,
                review_note=req.review_note,
                realized_r=req.realized_r,
                counterfactual_override=req.counterfactual_override,
                distill_episode=req.distill_episode,
                lesson_override=req.lesson_override,
            )
        except ValueError as exc:
            code = 404 if "not found" in str(exc).lower() else 400
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        return ok({**res, "scorecard": dl.compute_decision_scorecard(oos_only=True)})

    @app.get("/api/decisions/{decision_id}")
    def decisions_get(decision_id: str):
        store = evo_store.get_evolution_store()
        rec = store.get_decision(decision_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Decision not found: {decision_id}")
        return ok({"decision": rec})

    @app.api_route("/api/{rest_of_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def api_not_found(rest_of_path: str):
        raise HTTPException(status_code=404, detail=f"Unknown API route: /api/{rest_of_path}")

    # ----------------------------------------------------------------- static SPA
    dist = frontend_dist if frontend_dist is not None else FRONTEND_DIST
    index_path = os.path.join(dist, "index.html")
    if os.path.isfile(index_path):
        assets_dir = os.path.join(dist, "assets")
        if os.path.isdir(assets_dir):
            app.mount("/assets", _ImmutableStaticFiles(directory=assets_dir), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            static = _safe_static_path(dist, full_path) if full_path else None
            if static:
                return FileResponse(static)
            return FileResponse(index_path, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()

__all__ = ["app", "create_app", "sanitize"]
