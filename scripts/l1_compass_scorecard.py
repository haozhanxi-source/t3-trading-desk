"""
Layer 1 Real Macro Compass Forward Scorecard (Line B, Zero Lookahead).

Evaluates every historical Layer 1 Macro Compass run stored in data_store against
realized post-run market prices (+30d / +90d / +180d / current), computing:
  - Direction-adjusted return per leader & per direction card (long: +ret, short: -ret, pair: long - short)
  - Max Favorable Excursion (MFE%) and Max Adverse Excursion (MAE%)
  - Hit rate & average return broken down by:
      * 7-dimension primary driver
      * Cycle stage (stage1_inflection / stage2_continuation / stage3_crowded)
      * Macro offense posture (offensive / selective / defensive_wait)
"""
from __future__ import annotations

import json
import logging
import math
import sys
from bisect import bisect_left
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import data_store
import market_snapshot

logger = logging.getLogger(__name__)


def _load_symbol_daily_bars(symbol: str, *, store: data_store.TradingDeskStore) -> list[dict[str, Any]]:
    """Load daily bars from local desk SQLite first; fallback to yfinance for non-cached symbols."""
    try:
        norm_sym, ac = market_snapshot.normalize_symbol(symbol)
    except (ValueError, TypeError, RuntimeError):
        norm_sym, ac = symbol.strip().upper(), "us_stock"

    # Try local SQLite OHLCV cache first (zero network latency)
    for cand in dict.fromkeys([norm_sym, symbol.strip().upper()]):
        try:
            bars = store.get_ohlcv_bars(cand, timeframe="1d", limit=1500)
            if bars and len(bars) >= 5:
                return [
                    {
                        "date": str(b.get("bar_ts") or b.get("date") or "")[:10],
                        "open": float(b["open"]),
                        "high": float(b["high"]),
                        "low": float(b["low"]),
                        "close": float(b["close"]),
                    }
                    for b in bars
                    if b.get("close") is not None and float(b["close"]) > 0
                ]
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logger.debug("Local OHLCV lookup skipped for %s: %s", cand, exc)
            continue

    # Light fallback via market_snapshot (only if not in local DB)
    try:
        import yfinance as yf

        if ac in {"us_stock", "commodity", "fx", "crypto"}:
            df = yf.download(norm_sym, period="1y", auto_adjust=True, progress=False)
            if df is not None and not df.empty:
                import pandas as pd

                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = [c[0] for c in df.columns]
                df = df.dropna(subset=["Open", "High", "Low", "Close"])
                return [
                    {
                        "date": str(ts)[:10],
                        "open": float(row["Open"]),
                        "high": float(row["High"]),
                        "low": float(row["Low"]),
                        "close": float(row["Close"]),
                    }
                    for ts, row in df.iterrows()
                    if float(row["Close"]) > 0
                ]
    except (ImportError, OSError, ValueError, TypeError, KeyError) as exc:
        logger.debug("Fallback OHLCV fetch failed for %s: %s", symbol, exc)
    return []


def evaluate_leader_forward_performance(
    symbol: str,
    leg_direction: str,
    as_of_date: str,
    bars: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute strictly forward (zero-lookahead) performance after as_of_date."""
    norm_leg = "short" if str(leg_direction or "").strip().lower() == "short" else "long"
    if not bars:
        return {"symbol": symbol, "leg": norm_leg, "status": "no_price_data"}

    ordered = sorted(bars, key=lambda b: b["date"])
    dates = [b["date"] for b in ordered]
    # Entry benchmark: first trading day strictly >= as_of_date (or next open/close)
    idx0 = bisect_left(dates, as_of_date[:10])
    if idx0 >= len(ordered):
        return {"symbol": symbol, "leg": norm_leg, "status": "pending_next_session"}

    entry_bar = ordered[idx0]
    entry_px = float(entry_bar["close"])
    if entry_px <= 0 or not math.isfinite(entry_px):
        return {"symbol": symbol, "leg": norm_leg, "status": "invalid_entry_price"}

    fwd = ordered[idx0 + 1 :]
    elapsed_trading_days = len(fwd)
    if elapsed_trading_days == 0:
        return {
            "symbol": symbol,
            "leg": norm_leg,
            "status": "pending_forward_bars",
            "entry_date": entry_bar["date"],
            "entry_price": round(entry_px, 6),
            "elapsed_trading_days": 0,
            "ret_now_pct": 0.0,
        }

    sign = 1.0 if norm_leg == "long" else -1.0

    def _ret_at(offset_bars: int) -> float | None:
        if len(fwd) < offset_bars:
            return None
        px = float(fwd[offset_bars - 1]["close"])
        return round(sign * ((px / entry_px) - 1.0) * 100.0, 2)

    last_bar = fwd[-1]
    ret_now = round(sign * ((float(last_bar["close"]) / entry_px) - 1.0) * 100.0, 2)

    if norm_leg == "long":
        max_fav = max(((float(b["high"]) / entry_px) - 1.0) * 100.0 for b in fwd)
        max_adv = min(((float(b["low"]) / entry_px) - 1.0) * 100.0 for b in fwd)
    else:
        max_fav = max((1.0 - (float(b["low"]) / entry_px)) * 100.0 for b in fwd)
        max_adv = min((1.0 - (float(b["high"]) / entry_px)) * 100.0 for b in fwd)

    horizon_status = (
        "settled_180d"
        if elapsed_trading_days >= 126
        else ("settled_90d" if elapsed_trading_days >= 63 else ("settled_30d" if elapsed_trading_days >= 21 else "tracking"))
    )

    return {
        "symbol": symbol,
        "leg": norm_leg,
        "status": horizon_status,
        "entry_date": entry_bar["date"],
        "entry_price": round(entry_px, 6),
        "latest_date": last_bar["date"],
        "latest_price": round(float(last_bar["close"]), 6),
        "elapsed_trading_days": elapsed_trading_days,
        "ret_now_pct": ret_now,
        "ret_30d_pct": _ret_at(21),
        "ret_90d_pct": _ret_at(63),
        "ret_180d_pct": _ret_at(126),
        "mfe_pct": round(max(0.0, max_fav), 2),
        "mae_pct": round(min(0.0, max_adv), 2),
    }


def _aggregate_bucket(items: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [x for x in items if x.get("card_ret_now_pct") is not None]
    if not scored:
        return {"count": len(items), "scored_count": 0, "hit_rate_pct": None, "avg_ret_now_pct": None, "avg_mfe_pct": None, "avg_mae_pct": None}
    hits = sum(1 for x in scored if float(x["card_ret_now_pct"]) > 0.0)
    avg_ret = sum(float(x["card_ret_now_pct"]) for x in scored) / len(scored)
    mfes = [float(x["card_mfe_pct"]) for x in scored if x.get("card_mfe_pct") is not None]
    maes = [float(x["card_mae_pct"]) for x in scored if x.get("card_mae_pct") is not None]
    return {
        "count": len(items),
        "scored_count": len(scored),
        "hit_rate_pct": round((hits / len(scored)) * 100.0, 2),
        "avg_ret_now_pct": round(avg_ret, 2),
        "avg_mfe_pct": round(sum(mfes) / len(mfes), 2) if mfes else None,
        "avg_mae_pct": round(sum(maes) / len(maes), 2) if maes else None,
    }


def compute_compass_forward_scorecard(
    *,
    limit_runs: int = 50,
    store: data_store.TradingDeskStore | None = None,
    bars_provider: Any = None,
) -> dict[str, Any]:
    """Build zero-lookahead forward scorecard across all persisted L1 Macro Compass runs."""
    st = store or data_store.get_store()
    run_summaries = st.list_compass_runs(limit=limit_runs)

    bars_cache: dict[str, list[dict[str, Any]]] = {}

    def _get_bars(sym: str) -> list[dict[str, Any]]:
        if sym not in bars_cache:
            if bars_provider is not None:
                bars_cache[sym] = bars_provider(sym) or []
            else:
                bars_cache[sym] = _load_symbol_daily_bars(sym, store=st)
        return bars_cache[sym]

    all_cards: list[dict[str, Any]] = []
    runs_out: list[dict[str, Any]] = []

    for rsum in run_summaries:
        run_id = str(rsum.get("run_id") or "")
        detail = st.get_compass_run(run_id)
        if not detail:
            continue
        result = detail.get("result") if isinstance(detail.get("result"), dict) else {}
        finished_at = str(detail.get("finished_at_utc") or rsum.get("finished_at_utc") or "")
        run_date = finished_at[:10]
        posture = str(result.get("macro_offense_posture") or "selective")
        abstained = bool(result.get("abstained"))
        raw_dirs = result.get("directions")
        directions: list[Any] = raw_dirs if isinstance(raw_dirs, list) else []

        run_cards: list[dict[str, Any]] = []
        for card in directions:
            if not isinstance(card, dict):
                continue
            card_dir = str(card.get("direction") or "long").strip().lower()
            primary_drv = card.get("primary_driver")
            driver_dim = (
                str(primary_drv.get("dimension") or "未标注")
                if isinstance(primary_drv, dict)
                else str(primary_drv or "未标注")
            )
            cycle_stage = str(card.get("cycle_stage") or "unknown")
            conviction = str(card.get("conviction") or "medium")
            raw_leaders = card.get("leaders")
            leaders: list[Any] = raw_leaders if isinstance(raw_leaders, list) else []

            leader_evals: list[dict[str, Any]] = []
            for ld in leaders:
                if not isinstance(ld, dict):
                    continue
                sym = str(ld.get("symbol") or "").strip()
                if not sym:
                    continue
                leg = str(ld.get("leg") or ("short" if card_dir == "short" else "long")).strip().lower()
                ev = evaluate_leader_forward_performance(sym, leg, run_date, _get_bars(sym))
                leader_evals.append(ev)

            scored_leaders = [e for e in leader_evals if e.get("ret_now_pct") is not None and e.get("elapsed_trading_days", 0) > 0]
            if scored_leaders:
                card_ret_now = round(sum(float(e["ret_now_pct"]) for e in scored_leaders) / len(scored_leaders), 2)
                card_mfe = round(sum(float(e["mfe_pct"]) for e in scored_leaders) / len(scored_leaders), 2)
                card_mae = round(sum(float(e["mae_pct"]) for e in scored_leaders) / len(scored_leaders), 2)
                max_elapsed = max(int(e.get("elapsed_trading_days") or 0) for e in scored_leaders)
            else:
                card_ret_now = None
                card_mfe = None
                card_mae = None
                max_elapsed = 0

            card_entry = {
                "run_id": run_id,
                "run_date": run_date,
                "macro_offense_posture": posture,
                "title": str(card.get("title") or ""),
                "direction": card_dir,
                "conviction": conviction,
                "cycle_stage": cycle_stage,
                "primary_driver_dimension": driver_dim,
                "elapsed_trading_days": max_elapsed,
                "card_ret_now_pct": card_ret_now,
                "card_mfe_pct": card_mfe,
                "card_mae_pct": card_mae,
                "leaders": leader_evals,
            }
            run_cards.append(card_entry)
            all_cards.append(card_entry)

        runs_out.append({
            "run_id": run_id,
            "run_date": run_date,
            "regime_title": str(result.get("regime_title") or rsum.get("regime_title") or ""),
            "macro_offense_posture": posture,
            "abstained": abstained,
            "directions_count": len(run_cards),
            "summary": _aggregate_bucket(run_cards),
            "cards": run_cards,
        })

    def _group_by(field: str) -> dict[str, dict[str, Any]]:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for c in all_cards:
            key = str(c.get(field) or "unknown")
            buckets.setdefault(key, []).append(c)
        return {k: _aggregate_bucket(v) for k, v in sorted(buckets.items())}

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_runs": len(runs_out),
        "total_direction_cards": len(all_cards),
        "overall": _aggregate_bucket(all_cards),
        "by_driver_dimension": _group_by("primary_driver_dimension"),
        "by_cycle_stage": _group_by("cycle_stage"),
        "by_macro_offense_posture": _group_by("macro_offense_posture"),
        "by_direction": _group_by("direction"),
        "runs": runs_out,
    }


if __name__ == "__main__":
    print(json.dumps(compute_compass_forward_scorecard(), ensure_ascii=False, indent=2))
