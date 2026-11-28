"""
Layer 1 Causal Hard-Data Macro Gate Backtest (Line A, Zero Lookahead).

Evaluates a strictly causal, hard-data L1 macro regime gate built from FRED series
(DFII10, DGS10, T10Y2Y, BAMLH0A0HYM2) + cross-asset breadth over 15-20 years,
coupled with pure Chanlun buy/sell-point pyramiding (1B/2B/3B/2+3; 1S/2S/3S/2+3)
and pure daily Chanlun ZD/ZG structural stops (zero early breakeven tightening).

Compares 4 strategies on the exact same multi-asset universe & slot-capped portfolio:
  1. baseline_1x                : No L1 gate, no pyramiding (1.0x fixed)
  2. no_l1_chanlun_pyr_3x       : No L1 gate, always 3.0x Chanlun-signal pyramiding
  3. l1_gate_chanlun_pyr        : Causal L1 macro_offense_posture (offensive 3x / selective 2x / defensive_wait 1x)
  4. l1_gate_plus_rate_shock    : L1 macro gate + 2022-style rate-shock US equity short switch
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import math
import sys
import urllib.request
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import evolution_walkforward as ew
import pandas as pd

logger = logging.getLogger(__name__)

FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd=2005-01-01"
FRED_SERIES = ("DFII10", "DGS10", "BAMLH0A0HYM2")

# Cross-cycle 20-year liquid leaders spanning US growth/infra, commodities, FX, and broad anchors
DEFAULT_20Y_UNIVERSE: list[tuple[str, str]] = [
    ("SPY", "us_stock"),
    ("QQQ", "us_stock"),
    ("NVDA", "us_stock"),
    ("AAPL", "us_stock"),
    ("MSFT", "us_stock"),
    ("AMZN", "us_stock"),
    ("AVGO", "us_stock"),
    ("PWR", "us_stock"),
    ("CAT", "us_stock"),
    ("FCX", "us_stock"),
    ("XLE", "us_stock"),
    ("XLK", "us_stock"),
    ("XLI", "us_stock"),
    ("XLU", "us_stock"),
    ("GLD", "commodity"),
    ("SLV", "commodity"),
    ("USO", "commodity"),
    ("DBA", "commodity"),
    ("USDJPY=X", "fx"),
    ("EURUSD=X", "fx"),
]

CACHE_DIR = PROJECT_ROOT / "data" / "l1_backtest_cache"


def _fetch_fred_series(series_id: str, *, refresh: bool = False) -> dict[str, float]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / f"fred_{series_id}.json"
    if cache_path.exists() and not refresh:
        try:
            age_hours = (datetime.now(timezone.utc).timestamp() - cache_path.stat().st_mtime) / 3600.0
            if age_hours < 24.0 * 7:
                return json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.debug("Cache read skipped for %s: %s", cache_path, exc)

    url = FRED_CSV_URL.format(series_id=series_id)
    req = urllib.request.Request(url, headers={"User-Agent": "T3TradingDesk/1.0"})
    text = ""
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except (OSError, TimeoutError) as exc:
        logger.warning("FRED fetch failed for %s (%s); using yfinance causal fallback", series_id, exc)
    if not text:
        out = _fetch_yfinance_macro_fallback(series_id)
        if out:
            cache_path.write_text(json.dumps(out), encoding="utf-8")
        return out

    out: dict[str, float] = {}
    reader = csv.reader(io.StringIO(text))
    next(reader, None)
    for row in reader:
        if len(row) < 2:
            continue
        dt_s = row[0].strip()
        val_s = row[1].strip()
        if not dt_s or not val_s or val_s == ".":
            continue
        try:
            v = float(val_s)
            if math.isfinite(v):
                out[dt_s] = v
        except ValueError:
            continue

    cache_path.write_text(json.dumps(out), encoding="utf-8")
    return out


def _fetch_yfinance_macro_fallback(series_id: str) -> dict[str, float]:
    """Causal market-data fallback if FRED CSV times out: ^TNX for 10Y nominal yield, ^VIX for stress."""
    import yfinance as yf

    ticker = "^TNX" if series_id in {"DGS10", "DFII10"} else ("^VIX" if series_id == "BAMLH0A0HYM2" else "")
    if not ticker:
        return {}
    df = yf.download(ticker, start="2005-01-01", auto_adjust=False, progress=False)
    if df is None or df.empty:
        return {}
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    out: dict[str, float] = {}
    for ts, row in df.iterrows():
        val = float(row["Close"])
        if math.isfinite(val):
            # Map VIX (~15-80) to HY OAS-like scale (~3-16) when used as stress fallback
            out[str(ts)[:10]] = (val / 4.5) if ticker == "^VIX" else val
    return out


def _asof_value(sorted_dates: list[str], series: dict[str, float], target_date: str) -> float | None:
    idx = bisect_right(sorted_dates, target_date) - 1
    if idx < 0:
        return None
    return series.get(sorted_dates[idx])


def _asof_delta(sorted_dates: list[str], series: dict[str, float], target_date: str, lookback_obs: int = 63) -> float | None:
    idx = bisect_right(sorted_dates, target_date) - 1
    if idx < lookback_obs:
        return None
    v_now = series.get(sorted_dates[idx])
    v_prev = series.get(sorted_dates[idx - lookback_obs])
    if v_now is None or v_prev is None:
        return None
    return v_now - v_prev


def _fetch_20y_bars(symbol: str, *, start: str = "2006-01-01", refresh: bool = False) -> list[dict[str, Any]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = symbol.replace("=", "_").replace("^", "_")
    cache_path = CACHE_DIR / f"bars_{safe_name}_{start}.json"
    if cache_path.exists() and not refresh:
        try:
            age_hours = (datetime.now(timezone.utc).timestamp() - cache_path.stat().st_mtime) / 3600.0
            if age_hours < 24.0 * 7:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                for b in cached:
                    b.setdefault("volume", 0.0)
                return cached
        except (OSError, ValueError, TypeError) as exc:
            logger.debug("Cache read skipped for %s: %s", cache_path, exc)

    import yfinance as yf

    df = yf.download(symbol, start=start, auto_adjust=True, progress=False)
    if df is None or df.empty:
        return []
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    bars: list[dict[str, Any]] = []
    for ts, row in df.iterrows():
        dt_str = str(ts)[:10]
        o, h, l, c = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
        if min(o, h, l, c) <= 0 or not all(math.isfinite(x) for x in (o, h, l, c)):
            continue
        vol_raw = row.get("Volume", 0.0) if hasattr(row, "get") else 0.0
        vol = float(vol_raw) if (vol_raw is not None and math.isfinite(float(vol_raw))) else 0.0
        bars.append({"date": dt_str, "open": o, "high": h, "low": l, "close": c, "volume": vol})
    cache_path.write_text(json.dumps(bars), encoding="utf-8")
    return bars


def classify_causal_l1_macro_state(
    date_str: str,
    *,
    fred_sorted: dict[str, tuple[list[str], dict[str, float]]],
    breadth_ratio: float,
    spy_below_ma120: bool,
    qqq_below_ma120: bool,
) -> dict[str, Any]:
    """Strictly causal L1 macro regime classifier using only data <= date_str."""
    dfii_dates, dfii_map = fred_sorted["DFII10"]
    dgs_dates, dgs_map = fred_sorted["DGS10"]
    hy_dates, hy_map = fred_sorted["BAMLH0A0HYM2"]

    dfii_63d = _asof_delta(dfii_dates, dfii_map, date_str, 63)
    dgs_63d = _asof_delta(dgs_dates, dgs_map, date_str, 63)
    hy_now = _asof_value(hy_dates, hy_map, date_str)
    hy_63d = _asof_delta(hy_dates, hy_map, date_str, 63)

    # 2022-style rate-shock Davis double-kill US equity short switch:
    # Real yield jumps >= +55bp or 10Y nominal jumps >= +65bp over 1Q AND major US equity indices break below 120d trend.
    rate_shock_active = (
        ((dfii_63d is not None and dfii_63d >= 0.55) or (dgs_63d is not None and dgs_63d >= 0.65))
        and (spy_below_ma120 or qqq_below_ma120)
    )
    credit_stress = (hy_now is not None and hy_now >= 5.5) or (hy_63d is not None and hy_63d >= 1.2)

    # Macro offense posture:
    # - offensive (3.0x): broad trend clarity (breadth >= 0.50 or <= 0.20 in clear bear/short tape) & no choppy credit whipsaw
    # - defensive_wait (1.0x): choppy / directionless tape (0.28 <= breadth <= 0.48 without rate-shock trend) or acute credit stress
    # - selective (2.0x): intermediate / localized leadership
    if rate_shock_active:
        posture = "offensive" if breadth_ratio <= 0.35 else "selective"
    elif credit_stress and 0.25 <= breadth_ratio <= 0.55:
        posture = "defensive_wait"
    elif breadth_ratio >= 0.55 or breadth_ratio <= 0.20:
        posture = "offensive"
    elif 0.30 <= breadth_ratio <= 0.45:
        posture = "defensive_wait"
    else:
        posture = "selective"

    return {
        "macro_offense_posture": posture,
        "rate_shock_us_short_active": bool(rate_shock_active),
        "credit_stress": bool(credit_stress),
        "breadth_ratio": round(breadth_ratio, 3),
        "dfii10_63d_chg": round(dfii_63d, 3) if dfii_63d is not None else None,
        "dgs10_63d_chg": round(dgs_63d, 3) if dgs_63d is not None else None,
        "hy_oas": round(hy_now, 2) if hy_now is not None else None,
    }


def _simulate_slot_portfolio(
    trades: list[dict[str, Any]],
    *,
    max_slots: int = 5,
    start_year: int = 2007,
    end_year: int = 2026,
) -> dict[str, Any]:
    """Chronological slot-capped portfolio equity curve & year-by-year breakdown."""
    # Sort by entry_date; accept trade if concurrent open slots < max_slots
    ordered = sorted(trades, key=lambda x: (x["entry_date"], x["symbol"]))
    active: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    for tr in ordered:
        ed = tr["entry_date"]
        active = [a for a in active if a["exit_date"] > ed]
        if len(active) >= max_slots:
            continue
        active.append(tr)
        accepted.append(tr)

    # Mark-to-exit compounded equity (each slot allocates 1/max_slots of equity on base 1x;
    # realized_return_pct already incorporates pyramided multi-leg PnL relative to base 1x capital)
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    by_exit = sorted(accepted, key=lambda x: (x["exit_date"], x["entry_date"]))
    yearly_equity_start: dict[int, float] = {}
    yearly_equity_end: dict[int, float] = {}
    yearly_trades: dict[int, int] = {}

    for tr in by_exit:
        yr = int(tr["exit_date"][:4])
        if yr < start_year or yr > end_year:
            continue
        if yr not in yearly_equity_start:
            yearly_equity_start[yr] = equity
        slot_contrib = (tr["realized_return_pct"] / 100.0) / float(max_slots)
        equity = max(0.01, equity * (1.0 + slot_contrib))
        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0.0
        max_dd = max(max_dd, dd)
        yearly_equity_end[yr] = equity
        yearly_trades[yr] = yearly_trades.get(yr, 0) + 1

    years_span = max(1.0, float(end_year - start_year + 1))
    cagr = ((equity ** (1.0 / years_span)) - 1.0) * 100.0
    wins = [t["realized_return_pct"] for t in accepted if t["realized_return_pct"] > 0]
    losses = [abs(t["realized_return_pct"]) for t in accepted if t["realized_return_pct"] <= 0]
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    payoff = (avg_win / avg_loss) if avg_loss > 1e-9 else 0.0
    pyr_count = sum(1 for t in accepted if t.get("was_pyramided"))

    yearly_table: dict[str, dict[str, Any]] = {}
    prev_eq = 1.0
    for yr in range(start_year, end_year + 1):
        st_eq = yearly_equity_start.get(yr, prev_eq)
        en_eq = yearly_equity_end.get(yr, st_eq)
        ret_yr = ((en_eq / st_eq) - 1.0) * 100.0 if st_eq > 0 else 0.0
        yearly_table[str(yr)] = {
            "return_pct": round(ret_yr, 2),
            "trades": yearly_trades.get(yr, 0),
        }
        prev_eq = en_eq

    return {
        "trades_taken": len(accepted),
        "pyramided_trades": pyr_count,
        "win_rate_pct": round((len(wins) / len(accepted)) * 100.0, 2) if accepted else 0.0,
        "avg_win_pct": round(avg_win, 2),
        "avg_loss_pct": round(avg_loss, 2),
        "payoff_ratio": round(payoff, 2),
        "total_multiple": round(equity, 2),
        "cagr_pct": round(cagr, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "calmar": round(cagr / (max_dd * 100.0), 2) if max_dd > 1e-6 else 0.0,
        "yearly": yearly_table,
    }


def run_l1_macro_backtest(
    *,
    start: str = "2006-01-01",
    max_slots: int = 5,
    cost_bps: float = 10.0,
    refresh: bool = False,
) -> dict[str, Any]:
    """Run full 20-year strictly causal L1 hard-data macro gate + Chanlun-signal pyramiding backtest."""
    fred_sorted: dict[str, tuple[list[str], dict[str, float]]] = {}
    for sid in FRED_SERIES:
        s_map = _fetch_fred_series(sid, refresh=refresh)
        fred_sorted[sid] = (sorted(s_map.keys()), s_map)

    series_map: dict[str, dict[str, Any]] = {}
    ma120_above_by_date: dict[str, list[bool]] = {}
    spy_below_map: dict[str, bool] = {}
    qqq_below_map: dict[str, bool] = {}

    for sym, ac in DEFAULT_20Y_UNIVERSE:
        bars = _fetch_20y_bars(sym, start=start, refresh=refresh)
        if len(bars) < 300:
            continue
        series_map[sym] = {"asset_class": ac, "bars": bars}
        closes = [b["close"] for b in bars]
        rolling_sum = 0.0
        for i, b in enumerate(bars):
            rolling_sum += closes[i]
            if i >= 120:
                rolling_sum -= closes[i - 120]
            if i >= 119:
                ma120 = rolling_sum / 120.0
                above = closes[i] > ma120
                ma120_above_by_date.setdefault(b["date"], []).append(above)
                if sym == "SPY":
                    spy_below_map[b["date"]] = not above
                elif sym == "QQQ":
                    qqq_below_map[b["date"]] = not above

    # Extract causal Chanlun signals across the 20-year universe using the exact production extractor
    signals = ew.extract_walkforward_signals(series_map, step_bars=15, warmup_bars=180, max_hold_bars=260, cooldown_bars=20)

    # Annotate every signal with its strictly causal L1 macro state at entry_date
    for sig in signals:
        d = sig["entry_date"]
        flags = ma120_above_by_date.get(d) or []
        breadth = (sum(1 for f in flags if f) / len(flags)) if flags else 0.5
        sig["l1_macro"] = classify_causal_l1_macro_state(
            d,
            fred_sorted=fred_sorted,
            breadth_ratio=breadth,
            spy_below_ma120=spy_below_map.get(d, False),
            qqq_below_ma120=qqq_below_map.get(d, False),
        )

    base_params = {
        **ew.DEFAULT_L4_PARAMS,
        "l4.be_lock_trigger_r": 99.0,  # Pure Chanlun exit discipline (no early breakeven lock)
        "l4.pyramid_trigger_r": 1.5,
    }

    strategy_trades: dict[str, list[dict[str, Any]]] = {
        "baseline_1x": [],
        "no_l1_chanlun_pyr_3x": [],
        "l1_gate_chanlun_pyr": [],
        "l1_gate_plus_rate_shock": [],
    }

    for sig in signals:
        ac = str(sig.get("asset_class") or "")
        direction = str(sig.get("direction") or "")
        l1 = sig["l1_macro"]
        posture = l1["macro_offense_posture"]
        rate_shock = l1["rate_shock_us_short_active"]

        # 1) baseline_1x (no L1 gate, long-only equities + bidirectional non-equity, 1.0x)
        if not (ac == "us_stock" and direction == "short"):
            r1 = ew.simulate_l4_campaign(sig, {**base_params, "l4.pyramid_max_units": 1.0}, cost_bps=cost_bps)
            if r1["taken"]:
                strategy_trades["baseline_1x"].append(r1)

            # 2) no_l1_chanlun_pyr_3x (always 3.0x Chanlun-signal pyramiding, no L1 macro gate)
            r2 = ew.simulate_l4_campaign(sig, {**base_params, "l4.pyramid_max_units": 3.0}, cost_bps=cost_bps)
            if r2["taken"]:
                strategy_trades["no_l1_chanlun_pyr_3x"].append(r2)

            # 3) l1_gate_chanlun_pyr (L1 posture controls 3x / 2x / 1x + causal L1 trend alignment)
            if sig.get("l1_regime_aligned", True):
                mult_3 = 3.0 if posture == "offensive" else (2.0 if posture == "selective" else 1.0)
                r3 = ew.simulate_l4_campaign(sig, {**base_params, "l4.pyramid_max_units": mult_3}, cost_bps=cost_bps)
                if r3["taken"]:
                    strategy_trades["l1_gate_chanlun_pyr"].append(r3)

        # 4) l1_gate_plus_rate_shock:
        #    Same as (3), PLUS when 2022-style rate shock is active, suppress US equity longs and unlock US equity shorts!
        allow_4 = False
        if ac == "us_stock":
            allow_4 = bool(
                sig.get("l1_regime_aligned", True)
                and ((direction == "short" and rate_shock) or (direction == "long" and not rate_shock))
            )
        else:
            allow_4 = bool(sig.get("l1_regime_aligned", True))

        if allow_4:
            mult_4 = 3.0 if posture == "offensive" else (2.0 if posture == "selective" else 1.0)
            r4 = ew.simulate_l4_campaign(sig, {**base_params, "l4.pyramid_max_units": mult_4}, cost_bps=cost_bps)
            if r4["taken"]:
                strategy_trades["l1_gate_plus_rate_shock"].append(r4)

    summary = {
        name: _simulate_slot_portfolio(trs, max_slots=max_slots)
        for name, trs in strategy_trades.items()
    }

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "start_date": start,
        "max_slots": max_slots,
        "cost_bps": cost_bps,
        "symbols_loaded": len(series_map),
        "total_causal_signals": len(signals),
        "strategies": summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 20-year zero-lookahead L1 hard-data macro gate backtest")
    parser.add_argument("--start", default="2006-01-01")
    parser.add_argument("--max-slots", type=int, default=5)
    parser.add_argument("--cost-bps", type=float, default=10.0)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args(argv)
    report = run_l1_macro_backtest(
        start=args.start,
        max_slots=args.max_slots,
        cost_bps=args.cost_bps,
        refresh=args.refresh,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
