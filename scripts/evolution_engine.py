#!/usr/bin/env python3
"""Inner Ring Engine for the Three-Ring Self-Evolving Investment System.

Provides:
1. Deterministic multi-horizon price-path backfill evaluator (``evaluate_price_path_horizons``)
   with true signed returns, R-multiples, MFE/MAE, stop-hit sequencing, and sector benchmark alpha.
2. Automated Track C opportunity & L3 prediction ledger backfill runner (``run_outcome_backfill``)
   with Brier score computation and archive auto-sync.
3. Decoupled L1-L4 trade attribution classifier (``classify_trade_attribution``).
4. Complete Three-Ring Evolution Scorecard generator (``compute_evolution_scorecard``) for API & UI.
"""
# ruff: noqa: EXE001, UP017
from __future__ import annotations

import json
import math
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import portfolio_manager as pm
from evolution_store import (
    L0_CONSTITUTIONAL_INVARIANTS,
    EvolutionStore,
    get_evolution_store,
    utc_now_iso,
)

CONFIDENCE_PROB_MAP: dict[str, float] = {
    "low": 0.45,
    "medium": 0.65,
    "high": 0.80,
}

SECTOR_BENCHMARK_MAP: dict[str, str] = {
    # US & global thematic sectors
    "semis": "SMH",
    "semis_ai": "SMH",
    "us_semis_ai": "SMH",
    "ai_semis": "SMH",
    "ai": "SMH",
    "power_grid": "XLU",
    "us_power_grid": "XLU",
    "utilities": "XLU",
    "grid": "XLU",
    "nuclear": "XLU",
    "energy": "XLE",
    "commodities_energy": "XLE",
    "oil": "XLE",
    "oil_gas": "XLE",
    "precious_metals": "GLD",
    "commodities_precious": "GLD",
    "gold": "GLD",
    "silver": "GLD",
    "base_metals": "COPX",
    "commodities_base": "COPX",
    "metals_equities": "COPX",
    "copper": "COPX",
    "mining": "COPX",
    "tech": "QQQ",
    "software": "QQQ",
    "cloud": "QQQ",
    "us_megacap_cashflow": "QQQ",
    "megacap": "QQQ",
    "industrials": "XLI",
    "defense": "XLI",
    "aerospace": "XLI",
    "financials": "XLF",
    "banks": "XLF",
    "healthcare": "XLV",
    "biotech": "XLV",
    "pharma": "XLV",
    "materials": "XLB",
    "chemicals": "XLB",
    "shipping": "BDRY",
    "freight": "BDRY",
    "crypto": "BTC-USD",
    "digital_assets": "BTC-USD",
    "fx": "DX-Y.NYB",
    "fx_majors": "DX-Y.NYB",
    "forex": "DX-Y.NYB",
    # Broad market fallbacks
    "us_equity": "SPY",
    "us_stock_or_etf": "SPY",
    "us": "SPY",
    "us_sectors": "SPY",
    "a_share": "510300.SS",
    "a_shares": "510300.SS",
    "a_shares_etfs": "510300.SS",
    "a_shares_themes": "510300.SS",
}

_LAYER_ATTRIBUTION_MAP: dict[str, tuple[str, str]] = {
    "l1_regime_headwind": ("L1", "L1 宏观/周期方向误判"),
    "l2_weak_leader": ("L2", "L2 选错跟风弱标的"),
    "l3_thesis_falsified": ("L3", "L3 逻辑/指标证伪"),
    "l4_chased_extended": ("L4", "L4 执行/纪律损耗"),
    "shaken_out_30m_noise": ("L4", "L4 执行/纪律损耗"),
    "premature_profit_taking": ("L4", "L4 执行/纪律损耗"),
    "discipline_rule_breach": ("L4", "L4 执行/纪律损耗"),
    "normal_pilot_cost": ("pilot_cost", "正常 30m 试仓摩擦"),
    "full_main_wave_ride": ("alpha_win", "正向右偏兑现"),
    "clean_pyramid_win": ("alpha_win", "正向右偏兑现"),
    "disciplined_trailing_exit": ("alpha_win", "正向右偏兑现"),
    "thesis_target_reached": ("alpha_win", "正向右偏兑现"),
    "leader_rotation_upgrade": ("alpha_win", "正向右偏兑现"),
}

_LAYER_ORDER: tuple[tuple[str, str], ...] = (
    ("L1", "L1 宏观/周期方向误判"),
    ("L2", "L2 选错跟风弱标的"),
    ("L3", "L3 逻辑/指标证伪"),
    ("L4", "L4 执行/纪律损耗"),
    ("pilot_cost", "正常 30m 试仓摩擦"),
    ("alpha_win", "正向右偏兑现"),
    ("unclassified", "未归因"),
)


@dataclass(frozen=True)
class _ParsedBar:
    bar_date: date
    open: float
    high: float
    low: float
    close: float


def _parse_date(raw: Any) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, (int, float)) and math.isfinite(float(raw)):
        try:
            return datetime.fromtimestamp(float(raw), tz=timezone.utc).date()
        except (OverflowError, OSError, ValueError):
            return None
    text = str(raw).strip()
    if not text:
        return None
    # Strip trailing UTC / Z and try ISO date prefix first
    head = text[:10]
    if len(head) == 10 and head[4] == "-" and head[7] == "-":
        try:
            return date.fromisoformat(head)
        except ValueError:
            pass
    for fmt in (
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%d %H:%M UTC",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _parse_bars(bars: list[dict[str, Any]] | None) -> list[_ParsedBar]:
    if not bars:
        return []
    by_date: dict[date, _ParsedBar] = {}
    for item in bars:
        if not isinstance(item, dict):
            continue
        raw_dt = (
            item.get("date")
            if item.get("date") is not None
            else item.get("timestamp")
            if item.get("timestamp") is not None
            else item.get("time")
            if item.get("time") is not None
            else item.get("label")
        )
        dt = _parse_date(raw_dt)
        if dt is None:
            continue
        raw_close = item.get("close") if item.get("close") is not None else item.get("Close")
        if raw_close is None:
            continue
        try:
            close_v = float(raw_close)
            raw_open = item.get("open") if item.get("open") is not None else item.get("Open")
            open_v = float(raw_open) if raw_open is not None else close_v
            raw_high = item.get("high") if item.get("high") is not None else item.get("High")
            high_v = float(raw_high) if raw_high is not None else max(open_v, close_v)
            raw_low = item.get("low") if item.get("low") is not None else item.get("Low")
            low_v = float(raw_low) if raw_low is not None else min(open_v, close_v)
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in (open_v, high_v, low_v, close_v)):
            continue
        if close_v <= 0 or high_v <= 0 or low_v <= 0:
            continue
        by_date[dt] = _ParsedBar(bar_date=dt, open=open_v, high=high_v, low=low_v, close=close_v)
    return [by_date[d] for d in sorted(by_date.keys())]


def resolve_benchmark_symbol(sector_theme: str = "", market: str = "") -> str:
    """Resolve a sector or market benchmark ETF symbol with safe empty-string fallback."""
    clean_sector = str(sector_theme or "").strip().lower().replace("-", "_").replace(" ", "_")
    if clean_sector in SECTOR_BENCHMARK_MAP:
        return SECTOR_BENCHMARK_MAP[clean_sector]
    for token in clean_sector.split("_"):
        if token and token in SECTOR_BENCHMARK_MAP:
            return SECTOR_BENCHMARK_MAP[token]
    for key, bm in SECTOR_BENCHMARK_MAP.items():
        if key and key in clean_sector:
            return bm
    clean_market = str(market or "").strip().lower().replace("-", "_").replace(" ", "_")
    if clean_market in SECTOR_BENCHMARK_MAP:
        return SECTOR_BENCHMARK_MAP[clean_market]
    return ""


def _compute_benchmark_return(
    bm_bars: list[_ParsedBar],
    anchor_dt: date,
    end_dt: date,
) -> float | None:
    if not bm_bars:
        return None
    anchor_candidates = [b for b in bm_bars if b.bar_date <= anchor_dt]
    if anchor_candidates:
        bm_anchor = anchor_candidates[-1]
    else:
        near = [b for b in bm_bars if 0 <= (b.bar_date - anchor_dt).days <= 5]
        if not near:
            return None
        bm_anchor = near[0]
    end_candidates = [b for b in bm_bars if b.bar_date <= end_dt and b.bar_date >= bm_anchor.bar_date]
    if not end_candidates:
        return None
    bm_end = end_candidates[-1]
    if bm_anchor.close <= 0:
        return None
    return ((bm_end.close - bm_anchor.close) / bm_anchor.close) * 100.0


def evaluate_price_path_horizons(
    bars: list[dict[str, Any]],
    *,
    anchor_date: str,
    anchor_price: float,
    stop_price: float | None,
    direction: str,
    horizons: tuple[int, ...] = (30, 90, 180),
    benchmark_bars: list[dict[str, Any]] | None = None,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Pure deterministic multi-horizon evaluator over OHLCV bars.

    Computes true signed returns, R-multiples, MFE/MAE, stop-hit sequencing before peak MFE,
    big-move recall flag, and optional sector benchmark alpha across each requested horizon.
    """
    norm_dir = str(direction or "").strip().lower()
    if norm_dir not in ("long", "short"):
        raise ValueError(f"direction must be 'long' or 'short', got {direction!r}")
    anc_price = float(anchor_price)
    if not math.isfinite(anc_price) or anc_price <= 0:
        raise ValueError(f"anchor_price must be a finite positive float, got {anchor_price!r}")
    anchor_dt = _parse_date(anchor_date)
    if anchor_dt is None:
        raise ValueError(f"Invalid anchor_date: {anchor_date!r}")

    parsed = _parse_bars(bars)
    bm_parsed = _parse_bars(benchmark_bars) if benchmark_bars else []

    explicit_as_of = _parse_date(as_of_date) if as_of_date is not None else None
    if explicit_as_of is not None:
        effective_as_of = explicit_as_of
    elif parsed:
        effective_as_of = max(anchor_dt, parsed[-1].bar_date)
    else:
        effective_as_of = anchor_dt

    # Enforce strict no-lookahead cap at effective_as_of
    path_bars = [b for b in parsed if anchor_dt < b.bar_date <= effective_as_of]

    unit_1r: float | None = None
    eff_stop: float | None = None
    if stop_price is not None:
        sp = float(stop_price)
        if math.isfinite(sp) and sp > 0:
            raw_1r = (anc_price - sp) if norm_dir == "long" else (sp - anc_price)
            if raw_1r > 0:
                unit_1r = raw_1r
                eff_stop = sp

    horizons_out: dict[str, dict[str, Any]] = {}
    for h_raw in horizons:
        h_days = int(h_raw)
        h_key = f"{h_days}d"
        target_dt = anchor_dt + timedelta(days=h_days)
        window_bars = [b for b in path_bars if b.bar_date <= target_dt]
        post_near_bars = [b for b in path_bars if 0 < (b.bar_date - target_dt).days <= 5]

        eval_bars: list[_ParsedBar] = []
        status = "pending"
        if not window_bars:
            if effective_as_of >= target_dt and post_near_bars:
                eval_bars = [post_near_bars[0]]
                status = "resolved"
            else:
                status = "stale_data" if effective_as_of >= target_dt else "pending"
        else:
            last_bar_dt = window_bars[-1].bar_date
            if effective_as_of >= target_dt:
                if (target_dt - last_bar_dt).days <= 10:
                    eval_bars = window_bars
                    status = "resolved"
                elif post_near_bars:
                    eval_bars = [*window_bars, post_near_bars[0]]
                    status = "resolved"
                else:
                    eval_bars = window_bars
                    status = "stale_data"
            else:
                eval_bars = window_bars
                status = "in_progress"

        if not eval_bars:
            horizons_out[h_key] = {
                "horizon_days": h_days,
                "status": status,
                "target_date": target_dt.isoformat(),
                "as_of_bar_date": None,
                "bars_count": 0,
                "end_close": None,
                "return_pct": None,
                "r_multiple": None,
                "mfe_pct": None,
                "mae_pct": None,
                "mfe_r": None,
                "mae_r": None,
                "stop_hit_before_mfe": None,
                "same_bar_order_ambiguous": False,
                "big_move_hit": False,
                "benchmark_return_pct": None,
                "leader_alpha_pct": None,
            }
            continue

        end_bar = eval_bars[-1]
        end_close = end_bar.close

        if norm_dir == "long":
            signed_diff = end_close - anc_price
        else:
            signed_diff = anc_price - end_close
        return_pct = (signed_diff / anc_price) * 100.0
        r_multiple = (signed_diff / unit_1r) if unit_1r is not None else None

        best_fav_diff = 0.0
        worst_adv_diff = 0.0
        mfe_bar_date: date | None = None
        for b in eval_bars:
            if norm_dir == "long":
                fav_diff = b.high - anc_price
                adv_diff = b.low - anc_price
            else:
                fav_diff = anc_price - b.low
                adv_diff = anc_price - b.high
            if fav_diff > best_fav_diff or (mfe_bar_date is None and fav_diff >= best_fav_diff):
                best_fav_diff = max(0.0, fav_diff)
                mfe_bar_date = b.bar_date
            worst_adv_diff = min(worst_adv_diff, adv_diff)

        mfe_pct = (best_fav_diff / anc_price) * 100.0
        mae_pct = (worst_adv_diff / anc_price) * 100.0
        mfe_r = (best_fav_diff / unit_1r) if unit_1r is not None else None
        mae_r = (worst_adv_diff / unit_1r) if unit_1r is not None else None

        stop_hit_before_mfe: bool | None = None
        same_bar_order_ambiguous = False
        if eff_stop is not None and unit_1r is not None:
            first_stop_bar_date: date | None = None
            for b in eval_bars:
                if (norm_dir == "long" and b.low <= eff_stop) or (
                    norm_dir == "short" and b.high >= eff_stop
                ):
                    first_stop_bar_date = b.bar_date
                    break
            cutoff_date = mfe_bar_date or end_bar.bar_date
            if first_stop_bar_date is None or first_stop_bar_date > cutoff_date:
                stop_hit_before_mfe = False
                same_bar_order_ambiguous = False
            elif first_stop_bar_date < cutoff_date:
                stop_hit_before_mfe = True
                same_bar_order_ambiguous = False
            else:
                stop_hit_before_mfe = None
                same_bar_order_ambiguous = True

        big_move_hit = bool(
            (mfe_r is not None and mfe_r >= 2.5 - 1e-9) or (mfe_pct >= 15.0 - 1e-9)
        )

        bm_ret = _compute_benchmark_return(bm_parsed, anchor_dt, end_bar.bar_date) if bm_parsed else None
        leader_alpha: float | None = None
        if bm_ret is not None:
            leader_alpha = (return_pct - bm_ret) if norm_dir == "long" else (return_pct + bm_ret)

        horizons_out[h_key] = {
            "horizon_days": h_days,
            "status": status,
            "target_date": target_dt.isoformat(),
            "as_of_bar_date": end_bar.bar_date.isoformat(),
            "bars_count": len(eval_bars),
            "end_close": round(end_close, 6),
            "return_pct": round(return_pct, 4) + 0.0,
            "r_multiple": (round(r_multiple, 4) + 0.0) if r_multiple is not None else None,
            "mfe_pct": round(mfe_pct, 4) + 0.0,
            "mae_pct": round(mae_pct, 4) + 0.0,
            "mfe_r": (round(mfe_r, 4) + 0.0) if mfe_r is not None else None,
            "mae_r": (round(mae_r, 4) + 0.0) if mae_r is not None else None,
            "stop_hit_before_mfe": stop_hit_before_mfe,
            "same_bar_order_ambiguous": same_bar_order_ambiguous,
            "big_move_hit": big_move_hit,
            "benchmark_return_pct": (round(bm_ret, 4) + 0.0) if bm_ret is not None else None,
            "leader_alpha_pct": (round(leader_alpha, 4) + 0.0) if leader_alpha is not None else None,
        }

    all_resolved = bool(horizons_out) and all(v["status"] == "resolved" for v in horizons_out.values())
    return {
        "anchor_date": anchor_dt.isoformat(),
        "anchor_price": round(anc_price, 6),
        "stop_price": round(eff_stop, 6) if eff_stop is not None else None,
        "direction": norm_dir,
        "as_of_date": effective_as_of.isoformat(),
        "horizons": horizons_out,
        "all_resolved": all_resolved,
    }


def _default_price_fetcher(symbol: str) -> list[dict[str, Any]]:
    import market_snapshot as ms

    snap = ms.get_snapshot(
        symbol,
        period="2y",
        include_macro=False,
        include_fundamentals=False,
        include_ohlcv=True,
    )
    if not isinstance(snap, dict) or "error" in snap:
        return []
    bars = snap.get("ohlcv_daily")
    return bars if isinstance(bars, list) else []


def _extract_bars_from_fetcher_result(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [b for b in raw if isinstance(b, dict)]
    if isinstance(raw, dict):
        for key in ("ohlcv_daily", "bars", "data"):
            val = raw.get(key)
            if isinstance(val, list):
                return [b for b in val if isinstance(b, dict)]
    return []


def _normalize_confidence_tier(raw_conf: Any) -> tuple[str, float]:
    if isinstance(raw_conf, (int, float)) and math.isfinite(float(raw_conf)):
        prob = float(raw_conf)
        if prob > 1.0:
            prob = prob / 100.0
        prob = max(0.0, min(1.0, prob))
        if prob >= 0.72:
            return "high", round(prob, 4)
        if prob >= 0.55:
            return "medium", round(prob, 4)
        return "low", round(prob, 4)
    tier = str(raw_conf or "medium").strip().lower()
    if tier in CONFIDENCE_PROB_MAP:
        return tier, CONFIDENCE_PROB_MAP[tier]
    return "medium", CONFIDENCE_PROB_MAP["medium"]


def _sync_research_archives_to_ledger(
    store: EvolutionStore,
    *,
    research_root: str | None = None,
    dry_run: bool = False,
) -> int:
    """Auto-sync directional research/*/state.json archives into l3_prediction_ledger if missing."""
    try:
        import research_archive as ra
    except ImportError:
        return 0

    root = research_root or ra.DEFAULT_RESEARCH_DIR
    if not os.path.isdir(root):
        return 0

    existing = store.list_l3_predictions(limit=2000)
    seen_keys = {(str(p["symbol"]).upper(), int(p["archive_revision"])) for p in existing}

    synced = 0
    for dirpath, _, filenames in os.walk(root):
        if "state.json" not in filenames:
            continue
        state_path = os.path.join(dirpath, "state.json")
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(st, dict):
            continue
        direction = str(st.get("direction_bias") or "").strip().lower()
        if direction not in ("long", "short"):
            continue
        inst = _as_dict(st.get("instrument"))
        symbol = str(inst.get("symbol") or "").strip().upper()
        market = str(inst.get("market") or "").strip().upper()
        revision = int(st.get("revision") or 1)
        if not symbol or (symbol, revision) in seen_keys:
            continue

        # Attempt to locate an anchor price from state.json
        anchor_price: float | None = None
        anchors = _as_dict(st.get("chanlun_anchors"))
        val_bal = _as_dict(st.get("valuation_or_balance"))
        for candidate in (
            val_bal.get("anchor_price"),
            val_bal.get("current_price"),
            val_bal.get("close"),
            anchors.get("anchor_price"),
            anchors.get("close"),
            anchors.get("zg") if direction == "long" else anchors.get("zd"),
        ):
            if candidate is not None:
                try:
                    fv = float(candidate)
                    if math.isfinite(fv) and fv > 0:
                        anchor_price = fv
                        break
                except (TypeError, ValueError):
                    continue
        if anchor_price is None:
            continue

        tier, pred_prob = _normalize_confidence_tier(st.get("confidence"))
        exp_gap = _as_dict(st.get("expectation_gap"))
        leading_kpis = _as_list(exp_gap.get("leading_kpis"))
        red_team_risks = _as_list(st.get("red_team_risks"))
        drivers = _as_dict(st.get("layer1_drivers"))
        bm_sym = resolve_benchmark_symbol(str(drivers.get("primary") or ""), market)

        recorded_at = str(st.get("updated_at_utc") or st.get("created_at_utc") or utc_now_iso())
        if not dry_run:
            store.record_l3_prediction(
                {
                    "prediction_id": f"l3_{symbol}_r{revision}",
                    "symbol": symbol,
                    "market": market,
                    "archive_revision": revision,
                    "recorded_at_utc": recorded_at,
                    "direction_bias": direction,
                    "confidence": tier,
                    "predicted_prob": pred_prob,
                    "anchor_price": anchor_price,
                    "benchmark_symbol": bm_sym,
                    "leading_kpis": leading_kpis,
                    "red_team_risks": red_team_risks,
                }
            )
        seen_keys.add((symbol, revision))
        synced += 1
    return synced


def run_outcome_backfill(
    *,
    portfolio_dir: str | None = None,
    db_path: str | None = None,
    price_fetcher: Callable[[str], Any] | None = None,
    dry_run: bool = False,
    max_items: int = 100,
    as_of_date: str | None = None,
    research_root: str | None = None,
) -> dict[str, Any]:
    """Run deterministic multi-horizon backfill for Track C opportunities and L3 predictions."""
    started_at = utc_now_iso()
    store = get_evolution_store(db_path=db_path)
    fetcher = price_fetcher or _default_price_fetcher

    bar_cache: dict[str, list[dict[str, Any]]] = {}
    errors: list[dict[str, str]] = []

    def _get_bars(sym: str) -> list[dict[str, Any]]:
        key = str(sym or "").strip().upper()
        if not key:
            return []
        if key in bar_cache:
            return bar_cache[key]
        try:
            bars = _extract_bars_from_fetcher_result(fetcher(key))
        except Exception as exc:  # noqa: BLE001
            errors.append({"symbol": key, "error": str(exc)})
            bars = []
        bar_cache[key] = bars
        return bars

    synced_archives = _sync_research_archives_to_ledger(
        store, research_root=research_root, dry_run=dry_run
    )

    def _is_fully_resolved_horizons(container: Any) -> bool:
        if not isinstance(container, dict):
            return False
        horizons = container.get("horizons")
        if not isinstance(horizons, dict) or not horizons:
            return False
        return all(
            isinstance(horizons.get(h_key), dict)
            and str(horizons[h_key].get("status") or "").lower() == "resolved"
            for h_key in ("30d", "90d", "180d")
        )

    eff_max = max(0, int(max_items))

    # 1. Backfill Track C opportunities (pending/unresolved oldest-anchor first)
    all_opportunities = pm.load_opportunities(limit=5000, portfolio_dir=portfolio_dir)

    def _opp_sort_key(opp: dict[str, Any]) -> tuple[int, str, str]:
        resolved_flag = 1 if _is_fully_resolved_horizons(opp.get("backfill")) else 0
        raw_prov = opp.get("provenance")
        prov: dict[str, Any] = raw_prov if isinstance(raw_prov, dict) else {}
        anc = str(prov.get("anchor_date") or opp.get("created_at_utc") or "").strip()
        oid = str(opp.get("opportunity_id") or "")
        return (resolved_flag, anc, oid)

    all_opportunities.sort(key=_opp_sort_key)
    opportunities = all_opportunities[:eff_max]
    opp_checked = 0
    opp_updated = 0
    for opp in opportunities:
        opp_checked += 1
        opp_id = str(opp.get("opportunity_id") or "")
        symbol = str(opp.get("symbol") or "").strip().upper()
        direction = str(opp.get("direction") or "").strip().lower()
        anchor_price = opp.get("anchor_price")
        stop_price = opp.get("planned_stop_price")
        anchor_date = (
            (opp.get("provenance") or {}).get("anchor_date")
            if isinstance(opp.get("provenance"), dict)
            else None
        ) or opp.get("created_at_utc")
        if not symbol or direction not in ("long", "short") or anchor_price is None or not anchor_date:
            continue
        bars = _get_bars(symbol)
        if not bars:
            continue
        bm_sym = resolve_benchmark_symbol(
            str(opp.get("sector_theme") or ""),
            str(opp.get("market") or ""),
        )
        bm_bars = _get_bars(bm_sym) if (bm_sym and bm_sym != symbol) else None
        try:
            bf_payload = evaluate_price_path_horizons(
                bars,
                anchor_date=str(anchor_date),
                anchor_price=float(anchor_price),
                stop_price=float(stop_price) if stop_price is not None else None,
                direction=direction,
                horizons=(30, 90, 180),
                benchmark_bars=bm_bars,
                as_of_date=as_of_date,
            )
            bf_payload["benchmark_symbol"] = bm_sym
            bf_payload["backfilled_at_utc"] = utc_now_iso()
            if not dry_run:
                pm.update_opportunity_backfill(
                    opp_id,
                    bf_payload,
                    portfolio_dir=portfolio_dir,
                    auto_mark_reviewed=True,
                )
            opp_updated += 1
        except Exception as exc:  # noqa: BLE001
            errors.append({"opportunity_id": opp_id, "symbol": symbol, "error": str(exc)})

    # 2. Backfill L3 prediction ledger (pending/unresolved oldest-anchor first)
    all_predictions = store.list_l3_predictions(limit=5000)

    def _pred_sort_key(pred: dict[str, Any]) -> tuple[int, str, str]:
        resolved_flag = 1 if _is_fully_resolved_horizons(pred.get("horizon_outcomes")) else 0
        rec_at = str(pred.get("recorded_at_utc") or "").strip()
        pid = str(pred.get("prediction_id") or "")
        return (resolved_flag, rec_at, pid)

    all_predictions.sort(key=_pred_sort_key)
    predictions = all_predictions[:eff_max]
    pred_checked = 0
    pred_updated = 0
    for pred in predictions:
        pred_checked += 1
        pred_id = str(pred.get("prediction_id") or "")
        symbol = str(pred.get("symbol") or "").strip().upper()
        direction = str(pred.get("direction_bias") or "").strip().lower()
        anchor_price = pred.get("anchor_price")
        recorded_at = pred.get("recorded_at_utc")
        if not symbol or direction not in ("long", "short") or anchor_price is None or not recorded_at:
            continue
        bars = _get_bars(symbol)
        if not bars:
            continue
        bm_sym = str(pred.get("benchmark_symbol") or "").strip().upper() or resolve_benchmark_symbol(
            "", str(pred.get("market") or "")
        )
        bm_bars = _get_bars(bm_sym) if (bm_sym and bm_sym != symbol) else None
        try:
            eval_res = evaluate_price_path_horizons(
                bars,
                anchor_date=str(recorded_at),
                anchor_price=float(anchor_price),
                stop_price=None,
                direction=direction,
                horizons=(30, 90, 180),
                benchmark_bars=bm_bars,
                as_of_date=as_of_date,
            )
            now_iso = utc_now_iso()
            eval_res["backfilled_at_utc"] = now_iso
            horizons = eval_res.get("horizons") or {}
            h90 = horizons.get("90d") if isinstance(horizons, dict) else None
            brier_90d: float | None = None
            if (
                isinstance(h90, dict)
                and h90.get("status") == "resolved"
                and h90.get("return_pct") is not None
            ):
                eval_res["resolved_at_utc"] = now_iso
                outcome_bin = 1.0 if float(h90["return_pct"]) > 0.0 else 0.0
                prob = float(pred.get("predicted_prob", 0.5))
                brier_90d = round((prob - outcome_bin) ** 2, 6)

            if not dry_run:
                store.update_l3_prediction_outcomes(
                    pred_id,
                    eval_res,
                    brier_score_90d=brier_90d,
                )
            pred_updated += 1
        except Exception as exc:  # noqa: BLE001
            errors.append({"prediction_id": pred_id, "symbol": symbol, "error": str(exc)})

    completed_at = utc_now_iso()
    run_summary = {
        "dry_run": dry_run,
        "synced_archives": synced_archives,
        "errors": errors[:50],
    }
    run_record = {
        "run_id": f"bf_{uuid.uuid4().hex[:12]}",
        "started_at_utc": started_at,
        "completed_at_utc": completed_at,
        "opportunities_checked": opp_checked,
        "opportunities_updated": opp_updated,
        "predictions_checked": pred_checked,
        "predictions_updated": pred_updated,
        "errors_count": len(errors),
        "summary": run_summary,
    }
    if not dry_run:
        run_record = store.record_backfill_run(run_record)
    return run_record


def _extract_position_r(pos: dict[str, Any]) -> float | None:
    raw_r = pos.get("campaign_r_multiple")
    if raw_r is None:
        raw_r = pos.get("r_multiple")
    if raw_r is None:
        return None
    try:
        fv = float(raw_r)
        return fv if math.isfinite(fv) else None
    except (TypeError, ValueError):
        return None


def classify_trade_attribution(pos: dict[str, Any]) -> dict[str, Any]:
    """Map a closed position into a decoupled evolution layer bucket."""
    raw_tag = str(pos.get("attribution_tag") or "").strip()
    eff_r = _extract_position_r(pos)
    pnl = float(pos.get("realized_pnl") or 0.0)
    if raw_tag in _LAYER_ATTRIBUTION_MAP:
        layer, label = _LAYER_ATTRIBUTION_MAP[raw_tag]
        category = pm.ATTRIBUTION_TAGS.get(raw_tag, {}).get("category", "unknown")
    else:
        layer, label = ("unclassified", "未归因")
        category = "unclassified"
    return {
        "layer": layer,
        "label": label,
        "tag": raw_tag or None,
        "category": category,
        "r_multiple": eff_r,
        "realized_pnl": round(pnl, 2) + 0.0,
    }


def _safe_mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 4) + 0.0


def _load_portfolio_snapshot(
    portfolio_dir: str | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    account: dict[str, Any] | None = None
    positions: list[dict[str, Any]] = []
    opportunities: list[dict[str, Any]] = []
    try:
        account = pm.load_account(portfolio_dir=portfolio_dir)
    except (FileNotFoundError, OSError, pm.PortfolioError, ValueError):
        account = None
    try:
        positions = pm.load_positions(portfolio_dir=portfolio_dir)
    except (FileNotFoundError, OSError, pm.PortfolioError, ValueError):
        positions = []
    try:
        opportunities = pm.load_opportunities(limit=1000, portfolio_dir=portfolio_dir)
    except (FileNotFoundError, OSError, pm.PortfolioError, ValueError):
        opportunities = []
    return account, positions, opportunities


def compute_evolution_scorecard(
    *,
    portfolio_dir: str | None = None,
    db_path: str | None = None,
    research_root: str | None = None,
) -> dict[str, Any]:
    """Compute the unified L0 + North Star + L1-L4 + Ring Status Evolution Scorecard."""
    _ = research_root  # reserved for future archive inspection hooks
    store = get_evolution_store(db_path=db_path)
    account, positions, opportunities = _load_portfolio_snapshot(portfolio_dir=portfolio_dir)
    attr_analytics = pm.compute_attribution_analytics(portfolio_dir=portfolio_dir)

    open_positions = [p for p in positions if p.get("status") == "open"]
    closed_positions = [p for p in positions if p.get("status") == "closed"]

    # ------------------------------------------------------------------
    # L0 Survival Gates
    # ------------------------------------------------------------------
    max_dd_pct = 0.0
    if isinstance(account, dict):
        equity = float(account.get("equity") or 0.0)
        peak = float(account.get("peak_equity") or equity)
        if peak > 0 and equity < peak:
            max_dd_pct = round(((peak - equity) / peak) * 100.0, 4)

    # Concentration check: L0 single-sector leader exclusivity (at most 2 per sector_theme)
    sector_open_counts: dict[str, int] = {}
    for p in open_positions:
        sec = str(p.get("sector_theme") or "").strip().lower()
        if sec:
            sector_open_counts[sec] = sector_open_counts.get(sec, 0) + 1
    concentration_ok = all(cnt <= 2 for cnt in sector_open_counts.values())

    discipline_breach_count = sum(
        1 for p in closed_positions if str(p.get("attribution_tag") or "").strip() == "discipline_rule_breach"
    )
    trap_blowup_count = sum(
        1
        for p in closed_positions
        if (_extract_position_r(p) is not None and float(_extract_position_r(p) or 0.0) <= -1.5)
    )
    trap_blowup_rate_pct = (
        round((trap_blowup_count / len(closed_positions)) * 100.0, 4) if closed_positions else 0.0
    )

    veto_reasons: list[str] = []
    gate_status = "pass"
    overall_passed = True
    if max_dd_pct >= 20.0:
        gate_status = "breach"
        overall_passed = False
        veto_reasons.append(f"账户回撤 {max_dd_pct:.2f}% 触及 20.0% 硬否决红线")
    elif max_dd_pct >= 15.0:
        gate_status = "caution"
        veto_reasons.append(f"账户回撤 {max_dd_pct:.2f}% 触及 15.0% 警戒降仓阈值")
    if not concentration_ok:
        gate_status = "breach"
        overall_passed = False
        offending = [s for s, c in sector_open_counts.items() if c > 2]
        veto_reasons.append(f"单一板块持仓超过双寡头上限 (<=2): {', '.join(offending)}")
    if discipline_breach_count > 0:
        if gate_status == "pass":
            gate_status = "caution"
        veto_reasons.append(f"存在 {discipline_breach_count} 笔违背纪律 (discipline_rule_breach) 交易")
    if trap_blowup_count > 0 and trap_blowup_rate_pct > 25.0:
        if gate_status == "pass":
            gate_status = "caution"
        veto_reasons.append(f"单笔深度亏损 (<= -1.5R) 占比 {trap_blowup_rate_pct:.1f}% 偏高")

    l0_survival_gates = {
        "overall_passed": overall_passed,
        "status": gate_status,
        "max_drawdown_pct": max_dd_pct,
        "max_drawdown_limit_pct": 15.0,
        "max_drawdown_hard_limit_pct": 20.0,
        "trap_blowup_count": trap_blowup_count,
        "trap_blowup_rate_pct": trap_blowup_rate_pct,
        "discipline_breach_count": discipline_breach_count,
        "concentration_ok": concentration_ok,
        "veto_reasons": veto_reasons,
    }

    # ------------------------------------------------------------------
    # North Star Metrics
    # ------------------------------------------------------------------
    closed_count = int(attr_analytics.get("closed_count") or 0)
    if closed_count < 10:
        sample_tier = "insufficient"
    elif closed_count < 30:
        sample_tier = "emerging"
    else:
        sample_tier = "reliable"

    skewness = attr_analytics.get("skewness") if isinstance(attr_analytics.get("skewness"), dict) else {}
    multi_r_winners = skewness.get("multi_r_winners_count")
    if multi_r_winners is None:
        multi_r_winners = attr_analytics.get("multi_r_winners_count")
    top_20pct_share = skewness.get("top_20pct_profit_share_pct")
    if top_20pct_share is None:
        top_20pct_share = attr_analytics.get("top_20pct_profit_share_pct")

    north_star = {
        "closed_trades_count": closed_count,
        "expectancy_r": float(attr_analytics.get("expectancy_r") or 0.0),
        "payoff_ratio_r": attr_analytics.get("payoff_ratio_r"),
        "target_payoff_ratio_r": 2.5,
        "win_rate_pct": float(attr_analytics.get("win_rate_pct") or 0.0),
        "total_realized_r": float(attr_analytics.get("total_realized_r") or 0.0),
        "avg_win_r": float(attr_analytics.get("avg_win_r") or 0.0),
        "avg_loss_r_abs": float(attr_analytics.get("avg_loss_r_abs") or 0.0),
        "multi_r_winners_count": int(multi_r_winners or 0),
        "top_20pct_profit_share_pct": float(top_20pct_share or 0.0),
        "sample_tier": sample_tier,
    }

    # ------------------------------------------------------------------
    # Decoupled Attribution by Layer
    # ------------------------------------------------------------------
    layer_buckets: dict[str, dict[str, Any]] = {
        code: {"layer": code, "label": lbl, "trade_count": 0, "total_r": 0.0, "_r_count": 0, "_loss_r": 0.0}
        for code, lbl in _LAYER_ORDER
    }
    total_neg_r_abs = 0.0
    for pos in closed_positions:
        cls = classify_trade_attribution(pos)
        bkt = layer_buckets[cls["layer"]]
        bkt["trade_count"] += 1
        eff_r = cls["r_multiple"]
        if eff_r is not None:
            bkt["total_r"] += eff_r
            bkt["_r_count"] += 1
            if eff_r < 0:
                bkt["_loss_r"] += abs(eff_r)
                total_neg_r_abs += abs(eff_r)

    attribution_by_layer: list[dict[str, Any]] = []
    for code, _ in _LAYER_ORDER:
        bkt = layer_buckets[code]
        r_cnt = int(bkt["_r_count"])
        tot_r = round(float(bkt["total_r"]), 4) + 0.0
        avg_r = round(float(bkt["total_r"]) / r_cnt, 4) + 0.0 if r_cnt > 0 else 0.0
        share_loss = round((float(bkt["_loss_r"]) / total_neg_r_abs) * 100.0, 4) if total_neg_r_abs > 0 else 0.0
        attribution_by_layer.append(
            {
                "layer": bkt["layer"],
                "label": bkt["label"],
                "trade_count": int(bkt["trade_count"]),
                "total_r": tot_r,
                "avg_r": avg_r,
                "share_of_loss_pct": share_loss,
            }
        )

    # ------------------------------------------------------------------
    # L1 Layer Metrics (from Track C l1_direction_call & l1_abstention)
    # ------------------------------------------------------------------
    dir_calls = [o for o in opportunities if o.get("kind") == "l1_direction_call"]
    abstentions = [o for o in opportunities if o.get("kind") == "l1_abstention"]

    l1_ret_30d: list[float] = []
    l1_ret_90d: list[float] = []
    l1_r_90d: list[float] = []
    l1_big_move_hits = 0
    l1_trap_hits = 0
    l1_ambiguous_stop_mfe = 0
    l1_resolved_90d = 0

    for opp in dir_calls:
        bf = _as_dict(opp.get("backfill"))
        horizons = _as_dict(bf.get("horizons"))
        h30 = _as_dict(horizons.get("30d"))
        h90 = _as_dict(horizons.get("90d"))
        if h30.get("status") == "resolved" and h30.get("return_pct") is not None:
            l1_ret_30d.append(float(h30["return_pct"]))
        if h90.get("status") == "resolved":
            l1_resolved_90d += 1
            if h90.get("return_pct") is not None:
                l1_ret_90d.append(float(h90["return_pct"]))
            if h90.get("r_multiple") is not None:
                l1_r_90d.append(float(h90["r_multiple"]))
            if bool(h90.get("big_move_hit")):
                l1_big_move_hits += 1
            if bool(h90.get("same_bar_order_ambiguous")):
                l1_ambiguous_stop_mfe += 1
            if (h90.get("stop_hit_before_mfe") is True) or (
                h90.get("return_pct") is not None and float(h90["return_pct"]) <= -10.0
            ):
                l1_trap_hits += 1

    abs_loss_avoided: list[float] = []
    abs_validated = 0
    abs_resolved = 0
    for opp in abstentions:
        bf = _as_dict(opp.get("backfill"))
        horizons = _as_dict(bf.get("horizons"))
        h90 = _as_dict(horizons.get("90d"))
        h30 = _as_dict(horizons.get("30d"))
        ref = h90 if h90.get("status") == "resolved" else (h30 if h30.get("status") == "resolved" else None)
        if ref and ref.get("return_pct") is not None:
            abs_resolved += 1
            ret = float(ref["return_pct"])
            # Abstention is validated if avoiding the trade saved money (ret <= 0)
            if ret <= 0:
                abs_validated += 1
                abs_loss_avoided.append(abs(ret))
            else:
                abs_loss_avoided.append(-ret)

    l1_metrics = {
        "direction_calls_total": len(dir_calls),
        "direction_calls_resolved_90d": l1_resolved_90d,
        "avg_return_30d_pct": _safe_mean(l1_ret_30d),
        "avg_return_90d_pct": _safe_mean(l1_ret_90d),
        "avg_r_90d": _safe_mean(l1_r_90d),
        "big_move_recall_pct": (
            round((l1_big_move_hits / l1_resolved_90d) * 100.0, 4) if l1_resolved_90d > 0 else None
        ),
        "trap_rate_pct": (
            round((l1_trap_hits / l1_resolved_90d) * 100.0, 4) if l1_resolved_90d > 0 else None
        ),
        "ambiguous_stop_mfe_count": l1_ambiguous_stop_mfe,
        "abstentions_total": len(abstentions),
        "abstention_loss_avoided_avg_pct": _safe_mean(abs_loss_avoided),
        "abstention_validation_rate_pct": (
            round((abs_validated / abs_resolved) * 100.0, 4) if abs_resolved > 0 else None
        ),
    }

    # ------------------------------------------------------------------
    # L2 Layer Metrics (Leader Alpha & Weak Leader Drag)
    # ------------------------------------------------------------------
    alpha_30d: list[float] = []
    alpha_90d: list[float] = []
    predictions = store.list_l3_predictions(limit=1000)

    for opp in opportunities:
        bf = _as_dict(opp.get("backfill"))
        horizons = _as_dict(bf.get("horizons"))
        h30 = _as_dict(horizons.get("30d"))
        h90 = _as_dict(horizons.get("90d"))
        if h30.get("status") == "resolved" and h30.get("leader_alpha_pct") is not None:
            alpha_30d.append(float(h30["leader_alpha_pct"]))
        if h90.get("status") == "resolved" and h90.get("leader_alpha_pct") is not None:
            alpha_90d.append(float(h90["leader_alpha_pct"]))

    for pred in predictions:
        ho = _as_dict(pred.get("horizon_outcomes"))
        horizons = _as_dict(ho.get("horizons"))
        h30 = _as_dict(horizons.get("30d"))
        h90 = _as_dict(horizons.get("90d"))
        if h30.get("status") == "resolved" and h30.get("leader_alpha_pct") is not None:
            alpha_30d.append(float(h30["leader_alpha_pct"]))
        if h90.get("status") == "resolved" and h90.get("leader_alpha_pct") is not None:
            alpha_90d.append(float(h90["leader_alpha_pct"]))

    weak_leader_trades = [
        p for p in closed_positions if str(p.get("attribution_tag") or "").strip() == "l2_weak_leader"
    ]
    weak_leader_drag_r = round(
        sum(float(_extract_position_r(p) or 0.0) for p in weak_leader_trades), 4
    ) + 0.0

    l2_metrics = {
        "leader_samples_count": max(len(alpha_30d), len(alpha_90d)),
        "avg_leader_alpha_30d_pct": _safe_mean(alpha_30d),
        "avg_leader_alpha_90d_pct": _safe_mean(alpha_90d),
        "weak_leader_drag_r": weak_leader_drag_r,
        "weak_leader_count": len(weak_leader_trades),
    }

    # ------------------------------------------------------------------
    # L3 Layer Metrics (Brier Score, Calibration, Red Team, Thesis Drag)
    # ------------------------------------------------------------------
    brier_vals: list[float] = []
    high_conv_total = 0
    high_conv_misses = 0
    rt_evaluated = 0
    rt_realized = 0
    cal_data: dict[str, dict[str, Any]] = {
        tier: {"probs": [], "hits": []} for tier in ("low", "medium", "high")
    }

    for pred in predictions:
        ho = _as_dict(pred.get("horizon_outcomes"))
        horizons = _as_dict(ho.get("horizons"))
        h90 = _as_dict(horizons.get("90d"))
        if pred.get("red_team_realized") is not None:
            rt_evaluated += 1
            if bool(pred["red_team_realized"]):
                rt_realized += 1
        if h90.get("status") == "resolved" and h90.get("return_pct") is not None:
            hit = 1.0 if float(h90["return_pct"]) > 0.0 else 0.0
            prob = float(pred.get("predicted_prob", 0.5))
            brier = (
                float(pred["brier_score_90d"])
                if pred.get("brier_score_90d") is not None
                else (prob - hit) ** 2
            )
            brier_vals.append(brier)
            tier = str(pred.get("confidence") or "medium").strip().lower()
            if tier not in cal_data:
                tier = "medium"
            cal_data[tier]["probs"].append(prob)
            cal_data[tier]["hits"].append(hit)
            if tier == "high":
                high_conv_total += 1
                if hit < 0.5:
                    high_conv_misses += 1

    calibration_buckets = [
        {
            "tier": tier,
            "count": len(cal_data[tier]["probs"]),
            "avg_pred_prob": _safe_mean(cal_data[tier]["probs"]),
            "empirical_hit_rate": _safe_mean(cal_data[tier]["hits"]),
        }
        for tier in ("low", "medium", "high")
    ]

    thesis_falsified_trades = [
        p for p in closed_positions if str(p.get("attribution_tag") or "").strip() == "l3_thesis_falsified"
    ]
    thesis_falsified_drag_r = round(
        sum(float(_extract_position_r(p) or 0.0) for p in thesis_falsified_trades), 4
    ) + 0.0

    all_active_episodes = store.list_episodes(active_only=True, limit=1000)
    leading_ind_episodes = sum(
        1 for ep in all_active_episodes if ep.get("layer") == "L3" and bool(ep.get("leading_indicators"))
    )

    l3_metrics = {
        "predictions_total": len(predictions),
        "predictions_resolved_90d": len(brier_vals),
        "brier_score_90d": _safe_mean(brier_vals),
        "high_conviction_miss_rate_pct": (
            round((high_conv_misses / high_conv_total) * 100.0, 4) if high_conv_total > 0 else None
        ),
        "red_team_realization_rate_pct": (
            round((rt_realized / rt_evaluated) * 100.0, 4) if rt_evaluated > 0 else None
        ),
        "calibration_buckets": calibration_buckets,
        "thesis_falsified_drag_r": thesis_falsified_drag_r,
        "leading_indicator_episodes_count": leading_ind_episodes,
    }

    # ------------------------------------------------------------------
    # L4 Layer Metrics (Execution, Pyramiding Lift, Noise Shakeouts)
    # ------------------------------------------------------------------
    pyramided_r: list[float] = []
    single_tranche_r: list[float] = []
    noise_stop_outs = 0
    sentinel_protected = 0
    execution_drag_r_sum = 0.0
    capture_ratios: list[float] = []

    l4_drag_tags = {
        "l4_chased_extended",
        "shaken_out_30m_noise",
        "premature_profit_taking",
        "discipline_rule_breach",
    }

    for pos in closed_positions:
        eff_r = _extract_position_r(pos)
        tag = str(pos.get("attribution_tag") or "").strip()
        tranches = _as_list(pos.get("tranches"))
        is_pyramided = len(tranches) > 1 or str(pos.get("lifecycle_stage") or "") in ("pyramided", "main_wave")
        if eff_r is not None:
            if is_pyramided:
                pyramided_r.append(eff_r)
            else:
                single_tranche_r.append(eff_r)
            if tag in l4_drag_tags and eff_r < 0:
                execution_drag_r_sum += eff_r
        if tag == "shaken_out_30m_noise":
            noise_stop_outs += 1
        exit_cat = str(pos.get("exit_category") or "").strip().lower()
        if (
            exit_cat in ("sentinel", "trailing_stop", "stop_loss", "breakeven")
            and eff_r is not None
            and eff_r >= 0
        ) or tag == "disciplined_trailing_exit":
            sentinel_protected += 1

        # Capture ratio if MFE R recorded on position
        raw_mfe_r = pos.get("mfe_r")
        if raw_mfe_r is not None and eff_r is not None:
            try:
                mfe_val = float(raw_mfe_r)
                if math.isfinite(mfe_val) and mfe_val > 0.1:
                    capture_ratios.append(max(0.0, min(100.0, (eff_r / mfe_val) * 100.0)))
            except (TypeError, ValueError):
                pass

    pyramided_avg_r = _safe_mean(pyramided_r)
    single_avg_r = _safe_mean(single_tranche_r)
    pyramiding_lift_r = (
        round(pyramided_avg_r - single_avg_r, 4) + 0.0
        if (pyramided_avg_r is not None and single_avg_r is not None)
        else None
    )

    l4_metrics = {
        "capture_ratio_pct": _safe_mean(capture_ratios),
        "noise_stop_out_rate_pct": (
            round((noise_stop_outs / len(closed_positions)) * 100.0, 4) if closed_positions else 0.0
        ),
        "pyramided_trades_count": len(pyramided_r),
        "pyramided_avg_r": pyramided_avg_r,
        "single_tranche_avg_r": single_avg_r,
        "pyramiding_lift_r": pyramiding_lift_r,
        "execution_drag_r": round(execution_drag_r_sum, 4) + 0.0,
        "discipline_breach_count": discipline_breach_count,
        "sentinel_protected_exits_count": sentinel_protected,
    }

    # ------------------------------------------------------------------
    # Ring Status Summary
    # ------------------------------------------------------------------
    runs = store.list_backfill_runs(limit=500)
    proposals = store.list_proposals(limit=500)
    pending_proposals = sum(
        1 for pr in proposals if str(pr.get("status") or "").lower() in ("draft", "verified", "pending")
    )
    applied_overrides = sum(
        1 for pr in proposals if str(pr.get("status") or "").lower() == "applied"
    )

    ring_status = {
        "inner_last_backfill_at_utc": runs[0]["completed_at_utc"] if runs else None,
        "inner_total_runs": len(runs),
        "middle_active_episodes": len(all_active_episodes),
        "middle_total_recalls": sum(int(ep.get("times_recalled") or 0) for ep in all_active_episodes),
        "outer_pending_proposals": pending_proposals,
        "outer_applied_overrides": applied_overrides,
    }

    return {
        "generated_at_utc": utc_now_iso(),
        "l0_invariants": list(L0_CONSTITUTIONAL_INVARIANTS),
        "l0_survival_gates": l0_survival_gates,
        "north_star": north_star,
        "layers": {
            "l1": l1_metrics,
            "l2": l2_metrics,
            "l3": l3_metrics,
            "l4": l4_metrics,
        },
        "attribution_by_layer": attribution_by_layer,
        "ring_status": ring_status,
    }


# ---------------------------------------------------------------------------
# Automatic L1 Compass -> Track C Shadow Opportunity Pipeline
# ---------------------------------------------------------------------------
_ASSET_CLASS_TO_MARKET: dict[str, str] = {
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

_SCOPE_DEFAULT_SYMBOL: dict[str, str] = {
    "a_shares": "510300.SS",
    "us_equities": "SPY",
    "commodities": "HG=F",
    "fx": "EURUSD=X",
    "crypto": "BTC-USD",
    "cross_asset": "SPY",
}


def _resolve_price_from_bars(
    bars: list[dict[str, Any]],
    anchor_dt: date | None,
    *,
    max_lookback_days: int = 10,
) -> float | None:
    """Resolve an as-of close price strictly on or before ``anchor_dt``.

    Never falls forward to future bars (``bar_date > anchor_dt``) or to the last
    bar of the series. Returns ``None`` if no bar exists within ``max_lookback_days``
    calendar days on or before ``anchor_dt``.
    """
    if anchor_dt is None:
        return None
    parsed = _parse_bars(bars)
    if not parsed:
        return None
    on_or_before = [
        b
        for b in parsed
        if b.bar_date <= anchor_dt and (anchor_dt - b.bar_date).days <= max_lookback_days
    ]
    if on_or_before:
        latest = max(on_or_before, key=lambda b: b.bar_date)
        return float(latest.close)
    return None


def _extract_ticker_from_hint(hint: str) -> str:
    import re

    text = str(hint or "").strip()
    if not text:
        return ""
    for match in re.findall(r"\b([A-Z]{2,5}(?:=F|=X|-USD)?|[A-Z]{1,2}0|\d{6}\.(?:SS|SZ))\b", text):
        if match not in ("ETF", "USD", "CNY", "EUR", "JPY", "GBP", "PE", "PB", "EPS", "GDP", "CPI", "PMI", "FED", "OPEC"):
            return match
    return ""


def _load_universe_first_symbol(universe_names: list[str]) -> str:
    if not universe_names:
        return ""
    try:
        import scan_opportunities as so

        pools = so.load_universes()
        for uname in universe_names:
            pool = pools.get(str(uname or "").strip())
            if isinstance(pool, dict):
                syms = pool.get("symbols")
                if isinstance(syms, list):
                    for s in syms:
                        clean = str(s or "").strip()
                        if clean:
                            return clean
    except Exception:  # noqa: BLE001
        return ""
    return ""


def auto_log_compass_run_opportunities(
    run_id: str,
    compass_result: dict[str, Any],
    *,
    portfolio_dir: str | None = None,
    price_fetcher: Callable[[str], Any] | None = None,
    desk_db_path: str | None = None,
) -> dict[str, Any]:
    """Automatically log L1 Macro Compass directions & avoid_sectors into Track C shadow ledger.

    Strictly idempotent (pre-checks deterministic idempotency keys) and exception-isolated per item.
    """
    logged_count = 0
    skipped_count = 0
    warnings: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    if not isinstance(compass_result, dict):
        return {
            "run_id": run_id,
            "logged_count": 0,
            "skipped_count": 0,
            "warnings": [],
            "errors": [{"item": "compass_result", "error": "compass_result is not a dict"}],
        }

    anchor_map: dict[str, dict[str, Any]] = {}
    snap_sum = _as_dict(compass_result.get("macro_snapshot_summary"))
    for it in _as_list(snap_sum.get("anchors_items")):
        if isinstance(it, dict) and it.get("symbol"):
            anchor_map[str(it["symbol"]).strip().upper()] = it

    raw_anchor_ts = (
        compass_result.get("generated_at_utc")
        or snap_sum.get("fetched_at_utc")
        or utc_now_iso()
    )
    anchor_dt = _parse_date(raw_anchor_ts)
    anchor_date_str = anchor_dt.isoformat() if anchor_dt is not None else utc_now_iso()[:10]

    bar_cache: dict[str, list[dict[str, Any]]] = {}

    def _normalize_sym(raw_sym: str) -> tuple[str, str]:
        try:
            import market_snapshot as ms

            return ms.normalize_symbol(raw_sym)
        except Exception:  # noqa: BLE001
            return str(raw_sym or "").strip().upper(), "us_stock_or_etf"

    def _resolve_anchor_price(
        canon_sym: str,
        raw_sym: str,
        explicit_price: Any = None,
    ) -> tuple[float | None, dict[str, Any] | None]:
        anchor_item = anchor_map.get(canon_sym.upper()) or anchor_map.get(raw_sym.strip().upper())
        if isinstance(explicit_price, (int, float)) and math.isfinite(float(explicit_price)) and float(explicit_price) > 0:
            return float(explicit_price), anchor_item
        if isinstance(anchor_item, dict):
            for k in ("last", "close", "price"):
                v = anchor_item.get(k)
                if isinstance(v, (int, float)) and math.isfinite(float(v)) and float(v) > 0:
                    return float(v), anchor_item

        key = canon_sym.upper()
        if key not in bar_cache:
            bars = pm._load_local_cached_daily_bars(key, desk_db_path=desk_db_path)
            if not bars and raw_sym.strip().upper() != key:
                bars = pm._load_local_cached_daily_bars(raw_sym.strip().upper(), desk_db_path=desk_db_path)
            if not bars and price_fetcher is not None:
                try:
                    bars = _extract_bars_from_fetcher_result(price_fetcher(key))
                except Exception:  # noqa: BLE001
                    bars = []
            bar_cache[key] = bars

        px = _resolve_price_from_bars(bar_cache[key], anchor_dt)
        return px, anchor_item

    def _derive_planned_stop(
        direction: str,
        anchor_price: float,
        anchor_item: dict[str, Any] | None,
    ) -> tuple[float, bool]:
        if isinstance(anchor_item, dict):
            cl_hint = _as_dict(anchor_item.get("chanlun_hint"))
            if direction == "long":
                zd = cl_hint.get("latest_zd")
                if isinstance(zd, (int, float)) and math.isfinite(float(zd)) and 0 < float(zd) < anchor_price:
                    return round(float(zd), 6), False
            else:
                zg = cl_hint.get("latest_zg")
                if isinstance(zg, (int, float)) and math.isfinite(float(zg)) and float(zg) > anchor_price:
                    return round(float(zg), 6), False
        return round(anchor_price * (0.92 if direction == "long" else 1.08), 6), True

    # 1. Process L1 direction cards
    directions = _as_list(compass_result.get("directions"))
    for idx, card in enumerate(directions):
        if not isinstance(card, dict):
            skipped_count += 1
            continue
        card_id = str(card.get("id") or f"dir_{idx + 1}").strip()
        try:
            card_dir = str(card.get("direction") or "long").strip().lower()
            direction = "long" if card_dir == "pair" else card_dir
            if direction not in ("long", "short"):
                direction = "long"

            # Resolve representative symbol in deterministic priority order
            raw_sym = ""
            for list_key in ("reference_anchors", "candidate_symbols"):
                vals = [str(s).strip() for s in _as_list(card.get(list_key)) if str(s or "").strip()]
                if vals:
                    raw_sym = vals[0]
                    break
            if not raw_sym:
                for str_key in ("anchor_symbol", "proxy_symbol"):
                    val = str(card.get(str_key) or "").strip()
                    if val:
                        raw_sym = val
                        break
            if not raw_sym:
                leaders = [
                    str(ld.get("symbol") or "").strip()
                    for ld in _as_list(card.get("leaders"))
                    if isinstance(ld, dict) and str(ld.get("symbol") or "").strip()
                ]
                if leaders:
                    raw_sym = leaders[0]
            if not raw_sym:
                univ_names = [
                    str(u).strip()
                    for u in (_as_list(card.get("matched_universes")) or _as_list(card.get("recommended_universes")))
                    if str(u or "").strip()
                ]
                raw_sym = _load_universe_first_symbol(univ_names)
            if not raw_sym:
                raw_sym = _SCOPE_DEFAULT_SYMBOL.get(str(card.get("asset_scope") or "").strip().lower(), "SPY")

            canon_sym, asset_class = _normalize_sym(raw_sym)
            market = _ASSET_CLASS_TO_MARKET.get(asset_class, "US_STOCK")
            idem_key = f"l1-auto:{run_id}:{card_id}:{canon_sym.upper()}:{direction}"

            existing = pm.lookup_idempotent_result(
                idempotency_key=idem_key,
                expected_operation="log_opportunity",
                portfolio_dir=portfolio_dir,
            )
            if isinstance(existing, dict) and existing.get("opportunity_id"):
                skipped_count += 1
                continue

            anchor_price, anchor_item = _resolve_anchor_price(
                canon_sym, raw_sym, explicit_price=card.get("anchor_price")
            )
            if anchor_price is None or anchor_price <= 0:
                skipped_count += 1
                warnings.append(
                    {
                        "card_id": card_id,
                        "symbol": canon_sym,
                        "anchor_date": anchor_date_str,
                        "reason": "missing_asof_price",
                    }
                )
                continue

            planned_stop, stop_is_proxy = _derive_planned_stop(direction, anchor_price, anchor_item)
            conviction = str(card.get("conviction") or "medium").strip().lower()
            sector_theme = str(card.get("id") or card.get("title") or "l1_direction").strip()
            p_dim = str(_as_dict(card.get("primary_driver")).get("dimension") or "")
            s_dim = str(_as_dict(card.get("secondary_driver")).get("dimension") or "")
            gap = str(card.get("unpriced_gap") or card.get("thesis") or "").strip()
            note = (
                f"[L1自动归档 {run_id}] {card.get('title') or card_id} ({card.get('horizon') or '1Q~2Q'}) | "
                f"{p_dim}+{s_dim} | 预期差: {gap}"
            )
            if stop_is_proxy:
                note = f"{note} [止损采用L1 8%结构代理]"

            res = pm.log_opportunity(
                symbol=canon_sym,
                market=market,
                sector_theme=sector_theme,
                direction=direction,
                kind="l1_direction_call",
                anchor_price=anchor_price,
                planned_stop_price=planned_stop,
                root_cause_tag=f"l1_{conviction}_{card_dir}",
                lesson_note=note[:500],
                status="tracking",
                idempotency_key=idem_key,
                portfolio_dir=portfolio_dir,
                provenance={
                    "source": "macro_compass_auto",
                    "source_run_id": run_id,
                    "source_card_id": card_id,
                    "conviction": conviction,
                    "anchor_date": anchor_date_str,
                },
            )
            if res.get("idempotent_replay"):
                skipped_count += 1
            else:
                logged_count += 1
        except Exception as exc:  # noqa: BLE001
            errors.append({"card_id": card_id, "error": str(exc)})

    # 2. Process explicit avoid_sectors when a clear symbol/proxy can be mapped
    avoid_sectors = _as_list(compass_result.get("avoid_sectors"))
    for idx, item in enumerate(avoid_sectors):
        if not isinstance(item, dict):
            continue
        sector_name = str(item.get("sector") or "").strip()
        if not sector_name:
            continue
        try:
            raw_sym = ""
            for key in ("symbol", "proxy_symbol", "anchor_symbol"):
                val = str(item.get(key) or "").strip()
                if val:
                    raw_sym = val
                    break
            if not raw_sym:
                raw_sym = _extract_ticker_from_hint(str(item.get("short_proxy_hint") or ""))
            if not raw_sym:
                raw_sym = resolve_benchmark_symbol(sector_name)
            if not raw_sym:
                skipped_count += 1
                continue

            canon_sym, asset_class = _normalize_sym(raw_sym)
            market = _ASSET_CLASS_TO_MARKET.get(asset_class, "US_STOCK")
            avoid_dir = str(item.get("direction") or "long").strip().lower()
            if avoid_dir not in ("long", "short"):
                avoid_dir = "long"

            idem_key = f"l1-abstain-auto:{run_id}:{idx}:{canon_sym.upper()}:{avoid_dir}"
            existing = pm.lookup_idempotent_result(
                idempotency_key=idem_key,
                expected_operation="log_opportunity",
                portfolio_dir=portfolio_dir,
            )
            if isinstance(existing, dict) and existing.get("opportunity_id"):
                skipped_count += 1
                continue

            anchor_price, anchor_item = _resolve_anchor_price(
                canon_sym, raw_sym, explicit_price=item.get("anchor_price")
            )
            if anchor_price is None or anchor_price <= 0:
                skipped_count += 1
                warnings.append(
                    {
                        "avoid_sector": sector_name,
                        "symbol": canon_sym,
                        "anchor_date": anchor_date_str,
                        "reason": "missing_asof_price",
                    }
                )
                continue

            planned_stop, stop_is_proxy = _derive_planned_stop(avoid_dir, anchor_price, anchor_item)
            reason = str(item.get("reason") or "").strip()
            note = f"[L1规避板块 {run_id}] {sector_name} | 原因: {reason}"
            if stop_is_proxy:
                note = f"{note} [止损采用L1 8%结构代理]"

            res = pm.log_opportunity(
                symbol=canon_sym,
                market=market,
                sector_theme=sector_name,
                direction=avoid_dir,
                kind="l1_abstention",
                anchor_price=anchor_price,
                planned_stop_price=planned_stop,
                root_cause_tag="l1_avoid_sector",
                lesson_note=note[:500],
                status="tracking",
                idempotency_key=idem_key,
                portfolio_dir=portfolio_dir,
                provenance={
                    "source": "macro_compass_auto",
                    "source_run_id": run_id,
                    "avoid_sector": sector_name,
                    "anchor_date": anchor_date_str,
                },
            )
            if res.get("idempotent_replay"):
                skipped_count += 1
            else:
                logged_count += 1
        except Exception as exc:  # noqa: BLE001
            errors.append({"avoid_sector": sector_name, "error": str(exc)})

    return {
        "run_id": run_id,
        "logged_count": logged_count,
        "skipped_count": skipped_count,
        "warnings": warnings,
        "errors": errors,
    }


def sync_historical_compass_runs(
    *,
    desk_db_path: str | None = None,
    portfolio_dir: str | None = None,
    limit: int = 20,
    price_fetcher: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Scan completed historical macro_compass_runs in desk.db and backfill Track C shadow entries."""
    import sqlite3

    if desk_db_path is None:
        try:
            import data_store as ds

            db_file = ds.DEFAULT_DB_PATH
        except Exception:  # noqa: BLE001
            db_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "desk.db")
    else:
        db_file = desk_db_path

    if not os.path.isfile(db_file):
        return {
            "runs_scanned": 0,
            "logged_count": 0,
            "skipped_count": 0,
            "warnings": [],
            "errors": [],
        }

    eff_limit = max(1, min(int(limit), 200))
    rows: list[tuple[str, str]] = []
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=3.0)
        cur = conn.execute(
            """
            SELECT run_id, result_json
            FROM macro_compass_runs
            WHERE status = 'completed'
            ORDER BY finished_at_utc DESC, run_id DESC
            LIMIT ?
            """,
            (eff_limit,),
        )
        rows = [(str(r[0]), str(r[1])) for r in cur.fetchall()]
    except Exception as exc:  # noqa: BLE001
        return {
            "runs_scanned": 0,
            "logged_count": 0,
            "skipped_count": 0,
            "warnings": [],
            "errors": [{"stage": "read_desk_db", "error": str(exc)}],
        }
    finally:
        if conn is not None:
            conn.close()

    runs_scanned = 0
    total_logged = 0
    total_skipped = 0
    all_warnings: list[dict[str, Any]] = []
    all_errors: list[dict[str, str]] = []

    for run_id, raw_json in rows:
        runs_scanned += 1
        try:
            payload = json.loads(raw_json)
        except (TypeError, ValueError) as exc:
            all_errors.append({"run_id": run_id, "error": f"invalid result_json: {exc}"})
            continue
        res = auto_log_compass_run_opportunities(
            run_id,
            payload,
            portfolio_dir=portfolio_dir,
            price_fetcher=price_fetcher,
            desk_db_path=db_file,
        )
        total_logged += int(res.get("logged_count") or 0)
        total_skipped += int(res.get("skipped_count") or 0)
        for warn in res.get("warnings") or []:
            all_warnings.append({"run_id": run_id, **warn})
        for err in res.get("errors") or []:
            all_errors.append({"run_id": run_id, **err})

    return {
        "runs_scanned": runs_scanned,
        "logged_count": total_logged,
        "skipped_count": total_skipped,
        "warnings": all_warnings[:50],
        "errors": all_errors[:50],
    }

