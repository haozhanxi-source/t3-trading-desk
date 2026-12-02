"""Tests for the Forward Decision -> Counterfactual Verify -> Review -> Memory Loop."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import decision_loop as dl
import evolution_store as evo_store


def _make_bars(points: list[tuple[str, float, float, float, float]]) -> list[dict[str, Any]]:
    return [
        {"date": d, "open": o, "high": h, "low": l, "close": c}
        for d, o, h, l, c in points
    ]


def test_frozen_snapshot_is_immutable_in_store_and_sqlite_trigger(tmp_path: Path) -> None:
    db_path = str(tmp_path / "evo.db")
    rec = dl.record_decision(
        "BZ=F",
        "WATCH",
        direction="short",
        sector_theme="energy_crude",
        reason_tag="l2_no_30m_trigger",
        reason_summary="有条件偏空但当前继续观察，空头未放行",
        anchor_price=72.5,
        planned_entry=71.0,
        planned_stop=75.0,
        planned_target=64.0,
        decided_at_utc="2026-12-02T08:00:00+00:00",
        db_path=db_path,
    )
    assert rec["sample_regime"] == "oos_forward"
    assert rec["frozen_snapshot"]["anchor_price"] == 72.5
    assert rec["frozen_snapshot"]["unit_1r"] == 4.0  # |71.0 - 75.0|
    # Auto inline brief must have run and recorded baseline episodes/stats
    assert len(rec["recalled_episode_ids"]) >= 1
    assert isinstance(rec["pre_decision_stats"], dict)

    store = evo_store.get_evolution_store(db_path=db_path)
    with pytest.raises(ValueError, match="immutable"):
        store.update_decision(rec["decision_id"], frozen_snapshot={"tampered": True})

    # Direct SQLite UPDATE on frozen_snapshot_json must also abort via trigger
    conn = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="frozen_snapshot_json is immutable"):
            conn.execute(
                "UPDATE decision_ledger SET frozen_snapshot_json = ? WHERE decision_id = ?",
                (json.dumps({"tampered": True}), rec["decision_id"]),
            )
    finally:
        conn.close()


def test_no_trade_counterfactual_correct_restraint_vs_missed_big_move(tmp_path: Path) -> None:
    db_path = str(tmp_path / "evo.db")

    # Case 1: NO_TRADE short at 100, planned_stop=105 (1R=5). Price rallies to 108 -> correct_restraint
    d_restraint = dl.record_decision(
        "CL=F",
        "NO_TRADE",
        direction="short",
        sector_theme="energy_crude",
        reason_tag="l2_no_30m_trigger",
        reason_summary="日线偏空但30m未出卖点，放弃追空",
        anchor_price=100.0,
        planned_stop=105.0,
        planned_target=85.0,
        decided_at_utc="2026-12-02T08:00:00+00:00",
        db_path=db_path,
    )

    # Case 2: NO_TRADE long at 100, planned_stop=95 (1R=5). Price surges to 114 (+2.8R) without hitting 95 -> missed_big_move
    d_missed = dl.record_decision(
        "NVDA",
        "NO_TRADE",
        direction="long",
        sector_theme="us_semis_ai",
        reason_tag="crowded_or_extended",
        reason_summary="嫌位置高放弃入场",
        anchor_price=100.0,
        planned_stop=95.0,
        planned_target=115.0,
        decided_at_utc="2026-12-02T08:00:00+00:00",
        db_path=db_path,
    )

    def _fake_fetcher(sym: str) -> list[dict[str, Any]]:
        if sym == "CL=F":
            return _make_bars([
                ("2026-12-02", 100.0, 102.0, 99.0, 101.0),
                ("2026-12-05", 101.0, 108.0, 100.5, 107.0),
                ("2026-12-10", 107.0, 109.0, 105.0, 106.0),
            ])
        return _make_bars([
            ("2026-12-02", 100.0, 103.0, 98.5, 102.5),
            ("2026-12-06", 103.0, 114.0, 102.0, 113.0),
            ("2026-12-10", 113.0, 115.5, 111.0, 114.0),
        ])

    res = dl.verify_decisions(
        as_of_date="2026-12-10",
        db_path=db_path,
        price_fetcher=_fake_fetcher,
    )
    assert res["checked_count"] == 2
    assert res["pending_review_count"] == 2

    store = evo_store.get_evolution_store(db_path=db_path)
    r1 = store.get_decision(d_restraint["decision_id"])
    r2 = store.get_decision(d_missed["decision_id"])
    assert r1 is not None and r2 is not None
    assert r1["counterfactual_verdict"] == "correct_restraint"
    assert r1["needs_review"] is True
    assert r2["counterfactual_verdict"] == "missed_big_move"
    assert r2["needs_review"] is True

    # Review both and verify automatic episodic_memory distillation + re-recall
    rev1 = dl.review_decision(
        d_restraint["decision_id"],
        thesis_verdict="right",
        timing_execution_verdict="disciplined_pass",
        review_note="等待30m卖点未盲目追空，成功躲过逼空反弹。",
        db_path=db_path,
    )
    assert rev1["distilled_episode"] is not None
    assert rev1["distilled_episode"]["case_type"] == "trap_avoided"
    assert rev1["decision"]["needs_review"] is False

    rev2 = dl.review_decision(
        d_missed["decision_id"],
        thesis_verdict="right",
        timing_execution_verdict="over_conservative",
        review_note="主升离开段过度恐高放弃，错失近3R行情。",
        db_path=db_path,
    )
    assert rev2["distilled_episode"] is not None
    assert rev2["distilled_episode"]["case_type"] == "painful_postmortem"

    # Subsequent brief on NVDA should immediately recall the distilled painful episode & stats
    brief = dl.build_pre_decision_brief(
        "NVDA",
        sector_theme="us_semis_ai",
        direction="long",
        record_recall=True,
        db_path=db_path,
    )
    assert rev2["distilled_episode"]["episode_id"] in brief["recalled_episode_ids"]
    assert brief["historical_stats"]["missed_big_move_count"] == 1
    assert any("高危错题" in w for w in brief["warnings"])

    # Scorecard reflects 2D attribution matrix & cleared pending queue
    sc = dl.compute_decision_scorecard(oos_only=True, db_path=db_path)
    assert sc["total_decisions"] == 2
    assert sc["no_trade_metrics"]["correct_restraint"] == 1
    assert sc["no_trade_metrics"]["missed_big_move"] == 1
    assert sc["no_trade_metrics"]["restraint_accuracy_pct"] == 50.0
    assert sc["attribution_matrix_2d"]["right"]["disciplined_pass"] == 1
    assert sc["attribution_matrix_2d"]["right"]["over_conservative"] == 1
    assert sc["feedback_loop_metrics"]["distilled_episodes_count"] == 2
    assert sc["pending_review_count"] == 0


def test_watch_trigger_promotion_and_trade_win(tmp_path: Path) -> None:
    db_path = str(tmp_path / "evo.db")
    watch = dl.record_decision(
        "BZ=F",
        "WATCH",
        direction="short",
        sector_theme="energy_crude",
        reason_tag="waiting_trigger",
        reason_summary="布伦特原油有条件偏空，等待跌破70且30m出卖点",
        anchor_price=72.0,
        planned_entry=70.0,
        planned_stop=73.5,
        planned_target=63.0,
        trigger_conditions=["跌破70美元并确认30m三卖"],
        invalidation_conditions=["日线放量突破75美元"],
        decided_at_utc="2026-12-02T08:00:00+00:00",
        db_path=db_path,
    )

    def _fetcher_watch(_sym: str) -> list[dict[str, Any]]:
        return _make_bars([
            ("2026-12-02", 72.0, 72.5, 71.2, 71.8),
            ("2026-12-04", 71.5, 71.6, 69.5, 69.8),
        ])

    ver = dl.verify_decisions(as_of_date="2026-12-04", db_path=db_path, price_fetcher=_fetcher_watch)
    assert ver["pending_review_count"] == 1
    assert ver["pending_review_queue"][0]["counterfactual_verdict"] == "triggered_not_taken"
    assert ver["pending_review_queue"][0]["urgent"] is True

    # Promote WATCH into TRADE
    trade = dl.record_decision(
        "BZ=F",
        "TRADE",
        direction="short",
        sector_theme="energy_crude",
        reason_tag="thesis_aligned_entry",
        reason_summary="按计划跌破70且30m确认卖点入场做空",
        anchor_price=69.8,
        planned_entry=69.8,
        planned_stop=73.3,
        planned_target=62.8,
        parent_decision_id=watch["decision_id"],
        decided_at_utc="2026-12-04T09:00:00+00:00",
        db_path=db_path,
    )
    store = evo_store.get_evolution_store(db_path=db_path)
    parent_after = store.get_decision(watch["decision_id"])
    assert parent_after is not None
    assert parent_after["status"] == "promoted_to_trade"
    assert parent_after["counterfactual_verdict"] == "watch_promoted"
    assert parent_after["needs_review"] is False

    # Trade hits target 62.8 -> trade_win
    def _fetcher_trade(_sym: str) -> list[dict[str, Any]]:
        return _make_bars([
            ("2026-12-04", 69.8, 70.5, 68.0, 68.5),
            ("2026-12-15", 66.0, 66.2, 62.0, 62.5),
        ])

    ver2 = dl.verify_decisions(
        decision_id=trade["decision_id"],
        as_of_date="2026-12-15",
        db_path=db_path,
        price_fetcher=_fetcher_trade,
    )
    t_after = store.get_decision(trade["decision_id"])
    assert t_after is not None
    assert t_after["counterfactual_verdict"] == "trade_win"
    assert t_after["needs_review"] is True
    assert ver2["pending_review_count"] == 1


def test_fastapi_decisions_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    db_path = tmp_path / "evo_api.db"
    monkeypatch.setenv("EVOLUTION_DB_PATH", str(db_path))

    import backend.app as backend_app

    client = TestClient(backend_app.app)

    # 1. Brief endpoint
    r_brief = client.post(
        "/api/decisions/brief",
        json={"symbol": "BZ=F", "sector_theme": "energy_crude", "direction": "short"},
    )
    assert r_brief.status_code == 200
    assert r_brief.json()["target"]["symbol"] == "BZ=F"

    # 2. Record endpoint (no live fetch for deterministic speed)
    r_rec = client.post(
        "/api/decisions",
        json={
            "symbol": "BZ=F",
            "decision_type": "NO_TRADE",
            "direction": "short",
            "sector_theme": "energy_crude",
            "reason_tag": "l2_no_30m_trigger",
            "reason_summary": "API 测试：30m 未出卖点",
            "anchor_price": 96.0,
            "planned_stop": 103.0,
            "planned_target": 82.0,
            "fetch_live": False,
        },
    )
    assert r_rec.status_code == 200
    dec_id = r_rec.json()["decision"]["decision_id"]
    assert r_rec.json()["scorecard"]["total_decisions"] == 1

    # 3. List & Get endpoints
    r_list = client.get("/api/decisions", params={"decision_type": "NO_TRADE"})
    assert r_list.status_code == 200
    assert r_list.json()["count"] == 1
    r_get = client.get(f"/api/decisions/{dec_id}")
    assert r_get.status_code == 200
    assert r_get.json()["decision"]["decision_id"] == dec_id

    # 4. Review endpoint -> distills episode
    r_rev = client.post(
        f"/api/decisions/{dec_id}/review",
        json={
            "thesis_verdict": "right",
            "timing_execution_verdict": "disciplined_pass",
            "review_note": "API 复盘沉淀经验",
            "distill_episode": True,
        },
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["distilled_episode"] is not None
    assert r_rev.json()["scorecard"]["feedback_loop_metrics"]["distilled_episodes_count"] == 1

    # 5. Scorecard endpoint
    r_sc = client.get("/api/decisions/scorecard")
    assert r_sc.status_code == 200
    assert r_sc.json()["total_decisions"] == 1


def test_hit_entry_respects_breakdown_and_breakout_direction(tmp_path: Path) -> None:
    db_path = str(tmp_path / "evo_entry.db")
    # Short breakdown watch: anchor=72.0, planned_entry=70.0; bar 71.2..72.5 must NOT trigger
    watch_short = dl.record_decision(
        "BZ=F",
        "WATCH",
        direction="short",
        anchor_price=72.0,
        planned_entry=70.0,
        planned_stop=75.0,
        planned_target=64.0,
        decided_at_utc="2026-12-02T09:00:00+00:00",
        db_path=db_path,
    )
    dl.verify_decisions(
        decision_id=watch_short["decision_id"],
        as_of_date="2026-12-03",
        db_path=db_path,
        price_fetcher=lambda _s: _make_bars([("2026-12-02", 72.0, 72.5, 71.2, 71.8)]),
    )
    store = evo_store.get_evolution_store(db_path=db_path)
    after_no_hit = store.get_decision(watch_short["decision_id"])
    assert after_no_hit is not None
    assert after_no_hit["counterfactual_verdict"] == "pending"
    assert after_no_hit["needs_review"] is False

    # Long breakout watch: anchor=100.0, planned_entry=105.0; bar 99..101 must NOT trigger
    watch_long = dl.record_decision(
        "NVDA",
        "WATCH",
        direction="long",
        anchor_price=100.0,
        planned_entry=105.0,
        planned_stop=96.0,
        planned_target=115.0,
        decided_at_utc="2026-12-02T09:00:00+00:00",
        db_path=db_path,
    )
    dl.verify_decisions(
        decision_id=watch_long["decision_id"],
        as_of_date="2026-12-03",
        db_path=db_path,
        price_fetcher=lambda _s: _make_bars([("2026-12-02", 100.0, 101.0, 99.0, 100.5)]),
    )
    after_long = store.get_decision(watch_long["decision_id"])
    assert after_long is not None
    assert after_long["counterfactual_verdict"] == "pending"
    assert after_long["needs_review"] is False


def test_3d_accountability_empty_ledger_never_passes(tmp_path: Path) -> None:
    db_path = str(tmp_path / "evo_empty.db")
    sc = dl.compute_decision_scorecard(oos_only=True, db_path=db_path)
    acc = sc["accountability_3d"]
    assert acc["overall_status"] != "pass"
    assert acc["overall_grade"] == "D"
    assert acc["dimensions"]["idle_opportunity"]["zero_output_warning"] is True


def test_under_capture_and_auto_proposal_dedup_and_challenges(tmp_path: Path) -> None:
    db_path = str(tmp_path / "evo_cap.db")

    # Record 2 winning TRADE decisions where MFE reached +3.0R but user only captured +0.8R (< 45%)
    t1 = dl.record_decision(
        "NVDA",
        "TRADE",
        direction="long",
        sector_theme="us_semis_ai",
        anchor_price=100.0,
        planned_entry=100.0,
        planned_stop=95.0,
        planned_target=120.0,
        decided_at_utc="2026-12-02T08:00:00+00:00",
        db_path=db_path,
    )
    t2 = dl.record_decision(
        "AVGO",
        "TRADE",
        direction="long",
        sector_theme="us_semis_ai",
        anchor_price=100.0,
        planned_entry=100.0,
        planned_stop=95.0,
        planned_target=120.0,
        decided_at_utc="2026-12-03T08:00:00+00:00",
        db_path=db_path,
    )

    def _surge_fetcher(_sym: str) -> list[dict[str, Any]]:
        return _make_bars([
            ("2026-12-02", 100.0, 102.0, 99.0, 101.0),
            ("2026-12-05", 101.0, 115.0, 100.5, 114.0),  # MFE = +15 / 5 = 3.0R
            ("2026-12-08", 114.0, 116.0, 112.0, 115.0),
        ])

    dl.verify_decisions(as_of_date="2026-12-08", db_path=db_path, price_fetcher=_surge_fetcher)

    r1 = dl.review_decision(
        t1["decision_id"],
        thesis_verdict="right",
        timing_execution_verdict="shaken_out",
        realized_r=0.8,
        review_note="过早移保本被洗出",
        db_path=db_path,
    )
    assert r1["decision"]["realized_r"] == 0.8
    assert r1["decision"]["capture_ratio"] is not None
    assert r1["decision"]["capture_ratio"] < 0.45

    r2 = dl.review_decision(
        t2["decision_id"],
        thesis_verdict="right",
        timing_execution_verdict="shaken_out",
        realized_r=0.9,
        review_note="再次在30m回调时过早下车",
        db_path=db_path,
    )
    # Auto-generated proposals must include under_capture + shaken_out bounded L4 keys, all in 'draft'
    store = evo_store.get_evolution_store(db_path=db_path)
    props = store.list_proposals(limit=50)
    prop_keys = {p["parameter_key"] for p in props}
    assert "l4.main_wave_handover_r" in prop_keys
    assert "l4.be_lock_trigger_r" in prop_keys
    assert "l4.stop_atr30m_min_band" in prop_keys
    assert all(p["status"] == "draft" for p in props)
    assert len(r2["auto_generated_proposals"]) >= 1

    # Re-running verify must NOT create duplicate proposals
    count_before = len(props)
    dl.verify_decisions(as_of_date="2026-12-09", db_path=db_path, price_fetcher=_surge_fetcher)
    assert len(store.list_proposals(limit=50)) == count_before

    # Scorecard reflects under_capture fail
    sc = dl.compute_decision_scorecard(oos_only=True, db_path=db_path)
    assert sc["accountability_3d"]["dimensions"]["under_capture"]["status"] == "fail"
    assert sc["accountability_3d"]["dimensions"]["under_capture"]["under_capture_count"] == 2
    assert sc["open_evolution_proposals_count"] == count_before

    # Pre-decision brief must surface evolution_challenges, and record freezes evolution_response
    brief = dl.build_pre_decision_brief("NVDA", direction="long", record_recall=False, db_path=db_path)
    assert any(c["dimension"] == "under_capture" for c in brief["evolution_challenges"])

    t3 = dl.record_decision(
        "NVDA",
        "TRADE",
        direction="long",
        anchor_price=115.0,
        planned_stop=110.0,
        planned_target=130.0,
        evolution_response="本次1.6R后切换日线中枢防守，不提前移动保本。",
        decided_at_utc="2026-12-09T08:00:00+00:00",
        db_path=db_path,
    )
    assert t3["frozen_snapshot"]["evolution_response"] == "本次1.6R后切换日线中枢防守，不提前移动保本。"
    assert len(t3["frozen_snapshot"]["evolution_challenges_seen"]) >= 1


def test_rule_generation_ab_comparison_and_regime_drift(tmp_path: Path) -> None:
    db_path = str(tmp_path / "evo_gen_drift.db")
    store = evo_store.get_evolution_store(db_path=db_path)

    # Gen-0: 2 strong wins (+2.5R each)
    for idx, day in enumerate(("2026-12-02", "2026-12-03"), start=1):
        d = dl.record_decision(
            f"WIN{idx}",
            "TRADE",
            direction="long",
            anchor_price=100.0,
            planned_stop=95.0,
            planned_target=115.0,
            decided_at_utc=f"{day}T08:00:00+00:00",
            db_path=db_path,
        )
        dl.review_decision(
            d["decision_id"],
            thesis_verdict="right",
            timing_execution_verdict="right",
            realized_r=2.5,
            counterfactual_override="trade_win",
            review_note="主升完整吃满",
            distill_episode=False,
            db_path=db_path,
        )

    # Apply 1 proposal through proper draft -> applied lifecycle -> advances rule_generation to gen-1
    store.upsert_proposal(
        {
            "proposal_id": "prop_gen1_test",
            "target_layer": "L4",
            "category": "l4_geometry",
            "title": "Test applied rule",
            "rationale": "Advance to gen-1",
            "parameter_key": "l4.main_wave_handover_r",
            "current_value": 2.0,
            "proposed_value": 1.6,
            "status": "draft",
        }
    )
    store.transition_proposal(
        "prop_gen1_test",
        expected_statuses=("draft",),
        new_status="applied",
        patch={
            "approved_at_utc": "2026-12-04T00:00:00+00:00",
            "applied_at_utc": "2026-12-04T00:00:00+00:00",
        },
    )

    # Gen-1: 3 consecutive losses (-1.0R each) -> triggers regime_drift_warning & shows gen-0 vs gen-1 delta
    for idx, day in enumerate(("2026-12-05", "2026-12-06", "2026-12-07"), start=1):
        d = dl.record_decision(
            f"LOSS{idx}",
            "TRADE",
            direction="long",
            anchor_price=100.0,
            planned_stop=95.0,
            planned_target=115.0,
            decided_at_utc=f"{day}T08:00:00+00:00",
            db_path=db_path,
        )
        assert d["rule_generation"] == "gen-1"
        dl.review_decision(
            d["decision_id"],
            thesis_verdict="wrong",
            timing_execution_verdict="too_early",
            realized_r=-1.0,
            counterfactual_override="trade_loss",
            review_note="逻辑证伪止损",
            distill_episode=False,
            db_path=db_path,
        )

    sc = dl.compute_decision_scorecard(oos_only=True, db_path=db_path)
    assert sc["current_rule_generation"] == "gen-1"
    gen_cmp = sc["generation_comparison"]
    assert [g["generation"] for g in gen_cmp["generations"]] == ["gen-0", "gen-1"]
    assert gen_cmp["delta_vs_prev"]["from_generation"] == "gen-0"
    assert gen_cmp["delta_vs_prev"]["to_generation"] == "gen-1"
    assert gen_cmp["delta_vs_prev"]["delta_avg_r"] == -3.5

    # Also verify regime_drift_warning detects sharp recent degradation when recent window < full baseline
    # Add 2 more losses so recent 5 are all losses (-1.0R) while baseline includes the 2 early +2.5R wins
    for idx, day in enumerate(("2026-12-08", "2026-12-09"), start=4):
        d = dl.record_decision(
            f"LOSS{idx}",
            "TRADE",
            direction="long",
            anchor_price=100.0,
            planned_stop=95.0,
            planned_target=115.0,
            decided_at_utc=f"{day}T08:00:00+00:00",
            db_path=db_path,
        )
        dl.review_decision(
            d["decision_id"],
            thesis_verdict="wrong",
            timing_execution_verdict="too_early",
            realized_r=-1.0,
            counterfactual_override="trade_loss",
            review_note="环境切换连亏",
            distill_episode=False,
            db_path=db_path,
        )

    sc2 = dl.compute_decision_scorecard(oos_only=True, db_path=db_path)
    drift = sc2["regime_drift_warning"]
    assert drift["active"] is True
    assert drift["severity"] in ("warn", "alert")
    assert len(drift["signals"]) >= 1



