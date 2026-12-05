"""Tests for daily universe data refresher and portfolio equity digest banner."""

from __future__ import annotations

import json
import pathlib
import sys
from unittest.mock import patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import refresh_universe_data
import send_daily_digest


def test_collect_refresh_targets_dedupes_and_marks_active_intraday(tmp_path: pathlib.Path) -> None:
    uni_path = tmp_path / "universes.json"
    uni_path.write_text(
        json.dumps(
            {
                "pool_a": {"description": "A", "symbols": ["NVDA", "GC=F", "I0"]},
                "pool_b": {"description": "B", "symbols": ["GC=F", "BZ=F"]},
            }
        ),
        encoding="utf-8",
    )

    fake_archives = [
        {"symbol": "BZ=F", "status": "watchlist"},
        {"symbol": "NI0", "status": "archived"},
        {"symbol": "PWR", "status": "holding"},
    ]

    with (
        patch.object(refresh_universe_data.portfolio_manager, "is_initialized", return_value=True),
        patch.object(
            refresh_universe_data.portfolio_manager,
            "load_positions",
            return_value=[{"symbol": "NVDA", "raw_symbol": "NVDA", "status": "open"}],
        ),
        patch.object(refresh_universe_data.research_archive, "list_archives", return_value=fake_archives),
    ):
        targets, intraday_keys = refresh_universe_data.collect_refresh_targets(
            universes_path=str(uni_path),
            extra_symbols=["SPY"],
            intraday_symbols=["I0"],
        )

    syms = [sym for _, sym in targets]
    assert syms == ["NVDA", "GC=F", "I0", "BZ=F", "PWR", "SPY"]
    # NI0 is archived so it must NOT be pulled in or marked intraday
    assert "NI0" not in syms
    intraday_syms = {sym for _, sym in targets if refresh_universe_data._norm_key(sym) in intraday_keys}
    assert intraday_syms == {"NVDA", "BZ=F", "PWR", "I0"}


def test_refresh_universe_data_isolates_failures_and_reports_summary(tmp_path: pathlib.Path) -> None:
    uni_path = tmp_path / "universes.json"
    uni_path.write_text(
        json.dumps({"pool": {"description": "P", "symbols": ["NVDA", "BADSYM", "BZ=F"]}}),
        encoding="utf-8",
    )
    db_path = str(tmp_path / "desk.db")
    seen_intraday: dict[str, bool] = {}

    def fake_snapshot(sym: str, **kwargs):
        seen_intraday[sym] = bool(kwargs.get("include_intraday"))
        if sym == "BADSYM":
            return {"error": "upstream timeout"}
        return {
            "symbol": sym,
            "technicals": {"as_of_bar": "2026-12-04"},
            "data_quality": {"quality_grade": "good"},
            "sync_meta": {"cache_status": "refreshed"},
        }

    with (
        patch.object(refresh_universe_data.portfolio_manager, "is_initialized", return_value=False),
        patch.object(refresh_universe_data.research_archive, "list_archives", return_value=[]),
        patch.object(refresh_universe_data.market_snapshot, "get_snapshot", side_effect=fake_snapshot),
        patch.object(refresh_universe_data.market_snapshot, "fetch_macro_context", return_value={"VIX": {"last": 18.0}}),
    ):
        summary = refresh_universe_data.refresh_universe_data(
            universes_path=str(uni_path),
            intraday_symbols=["BZ=F"],
            workers=2,
            db_path=db_path,
        )

    assert summary["total_targets"] == 3
    assert summary["ok_count"] == 2
    assert summary["failed_count"] == 1
    assert summary["intraday_targets"] == 1
    assert summary["latest_as_of_bar"] == "2026-12-04"
    assert summary["macro_ok"] is True
    assert summary["failures"][0]["symbol"] == "BADSYM"
    assert seen_intraday == {"NVDA": False, "BADSYM": False, "BZ=F": True}


def test_digest_includes_portfolio_equity_banner() -> None:
    intel = {
        "sentinel": {"holdings": [], "watchlist": []},
        "macro_context": {"US10Y_Yield": {"last": 5.02, "chg_1d_pct": -1.06}},
        "compass_latest": None,
        "scorecard": {"current_rule_generation": "gen-2"},
        "active_decisions": [],
        "portfolio_summary": {
            "base_currency": "USD",
            "equity": 1005706.8,
            "drawdown_pct": 0.0,
            "total_open_risk_pct": 3.0,
            "open_positions_count": 1,
            "closed_positions_count": 1,
        },
        "collection_errors": [],
    }
    subject, plain, html_body = send_daily_digest.build_digest_content(intel=intel)
    assert "投研早报" in subject
    assert "USD 1,005,706.80" in plain
    assert "敞口风险 3.00%" in plain
    assert "1,005,706.80" in html_body
    assert "在途风险 3.00%" in html_body
