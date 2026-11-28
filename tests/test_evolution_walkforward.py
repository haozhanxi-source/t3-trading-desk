"""Offline unit & integration tests for Phase 2 of the Three-Ring Self-Evolving Investment System.

Covers:
  1. `load_daily_series_from_desk_db`: read-only SQLite loading, `min_bars` filtering,
     source-priority deduplication, and date deduplication.
  2. `extract_walkforward_signals`: strict zero-lookahead proof & L0 `a_share` long-only invariant.
  3. `simulate_l4_campaign`: consistent structural-stop `one_r` + `min_rr_floor` filtering,
     conservative intrabar stop-before-BE ordering, profitable-only pyramiding + cushion cap +
     daily-structure handover without `low7` choking, and `shaken_out_then_ran` detection.
  4. `evaluate_l4_parameter_walkforward` & `run_walkforward_evolution_lab`:
     chronological IS(60%)/OOS(40%) split, `overfit_flag`, `is_direction_consistency` &
     `oos_bootstrap_confidence` gates, `distill_episodes=True`, `propose_winners=True`
     idempotency (0 duplicates on second run).
  5. `evolution_proposals.verify_proposal` cold-start fallback to `historical_walkforward_oos`.
  6. `evolution_engine.auto_log_compass_run_opportunities` & `sync_historical_compass_runs`.
  7. `portfolio_manager.compute_position_excursion_metrics` & `backfill_closed_position_excursions`.
"""
from __future__ import annotations

import copy
import json
import math
import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
for _p in (ROOT_DIR, SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts import data_store
from scripts import evolution_engine as evo_engine
from scripts import evolution_proposals as evo_proposals
from scripts import evolution_store as evo_store
from scripts import evolution_walkforward as evo_wf
from scripts import portfolio_manager as pm

# ---------------------------------------------------------------------------
# Synthetic Data Helpers (100% offline, deterministic)
# ---------------------------------------------------------------------------


def _make_swing_bars(
    *,
    n_bars: int = 320,
    start_date: str = "2024-01-02",
    base_price: float = 100.0,
    trend_per_bar: float = 0.08,
    amplitude: float = 14.0,
    cycle_len: int = 36,
    phase: float = 0.0,
) -> list[dict[str, Any]]:
    """Generate deterministic daily OHLCV bars with clear Chanlun swings & zhongshu."""
    start_dt = date.fromisoformat(start_date)
    bars: list[dict[str, Any]] = []
    prev_close = base_price
    cur_dt = start_dt
    for i in range(n_bars):
        # Advance weekday-only dates
        while cur_dt.weekday() >= 5:
            cur_dt += timedelta(days=1)

        # Primary + secondary harmonic wave creates clean strokes and overlapping zhongshu
        w1 = math.sin(2.0 * math.pi * (i + phase) / float(cycle_len))
        w2 = 0.45 * math.sin(2.0 * math.pi * (i + phase) / float(max(10, cycle_len // 2)))
        target_close = max(5.0, base_price + trend_per_bar * i + amplitude * (w1 + w2))
        open_px = prev_close if i > 0 else target_close * 0.995
        spread = max(0.6, abs(target_close - open_px) * 0.55 + target_close * 0.012)
        high_px = max(open_px, target_close) + spread
        low_px = max(1.0, min(open_px, target_close) - spread)

        bars.append(
            {
                "date": cur_dt.isoformat(),
                "open": round(open_px, 4),
                "high": round(high_px, 4),
                "low": round(low_px, 4),
                "close": round(target_close, 4),
                "volume": float(1_000_000 + (i % 17) * 25_000),
            }
        )
        prev_close = target_close
        cur_dt += timedelta(days=1)
    return bars


def _seed_desk_db(
    db_path: Path,
    series_specs: list[dict[str, Any]],
    compass_runs: list[dict[str, Any]] | None = None,
) -> Path:
    """Create a synthetic desk.db using DeskDataStore schema and insert OHLCV & compass rows."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Initialize exact production schema
    data_store.DeskDataStore(db_path=str(db_path))

    conn = sqlite3.connect(str(db_path))
    try:
        for spec in series_specs:
            series_id = str(spec["series_id"])
            asset_class = str(spec["asset_class"])
            symbol = str(spec["symbol"])
            interval = str(spec.get("interval", "1d"))
            data_source = str(spec.get("data_source", "yfinance"))
            adjust_kind = str(spec.get("adjust_kind", "raw"))
            bars: list[dict[str, Any]] = spec["bars"]
            last_synced = str(spec.get("last_synced_at_utc", "2026-11-20T00:00:00Z"))
            earliest = bars[0]["date"] if bars else None
            latest = bars[-1]["date"] if bars else None

            conn.execute(
                """
                INSERT OR REPLACE INTO ohlcv_series (
                    series_id, asset_class, symbol, interval, data_source, adjust_kind,
                    bar_count, earliest_bar_key, latest_bar_key, latest_closed_bar_key,
                    covered_days, last_synced_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    series_id,
                    asset_class,
                    symbol,
                    interval,
                    data_source,
                    adjust_kind,
                    len(bars),
                    earliest,
                    latest,
                    latest,
                    len(bars),
                    last_synced,
                ),
            )

            for b in bars:
                b_date = str(b["date"])
                ts_iso = f"{b_date}T00:00:00Z"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO ohlcv_bars (
                        series_id, bar_key, bar_ts_iso, open, high, low, close, volume,
                        raw_high, raw_low, envelope_repaired, is_flat, fetched_at_utc, is_closed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 1)
                    """,
                    (
                        series_id,
                        b_date,
                        ts_iso,
                        float(b["open"]),
                        float(b["high"]),
                        float(b["low"]),
                        float(b["close"]),
                        float(b.get("volume", 1000.0)),
                        float(b["high"]),
                        float(b["low"]),
                        last_synced,
                    ),
                )

        if compass_runs:
            for cr in compass_runs:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO macro_compass_runs (
                        run_id, task_id, created_at_utc, finished_at_utc, status,
                        engine, effort, focus_prompt, regime_title, directions_count, result_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(cr["run_id"]),
                        str(cr.get("task_id", "")),
                        str(cr.get("created_at_utc", "2026-10-01T00:00:00Z")),
                        str(cr.get("finished_at_utc", "2026-10-01T00:05:00Z")),
                        str(cr.get("status", "completed")),
                        str(cr.get("engine", "claude")),
                        str(cr.get("effort", "medium")),
                        str(cr.get("focus_prompt", "")),
                        str(cr.get("regime_title", "Test Regime")),
                        int(cr.get("directions_count", 1)),
                        json.dumps(cr["result"], ensure_ascii=False),
                    ),
                )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _make_synthetic_signal(
    *,
    signal_id: str,
    symbol: str = "SYNTH",
    asset_class: str = "us_equity",
    direction: str = "long",
    entry_date: str = "2025-01-02",
    entry_price: float = 100.0,
    atr14_daily: float = 2.0,
    structural_stop_daily: float = 98.0,
    planned_target_dist: float = 6.0,
    future_bars: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "signal_id": signal_id,
        "symbol": symbol,
        "asset_class": asset_class,
        "direction": direction,
        "signal_type": "confirmed_buy" if direction == "long" else "confirmed_sell",
        "signal_date": entry_date,
        "entry_date": entry_date,
        "entry_price": entry_price,
        "atr14_daily": atr14_daily,
        "structural_stop_daily": structural_stop_daily,
        "base_tactical_dist": abs(entry_price - structural_stop_daily),
        "planned_target_dist": planned_target_dist,
        "planned_rr": round(planned_target_dist / max(1e-6, abs(entry_price - structural_stop_daily)), 4),
        "macro_structure": "uptrend" if direction == "long" else "downtrend",
        "price_vs_zhongshu": "above_zg" if direction == "long" else "below_zd",
        "future_bars": future_bars,
    }


def _make_bar(
    bar_date: str,
    o: float,
    h: float,
    lo: float,
    c: float,
    *,
    trail_tactical_low: float | None = None,
    trail_tactical_high: float | None = None,
    trail_daily_low: float | None = None,
    trail_daily_high: float | None = None,
) -> dict[str, Any]:
    return {
        "date": bar_date,
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "trail_tactical_low": trail_tactical_low if trail_tactical_low is not None else lo,
        "trail_tactical_high": trail_tactical_high if trail_tactical_high is not None else h,
        "trail_daily_low": trail_daily_low if trail_daily_low is not None else lo,
        "trail_daily_high": trail_daily_high if trail_daily_high is not None else h,
    }


@pytest.fixture(autouse=True)
def _clear_wf_caches() -> None:
    evo_wf._SIGNALS_CACHE.clear()
    evo_store._STORE_CACHE.clear()


# ---------------------------------------------------------------------------
# 1. load_daily_series_from_desk_db
# ---------------------------------------------------------------------------


def test_load_daily_series_from_desk_db_readonly_min_bars_and_dedup(tmp_path: Path) -> None:
    desk_db = tmp_path / "desk.db"

    bars_long = _make_swing_bars(n_bars=80, start_date="2025-01-02", base_price=100.0)
    # Include an intentional duplicate date entry; INSERT OR REPLACE on (series_id, bar_key) deduplicates by date
    bars_with_dup = [*bars_long, dict(bars_long[-1], close=bars_long[-1]["close"] + 1.0)]
    bars_short = _make_swing_bars(n_bars=40, start_date="2025-01-02", base_price=50.0)

    _seed_desk_db(
        desk_db,
        [
            # Lower-priority fallback source for CU0 (more bars, lower priority)
            {
                "series_id": "cn_future:CU0:1d:akshare_sina_daily_fb:raw",
                "asset_class": "cn_future",
                "symbol": "CU0",
                "interval": "1d",
                "data_source": "akshare_sina_daily_fb",
                "bars": _make_swing_bars(n_bars=90, start_date="2025-01-02", base_price=70000.0),
            },
            # Higher-priority primary source for CU0 -> must win deduplication
            {
                "series_id": "cn_future:CU0:1d:akshare_sina_main:raw",
                "asset_class": "cn_future",
                "symbol": "CU0",
                "interval": "1d",
                "data_source": "akshare_sina_main",
                "bars": bars_with_dup,
            },
            # Below min_bars -> must be filtered out
            {
                "series_id": "us_equity:SHORTY:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "SHORTY",
                "interval": "1d",
                "data_source": "yfinance",
                "bars": bars_short,
            },
            # Intraday 30m series -> must be ignored (only interval='1d')
            {
                "series_id": "us_equity:NVDA:30m:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "NVDA",
                "interval": "30m",
                "data_source": "yfinance",
                "bars": bars_long,
            },
        ],
    )

    # Make DB file read-only on disk to prove load_daily_series_from_desk_db opens strictly ?mode=ro
    os.chmod(desk_db, 0o444)
    try:
        loaded = evo_wf.load_daily_series_from_desk_db(desk_db_path=str(desk_db), min_bars=60)
    finally:
        os.chmod(desk_db, 0o644)

    assert set(loaded.keys()) == {"CU0"}
    cu = loaded["CU0"]
    assert cu["asset_class"] == "cn_future"
    assert cu["data_source"] == "akshare_sina_main"
    # Date deduplication preserved
    dates = [b["date"] for b in cu["bars"]]
    assert len(dates) == len(set(dates)) == 80
    assert dates == sorted(dates)

    # Non-existent DB returns empty dict cleanly
    assert evo_wf.load_daily_series_from_desk_db(desk_db_path=str(tmp_path / "missing.db")) == {}


# ---------------------------------------------------------------------------
# 2. extract_walkforward_signals: Strict Zero-Lookahead Proof
# ---------------------------------------------------------------------------


def test_extract_walkforward_signals_strict_zero_lookahead() -> None:
    bars_orig = _make_swing_bars(
        n_bars=320,
        start_date="2023-06-01",
        base_price=100.0,
        trend_per_bar=0.06,
        amplitude=16.0,
        cycle_len=34,
    )
    series_orig = {
        "SYNTH_US": {
            "symbol": "SYNTH_US",
            "asset_class": "us_equity",
            "data_source": "synthetic",
            "bars": bars_orig,
        }
    }
    sigs_orig = evo_wf.extract_walkforward_signals(
        series_orig,
        step_bars=10,
        warmup_bars=120,
        max_hold_bars=60,
        lookback_window=180,
        cooldown_bars=10,
        max_workers=1,
    )
    assert len(sigs_orig) >= 2, "Synthetic 320-bar Chanlun series should emit >=2 signals"

    date_to_idx = {b["date"]: idx for idx, b in enumerate(bars_orig)}
    first_sig = sigs_orig[0]
    first_sig_idx = date_to_idx[first_sig["signal_date"]]
    mutate_start_idx = first_sig_idx + 15
    assert mutate_start_idx < len(bars_orig) - 5
    mutate_date = bars_orig[mutate_start_idx]["date"]

    # Mutate all bars strictly after t + 15 (double all OHLC prices)
    bars_mut = copy.deepcopy(bars_orig)
    for k in range(mutate_start_idx, len(bars_mut)):
        for field in ("open", "high", "low", "close"):
            bars_mut[k][field] = round(bars_mut[k][field] * 2.0, 4)

    series_mut = {
        "SYNTH_US": {
            "symbol": "SYNTH_US",
            "asset_class": "us_equity",
            "data_source": "synthetic",
            "bars": bars_mut,
        }
    }
    sigs_mut = evo_wf.extract_walkforward_signals(
        series_mut,
        step_bars=10,
        warmup_bars=120,
        max_hold_bars=60,
        lookback_window=180,
        cooldown_bars=10,
        max_workers=1,
    )

    pre_orig = [s for s in sigs_orig if s["entry_date"] < mutate_date]
    pre_mut = [s for s in sigs_mut if s["entry_date"] < mutate_date]
    assert len(pre_orig) >= 1
    assert len(pre_orig) == len(pre_mut)

    for s0, s1 in zip(pre_orig, pre_mut):
        assert s0["signal_date"] == s1["signal_date"]
        assert s0["entry_date"] == s1["entry_date"]
        assert s0["entry_price"] == s1["entry_price"]
        assert s0["structural_stop_daily"] == s1["structural_stop_daily"]
        assert s0["planned_target_dist"] == s1["planned_target_dist"]


# ---------------------------------------------------------------------------
# 3. L0 Invariant: a_share NEVER Generates Short Signals
# ---------------------------------------------------------------------------


def test_walkforward_l0_a_share_never_generates_short_signals() -> None:
    downtrend_bars = _make_swing_bars(
        n_bars=320,
        start_date="2023-06-01",
        base_price=220.0,
        trend_per_bar=-0.42,
        amplitude=15.0,
        cycle_len=32,
        phase=8.0,
    )
    series_map = {
        "600519.SS": {
            "symbol": "600519.SS",
            "asset_class": "a_share",
            "data_source": "synthetic",
            "bars": downtrend_bars,
        },
        "SPY": {
            "symbol": "SPY",
            "asset_class": "us_stock_or_etf",
            "data_source": "synthetic",
            "bars": downtrend_bars,
        },
        "BEAR_COMMODITY": {
            "symbol": "BEAR_COMMODITY",
            "asset_class": "commodity_intl",
            "data_source": "synthetic",
            "bars": downtrend_bars,
        },
    }
    signals = evo_wf.extract_walkforward_signals(
        series_map,
        step_bars=10,
        warmup_bars=120,
        max_hold_bars=60,
        lookback_window=180,
        cooldown_bars=10,
        max_workers=1,
    )

    a_share_sigs = [s for s in signals if s["symbol"] == "600519.SS"]
    us_etf_sigs = [s for s in signals if s["symbol"] == "SPY"]
    comm_short_sigs = [s for s in signals if s["symbol"] == "BEAR_COMMODITY" and s["direction"] == "short"]

    # Confirm the downtrend actually produces short signals on symmetric two-way assets (commodities/FX/crypto)
    assert len(comm_short_sigs) >= 1, "Downtrend series should emit at least one short signal for commodity_intl"
    # L0 constitutional invariant: a_share is STRICTLY long-only; pure L2 also blocks blind US equity/ETF shorts
    assert all(s["direction"] != "short" for s in a_share_sigs)
    assert all(s["direction"] != "short" for s in us_etf_sigs)
    # Every signal carries causal L1 regime alignment boolean
    assert all(isinstance(s.get("l1_regime_aligned"), bool) for s in signals)


# ---------------------------------------------------------------------------
# 4. simulate_l4_campaign Unit Proofs
# ---------------------------------------------------------------------------


def test_simulate_l4_campaign_min_rr_floor_rejects_chased_signal() -> None:
    # entry=100, structural_stop=96 -> one_r=4.0; planned_target_dist=8.0 -> RR=2.0 < 2.5 floor
    chased_sig = _make_synthetic_signal(
        signal_id="chased:1",
        direction="long",
        entry_price=100.0,
        atr14_daily=2.0,
        structural_stop_daily=96.0,
        planned_target_dist=8.0,
        future_bars=[_make_bar("2025-01-03", 100.0, 102.0, 99.0, 101.0)],
    )
    res_reject = evo_wf.simulate_l4_campaign(chased_sig, evo_wf.DEFAULT_L4_PARAMS)
    assert res_reject["taken"] is False
    assert res_reject["exit_reason"] == "filtered_min_rr"

    # Lowering min_rr_floor to 1.8 accepts the same signal
    res_accept = evo_wf.simulate_l4_campaign(
        chased_sig,
        {**evo_wf.DEFAULT_L4_PARAMS, "l4.min_rr_floor": 1.8},
    )
    assert res_accept["taken"] is True


def test_simulate_l4_campaign_conservative_intrabar_stop_before_be_lock() -> None:
    # Long: entry=100, stop=98 (1R=2.0). Bar 0 hits BOTH low=97.5 (<=98 stop) AND high=104 (+2R >= 1R BE trigger).
    # Conservative ordering MUST trigger stop first; trade cannot magically lock BE.
    long_sig = _make_synthetic_signal(
        signal_id="intrabar:long",
        direction="long",
        entry_price=100.0,
        atr14_daily=2.0,
        structural_stop_daily=98.0,
        planned_target_dist=8.0,
        future_bars=[
            _make_bar("2025-01-03", 100.0, 104.5, 97.5, 103.0),
            _make_bar("2025-01-06", 103.0, 108.0, 102.0, 107.0),
        ],
    )
    res_long = evo_wf.simulate_l4_campaign(long_sig, evo_wf.DEFAULT_L4_PARAMS, cost_bps=0.0)
    assert res_long["taken"] is True
    assert res_long["exit_reason"] == "tactical_stop"
    assert res_long["was_be_locked"] is False
    assert res_long["realized_r"] == pytest.approx(-1.0, abs=1e-4)

    # Short: entry=100, stop=102 (1R=2.0). Bar 0 hits BOTH high=102.5 (>=102 stop) AND low=95 (+2.5R).
    short_sig = _make_synthetic_signal(
        signal_id="intrabar:short",
        direction="short",
        entry_price=100.0,
        atr14_daily=2.0,
        structural_stop_daily=102.0,
        planned_target_dist=8.0,
        future_bars=[
            _make_bar("2025-01-03", 100.0, 102.5, 95.0, 96.0),
            _make_bar("2025-01-06", 96.0, 97.0, 90.0, 91.0),
        ],
    )
    res_short = evo_wf.simulate_l4_campaign(short_sig, evo_wf.DEFAULT_L4_PARAMS, cost_bps=0.0)
    assert res_short["taken"] is True
    assert res_short["exit_reason"] == "tactical_stop"
    assert res_short["was_be_locked"] is False
    assert res_short["realized_r"] == pytest.approx(-1.0, abs=1e-4)


def test_simulate_l4_campaign_pyramiding_handover_no_low7_choke_and_shaken_out() -> None:
    # 1) Full lifecycle: BE lock -> survives bar below trail_tactical_low (no low7 choking) ->
    #    profitable pyramiding with cushion cap -> daily structure handover -> trailing exit
    # entry=100, stop=98 => 1R=2.0
    # be_lock=1.0R (102), pyramid=1.5R (103 close), handover=2.0R (104 high)
    trend_bars = [
        # Bar 0: high=102.2 (+1.1R) locks BE at 100.0
        _make_bar("2025-01-03", 100.0, 102.2, 99.2, 101.8, trail_tactical_low=101.0, trail_daily_low=97.0),
        # Bar 1: dips to 100.3 (below trail_tactical_low=101.0, but above BE=100.0) -> MUST survive!
        _make_bar("2025-01-06", 101.8, 102.0, 100.3, 101.5, trail_tactical_low=101.0, trail_daily_low=97.5),
        # Bar 2: closes at 103.4 (+1.7R >= 1.5R) -> triggers profitable pyramiding (zero principal risk)
        _make_bar("2025-01-07", 101.5, 103.6, 101.4, 103.4, trail_tactical_low=101.0, trail_daily_low=98.0),
        # Bar 3: high=104.8 (+2.4R >= 2.0R) -> hands over to daily_structure, Zhongshu ZD ratchets to 102.5
        {**_make_bar("2025-01-08", 103.4, 104.8, 103.0, 104.5, trail_tactical_low=102.0, trail_daily_low=102.5), "chanlun_zd": 102.5},
        # Bar 4: continues higher, new Zhongshu ZD ratchets to 105.0
        {**_make_bar("2025-01-09", 104.5, 108.0, 104.2, 107.5, trail_tactical_low=104.0, trail_daily_low=105.0), "chanlun_zd": 105.0},
        # Bar 5: breaks Zhongshu ZD=105.0 -> exits at daily_structure_stop
        {**_make_bar("2025-01-10", 107.0, 107.2, 104.5, 104.8, trail_tactical_low=104.5, trail_daily_low=105.0), "chanlun_zd": 105.0},
    ]
    trend_sig = _make_synthetic_signal(
        signal_id="trend:long",
        direction="long",
        entry_price=100.0,
        atr14_daily=2.0,
        structural_stop_daily=98.0,
        planned_target_dist=8.0,
        future_bars=trend_bars,
    )
    res_trend = evo_wf.simulate_l4_campaign(trend_sig, evo_wf.DEFAULT_L4_PARAMS, cost_bps=0.0)
    assert res_trend["taken"] is True
    assert res_trend["was_be_locked"] is True
    assert res_trend["was_pyramided"] is True
    assert res_trend["handed_over_to_daily"] is True
    assert res_trend["exit_reason"] == "daily_structure_stop"
    # Base leg: (105 - 100)/2 = +2.5R, plus pyramid leg: >0 => total > 2.5R
    assert res_trend["realized_r"] > 2.5
    assert res_trend["shaken_out_then_ran"] is False

    # 2) shaken_out_then_ran detection: stopped out at -1R on bar 0, then market runs +3.5R
    shaken_bars = [
        _make_bar("2025-01-03", 100.0, 100.4, 97.8, 98.2),
        _make_bar("2025-01-06", 98.5, 107.5, 98.4, 107.0),
    ]
    shaken_sig = _make_synthetic_signal(
        signal_id="shaken:long",
        direction="long",
        entry_price=100.0,
        atr14_daily=2.0,
        structural_stop_daily=98.0,
        planned_target_dist=8.0,
        future_bars=shaken_bars,
    )
    res_shaken = evo_wf.simulate_l4_campaign(shaken_sig, evo_wf.DEFAULT_L4_PARAMS, cost_bps=0.0)
    assert res_shaken["taken"] is True
    assert res_shaken["realized_r"] <= 0.2
    assert res_shaken["post_exit_mfe_r"] >= 2.5
    assert res_shaken["shaken_out_then_ran"] is True


# ---------------------------------------------------------------------------
# 5. evaluate_l4_parameter_walkforward & run_walkforward_evolution_lab
# ---------------------------------------------------------------------------


def _build_controlled_wf_signals(
    *,
    is_count: int = 30,
    oos_count: int = 20,
    mode: str = "winner",
) -> list[dict[str, Any]]:
    """Build deterministic signals for IS(60%)/OOS(40%) parameter-gate tests.

    Modes:
      - "winner": raising `l4.be_lock_trigger_r` from 1.0 to 1.4 avoids premature BE stop-outs
        on both IS and OOS (passes all 6 gates, including IS direction consistency & OOS bootstrap >= 0.65).
      - "overfit": raising `l4.be_lock_trigger_r` from 1.0 to 1.4 helps on IS (delta > +0.03R)
        but hurts on OOS (delta < -0.02R) -> triggers `overfit_flag == True`.
    """
    signals: list[dict[str, Any]] = []
    start_dt = date(2024, 1, 2)
    total = is_count + oos_count

    for i in range(total):
        is_oos = i >= is_count
        entry_dt = (start_dt + timedelta(days=i * 6)).isoformat()
        d1 = (start_dt + timedelta(days=i * 6 + 1)).isoformat()
        d2 = (start_dt + timedelta(days=i * 6 + 2)).isoformat()
        d3 = (start_dt + timedelta(days=i * 6 + 3)).isoformat()
        d4 = (start_dt + timedelta(days=i * 6 + 4)).isoformat()
        d5 = (start_dt + timedelta(days=i * 6 + 5)).isoformat()

        # Entry=100, stop=98 => 1R=2.0.
        # Under baseline be_lock=1.0R (102.0): Bar 0 reaches high=102.3 (+1.15R), locking BE at 100.0.
        # Under candidate be_lock=1.4R (102.8): Bar 0 does NOT lock BE.
        if mode == "winner" or not is_oos:
            # Bar 1 dips to 99.6 (stops out BE=100.0 at 0R, survives stop=98.0!),
            # then Bar 2 rallies to 107.0 (+3.5R). So be_lock=1.4 beats 1.0 decisively.
            fb = [
                _make_bar(d1, 100.0, 102.3, 99.5, 101.2, trail_daily_low=97.0),
                _make_bar(d2, 101.0, 101.2, 99.6, 101.0, trail_daily_low=97.5),
                _make_bar(d3, 101.2, 107.2, 101.0, 107.0, trail_daily_low=99.0),
                _make_bar(d4, 107.0, 107.5, 106.5, 107.0, trail_daily_low=99.5),
                _make_bar(d5, 107.0, 107.4, 106.6, 107.0, trail_daily_low=100.0),
            ]
        else:
            # Overfit OOS: Bar 1 crashes through 98.0 -> baseline exits at BE (0R),
            # while candidate 1.4R takes full -1.0R loss!
            fb = [
                _make_bar(d1, 100.0, 102.3, 99.5, 101.2, trail_daily_low=97.0),
                _make_bar(d2, 101.0, 101.1, 97.5, 97.6, trail_daily_low=97.0),
                _make_bar(d3, 97.6, 98.0, 96.0, 96.5, trail_daily_low=96.0),
                _make_bar(d4, 96.5, 97.0, 95.5, 96.0, trail_daily_low=95.5),
                _make_bar(d5, 96.0, 96.5, 95.0, 95.8, trail_daily_low=95.0),
            ]

        signals.append(
            _make_synthetic_signal(
                signal_id=f"SYN{i % 4}:long:{entry_dt}",
                symbol=f"SYN{i % 4}",
                asset_class="us_equity",
                direction="long",
                entry_date=entry_dt,
                entry_price=100.0,
                atr14_daily=2.0,
                structural_stop_daily=98.0,
                planned_target_dist=8.0,
                future_bars=fb,
            )
        )

    return signals


def test_evaluate_l4_parameter_walkforward_split_overfit_and_gates() -> None:
    # 1) Winner case: passes all 6 gates
    win_sigs = _build_controlled_wf_signals(is_count=30, oos_count=20, mode="winner")
    win_res = evo_wf.evaluate_l4_parameter_walkforward(
        "l4.be_lock_trigger_r",
        1.4,
        signals=win_sigs,
        cost_bps=0.0,
    )
    assert win_res["is_metrics"]["trades_taken"] == 30
    assert win_res["oos_metrics"]["trades_taken"] == 20
    assert win_res["split_cutoff_date"] == win_sigs[30]["entry_date"]
    assert win_res["overfit_flag"] is False
    assert win_res["is_delta_expectancy_r"] > 0.0
    assert win_res["oos_delta_expectancy_r"] > 0.0
    assert win_res["oos_bootstrap_win_prob"] >= 0.65
    assert win_res["gate_passed"] is True

    gate_map = {g["name"]: g["passed"] for g in win_res["gate_checks"]}
    assert gate_map["oos_sample_floor"] is True
    assert gate_map["oos_expectancy_non_regression"] is True
    assert gate_map["oos_survival_max_dd_guard"] is True
    assert gate_map["no_is_to_oos_overfit"] is True
    assert gate_map["is_direction_consistency"] is True
    assert gate_map["oos_bootstrap_confidence"] is True

    # 2) Overfit case: IS improves (+), OOS degrades (-) -> overfit_flag=True, gates fail
    ovf_sigs = _build_controlled_wf_signals(is_count=30, oos_count=20, mode="overfit")
    ovf_res = evo_wf.evaluate_l4_parameter_walkforward(
        "l4.be_lock_trigger_r",
        1.4,
        signals=ovf_sigs,
        cost_bps=0.0,
    )
    assert ovf_res["is_delta_expectancy_r"] > 0.03
    assert ovf_res["oos_delta_expectancy_r"] < -0.02
    assert ovf_res["overfit_flag"] is True
    assert ovf_res["gate_passed"] is False

    ovf_gates = {g["name"]: g["passed"] for g in ovf_res["gate_checks"]}
    assert ovf_gates["no_is_to_oos_overfit"] is False
    assert ovf_gates["oos_expectancy_non_regression"] is False
    assert ovf_gates["oos_bootstrap_confidence"] is False


def test_run_walkforward_evolution_lab_distill_and_idempotent_proposals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evo_db = tmp_path / "evo_wf.db"
    desk_db = tmp_path / "desk_wf.db"
    # Seed minimal desk.db so desk_db_path exists on disk
    _seed_desk_db(
        desk_db,
        [
            {
                "series_id": "us_equity:SYN0:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "SYN0",
                "bars": _make_swing_bars(n_bars=260),
            }
        ],
    )

    # Combine winner signals (triggers be_lock_trigger_r=1.4 winner + shaken_out episodes)
    # with a couple of clean big-winner & trap signals so all 3 episode types can distill
    controlled_sigs = _build_controlled_wf_signals(is_count=30, oos_count=20, mode="winner")
    # Add one trap loss & one clean big winner under default params
    controlled_sigs.append(
        _make_synthetic_signal(
            signal_id="TRAP:long:2024-06-01",
            symbol="TRAP",
            entry_date="2024-06-01",
            entry_price=100.0,
            atr14_daily=2.0,
            structural_stop_daily=98.0,
            planned_target_dist=8.0,
            future_bars=[
                _make_bar("2024-06-02", 100.0, 100.2, 97.5, 97.8),
                _make_bar("2024-06-03", 97.8, 98.0, 96.0, 96.2),
            ],
        )
    )
    controlled_sigs.append(
        _make_synthetic_signal(
            signal_id="BIGWIN:long:2024-06-05",
            symbol="BIGWIN",
            entry_date="2024-06-05",
            entry_price=100.0,
            atr14_daily=2.0,
            structural_stop_daily=98.0,
            planned_target_dist=8.0,
            future_bars=[
                _make_bar("2024-06-06", 100.0, 103.0, 99.8, 102.8, trail_daily_low=98.5),
                _make_bar("2024-06-07", 102.8, 106.0, 102.5, 105.8, trail_daily_low=101.0),
                _make_bar("2024-06-08", 105.8, 108.5, 105.2, 108.0, trail_daily_low=103.0),
            ],
        )
    )

    monkeypatch.setattr(
        evo_wf,
        "get_cached_desk_signals",
        lambda desk_db_path=None, **kwargs: (4, {"us_equity": 4}, controlled_sigs),
    )

    # First run: distill_episodes=True & propose_winners=True
    r1 = evo_wf.run_walkforward_evolution_lab(
        desk_db_path=str(desk_db),
        evolution_db_path=str(evo_db),
        distill_episodes=True,
        propose_winners=True,
        cost_bps=0.0,
    )
    assert r1["signals_count"] == len(controlled_sigs)
    assert r1["candidates_tested"] == sum(len(v) for v in evo_wf.CURATED_L4_GRID.values())
    assert len(r1["winners"]) >= 1
    assert r1["episodes_persisted"] >= 1
    assert r1["proposals_created"] >= 1
    assert len(r1["created_proposal_ids"]) == r1["proposals_created"]

    store = evo_store.get_evolution_store(str(evo_db))
    eps = store.list_episodes(layer="L4", active_only=True, limit=100)
    assert any(ep["episode_id"].startswith("ep-wf-") for ep in eps)

    # Verify proposals stopped at human-gated verified/gate_rejected (NEVER auto-approved/applied)
    props_after_r1 = store.list_proposals(limit=100)
    assert len(props_after_r1) == r1["proposals_created"]
    for p in props_after_r1:
        assert p["status"] == "verified"
        assert p["verification_report"]["verification_source"] == "historical_walkforward_oos"

    # Second run: strictly idempotent -> 0 duplicate proposals created
    r2 = evo_wf.run_walkforward_evolution_lab(
        desk_db_path=str(desk_db),
        evolution_db_path=str(evo_db),
        distill_episodes=True,
        propose_winners=True,
        cost_bps=0.0,
    )
    assert r2["proposals_created"] == 0
    assert r2["created_proposal_ids"] == []
    assert len(store.list_proposals(limit=100)) == len(props_after_r1)

    # Both walkforward runs are recorded in evolution_store
    latest = store.get_latest_walkforward_run()
    assert latest is not None
    assert latest["run_id"] in {r1["run_id"], r2["run_id"]}
    runs = store.list_walkforward_runs(limit=10)
    assert {r["run_id"] for r in runs} == {r1["run_id"], r2["run_id"]}


# ---------------------------------------------------------------------------
# 6. evolution_proposals.verify_proposal Cold-Start Walk-Forward Fallback
# ---------------------------------------------------------------------------


def test_verify_proposal_cold_start_falls_back_to_historical_walkforward_oos(
    tmp_path: Path,
) -> None:
    evo_db = tmp_path / "evo_cold.db"
    portfolio_dir = tmp_path / "portfolio_cold"
    desk_db = tmp_path / "desk_cold.db"
    portfolio_dir.mkdir(parents=True, exist_ok=True)
    pm.init_portfolio(portfolio_dir=str(portfolio_dir), equity=100_000.0, base_currency="USD")

    # Seed synthetic desk.db with 2 symbols of 300 daily swing bars so Chanlun emits signals
    _seed_desk_db(
        desk_db,
        [
            {
                "series_id": "us_equity:SWING1:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "SWING1",
                "bars": _make_swing_bars(n_bars=300, base_price=100.0, trend_per_bar=0.07, amplitude=15.0, cycle_len=34),
            },
            {
                "series_id": "us_equity:SWING2:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "SWING2",
                "bars": _make_swing_bars(n_bars=300, base_price=150.0, trend_per_bar=-0.12, amplitude=18.0, cycle_len=30),
            },
        ],
    )

    prop = evo_proposals.create_proposal(
        target_layer="L4",
        category="l4_geometry",
        title="冷启动样本外验证测试",
        rationale="实盘已平仓样本不足时自动回退至历史 Walk-Forward OOS 验证。",
        parameter_key="l4.be_lock_trigger_r",
        proposed_value=1.2,
        db_path=str(evo_db),
    )

    verified = evo_proposals.verify_proposal(
        prop["proposal_id"],
        portfolio_dir=str(portfolio_dir),
        db_path=str(evo_db),
        desk_db_path=str(desk_db),
        min_sample_floor=10,
    )
    report = verified["verification_report"]
    assert report["verification_source"] == "historical_walkforward_oos"
    assert report["method"] == "historical_walkforward_oos"
    assert report["symbols_count"] == 2
    assert report["desk_db_path"] == str(desk_db)
    assert isinstance(report["gate_checks"], list) and len(report["gate_checks"]) == 6


# ---------------------------------------------------------------------------
# 7. auto_log_compass_run_opportunities & sync_historical_compass_runs
# ---------------------------------------------------------------------------


def test_compass_auto_log_and_sync_historical_runs_idempotent(tmp_path: Path) -> None:
    portfolio_dir = tmp_path / "portfolio_compass"
    desk_db = tmp_path / "desk_compass.db"
    portfolio_dir.mkdir(parents=True, exist_ok=True)
    pm.init_portfolio(portfolio_dir=str(portfolio_dir), equity=100_000.0, base_currency="USD")

    # Seed desk.db with daily bars for SMH and XLE + one completed & one failed compass run
    smh_bars = _make_swing_bars(n_bars=40, start_date="2026-08-01", base_price=240.0, trend_per_bar=0.5, amplitude=5.0)
    xle_bars = _make_swing_bars(n_bars=40, start_date="2026-08-01", base_price=92.0, trend_per_bar=-0.2, amplitude=2.0)

    compass_payload = {
        "generated_at_utc": "2026-09-15T08:00:00Z",
        "macro_snapshot_summary": {
            "fetched_at_utc": "2026-09-15T08:00:00Z",
            "anchors_items": [
                {
                    "symbol": "SMH",
                    "last": 255.0,
                    "chanlun_hint": {"latest_zd": 238.0, "latest_zg": 262.0},
                },
                {
                    "symbol": "XLE",
                    "last": 88.0,
                    "chanlun_hint": {"latest_zd": 82.0, "latest_zg": 94.0},
                },
            ],
        },
        "directions": [
            {
                "id": "ai_semis_long",
                "title": "AI 算力半导体主升",
                "direction": "long",
                "conviction": "high",
                "horizon": "1Q~2Q",
                "reference_anchors": ["SMH"],
                "primary_driver": {"dimension": "技术与产业迭代"},
                "secondary_driver": {"dimension": "宏观双核"},
                "unpriced_gap": "远期 CapEx 上修未充分计价",
            },
            {
                "id": "energy_pair_trade",
                "title": "能源板块对冲",
                "direction": "pair",
                "conviction": "medium",
                "reference_anchors": ["XLE"],
                "primary_driver": {"dimension": "商品供需平衡"},
                "secondary_driver": {"dimension": "地缘叙事"},
                "thesis": "油气供给过剩结构配对",
            },
        ],
        "avoid_sectors": [
            {
                "sector": "energy",
                "symbol": "XLE",
                "direction": "long",
                "reason": "页岩油复产压制远期曲线",
            }
        ],
    }

    _seed_desk_db(
        desk_db,
        series_specs=[
            {
                "series_id": "us_equity:SMH:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "SMH",
                "bars": smh_bars,
            },
            {
                "series_id": "us_equity:XLE:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "XLE",
                "bars": xle_bars,
            },
        ],
        compass_runs=[
            {
                "run_id": "mc-completed-001",
                "status": "completed",
                "finished_at_utc": "2026-09-15T08:05:00Z",
                "directions_count": 2,
                "result": compass_payload,
            },
            {
                "run_id": "mc-failed-002",
                "status": "failed",
                "finished_at_utc": "2026-09-16T08:05:00Z",
                "directions_count": 1,
                "result": compass_payload,
            },
        ],
    )

    # First sync: only completed run is scanned; logs 2 directions + 1 abstention = 3 Track C opportunities
    res1 = evo_engine.sync_historical_compass_runs(
        desk_db_path=str(desk_db),
        portfolio_dir=str(portfolio_dir),
    )
    assert res1["runs_scanned"] == 1
    assert res1["logged_count"] == 3
    assert res1["errors"] == []

    opps = pm.load_opportunities(portfolio_dir=str(portfolio_dir))
    assert len(opps) == 3
    kinds = sorted(o["kind"] for o in opps)
    assert kinds == ["l1_abstention", "l1_direction_call", "l1_direction_call"]

    smh_opp = next(o for o in opps if o["symbol"] == "SMH")
    assert smh_opp["direction"] == "long"
    assert smh_opp["anchor_price"] == 255.0
    # Derived from chanlun_hint.latest_zd
    assert smh_opp["planned_stop_price"] == 238.0

    abstain_opp = next(o for o in opps if o["kind"] == "l1_abstention")
    assert abstain_opp["symbol"] == "XLE"
    assert abstain_opp["root_cause_tag"] == "l1_avoid_sector"

    # Second sync: strictly idempotent -> 0 new logs, all 3 skipped
    res2 = evo_engine.sync_historical_compass_runs(
        desk_db_path=str(desk_db),
        portfolio_dir=str(portfolio_dir),
    )
    assert res2["runs_scanned"] == 1
    assert res2["logged_count"] == 0
    assert res2["skipped_count"] == 3
    assert len(pm.load_opportunities(portfolio_dir=str(portfolio_dir))) == 3


# ---------------------------------------------------------------------------
# 8. compute_position_excursion_metrics & backfill_closed_position_excursions
# ---------------------------------------------------------------------------


def test_compute_and_backfill_closed_position_excursions(tmp_path: Path) -> None:
    # 1) Pure unit test for long & short excursion math + date window clamping
    bars_long = [
        {"date": "2026-05-01", "open": 90.0, "high": 200.0, "low": 50.0, "close": 95.0},   # before open -> ignored
        {"date": "2026-05-05", "open": 100.0, "high": 105.0, "low": 97.5, "close": 104.0},
        {"date": "2026-05-06", "open": 104.0, "high": 115.0, "low": 103.0, "close": 112.0},
        {"date": "2026-05-07", "open": 112.0, "high": 113.0, "low": 109.0, "close": 110.0},
        {"date": "2026-05-12", "open": 110.0, "high": 300.0, "low": 10.0, "close": 250.0},  # after close -> ignored
    ]
    long_pos = {
        "direction": "long",
        "opened_at_utc": "2026-05-05T14:00:00Z",
        "closed_at_utc": "2026-05-07T20:00:00Z",
        "initial_entry_price": 100.0,
        "avg_entry_price": 100.0,
        "exit_price": 110.0,
        "initial_stop_30m": 95.0,  # 1R = 5.0
    }
    m_long = pm.compute_position_excursion_metrics(long_pos, bars_long)
    # Boundary days (2026-05-05, 2026-05-07) anchor to execution prices (100.0, 110.0) without
    # polluting with pre-entry/post-exit daily highs/lows; strictly interior day 2026-05-06 contributes 115.0 / 103.0.
    assert m_long["peak_favorable_price"] == 115.0
    assert m_long["worst_adverse_price"] == 100.0
    assert m_long["mfe_r"] == pytest.approx(3.0, abs=1e-4)
    assert m_long["mae_r"] == pytest.approx(0.0, abs=1e-4)
    assert m_long["boundary_daily_only"] is True

    bars_short = [
        {"date": "2026-06-02", "open": 100.0, "high": 102.0, "low": 96.0, "close": 97.0},
        {"date": "2026-06-03", "open": 97.0, "high": 102.0, "low": 88.0, "close": 90.0},
        {"date": "2026-06-04", "open": 90.0, "high": 95.0, "low": 85.0, "close": 90.0},
    ]
    short_pos = {
        "direction": "short",
        "opened_at_utc": "2026-06-02T14:00:00Z",
        "closed_at_utc": "2026-06-04T20:00:00Z",
        "initial_entry_price": 100.0,
        "avg_entry_price": 100.0,
        "exit_price": 90.0,
        "initial_stop_30m": 104.0,  # 1R = 4.0
    }
    m_short = pm.compute_position_excursion_metrics(short_pos, bars_short)
    assert m_short["peak_favorable_price"] == 88.0
    assert m_short["worst_adverse_price"] == 102.0
    assert m_short["mfe_r"] == pytest.approx(3.0, abs=1e-4)
    assert m_short["mae_r"] == pytest.approx(-0.5, abs=1e-4)

    # Same-day round-trip must NEVER fabricate MFE/MAE from full-day high/low
    same_day_pos = {
        "direction": "long",
        "opened_at_utc": "2026-06-05T14:00:00Z",
        "closed_at_utc": "2026-06-05T14:01:00Z",
        "initial_entry_price": 100.0,
        "avg_entry_price": 100.0,
        "exit_price": 100.0,
        "initial_stop_30m": 99.0,
    }
    m_same = pm.compute_position_excursion_metrics(
        same_day_pos,
        [{"date": "2026-06-05", "open": 100.0, "high": 120.0, "low": 80.0, "close": 100.0}],
    )
    assert m_same["peak_favorable_price"] == 100.0
    assert m_same["worst_adverse_price"] == 100.0
    assert m_same["mfe_r"] == pytest.approx(0.0, abs=1e-4)
    assert m_same["mae_r"] == pytest.approx(0.0, abs=1e-4)

    # 2) Integration test: backfill_closed_position_excursions from temp desk.db
    portfolio_dir = tmp_path / "portfolio_exc"
    desk_db = tmp_path / "desk_exc.db"
    portfolio_dir.mkdir(parents=True, exist_ok=True)
    pm.init_portfolio(portfolio_dir=str(portfolio_dir), equity=100_000.0, base_currency="USD")

    today_str = date.today().isoformat()
    _seed_desk_db(
        desk_db,
        [
            {
                "series_id": "us_equity:NVDA:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "NVDA",
                "bars": [
                    {"date": today_str, "open": 100.0, "high": 115.0, "low": 97.5, "close": 110.0, "volume": 1e6}
                ],
            },
            {
                "series_id": "us_equity:TSLA:1d:yfinance:raw",
                "asset_class": "us_equity",
                "symbol": "TSLA",
                "bars": [
                    {"date": today_str, "open": 100.0, "high": 102.0, "low": 88.0, "close": 90.0, "volume": 1e6}
                ],
            },
        ],
    )

    p1 = pm.open_position(
        symbol="NVDA",
        asset_class="us_stock_or_etf",
        sector_theme="us_semis_ai",
        direction="long",
        entry_price=100.0,
        quantity=100,
        tactical_stop_30m=95.0,
        structural_stop_daily=92.0,
        portfolio_dir=str(portfolio_dir),
    )["position"]
    pm.close_position(
        p1["position_id"],
        exit_price=110.0,
        exit_reason="target hit",
        portfolio_dir=str(portfolio_dir),
    )

    p2 = pm.open_position(
        symbol="TSLA",
        asset_class="us_stock_or_etf",
        sector_theme="us_autos",
        direction="short",
        entry_price=100.0,
        quantity=100,
        tactical_stop_30m=104.0,
        structural_stop_daily=108.0,
        portfolio_dir=str(portfolio_dir),
    )["position"]
    pm.close_position(
        p2["position_id"],
        exit_price=90.0,
        exit_reason="target hit",
        portfolio_dir=str(portfolio_dir),
    )

    bf1 = pm.backfill_closed_position_excursions(
        portfolio_dir=str(portfolio_dir),
        desk_db_path=str(desk_db),
    )
    assert bf1["checked"] == 2
    assert bf1["updated"] == 2
    assert bf1["errors"] == []

    closed = {p["symbol"]: p for p in pm.load_positions(status="closed", portfolio_dir=str(portfolio_dir))}
    # Same-day open+close anchors to execution prices (100.0 -> 110.0 / 100.0 -> 90.0) without intraday leakage
    assert closed["NVDA"]["peak_favorable_price"] == 110.0
    assert closed["NVDA"]["worst_adverse_price"] == 100.0
    assert closed["NVDA"]["mfe_r"] == pytest.approx(2.0, abs=1e-4)
    assert closed["NVDA"]["mae_r"] == pytest.approx(0.0, abs=1e-4)

    assert closed["TSLA"]["peak_favorable_price"] == 90.0
    assert closed["TSLA"]["worst_adverse_price"] == 100.0
    assert closed["TSLA"]["mfe_r"] == pytest.approx(2.5, abs=1e-4)
    assert closed["TSLA"]["mae_r"] == pytest.approx(0.0, abs=1e-4)

    # Re-run without overwrite skips both already-populated closed positions
    bf2 = pm.backfill_closed_position_excursions(
        portfolio_dir=str(portfolio_dir),
        desk_db_path=str(desk_db),
        overwrite=False,
    )
    assert bf2["checked"] == 2
    assert bf2["updated"] == 0
    assert bf2["skipped"] == 2


def test_l2_chanlun_short_discipline_no_blind_us_equity_short_and_below_zd_only() -> None:
    """L2 never blindly shorts us_stock/a_share; commodities/FX only short strictly below_zd."""
    from scripts import evolution_walkforward as ew

    sell_tier = {"signal_meta": {"signal_type": "confirmed_sell", "direction": "short"}}
    cl_below = {
        "price_vs_zhongshu": "below_zd (-2.1%)",
        "latest_fractal": {"kind": "top", "confirmed_merged_bars_ago": 2},
        "signals": ["三卖确认"],
    }
    cl_above = {
        "price_vs_zhongshu": "above_zg (+3.4%)",
        "latest_fractal": {"kind": "top", "confirmed_merged_bars_ago": 2},
        "signals": ["一卖顶背驰"],
    }

    assert ew._detect_chanlun_entry_signal(cl_below, sell_tier, "a_share") == (None, "")
    assert ew._detect_chanlun_entry_signal(cl_below, sell_tier, "us_stock") == (None, "")
    assert ew._detect_chanlun_entry_signal(cl_above, sell_tier, "commodity_intl") == (None, "")
    assert ew._detect_chanlun_entry_signal(cl_below, sell_tier, "commodity_intl") == ("short", "confirmed_sell")


def test_walkforward_emits_real_percentage_return_and_drawdown_metrics() -> None:
    """Campaign simulator and metrics bundle expose accurate real percentage returns alongside R."""
    from scripts import evolution_walkforward as ew

    sig = {
        "signal_id": "sig-pct-1",
        "symbol": "GC=F",
        "asset_class": "commodity_intl",
        "direction": "long",
        "signal_type": "confirmed_buy",
        "signal_date": "2025-01-01",
        "entry_date": "2025-01-02",
        "entry_price": 100.0,
        "atr14_daily": 2.0,
        "structural_stop_daily": 96.0,
        "base_tactical_dist": 4.0,
        "planned_target_dist": 16.0,
        "planned_rr": 4.0,
        "macro_structure": "up",
        "price_vs_zhongshu": "above_zg",
        "future_bars": [
            {"date": "2025-01-03", "open": 100.0, "high": 103.0, "low": 99.0, "close": 102.0, "trail_daily_low": 96.0, "trail_daily_high": 103.0},
            {"date": "2025-01-06", "open": 102.0, "high": 110.0, "low": 101.0, "close": 110.0, "trail_daily_low": 99.0, "trail_daily_high": 110.0},
        ],
    }
    out = ew.simulate_l4_campaign(sig, dict(ew.DEFAULT_L4_PARAMS), cost_bps=0.0)
    assert out["taken"] is True
    assert out["realized_return_pct"] == pytest.approx(10.0, abs=0.05)
    assert out["mfe_pct"] == pytest.approx(10.0, abs=0.05)

    bundle = ew._compute_metrics_bundle([out])
    assert bundle["avg_return_pct"] == pytest.approx(10.0, abs=0.05)
    assert bundle["total_return_pct"] == pytest.approx(10.0, abs=0.05)
    assert bundle["max_drawdown_pct"] == 0.0
    assert bundle["avg_hold_days"] == pytest.approx(2.0, abs=0.1)
    assert bundle["capital_utilization_pct"] > 0.0
    assert bundle["portfolio_cagr_pct"] > 0.0
    assert bundle["portfolio_max_drawdown_pct"] == 0.0


def test_daily_chanlun_exit_and_no_rolling_channel_stop() -> None:
    """In daily_structure, rolling trail_daily_low is ignored; Chanlun ZD and sell signals govern exit."""
    from scripts import evolution_walkforward as ew

    sig = _make_synthetic_signal(
        signal_id="chanlun_exit:long",
        direction="long",
        entry_price=100.0,
        atr14_daily=2.0,
        structural_stop_daily=98.0,
        planned_target_dist=8.0,
        future_bars=[
            # Reaches +2.5R -> enters daily_structure; fake trail_daily_low=104.0 MUST NOT stop us out on bar 1
            {**_make_bar("2025-01-03", 100.0, 105.0, 99.5, 104.5, trail_daily_low=104.0), "chanlun_zd": 100.5, "chanlun_long_exit_signal": False},
            # Dips to 102.0 (below fake trail_daily_low=104.0, above chanlun_zd=100.5) -> survives!
            {**_make_bar("2025-01-06", 104.5, 104.8, 102.0, 104.0, trail_daily_low=104.0), "chanlun_zd": 100.5, "chanlun_long_exit_signal": False},
            # Confirmed daily Chanlun sell signal fires -> exits cleanly at close=108.0
            {**_make_bar("2025-01-07", 104.0, 109.0, 103.8, 108.0, trail_daily_low=104.0), "chanlun_zd": 101.0, "chanlun_long_exit_signal": True},
        ],
    )
    params = dict(ew.DEFAULT_L4_PARAMS)
    params["l4.be_lock_trigger_r"] = 99.0  # disable early BE lock
    params["l4.pyramid_trigger_r"] = 99.0  # isolate daily Chanlun exit without pyramid cushion stop
    out = ew.simulate_l4_campaign(sig, params, cost_bps=0.0)
    assert out["taken"] is True
    assert out["exit_reason"] == "daily_chanlun_exit"
    assert out["exit_date"] == "2025-01-07"
    assert out["hold_days"] == 3
    assert out["realized_return_pct"] > 7.5


def test_non_overlapping_open_position_and_immediate_reentry_after_exit() -> None:
    """Blocks parallel overlapping open position on same symbol, but allows immediate re-entry after close."""
    from scripts import evolution_walkforward as ew

    # Trade 1 opens 2025-01-02, tactically stopped out on 2025-01-06
    sig1 = _make_synthetic_signal(
        signal_id="GC:1",
        symbol="GC=F",
        entry_date="2025-01-02",
        entry_price=100.0,
        atr14_daily=2.0,
        structural_stop_daily=98.0,
        planned_target_dist=8.0,
        future_bars=[
            _make_bar("2025-01-03", 100.0, 101.0, 99.0, 100.5),
            _make_bar("2025-01-06", 100.5, 100.6, 97.5, 97.8),  # tactical stop hit on 2025-01-06
        ],
    )
    # Signal 2 fires 2025-01-05 while Trade 1 is STILL OPEN -> MUST be skipped as symbol_already_open
    sig2 = _make_synthetic_signal(
        signal_id="GC:2",
        symbol="GC=F",
        entry_date="2025-01-05",
        entry_price=100.5,
        atr14_daily=2.0,
        structural_stop_daily=98.5,
        planned_target_dist=8.0,
        future_bars=[_make_bar("2025-01-06", 100.5, 102.0, 100.0, 101.5)],
    )
    # Signal 3 fires 2025-01-07 AFTER Trade 1 closed on 2025-01-06 -> MUST immediately re-enter!
    sig3 = _make_synthetic_signal(
        signal_id="GC:3",
        symbol="GC=F",
        entry_date="2025-01-07",
        entry_price=98.0,
        atr14_daily=2.0,
        structural_stop_daily=96.0,
        planned_target_dist=8.0,
        future_bars=[_make_bar("2025-01-08", 98.0, 105.0, 97.8, 104.5)],
    )

    outcomes = ew._simulate_split_non_overlapping([sig1, sig2, sig3], dict(ew.DEFAULT_L4_PARAMS), cost_bps=0.0)
    assert outcomes[0]["taken"] is True
    assert outcomes[0]["exit_date"] == "2025-01-06"
    assert outcomes[1]["taken"] is False
    assert outcomes[1]["exit_reason"] == "symbol_already_open"
    assert outcomes[2]["taken"] is True
    assert outcomes[2]["entry_date"] == "2025-01-07"
    assert outcomes[2]["realized_return_pct"] > 6.0


def test_pure_daily_zd_offensive_pyramiding_does_not_tighten_stop_on_add() -> None:
    """Iron rules: l4.pyramid_max_units=3.0 adds at +1.5R and +3.0R WITHOUT tightening stop to a profit cushion."""
    from scripts import evolution_walkforward as ew

    # Entry 100, stop 96 (1R = 4):
    # - Bar 1: closes 106.5 (+1.625R >= 1.5R) -> adds T2 (+1.0x)
    # - Bar 2: normal shakeout pullback dips to 99.0 (below entry 100, ABOVE daily stop 96!)
    #   Under old cushion-stop bug this would have stopped out; under pure ZD guard it SURVIVES!
    # - Bar 3: rallies to close 112.5 (+3.125R >= 3.0R) -> adds T3 (+1.0x)
    # - Bar 4: rallies to 120.0 -> exits at horizon with full 3.0x wave!
    sig = _make_synthetic_signal(
        signal_id="NVDA:pyr3x",
        symbol="NVDA",
        entry_date="2025-02-03",
        entry_price=100.0,
        atr14_daily=4.0,
        structural_stop_daily=96.0,
        planned_target_dist=16.0,
        future_bars=[
            _make_bar("2025-02-04", 100.5, 107.0, 100.0, 106.5),
            _make_bar("2025-02-05", 105.0, 105.5, 99.0, 103.0),
            _make_bar("2025-02-06", 104.0, 113.0, 103.5, 112.5),
            _make_bar("2025-02-07", 113.0, 121.0, 112.0, 120.0),
        ],
    )
    params_3x = {
        **ew.DEFAULT_L4_PARAMS,
        "l4.be_lock_trigger_r": 99.0,
        "l4.pyramid_trigger_r": 1.5,
        "l4.pyramid_max_units": 3.0,
    }
    params_1x = {
        **ew.DEFAULT_L4_PARAMS,
        "l4.be_lock_trigger_r": 99.0,
        "l4.pyramid_trigger_r": 99.0,
        "l4.pyramid_max_units": 1.0,
    }
    res_3x = ew.simulate_l4_campaign(sig, params_3x, cost_bps=0.0)
    res_1x = ew.simulate_l4_campaign(sig, params_1x, cost_bps=0.0)

    assert res_3x["taken"] is True
    assert res_3x["was_pyramided"] is True
    assert res_3x["was_be_locked"] is False
    assert res_3x["exit_reason"] == "horizon_exit"
    # Base: (120-100)=+20%, T2: (120-106.5)=+13.5%, T3: (120-112.5)=+7.5% => total +41.0% vs +20.0%
    assert res_3x["realized_return_pct"] == pytest.approx(41.0, abs=0.1)
    assert res_1x["realized_return_pct"] == pytest.approx(20.0, abs=0.1)


def test_offensive_pyramid_triggers_only_on_chanlun_add_signal_not_fixed_multiple():
    """With Chanlun bar metadata, pyramiding triggers ONLY on profitable same-direction Chanlun buy/sell points."""
    bars = [
        # Bar 0: big surge +2.5R (110.0) WITHOUT Chanlun buy point -> MUST NOT chase!
        {**_make_bar("2025-03-03", 100.5, 111.0, 100.2, 110.0), "chanlun_long_add_signal": False},
        # Bar 1: dip into loss (-0.5R, 98.0) WITH Chanlun buy point -> MUST NOT average down while losing!
        {**_make_bar("2025-03-04", 109.0, 109.5, 97.5, 98.0), "chanlun_long_add_signal": True},
        # Bar 2: profitable (+1.0R, 104.0) WITH confirmed Chanlun 2B/3B buy point -> triggers T2 (+1x) at 104.0!
        {**_make_bar("2025-03-05", 98.5, 104.5, 98.2, 104.0), "chanlun_long_add_signal": True},
        # Bar 3..6: too close (<5 bars spacing) even if signal True -> MUST NOT double-add same wave
        {**_make_bar("2025-03-06", 104.0, 106.0, 103.5, 105.0), "chanlun_long_add_signal": True},
        {**_make_bar("2025-03-07", 105.0, 107.0, 104.5, 106.0), "chanlun_long_add_signal": False},
        {**_make_bar("2025-03-10", 106.0, 108.0, 105.5, 107.0), "chanlun_long_add_signal": False},
        {**_make_bar("2025-03-11", 107.0, 109.0, 106.5, 108.0), "chanlun_long_add_signal": False},
        # Bar 7: >=5 bars after Bar 2, profitable (+2.5R, 110.0) + fresh Chanlun 3B buy point -> triggers T3 (+1x) at 110.0!
        {**_make_bar("2025-03-12", 108.0, 111.0, 107.5, 110.0), "chanlun_long_add_signal": True},
        # Bar 8: exit at 120.0
        {**_make_bar("2025-03-13", 110.0, 121.0, 109.5, 120.0), "chanlun_long_add_signal": False},
    ]
    sig = _make_synthetic_signal(
        signal_id="CHANLUN_PYR:long:2025-03-02",
        symbol="CHANLUN_PYR",
        entry_date="2025-03-02",
        entry_price=100.0,
        atr14_daily=4.0,
        structural_stop_daily=96.0,
        planned_target_dist=20.0,
        future_bars=bars,
    )
    params_3x = {
        **evo_wf.DEFAULT_L4_PARAMS,
        "l4.be_lock_trigger_r": 99.0,
        "l4.pyramid_trigger_r": 1.5,
        "l4.pyramid_max_units": 3.0,
    }
    res = evo_wf.simulate_l4_campaign(sig, params_3x, cost_bps=0.0)
    assert res["taken"] is True
    assert res["was_pyramided"] is True
    # Base: (120-100)=+20%, T2 at 104.0: (120-104)=+16%, T3 at 110.0: (120-110)=+10% => total +46.0%
    assert res["realized_return_pct"] == pytest.approx(46.0, abs=0.1)




