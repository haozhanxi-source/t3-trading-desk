"""Tests for daily universe data refresher and portfolio equity digest banner."""

from __future__ import annotations

import json
import pathlib
import sys
from datetime import date
from unittest.mock import patch

import pandas as pd

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import decision_loop
import market_snapshot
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


def test_digest_surfaces_red_holding_alerts_and_renders_holdings_in_html() -> None:
    red_holding = {
        "symbol": "SMH",
        "name": "VanEck Semiconductor ETF",
        "direction": "short",
        "status": "RED_EXIT",
        "action_headline": "30m 收盘站上 448.0 战术止损位，立即撤离",
        "last_price": 451.2,
        "entry_price": 440.79,
        "tactical_stop_30m": 448.0,
        "unrealized_pnl_pct": -2.36,
        "red_alerts": [{"code": "stop_breached", "message": "30m 收盘站上 448.0"}],
        "yellow_alerts": [],
        "campaign_status": {"unrealized_r": -1.44},
        "observations_summary": {
            "daily_signal": "日线首中枢三卖确认",
            "intraday_30m_signal": "30分钟反抽突破止损位",
        },
    }
    pending_bar_holding = {
        "symbol": "PWR",
        "name": "Quanta Services",
        "direction": "long",
        "status": "YELLOW_LOOSENING",
        "action_headline": "最新行情时间早于止损生效时刻，等待新 K 线确认",
        "last_price": 654.85,
        "entry_price": 654.85,
        "tactical_stop_30m": 640.0,
        "unrealized_pnl_pct": 0.0,
        "red_alerts": [],
        "yellow_alerts": [{"code": "price_predates_stop_effective_ts", "message": "等待新K线"}],
        "campaign_status": {"unrealized_r": 0.0},
        "observations_summary": {
            "daily_signal": "日线回踩ZG附近",
            "intraday_30m_signal": "30分钟二买确认",
        },
    }
    intel = {
        "sentinel": {"holdings": [red_holding, pending_bar_holding], "watchlist": []},
        "macro_context": {},
        "compass_latest": None,
        "scorecard": {"current_rule_generation": "gen-2"},
        "active_decisions": [],
        "portfolio_summary": {},
    }
    subject, plain, html_body = send_daily_digest.build_digest_content(intel=intel)
    # Only the real RED holding triggers the subject alarm; pending-next-bar holding does not
    assert "🚨持仓警报1条" in subject
    assert "[持仓 RED] SMH" in plain
    assert "30m 收盘站上 448.0 战术止损位" in plain
    assert "[持仓·待新K线] PWR" in plain
    assert "SMH" in html_body and "持仓·RED" in html_body
    assert "PWR" in html_body and "持仓·待新K线" in html_body
    assert "日线首中枢三卖确认" in html_body


def test_repair_sina_cn_future_midnight_rollover_fixes_friday_and_keeps_weekdays() -> None:
    idx = pd.to_datetime(
        [
            "2026-12-03 23:30:00",
            "2026-12-04 00:00:00",  # Normal Thu night -> Fri 00:00 (must stay)
            "2026-12-04 00:30:00",
            "2026-12-04 23:30:00",
            "2026-12-05 00:30:00",
            "2026-12-05 01:00:00",
            "2026-12-07 00:00:00",  # Sina bug: Fri night 00:00 mislabeled as Mon 00:00
        ]
    ).tz_localize("Asia/Shanghai")
    df = pd.DataFrame(
        {
            "Open": [100, 101, 102, 20590, 20575, 20585, 20520],
            "High": [101, 102, 103, 20590, 20620, 20635, 20585],
            "Low": [99, 100, 101, 20500, 20575, 20575, 20520],
            "Close": [101, 102, 103, 20520, 20585, 20620, 20575],
            "Volume": [10, 10, 10, 2, 1, 14, 5],
        },
        index=idx,
    )

    repaired = market_snapshot._repair_sina_cn_future_midnight_rollover(df)
    ts_strs = [ts.strftime("%Y-%m-%d %H:%M:%S") for ts in repaired.index]
    assert ts_strs == [
        "2026-12-03 23:30:00",
        "2026-12-04 00:00:00",
        "2026-12-04 00:30:00",
        "2026-12-04 23:30:00",
        "2026-12-05 00:00:00",
        "2026-12-05 00:30:00",
        "2026-12-05 01:00:00",
    ]
    assert float(repaired.loc["2026-12-05 00:00:00+08:00", "Close"]) == 20575.0


def test_decision_loop_extract_bars_supports_time_and_label_keys() -> None:
    bars = [
        {"time": "2026-12-03", "label": "2026-12-03", "open": 687.47, "high": 701.33, "low": 678.16, "close": 680.28},
        {"time": "2026-12-04", "label": "2026-12-04", "open": 670.60, "high": 674.91, "low": 644.26, "close": 654.85},
    ]
    out = decision_loop._extract_bars_after_date(bars, date(2026, 12, 4), date(2026, 12, 5))
    assert len(out) == 1
    assert out[0]["date"] == date(2026, 12, 4)
    assert out[0]["low"] == 644.26
    assert out[0]["close"] == 654.85


def test_digest_upgrades_filter_false_alarm_unify_price_fold_stale_compass_and_render_radar() -> None:
    from datetime import datetime

    pending_with_event = {
        "symbol": "SMH",
        "name": "VanEck Semiconductor ETF",
        "direction": "short",
        "status": "YELLOW_LOOSENING",
        "last_price": 440.79,
        "entry_price": 440.79,
        "tactical_stop_30m": 448.0,
        "unrealized_pnl_pct": 0.0,
        "red_alerts": [],
        "yellow_alerts": [
            {"code": "price_predates_stop_effective_ts", "message": "等待新K线"},
            {"code": "event_imminent", "message": "2天后 FOMC"},
        ],
        "upcoming_events": [
            {"date": "2026-12-09", "days_until": 2, "imminent": True, "title": "FOMC Rate Decision"}
        ],
        "observations_summary": {"daily_signal": "日线三卖确认", "intraday_30m_signal": "30m三卖确认"},
    }
    bz_watch = {
        "symbol": "BZ=F",
        "name": "布伦特原油",
        "direction_bias": "short",
        "last_price": 93.22,
        "fired_triggers": [],
        "trigger_results": [],
        "upcoming_events": [],
    }
    bz_decision = {
        "decision_id": "dec-bz",
        "symbol": "BZ=F",
        "decision_type": "WATCH",
        "direction": "short",
        "decided_at_utc": "2026-12-02T12:20:00Z",
        "frozen_snapshot": {"anchor_price": 96.48, "planned_entry": 89.15, "planned_stop": 97.12, "planned_target": 79.48},
        "checkpoints": [{"horizon_key": "live", "price_at_check": 91.63, "return_pct": 5.03}],
        "needs_review": False,
    }
    intel = {
        "sentinel": {"holdings": [pending_with_event], "watchlist": [bz_watch]},
        "macro_context": {"US10Y_Yield": {"last": 5.02, "chg_1d_pct": -1.06}},
        "compass_latest": {
            "created_at_utc": "2026-11-28T00:00:00Z",
            "result": {
                "regime_title": "旧罗盘标题",
                "macro_offense_posture": "selective",
                "regime_summary": "这是一段不应该在滞后时展开的长摘要",
                "directions": [{"rank": 1, "direction": "short", "title": "过期主线", "horizon": "1Q"}],
                "avoid_sectors": [{"sector": "过期规避板块"}],
            },
        },
        "scorecard": {"current_rule_generation": "gen-2"},
        "active_decisions": [bz_decision],
        "portfolio_summary": {},
        "refresh_status": {
            "completed_at_utc": "2026-12-06T22:27:03Z",
            "ok_count": 130,
            "total_targets": 130,
            "failed_count": 0,
        },
        "market_radar": [
            {
                "group": "commodities",
                "label": "大宗商品",
                "total_count": 4,
                "items": [{"symbol": "CU0", "direction": "short", "close": 74200.0, "ret_20d_pct": -2.1}],
            },
            {
                "group": "fx",
                "label": "外汇",
                "total_count": 5,
                "items": [{"symbol": "USDJPY=X", "direction": "long", "close": 154.2, "ret_20d_pct": 1.3}],
            },
        ],
        "collection_errors": [],
    }
    subject, plain, html_body = send_daily_digest.build_digest_content(
        intel=intel,
        now_cst=datetime(2026, 12, 7, 7, 15, tzinfo=send_daily_digest.CST),
    )
    assert "🚨持仓警报" not in subject
    assert "今日30秒结论:" in plain
    assert "96.48 → 93.22" in plain
    assert "91.63" not in plain
    assert "大宗商品(4): CU0" in plain
    assert "外汇(5): USDJPY=X" in plain
    assert "过期规避板块" not in plain
    assert "过期规避板块" not in html_body
    assert "已滞后9天，建议刷新" in plain
    assert "12-07 06:27 CST" in plain
    assert "跨资产新出日线买卖点雷达" in html_body
