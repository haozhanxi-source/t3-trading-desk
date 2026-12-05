#!/usr/bin/env python3
"""Daily incremental OHLCV + macro warehouse refresher for T3 Trading Desk.

Refreshes 1d bars for the full universe pool (`universes.json`), open holdings,
and active research archives into `data/desk.db`, plus 30m intraday bars for
active holdings and watchlists so daily sentinel, backfill, and automated
decision runs always operate on up-to-date market data.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import pathlib
import sys
import time
from datetime import datetime, timezone
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import market_snapshot
import portfolio_manager
import research_archive
import scan_opportunities
from data_store import get_store

ACTIVE_ARCHIVE_STATUSES = {"holding", "watchlist", "actionable_long", "actionable_short"}


def _norm_key(sym: str) -> tuple[str, str]:
    s = str(sym or "").strip()
    try:
        norm_s, asset_class = market_snapshot.normalize_symbol(s)
        return (asset_class, norm_s)
    except Exception:  # noqa: BLE001
        return ("unknown", s.upper())


def collect_refresh_targets(
    *,
    universes: list[str] | None = None,
    extra_symbols: list[str] | None = None,
    intraday_symbols: list[str] | None = None,
    all_intraday: bool = False,
    universes_path: str | None = None,
    portfolio_dir: str | None = None,
    research_root: str | None = None,
) -> tuple[list[tuple[str, str]], set[tuple[str, str]]]:
    """Return deduplicated (source, symbol) list and normalized keys requiring 30m refresh."""
    all_universes = scan_opportunities.load_universes(universes_path)
    selected_pools = list(universes) if universes else list(all_universes.keys())
    unknown = [name for name in selected_pools if name not in all_universes]
    if unknown:
        raise ValueError(f"Unknown universe(s): {', '.join(unknown)}")

    raw_targets: list[tuple[str, str]] = []
    intraday_keys: set[tuple[str, str]] = set()

    for pool in selected_pools:
        for sym in all_universes[pool].get("symbols", []):
            raw_targets.append((pool, str(sym).strip()))

    if portfolio_manager.is_initialized(portfolio_dir):
        for pos in portfolio_manager.load_positions(portfolio_dir=portfolio_dir, status="open"):
            sym = str(pos.get("raw_symbol") or pos.get("symbol") or "").strip()
            if sym:
                raw_targets.append(("holding", sym))
                intraday_keys.add(_norm_key(sym))

    try:
        archives = research_archive.list_archives(research_root=research_root)
    except Exception:  # noqa: BLE001
        archives = []
    for arc in archives:
        status = str(arc.get("status") or "").strip().lower()
        sym = str(arc.get("symbol") or "").strip()
        if sym and status in ACTIVE_ARCHIVE_STATUSES:
            raw_targets.append((f"archive:{status}", sym))
            intraday_keys.add(_norm_key(sym))

    for sym in extra_symbols or []:
        s = str(sym or "").strip()
        if s:
            raw_targets.append(("extra", s))

    for sym in intraday_symbols or []:
        s = str(sym or "").strip()
        if s:
            raw_targets.append(("intraday", s))
            intraday_keys.add(_norm_key(s))

    deduped: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for src, sym in raw_targets:
        if not sym:
            continue
        key = _norm_key(sym)
        if key in seen:
            continue
        seen.add(key)
        deduped.append((src, sym))
        if all_intraday:
            intraday_keys.add(key)

    return deduped, intraday_keys


def _refresh_one(
    source: str,
    symbol: str,
    *,
    period: str,
    include_intraday: bool,
    db_path: str | None,
) -> dict[str, Any]:
    try:
        snap = market_snapshot.get_snapshot(
            symbol,
            period=period,
            include_macro=False,
            include_fundamentals=False,
            full_chanlun=False,
            include_intraday=include_intraday,
            intraday_interval="30m",
            refresh=True,
            use_store=True,
            db_path=db_path,
        )
    except Exception as exc:  # noqa: BLE001
        return {"source": source, "symbol": symbol, "ok": False, "error": str(exc)}

    if not isinstance(snap, dict) or "error" in snap:
        err = snap.get("error", "invalid snapshot") if isinstance(snap, dict) else "invalid snapshot"
        return {"source": source, "symbol": symbol, "ok": False, "error": str(err)}

    dq = snap.get("data_quality") or {}
    tech = snap.get("technicals") or {}
    return {
        "source": source,
        "symbol": snap.get("symbol", symbol),
        "raw_symbol": symbol,
        "ok": True,
        "as_of_bar": tech.get("as_of_bar"),
        "quality_grade": dq.get("quality_grade", "good"),
        "include_intraday": include_intraday,
        "cache_status": (snap.get("sync_meta") or {}).get("cache_status"),
    }


def refresh_universe_data(
    *,
    universes: list[str] | None = None,
    extra_symbols: list[str] | None = None,
    intraday_symbols: list[str] | None = None,
    all_intraday: bool = False,
    period: str = "3y",
    workers: int = 4,
    db_path: str | None = None,
    universes_path: str | None = None,
    portfolio_dir: str | None = None,
    research_root: str | None = None,
    skip_macro: bool = False,
) -> dict[str, Any]:
    started_at = datetime.now(timezone.utc)
    t0 = time.monotonic()

    store = get_store(db_path)
    targets, intraday_keys = collect_refresh_targets(
        universes=universes,
        extra_symbols=extra_symbols,
        intraday_symbols=intraday_symbols,
        all_intraday=all_intraday,
        universes_path=universes_path,
        portfolio_dir=portfolio_dir,
        research_root=research_root,
    )

    macro_ok = True
    macro_error: str | None = None
    if not skip_macro:
        try:
            macro_ctx = market_snapshot.fetch_macro_context() or {}
            macro_ok = bool(macro_ctx)
        except Exception as exc:  # noqa: BLE001
            macro_ok = False
            macro_error = str(exc)

    results: list[dict[str, Any]] = []
    max_workers = max(1, int(workers))
    if max_workers == 1 or len(targets) <= 1:
        for src, sym in targets:
            results.append(
                _refresh_one(
                    src,
                    sym,
                    period=period,
                    include_intraday=_norm_key(sym) in intraday_keys,
                    db_path=store.db_path,
                )
            )
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [
                pool.submit(
                    _refresh_one,
                    src,
                    sym,
                    period=period,
                    include_intraday=_norm_key(sym) in intraday_keys,
                    db_path=store.db_path,
                )
                for src, sym in targets
            ]
            for fut in concurrent.futures.as_completed(futures):
                results.append(fut.result())

    ok_rows = [r for r in results if r.get("ok")]
    failed_rows = [r for r in results if not r.get("ok")]
    degraded_rows = [r for r in ok_rows if r.get("quality_grade") == "degraded"]
    as_of_dates = sorted(str(r["as_of_bar"]) for r in ok_rows if r.get("as_of_bar"))

    return {
        "started_at_utc": started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "completed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "db_path": store.db_path,
        "total_targets": len(targets),
        "intraday_targets": sum(1 for _, sym in targets if _norm_key(sym) in intraday_keys),
        "ok_count": len(ok_rows),
        "failed_count": len(failed_rows),
        "degraded_count": len(degraded_rows),
        "latest_as_of_bar": as_of_dates[-1] if as_of_dates else None,
        "macro_ok": macro_ok,
        "macro_error": macro_error,
        "failures": [
            {"source": r["source"], "symbol": r["symbol"], "error": r.get("error", "")}
            for r in failed_rows
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Incrementally refresh daily OHLCV for all universes + 30m for active holdings/watchlists."
    )
    parser.add_argument("--universes", nargs="+", help="Optional subset of universe pool names to refresh")
    parser.add_argument("--symbols", nargs="+", help="Optional extra symbols to include")
    parser.add_argument("--intraday-symbols", nargs="+", help="Optional symbols that should also refresh 30m")
    parser.add_argument("--all-intraday", action="store_true", help="Refresh 30m bars for every target symbol")
    parser.add_argument("--period", default="3y", help="Daily history period (default: 3y)")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent refresh workers (default: 4)")
    parser.add_argument("--db-path", default=None, help="Optional desk.db path override")
    parser.add_argument("--skip-macro", action="store_true", help="Skip macro context refresh")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if any symbol fails")
    args = parser.parse_args(argv)

    summary = refresh_universe_data(
        universes=args.universes,
        extra_symbols=args.symbols,
        intraday_symbols=args.intraday_symbols,
        all_intraday=args.all_intraday,
        period=args.period,
        workers=args.workers,
        db_path=args.db_path,
        skip_macro=args.skip_macro,
    )
    print(json.dumps(summary, ensure_ascii=False))

    total = summary["total_targets"]
    failed = summary["failed_count"]
    if args.strict and failed > 0:
        return 1
    if total > 0 and failed > total / 2:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
