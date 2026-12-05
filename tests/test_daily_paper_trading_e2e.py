"""End-to-end multi-day automated paper-trading lifecycle test.

Drives the full autonomous loop on an isolated tmp_path workspace:
  Day 1: Brief -> Admission -> Open Paper Position -> Freeze TRADE + WATCH Decisions
  Day 2: Live Price Verification (with real `time`/`label` fetcher bar shape) ->
         WATCH Trigger Hit -> Review & Episodic Memory Distillation -> Chanlun Trail Stop
  Day 3: RED_EXIT Holding Alert -> Upgraded Morning Digest (Equity + RED Alert + Active
         Decisions + Heartbeat) -> Close Position -> Final Verify, Review & Scorecard
"""

from __future__ import annotations

import pathlib
import sys
from datetime import date, datetime, timedelta, timezone

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
for _p in (str(REPO_ROOT), str(REPO_ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import decision_loop
import portfolio_manager as pm
import send_daily_digest


def test_full_multiday_paper_trading_lifecycle(tmp_path: pathlib.Path) -> None:
    pdir = str(tmp_path / "portfolio")
    evo_db = str(tmp_path / "evolution" / "evolution.db")
    research_root = str(tmp_path / "research")
    pathlib.Path(research_root).mkdir(parents=True, exist_ok=True)

    # ---------- Day 1: Init portfolio, run pre-decision brief, open SMH short, freeze TRADE + WATCH ----------
    pm.init_portfolio(portfolio_dir=pdir, equity=1_000_000.0, base_currency="USD")

    brief = decision_loop.build_pre_decision_brief(
        symbol="SMH",
        direction="short",
        sector_theme="us_semis_ai",
        db_path=evo_db,
    )
    assert "recalled_episode_ids" in brief

    admission = pm.check_sector_slot_admission(
        positions=pm.load_positions(portfolio_dir=pdir),
        account=pm.load_account(portfolio_dir=pdir),
        sector_theme="us_semis_ai",
        symbol="SMH",
        new_risk_amount=6034.77,
        leader_role="sole_leader",
        macro_factors=["us_hawkish_rates_5pct"],
    )
    assert admission["allowed"] is True

    opened = pm.open_position(
        symbol="SMH",
        asset_class="us_stock_or_etf",
        direction="short",
        sector_theme="us_semis_ai",
        leader_role="sole_leader",
        entry_price=440.79,
        tactical_stop_30m=448.0,
        structural_stop_daily=473.93,
        target_price=390.0,
        quantity=837,
        fx_to_account=1.0,
        macro_factors=["us_hawkish_rates_5pct"],
        notes="E2E pilot short on dual 3rd sell",
        portfolio_dir=pdir,
    )
    pos_id = opened["position"]["position_id"]
    assert opened["position"]["status"] == "open"

    day1 = date(2026, 12, 3)
    day2 = day1 + timedelta(days=1)
    day3 = day1 + timedelta(days=2)

    trade_dec = decision_loop.record_decision(
        symbol="SMH",
        market="US_STOCK",
        asset_class="us_stock_or_etf",
        sector_theme="us_semis_ai",
        direction="short",
        decision_type="TRADE",
        confidence="high",
        anchor_price=440.79,
        planned_entry=440.79,
        planned_stop=448.0,
        planned_target=390.0,
        reason_tag="davis_double_kill_dual_3rd_sell",
        reason_summary="Daily + 30m 3rd sell resonance",
        thesis_summary="High rates + AI CapEx deceleration",
        linked_position_id=pos_id,
        decided_at_utc=f"{day1.isoformat()}T13:00:00+00:00",
        db_path=evo_db,
        research_root=research_root,
    )
    watch_dec = decision_loop.record_decision(
        symbol="PWR",
        market="US_STOCK",
        asset_class="us_stock_or_etf",
        sector_theme="us_power_grid",
        direction="long",
        decision_type="WATCH",
        confidence="medium",
        anchor_price=680.28,
        planned_entry=659.0,
        planned_stop=608.0,
        planned_target=788.0,
        reason_tag="chase_risk_rr_below_2p5",
        reason_summary="Wait for pullback to ZG=659",
        thesis_summary="Grid bottleneck leader",
        decided_at_utc=f"{day1.isoformat()}T13:00:00+00:00",
        db_path=evo_db,
        research_root=research_root,
    )

    # ---------- Day 2: Verify with live `time`/`label` bars, trail SMH stop, review triggered PWR WATCH ----------
    def day2_fetcher(sym: str):
        if sym == "SMH":
            return [
                {"time": day1.isoformat(), "label": day1.isoformat(), "open": 442.0, "high": 445.0, "low": 438.0, "close": 440.79},
                {"time": day2.isoformat(), "label": day2.isoformat(), "open": 440.0, "high": 441.0, "low": 420.0, "close": 422.0},
            ]
        if sym == "PWR":
            return [
                {"time": day1.isoformat(), "label": day1.isoformat(), "open": 685.0, "high": 690.0, "low": 675.0, "close": 680.28},
                {"time": day2.isoformat(), "label": day2.isoformat(), "open": 670.0, "high": 672.0, "low": 650.0, "close": 654.85},
            ]
        return []

    v2 = decision_loop.verify_decisions(
        as_of_date=day2,
        db_path=evo_db,
        portfolio_dir=pdir,
        research_root=research_root,
        price_fetcher=day2_fetcher,
    )
    assert v2["checked_count"] == 2
    assert v2["pending_review_count"] == 1
    assert v2["pending_review_queue"][0]["decision_id"] == watch_dec["decision_id"]
    assert v2["pending_review_queue"][0]["counterfactual_verdict"] == "triggered_not_taken"

    # Tighten SMH stop via Chanlun 30m structure high to 435.0 (locking profit!)
    trailed = pm.trail_stop(
        position_id=pos_id,
        new_stop_30m=435.0,
        reason="New 30m lower high structure at 435.0",
        portfolio_dir=pdir,
    )
    assert trailed["position"]["tactical_stop_30m"] == 435.0
    assert trailed["position"]["current_open_risk_amount"] == 0.0
    assert trailed["position"]["locked_profit_amount"] > 0

    # Review triggered PWR WATCH decision and clear pending queue
    reviewed_watch = decision_loop.review_decision(
        decision_id=watch_dec["decision_id"],
        thesis_verdict="right",
        timing_execution_verdict="over_conservative",
        review_note="Pullback hit 659 as planned; daily top fractal prevented entry, wait for bottom fractal.",
        distill_episode=True,
        db_path=evo_db,
    )
    assert reviewed_watch["decision"]["status"] == "reviewed"
    assert reviewed_watch["distilled_episode"] is not None

    # ---------- Day 3: Digest surfaces RED_EXIT + Active Decisions + Heartbeat; close SMH & verify scorecard ----------
    active_after_day2 = [
        d
        for d in decision_loop.evo_store.get_evolution_store(evo_db).list_decisions(include_checkpoints=True, limit=50)
        if d["status"] in {"open", "tracking", "verified"}
    ]
    assert len(active_after_day2) == 1
    assert active_after_day2[0]["symbol"] == "SMH"

    now_utc = datetime(2026, 12, 5, 23, 15, tzinfo=timezone.utc)
    intel = {
        "sentinel": {
            "holdings": [
                {
                    "symbol": "SMH",
                    "name": "VanEck Semiconductor ETF",
                    "direction": "short",
                    "status": "RED_EXIT",
                    "action_headline": "30m 收盘站上移动止损位 435.0，立即止盈撤离",
                    "last_price": 436.5,
                    "entry_price": 440.79,
                    "tactical_stop_30m": 435.0,
                    "unrealized_pnl_pct": 0.97,
                    "red_alerts": [{"code": "stop_breached", "message": "触发 30m 结构移动止损 435.0"}],
                    "yellow_alerts": [],
                    "campaign_status": {"unrealized_r": 0.59},
                    "observations_summary": {
                        "daily_signal": "日线三卖延续 | 日线首中枢三卖确认(ZD=554.66)",
                        "intraday_30m_signal": "30分钟反抽突破435.0 | 30分钟底分型向上笔确认",
                    },
                }
            ],
            "watchlist": [],
        },
        "macro_context": {"US10Y_Yield": {"last": 5.02, "chg_1d_pct": -1.06}},
        "compass_latest": None,
        "scorecard": decision_loop.compute_decision_scorecard(db_path=evo_db, oos_only=True),
        "active_decisions": active_after_day2,
        "portfolio_summary": pm.summarize_portfolio(portfolio_dir=pdir),
        "refresh_status": {
            "completed_at_utc": "2026-12-05T22:27:00Z",
            "ok_count": 130,
            "total_targets": 130,
            "failed_count": 0,
        },
        "collection_errors": [],
    }
    subject, plain, html_body = send_daily_digest.build_digest_content(
        intel=intel,
        now_cst=now_utc.astimezone(send_daily_digest.CST),
    )
    assert "🚨持仓警报1条" in subject
    assert "USD 1,000,000.00" in plain
    assert "[持仓 RED] SMH" in plain
    assert "活跃前瞻决策追踪 (1 笔)" in plain
    assert "[TRADE·做空] SMH" in plain
    assert "自动化心跳: 全池刷新 130/130" in plain
    assert "活跃前瞻决策追踪（1 笔）" in html_body
    assert "全池刷新 130/130" in html_body

    # Execute simulated close at trailing stop 435.0
    closed = pm.close_position(
        position_id=pos_id,
        exit_price=435.0,
        exit_reason="Triggered 30m Chanlun trailing stop 435.0",
        exit_category="trailing_stop",
        portfolio_dir=pdir,
    )
    assert closed["position"]["status"] == "closed"
    assert closed["position"]["realized_pnl"] > 0
    expected_r = round(closed["position"]["r_multiple"], 2)
    assert expected_r > 0

    # Verify closed TRADE -> review -> check final OOS scorecard
    def day3_fetcher(sym: str):
        if sym == "SMH":
            return day2_fetcher("SMH") + [
                {"time": day3.isoformat(), "label": day3.isoformat(), "open": 425.0, "high": 438.0, "low": 424.0, "close": 436.5}
            ]
        return day2_fetcher(sym)

    v3 = decision_loop.verify_decisions(
        as_of_date=day3,
        db_path=evo_db,
        portfolio_dir=pdir,
        research_root=research_root,
        price_fetcher=day3_fetcher,
    )
    assert v3["pending_review_count"] == 1
    assert v3["pending_review_queue"][0]["decision_id"] == trade_dec["decision_id"]

    decision_loop.review_decision(
        decision_id=trade_dec["decision_id"],
        thesis_verdict="right",
        timing_execution_verdict="right",
        realized_r=expected_r,
        review_note="Clean Chanlun trailing exit locking profit.",
        distill_episode=True,
        db_path=evo_db,
    )

    sc = decision_loop.compute_decision_scorecard(db_path=evo_db, oos_only=True)
    assert sc["trade_metrics"]["resolved"] == 1
    assert sc["trade_metrics"]["wins"] == 1
    assert sc["trade_metrics"]["win_rate_pct"] == 100.0
    assert sc["feedback_loop_metrics"]["distilled_episodes_count"] >= 2
    assert sc["pending_review_count"] == 0
    assert sc["accountability_3d"]["dimensions"]["loss"]["status"] == "pass"
    # Exiting at +0.80R after +2.88R MFE rightly triggers the under-capture accountability check (<45%)
    assert sc["accountability_3d"]["dimensions"]["under_capture"]["under_capture_count"] == 1
