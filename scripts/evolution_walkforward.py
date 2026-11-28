#!/usr/bin/env python3
"""Real-Data Historical Walk-Forward Evolution Engine.

Provides zero-lookahead Chanlun signal extraction, bar-by-bar L4 campaign
simulation (breakeven lock, zero-principal-risk profitable pyramiding,
daily-structure main-wave handover, causal trailing stops), strict
chronological In-Sample (60%) vs Out-of-Sample Holdout (40%) evaluation,
empirical episode distillation, and human-gated proposal generation.

Core safety invariants:
1. Opens ``data/desk.db`` strictly in read-only SQLite URI mode (``?mode=ro``).
2. Zero lookahead: Chanlun analysis at index ``t`` only sees ``bars[:t+1]``,
   entries execute at ``bars[t+1]["open"]``, trailing stops use strictly causal
   past highs/lows, and stop hits are checked BEFORE favorable upgrades on each bar.
3. L0 Constitutional Invariants enforced unconditionally:
   - ``a_share`` is STRICTLY long-only (never short).
   - Never auto-approves or auto-applies proposals (stops at ``verified``).
"""
# ruff: noqa: EXE001, UP017
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import random
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import pandas as pd

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

try:
    from scripts import chanlun, data_store
    from scripts.evolution_store import get_evolution_store  # type: ignore[import-not-found]
except ImportError:
    import chanlun  # type: ignore[no-redef]
    import data_store  # type: ignore[no-redef]
    from evolution_store import get_evolution_store  # type: ignore[no-redef]

DEFAULT_L4_PARAMS: dict[str, float] = {
    "l4.be_lock_trigger_r": 1.0,
    "l4.pyramid_trigger_r": 1.5,
    "l4.pyramid_cushion_giveback_cap": 0.65,
    "l4.pyramid_max_units": 1.0,
    "l4.main_wave_handover_r": 2.0,
    "l4.min_rr_floor": 2.5,
    "l4.stop_atr30m_min_band": 0.5,
}

CURATED_L4_GRID: dict[str, list[float]] = {
    "l4.be_lock_trigger_r": [0.8, 1.4, 1.8, 2.2, 99.0],
    "l4.pyramid_trigger_r": [1.2, 1.8, 2.0],
    "l4.pyramid_cushion_giveback_cap": [0.50, 0.55, 0.75],
    "l4.pyramid_max_units": [2.0, 3.0, 3.5],
    "l4.main_wave_handover_r": [1.6, 1.8, 2.4],
    "l4.min_rr_floor": [1.5, 2.0, 2.8, 3.2],
    "l4.stop_atr30m_min_band": [0.4, 0.7, 0.85],
}

_LONG_ADD_SIGNAL_TOKENS: tuple[str, ...] = ("一买", "二买", "三买", "1B", "2B", "3B", "2+3", "3出", "4出")
_SHORT_ADD_SIGNAL_TOKENS: tuple[str, ...] = ("一卖", "二卖", "三卖", "1S", "2S", "3S", "2+3", "3出", "4出")
_LONG_EXIT_SIGNAL_TOKENS: tuple[str, ...] = ("一卖", "二卖", "三卖", "1S", "2S", "3S", "顶背驰")
_SHORT_EXIT_SIGNAL_TOKENS: tuple[str, ...] = ("一买", "二买", "三买", "1B", "2B", "3B", "底背驰")

_BULLISH_SIGNAL_TOKENS: tuple[str, ...] = (
    "一买",
    "二买",
    "三买",
    "1B",
    "2B",
    "3B",
    "3出",
    "4出",
    "2+3",
)
_BEARISH_SIGNAL_TOKENS: tuple[str, ...] = (
    "一卖",
    "二卖",
    "三卖",
    "1S",
    "2S",
    "3S",
    "3出",
    "4出",
)


_SIGNALS_CACHE_LOCK = threading.Lock()
_SIGNALS_CACHE: dict[tuple[Any, ...], tuple[int, dict[str, int], list[dict[str, Any]]]] = {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_finite_pos(val: Any) -> bool:
    try:
        fv = float(val)
        return math.isfinite(fv) and fv > 0.0
    except (TypeError, ValueError):
        return False


def _source_priority(asset_class: str, data_source: str) -> int:
    ac = str(asset_class or "").strip().lower()
    ds = str(data_source or "").strip().lower()
    if ac == "cn_future":
        if ds == "akshare_sina_main":
            return 3
        if ds == "akshare_sina_daily_fb":
            return 1
        return 2
    return 2


def load_daily_series_from_desk_db(
    desk_db_path: str | None = None,
    min_bars: int = 250,
) -> dict[str, dict[str, Any]]:
    """Load deduplicated 1d OHLCV series from ``desk.db`` strictly in read-only mode."""
    resolved = data_store.resolve_db_path(desk_db_path)
    if not resolved or not os.path.exists(resolved):
        return {}

    eff_min_bars = max(30, int(min_bars))
    uri = f"file:{resolved}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT series_id, asset_class, symbol, data_source, bar_count, last_synced_at_utc
            FROM ohlcv_series
            WHERE interval = '1d' AND bar_count >= ?
            """,
            (eff_min_bars,),
        ).fetchall()

        best_by_symbol: dict[str, sqlite3.Row] = {}
        for row in rows:
            sym = str(row["symbol"] or "").strip()
            if not sym:
                continue
            existing = best_by_symbol.get(sym)
            if existing is None:
                best_by_symbol[sym] = row
                continue
            cand_rank = (
                _source_priority(str(row["asset_class"]), str(row["data_source"])),
                int(row["bar_count"] or 0),
                str(row["last_synced_at_utc"] or ""),
            )
            cur_rank = (
                _source_priority(str(existing["asset_class"]), str(existing["data_source"])),
                int(existing["bar_count"] or 0),
                str(existing["last_synced_at_utc"] or ""),
            )
            if cand_rank > cur_rank:
                best_by_symbol[sym] = row

        series_map: dict[str, dict[str, Any]] = {}
        for sym in sorted(best_by_symbol.keys()):
            meta = best_by_symbol[sym]
            bar_rows = conn.execute(
                """
                SELECT bar_key, open, high, low, close, volume
                FROM ohlcv_bars
                WHERE series_id = ?
                ORDER BY bar_key ASC
                """,
                (str(meta["series_id"]),),
            ).fetchall()

            bars: list[dict[str, Any]] = []
            for br in bar_rows:
                o, h, lo, c = br["open"], br["high"], br["low"], br["close"]
                if not (_is_finite_pos(o) and _is_finite_pos(h) and _is_finite_pos(lo) and _is_finite_pos(c)):
                    continue
                fo, fh, fl, fc = float(o), float(h), float(lo), float(c)
                if fh < fl:
                    continue
                vol_raw = br["volume"]
                fv = float(vol_raw) if vol_raw is not None and math.isfinite(float(vol_raw)) else 0.0
                bars.append(
                    {
                        "date": str(br["bar_key"]),
                        "open": fo,
                        "high": fh,
                        "low": fl,
                        "close": fc,
                        "volume": max(0.0, fv),
                    }
                )

            if len(bars) < eff_min_bars:
                continue

            series_map[sym] = {
                "symbol": sym,
                "asset_class": str(meta["asset_class"] or "").strip().lower(),
                "data_source": str(meta["data_source"] or "").strip(),
                "bars": bars,
            }
        return series_map
    finally:
        conn.close()


def _precompute_causal_arrays(bars: list[dict[str, Any]]) -> tuple[list[float], list[float], list[float], list[float], list[float]]:
    """Compute strictly causal ATR14, 7-bar swing low/high, and 20-bar swing low/high."""
    n = len(bars)
    tr = [0.0] * n
    atr14 = [0.0] * n
    low7 = [0.0] * n
    high7 = [0.0] * n
    low20 = [0.0] * n
    high20 = [0.0] * n

    for i in range(n):
        h = bars[i]["high"]
        lo = bars[i]["low"]
        if i == 0:
            tr[i] = h - lo
        else:
            prev_c = bars[i - 1]["close"]
            tr[i] = max(h - lo, abs(h - prev_c), abs(lo - prev_c))

        w14_start = max(0, i - 13)
        atr14[i] = sum(tr[w14_start : i + 1]) / float(i - w14_start + 1)

        w7_start = max(0, i - 6)
        low7[i] = min(bars[j]["low"] for j in range(w7_start, i + 1))
        high7[i] = max(bars[j]["high"] for j in range(w7_start, i + 1))

        w20_start = max(0, i - 19)
        low20[i] = min(bars[j]["low"] for j in range(w20_start, i + 1))
        high20[i] = max(bars[j]["high"] for j in range(w20_start, i + 1))

    return atr14, low7, high7, low20, high20


_NO_BLIND_SHORT_ASSET_CLASSES: frozenset[str] = frozenset(
    {"a_share", "us_stock", "us_stock_or_etf", "us_equity", "macro"}
)


def _detect_chanlun_entry_signal(
    cl: dict[str, Any],
    sig_tier: dict[str, Any],
    asset_class: str,
) -> tuple[str | None, str]:
    """Identify confirmed bullish/bearish Chanlun structural entry strictly respecting L0 rules."""
    if not isinstance(cl, dict) or "error" in cl:
        return None, ""

    raw_meta = sig_tier.get("signal_meta")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    sig_type = str(meta.get("signal_type") or "").strip().lower()
    sig_dir = str(meta.get("direction") or "").strip().lower()
    pos_vs_zs = str(cl.get("price_vs_zhongshu") or "").strip().lower()
    lf = cl.get("latest_fractal") if isinstance(cl.get("latest_fractal"), dict) else None
    signals_list = [str(s) for s in (cl.get("signals") or [])]
    signals_joined = " | ".join(signals_list)

    # Check if price is over-extended (> +12% above ZG) to avoid chasing stale breakouts
    chased_above_zg = False
    raw_lz = cl.get("latest_zhongshu")
    if isinstance(raw_lz, dict) and _is_finite_pos(raw_lz.get("zg")):
        zg_val = float(raw_lz["zg"])
        last_close = cl.get("last_close") or cl.get("latest_close")
        if last_close is not None and _is_finite_pos(last_close) and float(last_close) > zg_val * 1.12:
            chased_above_zg = True

    # Long entry check
    if (
        sig_type == "confirmed_buy"
        and sig_dir == "long"
        and not chased_above_zg
        and lf is not None
        and lf.get("kind") == "bottom"
        and int(lf.get("confirmed_merged_bars_ago", 99)) <= 10
    ):
        return "long", "confirmed_buy"
    if (
        sig_type == "momentum_long"
        and pos_vs_zs.startswith("above_zg")
        and lf is not None
        and lf.get("kind") == "bottom"
        and int(lf.get("confirmed_merged_bars_ago", 99)) <= 8
    ):
        return "long", "momentum_above_zg"
    if (
        sig_dir != "short"
        and sig_type not in {"confirmed_sell", "exhaustion_sell_warn", "momentum_short"}
        and any(tok in signals_joined for tok in _BULLISH_SIGNAL_TOKENS)
        and lf is not None
        and lf.get("kind") == "bottom"
        and int(lf.get("confirmed_merged_bars_ago", 99)) <= 6
    ):
        return "long", "structural_buy_fractal"

    # Short entry check:
    # - A-shares are strictly long-only (L0 invariant).
    # - Equities / ETFs / macro indices NEVER take blind L2 technical reverse-shorts;
    #   daily sell points serve as long profit-taking exits unless L1+L3 Davis double-kill confirms.
    # - For bidirectional assets (commodities/FX/crypto), require genuine breakdown BELOW Zhongshu ZD
    #   (3-sell / bearish momentum leaving ZD), never shorting above ZG or inside Zhongshu chop.
    norm_ac = str(asset_class or "").strip().lower()
    if norm_ac in _NO_BLIND_SHORT_ASSET_CLASSES:
        return None, ""
    if not pos_vs_zs.startswith("below_zd"):
        return None, ""

    if (
        sig_type == "confirmed_sell"
        and sig_dir == "short"
        and lf is not None
        and lf.get("kind") == "top"
        and int(lf.get("confirmed_merged_bars_ago", 99)) <= 10
    ):
        return "short", "confirmed_sell"
    if (
        sig_type == "momentum_short"
        and lf is not None
        and lf.get("kind") == "top"
        and int(lf.get("confirmed_merged_bars_ago", 99)) <= 8
    ):
        return "short", "momentum_below_zd"
    if (
        sig_dir != "long"
        and sig_type not in {"confirmed_buy", "exhaustion_buy_warn", "momentum_long"}
        and any(tok in signals_joined for tok in _BEARISH_SIGNAL_TOKENS)
        and lf is not None
        and lf.get("kind") == "top"
        and int(lf.get("confirmed_merged_bars_ago", 99)) <= 6
    ):
        return "short", "structural_sell_fractal"

    return None, ""


def _resolve_structural_stop(
    cl: dict[str, Any],
    direction: str,
    close_t: float,
    atr14_t: float,
) -> float:
    """Resolve daily structural stop (ZD/prior bottom for long, ZG/prior top for short) from bars <= t."""
    raw_lz = cl.get("latest_zhongshu")
    lz: dict[str, Any] | None = raw_lz if isinstance(raw_lz, dict) else None
    raw_lf = cl.get("latest_fractal")
    lf: dict[str, Any] | None = raw_lf if isinstance(raw_lf, dict) else None
    raw_strokes = cl.get("recent_strokes")
    strokes: list[Any] = raw_strokes if isinstance(raw_strokes, list) else []

    if direction == "long":
        candidates: list[float] = []
        if lz and _is_finite_pos(lz.get("zd")) and float(lz["zd"]) < close_t:
            candidates.append(float(lz["zd"]))
        if lf and lf.get("kind") == "bottom" and _is_finite_pos(lf.get("price")) and float(lf["price"]) < close_t:
            candidates.append(float(lf["price"]))
        for st in reversed(strokes):
            if isinstance(st, dict) and _is_finite_pos(st.get("low")) and float(st["low"]) < close_t:
                candidates.append(float(st["low"]))
                break
        if candidates:
            return candidates[0]
        return max(1e-6, close_t - 2.2 * atr14_t)

    candidates = []
    if lz and _is_finite_pos(lz.get("zg")) and float(lz["zg"]) > close_t:
        candidates.append(float(lz["zg"]))
    if lf and lf.get("kind") == "top" and _is_finite_pos(lf.get("price")) and float(lf["price"]) > close_t:
        candidates.append(float(lf["price"]))
    for st in reversed(strokes):
        if isinstance(st, dict) and _is_finite_pos(st.get("high")) and float(st["high"]) > close_t:
            candidates.append(float(st["high"]))
            break
    if candidates:
        return candidates[0]
    return close_t + 2.2 * atr14_t


def _extract_chanlun_bar_state(cl: dict[str, Any], sig_tier: dict[str, Any]) -> dict[str, Any]:
    """Extract strictly causal daily Chanlun state (ZD/ZG, exit signals, structural add signals)."""
    raw_lz = cl.get("latest_zhongshu")
    lz: dict[str, Any] | None = raw_lz if isinstance(raw_lz, dict) else None
    zd = float(lz["zd"]) if (lz and _is_finite_pos(lz.get("zd"))) else None
    zg = float(lz["zg"]) if (lz and _is_finite_pos(lz.get("zg"))) else None

    raw_meta = sig_tier.get("signal_meta")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    sig_type = str(meta.get("signal_type") or "").strip().lower()
    sig_dir = str(meta.get("direction") or "").strip().lower()
    pos_vs_zs = str(cl.get("price_vs_zhongshu") or "").strip().lower()
    lf = cl.get("latest_fractal") if isinstance(cl.get("latest_fractal"), dict) else None
    signals_joined = " | ".join(str(s) for s in (cl.get("signals") or []))

    recent_top = lf is not None and lf.get("kind") == "top" and int(lf.get("confirmed_merged_bars_ago", 99)) <= 6
    recent_bottom = lf is not None and lf.get("kind") == "bottom" and int(lf.get("confirmed_merged_bars_ago", 99)) <= 6

    long_exit = (
        (sig_type in {"confirmed_sell", "exhaustion_sell_warn"} and sig_dir == "short")
        or (
            sig_dir != "long"
            and recent_top
            and any(tok in signals_joined for tok in _LONG_EXIT_SIGNAL_TOKENS)
        )
    )
    short_exit = (
        (sig_type in {"confirmed_buy", "exhaustion_buy_warn"} and sig_dir == "long")
        or (
            sig_dir != "short"
            and recent_bottom
            and any(tok in signals_joined for tok in _SHORT_EXIT_SIGNAL_TOKENS)
        )
    )
    long_add = (
        sig_dir != "short"
        and not long_exit
        and (
            (sig_type == "confirmed_buy" and sig_dir == "long")
            or (
                recent_bottom
                and any(tok in signals_joined for tok in _LONG_ADD_SIGNAL_TOKENS)
            )
            or (
                pos_vs_zs.startswith("above_zg")
                and any(tok in signals_joined for tok in ("三买", "3B", "2+3", "3出", "4出"))
            )
        )
    )
    short_add = (
        sig_dir != "long"
        and not short_exit
        and (
            (sig_type == "confirmed_sell" and sig_dir == "short")
            or (
                recent_top
                and any(tok in signals_joined for tok in _SHORT_ADD_SIGNAL_TOKENS)
            )
            or (
                pos_vs_zs.startswith("below_zd")
                and any(tok in signals_joined for tok in ("三卖", "3S", "2+3", "3出", "4出"))
            )
        )
    )

    return {
        "chanlun_zd": zd,
        "chanlun_zg": zg,
        "chanlun_long_exit_signal": bool(long_exit),
        "chanlun_short_exit_signal": bool(short_exit),
        "chanlun_long_add_signal": bool(long_add),
        "chanlun_short_add_signal": bool(short_add),
    }


def _extract_symbol_signals_worker(
    args: tuple[str, dict[str, Any], int, int, int, int, int],
) -> list[dict[str, Any]]:
    """Worker for extracting zero-lookahead Chanlun signals and causal daily Chanlun state."""
    sym, entry, eff_step, eff_warmup, eff_hold, eff_lookback, eff_cooldown = args
    asset_class = str(entry.get("asset_class") or "").strip().lower()
    bars = entry.get("bars") or []
    n = len(bars)
    if n <= eff_warmup + 20:
        return []

    full_df = pd.DataFrame(
        {
            "Open": [b["open"] for b in bars],
            "High": [b["high"] for b in bars],
            "Low": [b["low"] for b in bars],
            "Close": [b["close"] for b in bars],
            "Volume": [b["volume"] for b in bars],
        },
        index=pd.to_datetime([b["date"] for b in bars]),
    )
    atr14, low7, high7, low20, high20 = _precompute_causal_arrays(bars)

    # Single causal Chanlun pass across the symbol (every 10 trading bars = bi-weekly checkpoint,
    # zero lookahead; daily Zhongshu formation spans >= 15 bars) so both entry detection and
    # forward daily Chanlun ZD/ZG & exit/add signals come from genuine Chanlun structure.
    eval_step = min(10, max(1, eff_step))
    causal_state: list[dict[str, Any]] = [
        {
            "chanlun_zd": None,
            "chanlun_zg": None,
            "chanlun_long_exit_signal": False,
            "chanlun_short_exit_signal": False,
            "chanlun_long_add_signal": False,
            "chanlun_short_add_signal": False,
        }
        for _ in range(n)
    ]
    entry_snapshots: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}

    last_zd: float | None = None
    last_zg: float | None = None
    for k in range(eff_warmup, n):
        if (k - eff_warmup) % eval_step == 0 or k == n - 1:
            slice_start = max(0, k - eff_lookback + 1)
            df_prefix = full_df.iloc[slice_start : k + 1]
            cl = chanlun.analyze_chanlun(df_prefix, timeframe_label="日线", full_export=False)
            if isinstance(cl, dict) and "error" not in cl:
                sig_tier = chanlun.evaluate_signal_tier(cl, timeframe_label="日线")
                st = _extract_chanlun_bar_state(cl, sig_tier)
                if st["chanlun_zd"] is not None:
                    last_zd = st["chanlun_zd"]
                if st["chanlun_zg"] is not None:
                    last_zg = st["chanlun_zg"]
                causal_state[k] = {
                    "chanlun_zd": last_zd,
                    "chanlun_zg": last_zg,
                    "chanlun_long_exit_signal": st["chanlun_long_exit_signal"],
                    "chanlun_short_exit_signal": st["chanlun_short_exit_signal"],
                    "chanlun_long_add_signal": st["chanlun_long_add_signal"],
                    "chanlun_short_add_signal": st["chanlun_short_add_signal"],
                }
                if k < n - 20 and (k - eff_warmup) % eff_step == 0:
                    entry_snapshots[k] = (cl, sig_tier)
                continue
        # Between checkpoints, carry forward ONLY past ZD/ZG (no stale pulse signals)
        causal_state[k] = {
            "chanlun_zd": last_zd,
            "chanlun_zg": last_zg,
            "chanlun_long_exit_signal": False,
            "chanlun_short_exit_signal": False,
            "chanlun_long_add_signal": False,
            "chanlun_short_add_signal": False,
        }

    sym_signals: list[dict[str, Any]] = []
    last_entry_idx: dict[str, int] = {"long": -999999, "short": -999999}

    for t in range(eff_warmup, n - 20, eff_step):
        long_ready = (t - last_entry_idx["long"]) >= eff_cooldown
        short_ready = asset_class != "a_share" and (t - last_entry_idx["short"]) >= eff_cooldown
        if not long_ready and not short_ready:
            continue

        snap = entry_snapshots.get(t)
        if snap is None:
            slice_start = max(0, t - eff_lookback + 1)
            df_prefix = full_df.iloc[slice_start : t + 1]
            cl = chanlun.analyze_chanlun(df_prefix, timeframe_label="日线", full_export=False)
            if not isinstance(cl, dict) or "error" in cl:
                continue
            sig_tier = chanlun.evaluate_signal_tier(cl, timeframe_label="日线")
        else:
            cl, sig_tier = snap

        direction, sig_label = _detect_chanlun_entry_signal(cl, sig_tier, asset_class)
        if direction is None:
            continue
        if t - last_entry_idx[direction] < eff_cooldown:
            continue

        close_t = bars[t]["close"]
        atr_t = atr14[t]
        if not _is_finite_pos(atr_t):
            continue

        entry_bar = bars[t + 1]
        entry_price = entry_bar["open"]
        if not _is_finite_pos(entry_price):
            continue

        structural_stop = _resolve_structural_stop(cl, direction, close_t, atr_t)
        if direction == "long" and not (structural_stop < entry_price):
            continue
        if direction == "short" and not (structural_stop > entry_price):
            continue

        structural_dist = abs(entry_price - structural_stop)
        if structural_dist <= 0.0:
            continue

        if direction == "long":
            pivot_dist = entry_price - low7[t]
        else:
            pivot_dist = high7[t] - entry_price
        if pivot_dist <= 0.0:
            pivot_dist = 1.2 * atr_t

        base_tactical_dist = min(structural_dist, max(0.35 * atr_t, min(pivot_dist, 1.2 * atr_t)))
        if base_tactical_dist <= 0.0:
            continue

        raw_lz = cl.get("latest_zhongshu")
        lz: dict[str, Any] | None = raw_lz if isinstance(raw_lz, dict) else None
        if lz and _is_finite_pos(lz.get("zg")) and _is_finite_pos(lz.get("zd")) and float(lz["zg"]) > float(lz["zd"]):
            zs_height = float(lz["zg"]) - float(lz["zd"])
            # Tight consolidations before major breakouts should not be artificially capped by small zs_height
            raw_target_dist = max(2.0 * zs_height, 3.0 * structural_dist)
        else:
            raw_target_dist = 3.0 * structural_dist

        planned_target_dist = max(1.5 * base_tactical_dist, min(raw_target_dist, 8.0 * base_tactical_dist))
        planned_rr = round(planned_target_dist / base_tactical_dist, 4)

        future_end = min(n, t + 1 + eff_hold)
        future_bars: list[dict[str, Any]] = []
        for k in range(t + 1, future_end):
            fb = bars[k]
            cs = causal_state[k]
            future_bars.append(
                {
                    "date": fb["date"],
                    "open": fb["open"],
                    "high": fb["high"],
                    "low": fb["low"],
                    "close": fb["close"],
                    "trail_tactical_low": low7[k],
                    "trail_tactical_high": high7[k],
                    "trail_daily_low": low20[k],
                    "trail_daily_high": high20[k],
                    "chanlun_zd": cs["chanlun_zd"],
                    "chanlun_zg": cs["chanlun_zg"],
                    "chanlun_long_exit_signal": cs["chanlun_long_exit_signal"],
                    "chanlun_short_exit_signal": cs["chanlun_short_exit_signal"],
                    "chanlun_long_add_signal": cs["chanlun_long_add_signal"],
                    "chanlun_short_add_signal": cs["chanlun_short_add_signal"],
                }
            )

        if len(future_bars) < 5:
            continue

        # Strictly causal L1 macro-trend regime alignment (bars <= t, zero lookahead):
        # 120-bar (~6M) trend anchor + 63-bar (~1Q) directional momentum.
        ma_start = max(0, t - 119)
        ma120_t = sum(float(bars[j]["close"]) for j in range(ma_start, t + 1)) / float(t - ma_start + 1)
        mom_ref_idx = max(0, t - 63)
        mom_ref_px = float(bars[mom_ref_idx]["close"])
        mom63_t = ((close_t / mom_ref_px) - 1.0) if mom_ref_px > 0.0 else 0.0
        l1_regime_aligned = (
            (close_t > ma120_t and mom63_t > 0.0)
            if direction == "long"
            else (close_t < ma120_t and mom63_t < 0.0)
        )

        last_entry_idx[direction] = t
        sig_id = f"{sym}:{direction}:{entry_bar['date']}"
        sym_signals.append(
            {
                "signal_id": sig_id,
                "symbol": sym,
                "asset_class": asset_class,
                "direction": direction,
                "signal_type": sig_label,
                "signal_date": bars[t]["date"],
                "entry_date": entry_bar["date"],
                "entry_price": round(entry_price, 6),
                "atr14_daily": round(atr_t, 6),
                "structural_stop_daily": round(structural_stop, 6),
                "base_tactical_dist": round(base_tactical_dist, 6),
                "planned_target_dist": round(planned_target_dist, 6),
                "planned_rr": planned_rr,
                "l1_regime_aligned": bool(l1_regime_aligned),
                "macro_structure": str(cl.get("macro_structure") or ""),
                "price_vs_zhongshu": str(cl.get("price_vs_zhongshu") or ""),
                "future_bars": future_bars,
            }
        )

    return sym_signals


def extract_walkforward_signals(
    series_map: dict[str, dict[str, Any]],
    *,
    step_bars: int = 15,
    warmup_bars: int = 120,
    max_hold_bars: int = 252,
    lookback_window: int = 180,
    cooldown_bars: int = 15,
    max_workers: int | None = None,
) -> list[dict[str, Any]]:
    """Scan all daily series with strict zero-lookahead Chanlun windows and build raw entry signals."""
    eff_step = max(1, int(step_bars))
    eff_warmup = max(30, int(warmup_bars))
    eff_hold = max(20, int(max_hold_bars))
    eff_lookback = max(eff_warmup, int(lookback_window))
    eff_cooldown = max(1, int(cooldown_bars))

    tasks = [
        (sym, series_map[sym], eff_step, eff_warmup, eff_hold, eff_lookback, eff_cooldown)
        for sym in sorted(series_map.keys())
    ]
    if not tasks:
        return []

    cpu_cnt = os.cpu_count() or 1
    workers = (
        max(1, int(max_workers))
        if max_workers is not None
        else (1 if ("PYTEST_CURRENT_TEST" in os.environ or len(tasks) <= 3) else min(cpu_cnt, len(tasks), 4))
    )

    signals: list[dict[str, Any]] = []
    if workers > 1:
        try:
            with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
                for chunk in ex.map(_extract_symbol_signals_worker, tasks):
                    signals.extend(chunk)
        except (OSError, PermissionError, RuntimeError):
            for task in tasks:
                signals.extend(_extract_symbol_signals_worker(task))
    else:
        for task in tasks:
            signals.extend(_extract_symbol_signals_worker(task))

    signals.sort(key=lambda s: (s["entry_date"], s["symbol"], s["direction"]))
    return signals


def get_cached_desk_signals(
    desk_db_path: str | None = None,
    *,
    min_bars: int = 250,
    step_bars: int = 15,
    warmup_bars: int = 120,
    max_hold_bars: int = 252,
    lookback_window: int = 180,
) -> tuple[int, dict[str, int], list[dict[str, Any]]]:
    """Load desk.db daily series and extract zero-lookahead signals with mtime-keyed process cache."""
    resolved = data_store.resolve_db_path(desk_db_path)
    if not resolved or not os.path.exists(resolved):
        return 0, {}, []
    try:
        mtime_ns = os.stat(resolved).st_mtime_ns
    except OSError:
        mtime_ns = 0
    cache_key = (resolved, mtime_ns, int(min_bars), int(step_bars), int(warmup_bars), int(max_hold_bars), int(lookback_window))
    with _SIGNALS_CACHE_LOCK:
        cached = _SIGNALS_CACHE.get(cache_key)
        if cached is not None:
            return cached

    series_map = load_daily_series_from_desk_db(desk_db_path=resolved, min_bars=min_bars)
    asset_class_counts: dict[str, int] = {}
    for entry in series_map.values():
        ac = str(entry.get("asset_class") or "unknown")
        asset_class_counts[ac] = asset_class_counts.get(ac, 0) + 1
    signals = extract_walkforward_signals(
        series_map,
        step_bars=step_bars,
        warmup_bars=warmup_bars,
        max_hold_bars=max_hold_bars,
        lookback_window=lookback_window,
    )
    bundle = (len(series_map), asset_class_counts, signals)
    with _SIGNALS_CACHE_LOCK:
        if len(_SIGNALS_CACHE) >= 8:
            _SIGNALS_CACHE.clear()
        _SIGNALS_CACHE[cache_key] = bundle
    return bundle


def simulate_l4_campaign(
    signal: dict[str, Any],
    params: dict[str, Any],
    *,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    """Simulate a single L4 campaign bar-by-bar with zero lookahead and conservative intrabar order."""
    be_lock_trigger_r = float(params.get("l4.be_lock_trigger_r", DEFAULT_L4_PARAMS["l4.be_lock_trigger_r"]))
    pyramid_trigger_r = float(params.get("l4.pyramid_trigger_r", DEFAULT_L4_PARAMS["l4.pyramid_trigger_r"]))
    pyramid_cushion_giveback_cap = float(
        params.get("l4.pyramid_cushion_giveback_cap", DEFAULT_L4_PARAMS["l4.pyramid_cushion_giveback_cap"])
    )
    pyramid_max_units = float(
        params.get("l4.pyramid_max_units", DEFAULT_L4_PARAMS["l4.pyramid_max_units"])
    )
    main_wave_handover_r = float(
        params.get("l4.main_wave_handover_r", DEFAULT_L4_PARAMS["l4.main_wave_handover_r"])
    )
    min_rr_floor = float(params.get("l4.min_rr_floor", DEFAULT_L4_PARAMS["l4.min_rr_floor"]))
    stop_atr30m_min_band = float(
        params.get("l4.stop_atr30m_min_band", DEFAULT_L4_PARAMS["l4.stop_atr30m_min_band"])
    )

    direction = str(signal["direction"])
    entry_price = float(signal["entry_price"])
    atr14_daily = float(signal["atr14_daily"])
    structural_stop_daily = float(signal["structural_stop_daily"])
    structural_dist = abs(entry_price - structural_stop_daily)
    planned_target_dist = float(signal["planned_target_dist"])
    future_bars: list[dict[str, Any]] = signal["future_bars"]

    # Anchor 1R to the actual daily Chanlun structural invalidation bounded by [stop_band*ATR, 3.5*ATR],
    # and evaluate planned_rr consistently against this exact 1R so chased entries far from ZD/ZG are rejected.
    effective_stop_dist = min(
        max(structural_dist, stop_atr30m_min_band * 1.0 * atr14_daily),
        3.5 * atr14_daily,
    )
    one_r = effective_stop_dist
    effective_planned_rr = (planned_target_dist / one_r) if one_r > 0.0 else 0.0
    if effective_planned_rr < min_rr_floor:
        return {
            "taken": False,
            "signal_id": signal["signal_id"],
            "symbol": signal["symbol"],
            "asset_class": signal["asset_class"],
            "direction": direction,
            "signal_type": signal["signal_type"],
            "l1_regime_aligned": bool(signal.get("l1_regime_aligned", False)),
            "entry_date": signal["entry_date"],
            "exit_date": signal["entry_date"],
            "hold_days": 0,
            "realized_r": 0.0,
            "realized_return_pct": 0.0,
            "mfe_r": 0.0,
            "mfe_pct": 0.0,
            "mae_r": 0.0,
            "mae_pct": 0.0,
            "post_exit_mfe_r": 0.0,
            "post_exit_mfe_pct": 0.0,
            "was_be_locked": False,
            "was_pyramided": False,
            "handed_over_to_daily": False,
            "exit_reason": "filtered_min_rr",
            "shaken_out_then_ran": False,
        }

    stop = (entry_price - effective_stop_dist) if direction == "long" else (entry_price + effective_stop_dist)

    cost_rate = max(0.0, float(cost_bps)) / 10000.0

    def _leg_cost_r(price: float, units: float) -> float:
        return units * (price * cost_rate) / one_r

    def _base_excursion_r(price: float) -> float:
        if direction == "long":
            return (price - entry_price) / one_r
        return (entry_price - price) / one_r

    base_units = 1.0
    pyramid_legs: list[tuple[float, float]] = []
    realized_cost_r = _leg_cost_r(entry_price, base_units)

    # Chanlun-signal offensive pyramiding schedule when pyramid_max_units > 1.0:
    # Iron rules:
    #   1. Only pyramid on subsequent same-direction Chanlun buy/sell points (1B/2B/3B/2+3 for long;
    #      1S/2S/3S/2+3 for short) while the base position is profitable (NEVER average down, NEVER chase fixed multiples).
    #   2. NEVER tighten stop to a tight profit-cushion on add — keep stops anchored on daily Chanlun ZD/ZG.
    offensive_schedule: list[tuple[float, float]] = []
    if pyramid_max_units > 1.0 + 1e-9:
        first_add = min(1.0, pyramid_max_units - 1.0)
        if first_add > 1e-9:
            offensive_schedule.append((pyramid_trigger_r, first_add))
        second_add = max(0.0, pyramid_max_units - 1.0 - first_add)
        if second_add > 1e-9:
            offensive_schedule.append((pyramid_trigger_r * 2.0, second_add))
    offensive_added: list[bool] = [False] * len(offensive_schedule)
    last_add_bar_idx: int = -10  # enforce >= 5 bars spacing between distinct Chanlun add signals

    regime = "tactical"
    be_locked = False
    pyramided = False
    mfe_r = 0.0
    mae_r = 0.0
    exit_idx: int | None = None
    exit_price = future_bars[-1]["close"]
    exit_date = future_bars[-1]["date"]
    exit_reason = "horizon_exit"

    for idx, bar in enumerate(future_bars):
        # 1. Conservative check: stop hit BEFORE favorable upgrades on the same bar
        if direction == "long":
            if bar["low"] <= stop:
                exit_price = min(bar["open"], stop)
                exit_date = bar["date"]
                exit_idx = idx
                exit_reason = (
                    "daily_structure_stop"
                    if regime == "daily_structure"
                    else ("breakeven_stop" if be_locked else "tactical_stop")
                )
                break
            fav_r = _base_excursion_r(bar["high"])
            adv_r = _base_excursion_r(bar["low"])
            close_r = _base_excursion_r(bar["close"])
        else:
            if bar["high"] >= stop:
                exit_price = max(bar["open"], stop)
                exit_date = bar["date"]
                exit_idx = idx
                exit_reason = (
                    "daily_structure_stop"
                    if regime == "daily_structure"
                    else ("breakeven_stop" if be_locked else "tactical_stop")
                )
                break
            fav_r = _base_excursion_r(bar["low"])
            adv_r = _base_excursion_r(bar["high"])
            close_r = _base_excursion_r(bar["close"])

        mfe_r = max(mfe_r, fav_r)
        mae_r = min(mae_r, adv_r)

        # 2. Optional early breakeven lock (>= 50.0 disables fixed-multiple early BE, letting Chanlun structure govern)
        if not be_locked and be_lock_trigger_r < 50.0 and fav_r >= be_lock_trigger_r:
            stop = max(stop, entry_price) if direction == "long" else min(stop, entry_price)
            be_locked = True

        # 3. Structural profitable-only pyramiding with ZERO principal risk (fee-aware) & cushion giveback cap
        has_chanlun_add_meta = (
            "chanlun_long_add_signal" in bar if direction == "long" else "chanlun_short_add_signal" in bar
        )
        structural_add_ready = (
            bool(bar.get("chanlun_long_add_signal") if direction == "long" else bar.get("chanlun_short_add_signal"))
            if has_chanlun_add_meta
            else True
        )
        # 3. Pyramiding branch:
        #    - When l4.pyramid_max_units > 1.0: Chanlun-signal offensive pyramiding (add on subsequent
        #      same-direction Chanlun buy/sell points while profitable, >=5 bars apart, WITHOUT tightening stop).
        #      Falls back to trig_r only on synthetic unit-test bars that omit chanlun_*_add_signal metadata.
        #    - When l4.pyramid_max_units <= 1.0: legacy single-add zero-principal-risk compatibility path.
        if offensive_schedule:
            for ti, (trig_r, add_u) in enumerate(offensive_schedule):
                if offensive_added[ti]:
                    continue
                if has_chanlun_add_meta:
                    can_add = (
                        close_r > 0.0
                        and structural_add_ready
                        and (idx - last_add_bar_idx) >= 5
                    )
                else:
                    can_add = close_r >= trig_r
                if can_add:
                    add_price = bar["close"]
                    pyramid_legs.append((add_u, add_price))
                    realized_cost_r += _leg_cost_r(add_price, add_u)
                    offensive_added[ti] = True
                    last_add_bar_idx = idx
                    pyramided = True
                    break  # at most one add tranche per Chanlun signal bar
        elif not pyramided and close_r >= pyramid_trigger_r and (
            structural_add_ready or close_r >= pyramid_trigger_r + 0.8
        ):
            open_profit_r = base_units * close_r
            add_price = bar["close"]
            net_open_profit_r = open_profit_r - realized_cost_r - _leg_cost_r(add_price, base_units)
            if net_open_profit_r > 0.0:
                cand_units = min(0.75, max(0.25, pyramid_cushion_giveback_cap * 0.8))
                floor_profit_px = max(0.0, (1.0 - pyramid_cushion_giveback_cap) * net_open_profit_r * one_r)
                total_units = base_units + cand_units
                add_entry_cost_r = _leg_cost_r(add_price, cand_units)
                est_exit_cost_r = _leg_cost_r(max(entry_price, add_price), total_units)
                total_fee_px = (realized_cost_r + add_entry_cost_r + est_exit_cost_r) * one_r
                if direction == "long":
                    req_stop = (
                        base_units * entry_price + cand_units * add_price + floor_profit_px + total_fee_px
                    ) / total_units
                    net_r_at_stop = (
                        (base_units * (req_stop - entry_price) + cand_units * (req_stop - add_price)) / one_r
                        - realized_cost_r
                        - add_entry_cost_r
                        - _leg_cost_r(req_stop, total_units)
                    )
                    if add_price - req_stop >= 0.25 * one_r and net_r_at_stop >= 0.0:
                        pyramid_legs.append((cand_units, add_price))
                        realized_cost_r += add_entry_cost_r
                        stop = max(stop, req_stop)
                        pyramided = True
                        be_locked = True
                else:
                    req_stop = (
                        base_units * entry_price + cand_units * add_price - floor_profit_px - total_fee_px
                    ) / total_units
                    net_r_at_stop = (
                        (base_units * (entry_price - req_stop) + cand_units * (add_price - req_stop)) / one_r
                        - realized_cost_r
                        - add_entry_cost_r
                        - _leg_cost_r(req_stop, total_units)
                    )
                    if req_stop - add_price >= 0.25 * one_r and net_r_at_stop >= 0.0:
                        pyramid_legs.append((cand_units, add_price))
                        realized_cost_r += add_entry_cost_r
                        stop = min(stop, req_stop)
                        pyramided = True
                        be_locked = True

        # 4. Main-wave handover to daily Chanlun structure regime
        if regime == "tactical" and fav_r >= main_wave_handover_r:
            regime = "daily_structure"

        # 5. Pure daily Chanlun structural defense (NO rolling 20-day / 40-day price channel):
        #    - Monotonically ratchet stop to newly elevated daily Zhongshu ZD (long) / lowered ZG (short).
        #    - Exit cleanly on confirmed daily Chanlun reversal sell/buy signal once in main wave / profit.
        if regime == "daily_structure":
            if direction == "long":
                zd = bar.get("chanlun_zd")
                if zd is not None and _is_finite_pos(zd):
                    zd_val = float(zd)
                    if zd_val < bar["close"]:
                        stop = max(stop, zd_val)
                if bar.get("chanlun_long_exit_signal") and close_r > 0.0:
                    exit_price = bar["close"]
                    exit_date = bar["date"]
                    exit_idx = idx
                    exit_reason = "daily_chanlun_exit"
                    break
            else:
                zg = bar.get("chanlun_zg")
                if zg is not None and _is_finite_pos(zg):
                    zg_val = float(zg)
                    if zg_val > bar["close"]:
                        stop = min(stop, zg_val)
                if bar.get("chanlun_short_exit_signal") and close_r > 0.0:
                    exit_price = bar["close"]
                    exit_date = bar["date"]
                    exit_idx = idx
                    exit_reason = "daily_chanlun_exit"
                    break

    # Realize PnL in both R (risk-unit normalized) and real percentage return (%)
    total_units_all = base_units + sum(u for u, _ in pyramid_legs)
    if direction == "long":
        gross_r = base_units * (exit_price - entry_price) / one_r
        gross_pct = base_units * (exit_price - entry_price) / entry_price
        for leg_u, leg_entry in pyramid_legs:
            gross_r += leg_u * (exit_price - leg_entry) / one_r
            gross_pct += leg_u * (exit_price - leg_entry) / entry_price
    else:
        gross_r = base_units * (entry_price - exit_price) / one_r
        gross_pct = base_units * (entry_price - exit_price) / entry_price
        for leg_u, leg_entry in pyramid_legs:
            gross_r += leg_u * (leg_entry - exit_price) / one_r
            gross_pct += leg_u * (leg_entry - exit_price) / entry_price

    exit_cost_r = _leg_cost_r(exit_price, total_units_all)
    total_cost_r = realized_cost_r + exit_cost_r
    realized_r = round(gross_r - total_cost_r, 4)
    total_cost_pct = (total_cost_r * one_r) / entry_price if entry_price > 0.0 else 0.0
    realized_return_pct = round((gross_pct - total_cost_pct) * 100.0, 2)
    mfe_pct = round((mfe_r * one_r / entry_price) * 100.0, 2) if entry_price > 0.0 else 0.0
    mae_pct = round((mae_r * one_r / entry_price) * 100.0, 2) if entry_price > 0.0 else 0.0

    # Post-exit MFE scan (strictly after exit_idx, used only to measure shaken_out_then_ran)
    post_exit_mfe_r = 0.0
    if exit_idx is not None and exit_idx + 1 < len(future_bars):
        for fb in future_bars[exit_idx + 1 :]:
            post_fav = _base_excursion_r(fb["high"] if direction == "long" else fb["low"])
            post_exit_mfe_r = max(post_exit_mfe_r, post_fav)
    post_exit_mfe_pct = round((post_exit_mfe_r * one_r / entry_price) * 100.0, 2) if entry_price > 0.0 else 0.0

    shaken_out_then_ran = realized_r <= 0.2 and post_exit_mfe_r >= 2.5
    hold_days = (exit_idx + 1) if exit_idx is not None else len(future_bars)

    return {
        "taken": True,
        "signal_id": signal["signal_id"],
        "symbol": signal["symbol"],
        "asset_class": signal["asset_class"],
        "direction": direction,
        "signal_type": signal["signal_type"],
        "l1_regime_aligned": bool(signal.get("l1_regime_aligned", False)),
        "entry_date": signal["entry_date"],
        "exit_date": exit_date,
        "hold_days": hold_days,
        "realized_r": realized_r,
        "realized_return_pct": realized_return_pct,
        "mfe_r": round(mfe_r, 4),
        "mfe_pct": mfe_pct,
        "mae_r": round(mae_r, 4),
        "mae_pct": mae_pct,
        "post_exit_mfe_r": round(post_exit_mfe_r, 4),
        "post_exit_mfe_pct": post_exit_mfe_pct,
        "was_be_locked": be_locked,
        "was_pyramided": pyramided,
        "handed_over_to_daily": regime == "daily_structure",
        "exit_reason": exit_reason,
        "shaken_out_then_ran": shaken_out_then_ran,
    }


def _compute_metrics_bundle(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute standardized IS/OOS metric bundle from simulated campaign outcomes."""
    taken = [o for o in outcomes if o.get("taken")]
    filtered_count = len(outcomes) - len(taken)
    n = len(taken)
    if n == 0:
        return {
            "trades_taken": 0,
            "trades_filtered": filtered_count,
            "expectancy_r": 0.0,
            "total_r": 0.0,
            "payoff_ratio_r": 0.0,
            "avg_return_pct": 0.0,
            "total_return_pct": 0.0,
            "avg_win_pct": 0.0,
            "avg_loss_pct_abs": 0.0,
            "payoff_ratio_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "avg_hold_days": 0.0,
            "capital_utilization_pct": 0.0,
            "portfolio_cagr_pct": 0.0,
            "portfolio_max_drawdown_pct": 0.0,
            "win_rate_pct": 0.0,
            "avg_win_r": 0.0,
            "avg_loss_r_abs": 0.0,
            "multi_r_winners_count": 0,
            "top_20pct_profit_share_pct": 0.0,
            "max_drawdown_r": 0.0,
            "capture_ratio_pct": 0.0,
            "shaken_out_rate_pct": 0.0,
            "pyramided_avg_r": 0.0,
            "single_tranche_avg_r": 0.0,
        }

    r_vals = [float(o["realized_r"]) for o in taken]
    pct_vals = [float(o.get("realized_return_pct", 0.0)) for o in taken]
    total_r = sum(r_vals)
    expectancy_r = total_r / float(n)
    total_return_pct = sum(pct_vals)
    avg_return_pct = total_return_pct / float(n)

    wins = [r for r in r_vals if r > 0.0]
    losses = [r for r in r_vals if r < 0.0]
    pct_wins = [p for p in pct_vals if p > 0.0]
    pct_losses = [p for p in pct_vals if p < 0.0]
    win_rate_pct = (len(wins) / float(n)) * 100.0
    avg_win_r = (sum(wins) / float(len(wins))) if wins else 0.0
    avg_loss_r_abs = (abs(sum(losses)) / float(len(losses))) if losses else 0.0
    payoff_ratio_r = (avg_win_r / avg_loss_r_abs) if avg_loss_r_abs > 1e-9 else (avg_win_r if avg_win_r > 0 else 0.0)
    avg_win_pct = (sum(pct_wins) / float(len(pct_wins))) if pct_wins else 0.0
    avg_loss_pct_abs = (abs(sum(pct_losses)) / float(len(pct_losses))) if pct_losses else 0.0
    payoff_ratio_pct = (
        (avg_win_pct / avg_loss_pct_abs)
        if avg_loss_pct_abs > 1e-9
        else (avg_win_pct if avg_win_pct > 0 else 0.0)
    )
    multi_r_winners_count = sum(1 for r in r_vals if r >= 2.5)

    # Top 20% profit share among winning trades
    if wins:
        sorted_wins = sorted(wins, reverse=True)
        top_k = max(1, math.ceil(len(sorted_wins) * 0.2))
        total_win_r = sum(sorted_wins)
        top_20pct_profit_share_pct = (sum(sorted_wins[:top_k]) / total_win_r) * 100.0 if total_win_r > 1e-9 else 0.0
    else:
        top_20pct_profit_share_pct = 0.0

    # Real equity curve peak-to-trough max drawdown in both R and % (ordered by exit_date)
    ordered = sorted(taken, key=lambda o: (str(o.get("exit_date") or ""), str(o.get("entry_date") or "")))
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    cum_pct = 0.0
    peak_pct = 0.0
    max_dd_pct = 0.0
    # Compounded portfolio simulation scaled cleanly to a 100%-capital multi-slot book
    # (25% per slot for concentrated <=4 symbol portfolios; 10% per slot for broad 10+ symbol scans)
    distinct_syms = len({str(o.get("symbol") or "") for o in taken if o.get("symbol")})
    slot_weight = 1.0 / float(max(4, min(10, distinct_syms)))
    port_eq = 1.0
    port_peak = 1.0
    port_max_dd = 0.0
    for o in ordered:
        cum += float(o["realized_r"])
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        r_pct = float(o.get("realized_return_pct", 0.0))
        cum_pct += r_pct
        peak_pct = max(peak_pct, cum_pct)
        max_dd_pct = max(max_dd_pct, peak_pct - cum_pct)
        port_eq *= max(0.01, 1.0 + slot_weight * (r_pct / 100.0))
        port_peak = max(port_peak, port_eq)
        if port_peak > 0.0:
            port_max_dd = max(port_max_dd, (port_peak - port_eq) / port_peak * 100.0)

    hold_vals = [max(1, int(o.get("hold_days") or 0)) for o in taken]
    avg_hold_days = sum(hold_vals) / float(n)
    entry_dates = [str(o.get("entry_date") or "") for o in taken if o.get("entry_date")]
    exit_dates = [str(o.get("exit_date") or "") for o in taken if o.get("exit_date")]
    span_years = 1.0
    span_trading_days = 252.0
    if entry_dates and exit_dates:
        try:
            d0 = datetime.strptime(min(entry_dates)[:10], "%Y-%m-%d")
            d1 = datetime.strptime(max(exit_dates)[:10], "%Y-%m-%d")
            cal_days = max(30, (d1 - d0).days)
            span_years = max(0.25, cal_days / 365.25)
            span_trading_days = max(20.0, span_years * 252.0)
        except ValueError:
            pass
    capital_utilization_pct = (sum(hold_vals) * (slot_weight * 100.0)) / span_trading_days
    portfolio_cagr_pct = (port_eq ** (1.0 / span_years) - 1.0) * 100.0 if port_eq > 0.0 else -100.0

    # Capture ratio on trades that had meaningful favorable excursion (> 0.5R)
    cap_ratios = [
        min(2.0, max(0.0, float(o["realized_r"])) / float(o["mfe_r"]))
        for o in taken
        if float(o.get("mfe_r", 0.0)) > 0.5
    ]
    capture_ratio_pct = (sum(cap_ratios) / float(len(cap_ratios))) * 100.0 if cap_ratios else 0.0

    shaken_count = sum(1 for o in taken if o.get("shaken_out_then_ran"))
    shaken_out_rate_pct = (shaken_count / float(n)) * 100.0

    pyr_r = [float(o["realized_r"]) for o in taken if o.get("was_pyramided")]
    single_r = [float(o["realized_r"]) for o in taken if not o.get("was_pyramided")]
    pyramided_avg_r = (sum(pyr_r) / float(len(pyr_r))) if pyr_r else 0.0
    single_tranche_avg_r = (sum(single_r) / float(len(single_r))) if single_r else 0.0

    return {
        "trades_taken": n,
        "trades_filtered": filtered_count,
        "expectancy_r": round(expectancy_r, 4),
        "total_r": round(total_r, 4),
        "payoff_ratio_r": round(payoff_ratio_r, 4),
        "avg_return_pct": round(avg_return_pct, 2),
        "total_return_pct": round(total_return_pct, 2),
        "avg_win_pct": round(avg_win_pct, 2),
        "avg_loss_pct_abs": round(avg_loss_pct_abs, 2),
        "payoff_ratio_pct": round(payoff_ratio_pct, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "avg_hold_days": round(avg_hold_days, 1),
        "capital_utilization_pct": round(capital_utilization_pct, 1),
        "portfolio_cagr_pct": round(portfolio_cagr_pct, 2),
        "portfolio_max_drawdown_pct": round(port_max_dd, 2),
        "win_rate_pct": round(win_rate_pct, 2),
        "avg_win_r": round(avg_win_r, 4),
        "avg_loss_r_abs": round(avg_loss_r_abs, 4),
        "multi_r_winners_count": multi_r_winners_count,
        "top_20pct_profit_share_pct": round(top_20pct_profit_share_pct, 2),
        "max_drawdown_r": round(max_dd, 4),
        "capture_ratio_pct": round(capture_ratio_pct, 2),
        "shaken_out_rate_pct": round(shaken_out_rate_pct, 2),
        "pyramided_avg_r": round(pyramided_avg_r, 4),
        "single_tranche_avg_r": round(single_tranche_avg_r, 4),
    }


def _split_signals_chronological(
    signals: list[dict[str, Any]],
    is_ratio: float = 0.60,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    ordered = sorted(signals, key=lambda s: (s["entry_date"], s["symbol"], s["direction"]))
    if not ordered:
        return [], [], ""

    unique_dates = sorted({str(s["entry_date"]) for s in ordered})
    if len(unique_dates) < 2:
        return [], list(ordered), unique_dates[0]

    counts_by_date: dict[str, int] = {}
    for s in ordered:
        d = str(s["entry_date"])
        counts_by_date[d] = counts_by_date.get(d, 0) + 1

    target_is = len(ordered) * float(is_ratio)
    best_cutoff = unique_dates[1]
    best_diff = float("inf")
    cum_is = 0
    for d_idx in range(len(unique_dates) - 1):
        cum_is += counts_by_date[unique_dates[d_idx]]
        diff = abs(cum_is - target_is)
        if diff < best_diff:
            best_diff = diff
            best_cutoff = unique_dates[d_idx + 1]

    cutoff = best_cutoff
    is_sigs: list[dict[str, Any]] = []
    oos_sigs: list[dict[str, Any]] = []
    for s in ordered:
        if str(s["entry_date"]) < cutoff:
            pre_bars = [b for b in (s.get("future_bars") or []) if str(b.get("date") or "") < cutoff]
            if len(pre_bars) < 5:
                continue
            s_copy = dict(s)
            s_copy["future_bars"] = pre_bars
            is_sigs.append(s_copy)
        else:
            oos_sigs.append(s)

    return is_sigs, oos_sigs, cutoff


def _simulate_split_non_overlapping(
    signals: list[dict[str, Any]],
    params: dict[str, Any],
    *,
    cost_bps: float = 10.0,
) -> list[dict[str, Any]]:
    """Simulate chronological signals without parallel overlapping positions on the same symbol.

    Once a position closes (whether via tactical stop, BE stop, or Chanlun structural exit),
    immediate re-entry on the same symbol is allowed on any subsequent signal (entry_date > exit_date).
    """
    active_exit_by_symbol: dict[str, str] = {}
    outcomes: list[dict[str, Any]] = []
    for sig in signals:
        sym = str(sig.get("symbol") or "")
        entry_date = str(sig.get("entry_date") or "")
        prev_exit = active_exit_by_symbol.get(sym)
        if prev_exit is not None and entry_date <= prev_exit:
            outcomes.append(
                {
                    "taken": False,
                    "signal_id": sig["signal_id"],
                    "symbol": sym,
                    "asset_class": sig["asset_class"],
                    "direction": str(sig["direction"]),
                    "signal_type": sig["signal_type"],
                    "entry_date": entry_date,
                    "exit_date": entry_date,
                    "hold_days": 0,
                    "realized_r": 0.0,
                    "realized_return_pct": 0.0,
                    "mfe_r": 0.0,
                    "mfe_pct": 0.0,
                    "mae_r": 0.0,
                    "mae_pct": 0.0,
                    "post_exit_mfe_r": 0.0,
                    "post_exit_mfe_pct": 0.0,
                    "was_be_locked": False,
                    "was_pyramided": False,
                    "handed_over_to_daily": False,
                    "exit_reason": "symbol_already_open",
                    "shaken_out_then_ran": False,
                }
            )
            continue
        out = simulate_l4_campaign(sig, params, cost_bps=cost_bps)
        outcomes.append(out)
        if out.get("taken") and out.get("exit_date"):
            active_exit_by_symbol[sym] = str(out["exit_date"])
    return outcomes


def evaluate_walkforward_params(
    signals: list[dict[str, Any]],
    params: dict[str, Any] | None = None,
    *,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    """Evaluate a parameter set across chronological IS (60%) and OOS (40%) splits."""
    eff_params = dict(DEFAULT_L4_PARAMS)
    if params:
        eff_params.update(params)

    is_sigs, oos_sigs, cutoff = _split_signals_chronological(signals)
    is_outcomes = _simulate_split_non_overlapping(is_sigs, eff_params, cost_bps=cost_bps)
    oos_outcomes = _simulate_split_non_overlapping(oos_sigs, eff_params, cost_bps=cost_bps)

    return {
        "params": eff_params,
        "split_cutoff_date": cutoff,
        "is_signals_count": len(is_sigs),
        "oos_signals_count": len(oos_sigs),
        "is_metrics": _compute_metrics_bundle(is_outcomes),
        "oos_metrics": _compute_metrics_bundle(oos_outcomes),
        "is_outcomes": is_outcomes,
        "oos_outcomes": oos_outcomes,
    }


def _bootstrap_paired_oos_win_prob(
    base_outcomes: list[dict[str, Any]],
    cand_outcomes: list[dict[str, Any]],
    n_boot: int = 400,
    seed: int = 42,
) -> float:
    n = min(len(base_outcomes), len(cand_outcomes))
    if n == 0:
        return 0.0
    deltas = [
        (float(cand_outcomes[i]["realized_r"]) if cand_outcomes[i].get("taken") else 0.0)
        - (float(base_outcomes[i]["realized_r"]) if base_outcomes[i].get("taken") else 0.0)
        for i in range(n)
    ]
    rng = random.Random(seed)
    wins = 0
    for _ in range(n_boot):
        s = sum(deltas[rng.randrange(n)] for _ in range(n))
        if s > 1e-9:
            wins += 1
    return round(wins / float(n_boot), 4)


def evaluate_l4_parameter_walkforward(
    parameter_key: str,
    proposed_value: float,
    *,
    desk_db_path: str | None = None,
    series_map: dict[str, dict[str, Any]] | None = None,
    signals: list[dict[str, Any]] | None = None,
    base_params: dict[str, Any] | None = None,
    baseline_eval: dict[str, Any] | None = None,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    """Compare baseline vs single L4 parameter override on strict chronological IS & OOS."""
    key = str(parameter_key or "").strip()
    if key not in DEFAULT_L4_PARAMS:
        raise ValueError(f"Unsupported L4 walkforward parameter_key: {key!r}")

    if signals is None:
        if series_map is not None:
            signals = extract_walkforward_signals(series_map)
        else:
            _, _, signals = get_cached_desk_signals(desk_db_path=desk_db_path)

    eff_base = dict(DEFAULT_L4_PARAMS)
    if base_params:
        eff_base.update(base_params)

    base_res = baseline_eval if baseline_eval is not None else evaluate_walkforward_params(
        signals, eff_base, cost_bps=cost_bps
    )

    cand_params = dict(eff_base)
    cand_params[key] = float(proposed_value)
    cand_res = evaluate_walkforward_params(signals, cand_params, cost_bps=cost_bps)

    b_is = base_res["is_metrics"]
    b_oos = base_res["oos_metrics"]
    c_is = cand_res["is_metrics"]
    c_oos = cand_res["oos_metrics"]

    is_delta_exp = round(float(c_is["expectancy_r"]) - float(b_is["expectancy_r"]), 4)
    oos_delta_exp = round(float(c_oos["expectancy_r"]) - float(b_oos["expectancy_r"]), 4)
    oos_delta_dd = round(float(c_oos["max_drawdown_r"]) - float(b_oos["max_drawdown_r"]), 4)
    is_delta_ret_pct = round(float(c_is.get("avg_return_pct", 0.0)) - float(b_is.get("avg_return_pct", 0.0)), 2)
    oos_delta_ret_pct = round(float(c_oos.get("avg_return_pct", 0.0)) - float(b_oos.get("avg_return_pct", 0.0)), 2)
    oos_delta_dd_pct = round(float(c_oos.get("max_drawdown_pct", 0.0)) - float(b_oos.get("max_drawdown_pct", 0.0)), 2)

    boot_win_prob = _bootstrap_paired_oos_win_prob(
        base_res["oos_outcomes"], cand_res["oos_outcomes"], n_boot=400, seed=42
    )
    overfit_flag = is_delta_exp > 0.03 and oos_delta_exp < -0.02

    oos_trade_count = int(c_oos["trades_taken"])
    base_oos_dd = float(b_oos["max_drawdown_r"])
    cand_oos_dd = float(c_oos["max_drawdown_r"])
    dd_limit = round(base_oos_dd * 1.15, 4) if base_oos_dd > 0.0 else 0.0
    survival_ok = (cand_oos_dd <= dd_limit) if base_oos_dd > 0.0 else (cand_oos_dd <= 0.0)

    gate_checks = [
        {
            "name": "oos_sample_floor",
            "passed": oos_trade_count >= 15,
            "detail": f"oos_trades={oos_trade_count} (required>=15)",
        },
        {
            "name": "oos_expectancy_non_regression",
            "passed": oos_delta_exp > 0.0,
            "detail": (
                f"oos_delta_expectancy_r={oos_delta_exp:+.4f} "
                f"({b_oos['expectancy_r']:+.4f} -> {c_oos['expectancy_r']:+.4f}, required>0.0)"
            ),
        },
        {
            "name": "oos_survival_max_dd_guard",
            "passed": survival_ok,
            "detail": f"oos_max_dd_r={cand_oos_dd:.4f} vs limit={dd_limit:.4f} (baseline={base_oos_dd:.4f})",
        },
        {
            "name": "no_is_to_oos_overfit",
            "passed": not overfit_flag,
            "detail": f"is_delta={is_delta_exp:+.4f}R, oos_delta={oos_delta_exp:+.4f}R, overfit_flag={overfit_flag}",
        },
        {
            "name": "is_direction_consistency",
            "passed": is_delta_exp >= 0.0,
            "detail": f"is_delta_expectancy_r={is_delta_exp:+.4f} (required>=0.0)",
        },
        {
            "name": "oos_bootstrap_confidence",
            "passed": boot_win_prob >= 0.65,
            "detail": f"oos_bootstrap_win_prob={boot_win_prob:.1%} (required>=65.0%)",
        },
    ]
    gate_passed = all(c["passed"] for c in gate_checks)

    return {
        "parameter_key": key,
        "baseline_value": eff_base[key],
        "proposed_value": float(proposed_value),
        "split_cutoff_date": base_res["split_cutoff_date"],
        "total_signals": len(signals),
        "baseline_is_metrics": b_is,
        "baseline_oos_metrics": b_oos,
        "is_metrics": c_is,
        "oos_metrics": c_oos,
        "is_delta_expectancy_r": is_delta_exp,
        "oos_delta_expectancy_r": oos_delta_exp,
        "oos_delta_max_dd_r": oos_delta_dd,
        "is_delta_return_pct": is_delta_ret_pct,
        "oos_delta_return_pct": oos_delta_ret_pct,
        "oos_delta_max_dd_pct": oos_delta_dd_pct,
        "oos_bootstrap_win_prob": boot_win_prob,
        "overfit_flag": overfit_flag,
        "gate_passed": gate_passed,
        "gate_checks": gate_checks,
    }


def _build_distilled_episodes(outcomes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract deterministic empirical episodes from real walk-forward trades."""
    taken = [o for o in outcomes if o.get("taken")]
    episodes: list[dict[str, Any]] = []

    def _stable_id(kind: str, o: dict[str, Any]) -> str:
        raw = f"{kind}|{o['symbol']}|{o['direction']}|{o['entry_date']}|{o['exit_date']}"
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
        return f"ep-wf-{kind}-{digest}"

    # 1. Top big-move winners (>= 2.5R)
    big_winners = sorted(
        [o for o in taken if float(o["realized_r"]) >= 2.5],
        key=lambda o: (-float(o["realized_r"]), o["entry_date"]),
    )[:5]
    for o in big_winners:
        episodes.append(
            {
                "episode_id": _stable_id("win", o),
                "layer": "L4",
                "case_type": "best_practice",
                "title": f"实证大波段胜例: {o['symbol']} {o['direction'].upper()} ({o['entry_date']}) {o.get('realized_return_pct', 0.0):+.2f}%",
                "regime_signature": {
                    "source": "historical_walkforward",
                    "asset_class": o["asset_class"],
                    "was_pyramided": bool(o["was_pyramided"]),
                    "handed_over_to_daily": bool(o["handed_over_to_daily"]),
                },
                "asset_class": o["asset_class"],
                "sector_theme": o["asset_class"],
                "direction": o["direction"],
                "structure_pattern": str(o["signal_type"]),
                "trigger_pattern": f"daily_chanlun_{o['signal_type']}",
                "failure_mode": "",
                "lesson_summary": (
                    f"{o['symbol']} 于 {o['entry_date']} 触发 {o['signal_type']} ({o['direction']})，"
                    f"最高浮盈 {o.get('mfe_pct', 0.0):+.2f}%，最终兑现 {o.get('realized_return_pct', 0.0):+.2f}%"
                    f"（退出方式={o['exit_reason']}，浮盈加仓={o['was_pyramided']}，交接日线={o['handed_over_to_daily']}）。"
                ),
                "leading_indicators": ["daily_chanlun_structure", "main_wave_handover", "zero_risk_pyramiding"],
                "evidence_refs": [f"wf_signal:{o['signal_id']}"],
                "r_multiple": float(o["realized_r"]),
                "active": True,
            }
        )

    # 2. Worst shaken-out-then-ran cases
    shaken = sorted(
        [o for o in taken if o.get("shaken_out_then_ran")],
        key=lambda o: (-float(o["post_exit_mfe_r"]), float(o["realized_r"])),
    )[:5]
    for o in shaken:
        episodes.append(
            {
                "episode_id": _stable_id("shaken", o),
                "layer": "L4",
                "case_type": "anti_pattern",
                "title": (
                    f"洗出后踏空主升: {o['symbol']} {o['direction'].upper()} ({o['entry_date']}) "
                    f"兑现{o.get('realized_return_pct', 0.0):+.2f}% / 离场后涨至{o.get('post_exit_mfe_pct', 0.0):+.2f}%"
                ),
                "regime_signature": {
                    "source": "historical_walkforward",
                    "asset_class": o["asset_class"],
                    "exit_reason": o["exit_reason"],
                },
                "asset_class": o["asset_class"],
                "sector_theme": o["asset_class"],
                "direction": o["direction"],
                "structure_pattern": str(o["signal_type"]),
                "trigger_pattern": f"daily_chanlun_{o['signal_type']}",
                "failure_mode": "shaken_out_30m_noise",
                "lesson_summary": (
                    f"{o['symbol']} 于 {o['entry_date']} 入场后以 {o['exit_reason']} 离场（{o.get('realized_return_pct', 0.0):+.2f}%），"
                    f"但离场后行情延续至 {o.get('post_exit_mfe_pct', 0.0):+.2f}%；提示审查战术止损带宽与保本锁仓节奏。"
                ),
                "leading_indicators": ["stop_atr30m_min_band", "be_lock_trigger_r"],
                "evidence_refs": [f"wf_signal:{o['signal_id']}"],
                "r_multiple": float(o["realized_r"]),
                "active": True,
            }
        )

    # 3. Worst trap losses
    traps = sorted(
        [o for o in taken if float(o["realized_r"]) <= -0.8],
        key=lambda o: (float(o["realized_r"]), o["entry_date"]),
    )[:5]
    for o in traps:
        episodes.append(
            {
                "episode_id": _stable_id("trap", o),
                "layer": "L4",
                "case_type": "anti_pattern",
                "title": f"实证结构陷阱止损: {o['symbol']} {o['direction'].upper()} ({o['entry_date']}) {o.get('realized_return_pct', 0.0):+.2f}%",
                "regime_signature": {
                    "source": "historical_walkforward",
                    "asset_class": o["asset_class"],
                    "exit_reason": o["exit_reason"],
                },
                "asset_class": o["asset_class"],
                "sector_theme": o["asset_class"],
                "direction": o["direction"],
                "structure_pattern": str(o["signal_type"]),
                "trigger_pattern": f"daily_chanlun_{o['signal_type']}",
                "failure_mode": "l4_chased_extended",
                "lesson_summary": (
                    f"{o['symbol']} 于 {o['entry_date']} 触发 {o['signal_type']} 后快速触发 {o['exit_reason']}，"
                    f"最大浮盈仅 {o.get('mfe_pct', 0.0):+.2f}%，实亏 {o.get('realized_return_pct', 0.0):+.2f}%；需结合 L1/L3 宏观与基本面共振过滤。"
                ),
                "leading_indicators": ["min_rr_floor", "l3_fundamental_resonance"],
                "evidence_refs": [f"wf_signal:{o['signal_id']}"],
                "r_multiple": float(o["realized_r"]),
                "active": True,
            }
        )

    return episodes


def run_walkforward_evolution_lab(
    *,
    desk_db_path: str | None = None,
    evolution_db_path: str | None = None,
    series_map: dict[str, dict[str, Any]] | None = None,
    distill_episodes: bool = False,
    propose_winners: bool = False,
    cost_bps: float = 10.0,
) -> dict[str, Any]:
    """Run full multi-asset chronological IS/OOS walk-forward lab and persist run report."""
    started_at = _utc_now_iso()
    t0 = time.monotonic()

    resolved_desk_db = data_store.resolve_db_path(desk_db_path) if series_map is None else str(desk_db_path or "")
    if series_map is None:
        symbols_count, asset_class_counts, signals = get_cached_desk_signals(desk_db_path=desk_db_path)
    else:
        symbols_count = len(series_map)
        asset_class_counts = {}
        for entry in series_map.values():
            ac = str(entry.get("asset_class") or "unknown")
            asset_class_counts[ac] = asset_class_counts.get(ac, 0) + 1
        signals = extract_walkforward_signals(series_map)

    # Lazy import to avoid circular import at module load time
    try:
        from scripts import evolution_proposals
    except ImportError:
        import evolution_proposals  # type: ignore[no-redef]

    active_overrides = evolution_proposals.get_active_parameter_overrides(db_path=evolution_db_path)
    base_l4_params: dict[str, float] = {
        k: float(active_overrides.get(k, default_val))
        for k, default_val in DEFAULT_L4_PARAMS.items()
    }

    baseline_eval = evaluate_walkforward_params(signals, base_l4_params, cost_bps=cost_bps)

    candidates: list[dict[str, Any]] = []
    for param_key, values in CURATED_L4_GRID.items():
        cur_base_val = float(base_l4_params[param_key])
        for val in values:
            if abs(float(val) - cur_base_val) < 1e-6:
                continue
            res = evaluate_l4_parameter_walkforward(
                param_key,
                val,
                signals=signals,
                base_params=base_l4_params,
                baseline_eval=baseline_eval,
                cost_bps=cost_bps,
            )
            candidates.append(res)

    # Rank strictly by IS improvement so OOS remains a pure holdout verification gate (zero OOS selection bias)
    candidates.sort(
        key=lambda c: (
            not c["gate_passed"],
            -float(c["is_delta_expectancy_r"]),
            str(c["parameter_key"]),
            float(c["proposed_value"]),
        )
    )
    winners = [c for c in candidates if c["gate_passed"]]
    overfit_or_rejected = [c for c in candidates if not c["gate_passed"]]

    all_base_outcomes = baseline_eval["is_outcomes"] + baseline_eval["oos_outcomes"]
    distilled_payloads = _build_distilled_episodes(all_base_outcomes)

    store = get_evolution_store(evolution_db_path)
    episodes_persisted = 0
    if distill_episodes:
        for ep in distilled_payloads:
            store.upsert_episode(ep)
            episodes_persisted += 1

    created_proposals: list[dict[str, Any]] = []
    if propose_winners:
        seen_keys: set[str] = set()
        for cand in winners:
            if float(cand["oos_delta_expectancy_r"]) < 0.02:
                continue
            pkey = str(cand["parameter_key"])
            if pkey in seen_keys:
                continue
            seen_keys.add(pkey)
            prop = evolution_proposals.create_proposal(
                target_layer="L4",
                category="l4_geometry",
                title=f"Walk-Forward OOS 实证调优: {pkey} {base_l4_params[pkey]} -> {cand['proposed_value']}",
                rationale=(
                    f"基于 {symbols_count} 个真实品种、{len(signals)} 个零未来函数缠论信号的严格时序 IS(60%)/OOS(40%) "
                    f"样本外验证：样本外单笔平均收益变化 {cand.get('oos_delta_return_pct', 0.0):+.2f}%，"
                    f"最大回撤变化 {cand.get('oos_delta_max_dd_pct', 0.0):+.2f}%，"
                    f"Bootstrap 胜率 {cand['oos_bootstrap_win_prob']:.1%}，且无过拟合。"
                ),
                parameter_key=pkey,
                proposed_value=cand["proposed_value"],
                current_value=base_l4_params[pkey],
                evidence_sample_count=int(cand["oos_metrics"]["trades_taken"]),
                db_path=evolution_db_path,
                deduplicate_open=True,
            )
            if prop.get("deduplicated"):
                continue
            verified = evolution_proposals.verify_proposal(
                str(prop["proposal_id"]),
                db_path=evolution_db_path,
                desk_db_path=desk_db_path,
            )
            created_proposals.append(verified)
            if len(created_proposals) >= 3:
                break

    runtime_seconds = round(time.monotonic() - t0, 3)
    completed_at = _utc_now_iso()
    run_id = f"wf_{uuid.uuid4().hex[:12]}"

    all_base_is = baseline_eval["is_outcomes"]
    all_base_oos = baseline_eval["oos_outcomes"]
    l1_attribution = {
        "l1_aligned_is": _compute_metrics_bundle([o for o in all_base_is if o.get("l1_regime_aligned")]),
        "l1_aligned_oos": _compute_metrics_bundle([o for o in all_base_oos if o.get("l1_regime_aligned")]),
        "l1_misaligned_is": _compute_metrics_bundle([o for o in all_base_is if not o.get("l1_regime_aligned")]),
        "l1_misaligned_oos": _compute_metrics_bundle([o for o in all_base_oos if not o.get("l1_regime_aligned")]),
    }

    # Direct apples-to-apples comparison: no-push vs pure daily-ZD/ZG offensive pyramiding (2x / 3x)
    pyramiding_comparison: dict[str, Any] = {}
    for cmp_key, max_u in (("no_push_1x", 1.0), ("push_2x_pure_zd", 2.0), ("push_3x_pure_zd", 3.0)):
        cmp_params = {
            **base_l4_params,
            "l4.be_lock_trigger_r": 99.0,
            "l4.pyramid_max_units": max_u,
            # Disable legacy cushion-stop add on the 1x baseline so no_push_1x is genuinely 1.0x
            "l4.pyramid_trigger_r": 99.0 if max_u <= 1.0 else float(base_l4_params.get("l4.pyramid_trigger_r", 1.5)),
        }
        cmp_eval = evaluate_walkforward_params(signals, cmp_params, cost_bps=cost_bps)
        pyramiding_comparison[cmp_key] = {
            "pyramid_max_units": max_u,
            "is_metrics": cmp_eval["is_metrics"],
            "oos_metrics": cmp_eval["oos_metrics"],
        }

    report: dict[str, Any] = {
        "run_id": run_id,
        "started_at_utc": started_at,
        "completed_at_utc": completed_at,
        "runtime_seconds": runtime_seconds,
        "desk_db_path": resolved_desk_db,
        "symbols_count": symbols_count,
        "asset_class_counts": asset_class_counts,
        "signals_count": len(signals),
        "split_cutoff_date": baseline_eval["split_cutoff_date"],
        "baseline": {
            "params": baseline_eval["params"],
            "is_metrics": baseline_eval["is_metrics"],
            "oos_metrics": baseline_eval["oos_metrics"],
        },
        "l1_attribution": l1_attribution,
        "pyramiding_comparison": pyramiding_comparison,
        "candidates_tested": len(candidates),
        "candidates": candidates,
        "winners": winners,
        "overfit_or_rejected": overfit_or_rejected,
        "distilled_episodes_count": len(distilled_payloads),
        "episodes_persisted": episodes_persisted,
        "proposals_created": len(created_proposals),
        "created_proposal_ids": [str(p["proposal_id"]) for p in created_proposals],
    }

    store.record_walkforward_run(
        {
            "run_id": run_id,
            "started_at_utc": started_at,
            "completed_at_utc": completed_at,
            "desk_db_path": resolved_desk_db,
            "symbols_count": symbols_count,
            "signals_count": len(signals),
            "is_trades_count": int(baseline_eval["is_metrics"]["trades_taken"]),
            "oos_trades_count": int(baseline_eval["oos_metrics"]["trades_taken"]),
            "split_cutoff_date": str(baseline_eval["split_cutoff_date"]),
            "baseline_is_expectancy_r": float(baseline_eval["is_metrics"]["expectancy_r"]),
            "baseline_oos_expectancy_r": float(baseline_eval["oos_metrics"]["expectancy_r"]),
            "baseline_oos_max_dd_r": float(baseline_eval["oos_metrics"]["max_drawdown_r"]),
            "candidates_tested": len(candidates),
            "winners_count": len(winners),
            "episodes_distilled": episodes_persisted,
            "proposals_created": len(created_proposals),
            "runtime_seconds": runtime_seconds,
            "report": report,
        }
    )

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Real-Data Historical Walk-Forward Evolution Lab")
    parser.add_argument("--desk-db", default=None, help="Path to read-only desk.db")
    parser.add_argument("--evolution-db", default=None, help="Path to evolution.db")
    parser.add_argument("--distill-episodes", action="store_true", help="Persist distilled empirical episodes")
    parser.add_argument("--propose-winners", action="store_true", help="Create verified (human-gated) proposals for winners")
    args = parser.parse_args()

    report = run_walkforward_evolution_lab(
        desk_db_path=args.desk_db,
        evolution_db_path=args.evolution_db,
        distill_episodes=args.distill_episodes,
        propose_winners=args.propose_winners,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


__all__ = [
    "CURATED_L4_GRID",
    "DEFAULT_L4_PARAMS",
    "evaluate_l4_parameter_walkforward",
    "evaluate_walkforward_params",
    "extract_walkforward_signals",
    "get_cached_desk_signals",
    "load_daily_series_from_desk_db",
    "run_walkforward_evolution_lab",
    "simulate_l4_campaign",
]

if __name__ == "__main__":
    raise SystemExit(main())
