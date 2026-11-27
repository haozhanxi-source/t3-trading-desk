"""Comprehensive offline unit & integration tests for the Three-Ring Self-Evolving Investment System.

Covers:
  1. L0 Constitutional Immutability & Survival Gates.
  2. Inner Ring: Signed 30d/90d/180d outcome backfill, stop-hit sequencing, no-lookahead,
     benchmark alpha, Track C opportunity persistence, and L3 Brier score calculation.
  3. Decoupled L0-L4 Evolution Scorecard & Attribution analytics.
  4. Middle Ring: Episodic memory seeding idempotency, strict anti-anchoring L1 sanitization,
     deterministic L1/L3 retrieval, recall counters, and closed-trade distillation.
  5. Outer Ring: Cross-symbol blind-spot detection thresholds and human-gated proposal lifecycle
     (draft -> verified -> approved -> applied -> rolled_back) with parameter override rollback.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import episodic_memory as em
from scripts import evolution_engine as ee
from scripts import evolution_proposals as ep
from scripts import evolution_store as es
from scripts import portfolio_manager as pm

# ---------------------------------------------------------------------------
# Deterministic Helpers
# ---------------------------------------------------------------------------


def _make_daily_bars(
    start_date: str,
    closes: list[float],
    *,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    opens: list[float] | None = None,
) -> list[dict[str, Any]]:
    """Generate consecutive daily OHLC bars starting from ``start_date`` (inclusive)."""
    start_dt = date.fromisoformat(start_date)
    bars: list[dict[str, Any]] = []
    for idx, close_v in enumerate(closes):
        cur_dt = start_dt + timedelta(days=idx)
        open_v = opens[idx] if opens is not None else close_v
        high_v = highs[idx] if highs is not None else max(open_v, close_v)
        low_v = lows[idx] if lows is not None else min(open_v, close_v)
        bars.append(
            {
                "date": cur_dt.isoformat(),
                "open": float(open_v),
                "high": float(high_v),
                "low": float(low_v),
                "close": float(close_v),
            }
        )
    return bars


def _make_linear_bars(
    start_date: str,
    days: int,
    start_price: float,
    end_price: float,
    *,
    wiggle: float = 0.0,
) -> list[dict[str, Any]]:
    """Build ``days + 1`` daily bars interpolating linearly from start_price to end_price."""
    closes = [
        start_price + (end_price - start_price) * (i / max(1, days))
        for i in range(days + 1)
    ]
    highs = [c + wiggle for c in closes]
    lows = [max(0.01, c - wiggle) for c in closes]
    return _make_daily_bars(start_date, closes, highs=highs, lows=lows)


def _open_and_close_trade(
    portfolio_dir: str,
    *,
    symbol: str,
    sector_theme: str,
    entry_price: float,
    stop_price: float,
    exit_price: float,
    quantity: float,
    campaign_1r_amount: float,
    attribution_tag: str,
    direction: str = "long",
    exit_category: str = "manual",
    exit_reason: str = "test exit",
    lesson_note: str = "test lesson",
) -> dict[str, Any]:
    opened = pm.open_position(
        symbol=symbol,
        direction=direction,
        sector_theme=sector_theme,
        entry_price=entry_price,
        tactical_stop_30m=stop_price,
        quantity=quantity,
        campaign_1r_amount=campaign_1r_amount,
        portfolio_dir=portfolio_dir,
    )
    pid = opened["position"]["position_id"]
    closed = pm.close_position(
        pid,
        exit_price=exit_price,
        exit_reason=exit_reason,
        exit_category=exit_category,
        attribution_tag=attribution_tag,
        lesson_note=lesson_note,
        portfolio_dir=portfolio_dir,
    )
    return closed["position"]


# ---------------------------------------------------------------------------
# 1. L0 Immutability & Survival Gates
# ---------------------------------------------------------------------------


class TestL0ImmutabilityAndSurvivalGates:
    def test_l0_constitutional_invariants_has_all_seven_rules(self) -> None:
        assert len(es.L0_CONSTITUTIONAL_INVARIANTS) == 7
        ids = {item["id"] for item in es.L0_CONSTITUTIONAL_INVARIANTS}
        expected = {
            "l0_max_dd_veto",
            "l0_a_share_long_only",
            "l0_no_averaging_down",
            "l0_single_sector_leader",
            "l0_no_mean_reversion",
            "l0_dual_timeframe_separation",
            "l0_human_gate_for_rules",
        }
        assert ids == expected
        for item in es.L0_CONSTITUTIONAL_INVARIANTS:
            assert item["enforcement"] == "hard_veto"
            assert item["title"].strip()
            assert item["rule"].strip()

    @pytest.mark.parametrize("bad_layer", ["L0", "l0", " l0 "])
    def test_create_proposal_rejects_l0_target_layer(
        self, tmp_path: Path, bad_layer: str
    ) -> None:
        db_file = str(tmp_path / "evo.db")
        with pytest.raises(ValueError, match="L0 constitutional invariants are immutable"):
            ep.create_proposal(
                target_layer=bad_layer,
                category="l4_geometry",
                title="Try modifying L0",
                rationale="Should always be rejected by constitutional guard.",
                parameter_key="l4.min_rr_floor",
                proposed_value=2.5,
                db_path=db_file,
            )

        store = es.get_evolution_store(db_file)
        with pytest.raises(ValueError, match="L0 constitutional invariants are immutable"):
            store.upsert_proposal(
                {
                    "target_layer": bad_layer,
                    "title": "Direct store bypass attempt",
                    "parameter_key": "l4.min_rr_floor",
                }
            )

    @pytest.mark.parametrize(
        "forbidden_kw",
        [
            "a_share_short",
            "disable_stop_loss",
            "average_down_on_loss",
            "enable_rsi_mean_reversion",
            "remove_max_dd_veto",
            "bypass_leader_exclusivity",
        ],
    )
    def test_create_proposal_rejects_forbidden_l0_keywords_even_on_l4(
        self, tmp_path: Path, forbidden_kw: str
    ) -> None:
        db_file = str(tmp_path / "evo.db")
        # Keyword in parameter_key
        with pytest.raises(ValueError, match="L0 constitutional invariants are immutable"):
            ep.create_proposal(
                target_layer="L4",
                category="l4_geometry",
                title="Normal title",
                rationale="Normal rationale that looks harmless.",
                parameter_key=f"l4.{forbidden_kw}",
                proposed_value=1.0,
                db_path=db_file,
            )
        # Keyword in title
        with pytest.raises(ValueError, match="L0 constitutional invariants are immutable"):
            ep.create_proposal(
                target_layer="L4",
                category="l4_geometry",
                title=f"Proposal to {forbidden_kw} during drawdowns",
                rationale="Normal rationale that looks harmless.",
                parameter_key="l4.min_rr_floor",
                proposed_value=2.5,
                db_path=db_file,
            )
        # Keyword in rationale
        with pytest.raises(ValueError, match="L0 constitutional invariants are immutable"):
            ep.create_proposal(
                target_layer="L4",
                category="l4_geometry",
                title="Adjust RR floor",
                rationale=f"We should {forbidden_kw.replace('_', ' ')} to boost win rate.",
                parameter_key="l4.min_rr_floor",
                proposed_value=2.5,
                db_path=db_file,
            )

    def test_create_proposal_rejects_out_of_bounds_parameters(self, tmp_path: Path) -> None:
        db_file = str(tmp_path / "evo.db")
        # Below min bound (min is 2.2)
        with pytest.raises(ValueError, match="outside allowed bounds"):
            ep.create_proposal(
                target_layer="L4",
                category="l4_geometry",
                title="Lower RR floor too far",
                rationale="Lowering RR floor below constitutional tolerance.",
                parameter_key="l4.min_rr_floor",
                proposed_value=1.1,
                db_path=db_file,
            )
        # Above max bound (max is 3.2)
        with pytest.raises(ValueError, match="outside allowed bounds"):
            ep.create_proposal(
                target_layer="L4",
                category="l4_geometry",
                title="Raise RR floor too far",
                rationale="Raising RR floor above upper bound.",
                parameter_key="l4.min_rr_floor",
                proposed_value=5.0,
                db_path=db_file,
            )
        # Layer mismatch
        with pytest.raises(ValueError, match="belongs to layer"):
            ep.create_proposal(
                target_layer="L3",
                category="l3_indicator",
                title="Wrong layer for L4 param",
                rationale="Mismatched layer should fail validation.",
                parameter_key="l4.min_rr_floor",
                proposed_value=2.6,
                db_path=db_file,
            )

    def test_scorecard_l0_survival_gates_healthy_caution_and_breach(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio")
        db_file = str(tmp_path / "evo.db")
        pm.init_portfolio(
            portfolio_dir=pdir,
            equity=100_000.0,
            base_currency="USD",
            default_risk_per_trade_pct=1.0,
        )

        # 1. Healthy state: one winning trade, 0% drawdown, 0 discipline breaches
        _open_and_close_trade(
            pdir,
            symbol="PWR",
            sector_theme="power_grid",
            entry_price=100.0,
            stop_price=95.0,
            exit_price=115.0,
            quantity=100,
            campaign_1r_amount=1_000.0,
            attribution_tag="full_main_wave_ride",
        )
        healthy = ee.compute_evolution_scorecard(portfolio_dir=pdir, db_path=db_file)
        gates = healthy["l0_survival_gates"]
        assert gates["overall_passed"] is True
        assert gates["status"] == "pass"
        assert gates["max_drawdown_pct"] == 0.0
        assert gates["discipline_breach_count"] == 0
        assert gates["concentration_ok"] is True
        assert gates["veto_reasons"] == []

        # 2. Discipline breach -> flags caution with non-empty veto_reasons
        _open_and_close_trade(
            pdir,
            symbol="NVDA",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            stop_price=95.0,
            exit_price=96.0,
            quantity=100,
            campaign_1r_amount=1_000.0,
            attribution_tag="discipline_rule_breach",
        )
        caution = ee.compute_evolution_scorecard(portfolio_dir=pdir, db_path=db_file)
        assert caution["l0_survival_gates"]["discipline_breach_count"] == 1
        assert caution["l0_survival_gates"]["status"] == "caution"
        assert any("discipline_rule_breach" in r for r in caution["l0_survival_gates"]["veto_reasons"])

        # 3. Severe gap-down loss pushing max drawdown > 20% -> hard breach
        _open_and_close_trade(
            pdir,
            symbol="AMD",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            stop_price=98.0,
            exit_price=40.0,  # -$24,000 gap loss on 400 shares -> >23% drawdown from 101.5k peak
            quantity=400,
            campaign_1r_amount=1_000.0,
            attribution_tag="l3_thesis_falsified",
        )
        breached = ee.compute_evolution_scorecard(portfolio_dir=pdir, db_path=db_file)
        bg = breached["l0_survival_gates"]
        assert bg["max_drawdown_pct"] > 20.0
        assert bg["overall_passed"] is False
        assert bg["status"] == "breach"
        assert any("20.0%" in r for r in bg["veto_reasons"])


# ---------------------------------------------------------------------------
# 2. Inner Ring — Signed 30d/90d/180d Outcome Backfill & No Lookahead
# ---------------------------------------------------------------------------


class TestInnerRingBackfill:
    def test_evaluate_price_path_long_winner_hits_3r_without_stop(self) -> None:
        # Anchor 100, stop 95 (1R = 5). Smooth rally to 118 (+3.6R) over 100 days.
        bars = _make_linear_bars("2025-01-01", 100, 100.0, 118.0, wiggle=0.5)
        res = ee.evaluate_price_path_horizons(
            bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=95.0,
            direction="long",
            horizons=(30, 90),
        )
        assert res["all_resolved"] is True
        h90 = res["horizons"]["90d"]
        assert h90["status"] == "resolved"
        assert h90["stop_hit_before_mfe"] is False
        assert h90["big_move_hit"] is True
        assert h90["return_pct"] > 15.0
        assert h90["r_multiple"] is not None and h90["r_multiple"] > 3.0
        assert h90["mfe_r"] is not None and h90["mfe_r"] > 3.0

    def test_evaluate_price_path_long_loser_stop_before_rally_preserves_negative_sign(
        self,
    ) -> None:
        # Day 0: 100, Day 1..15: drops to 92 (hits stop=95 on day 8),
        # Day 16..50: rallies to 116 (peak MFE after stop hit),
        # Day 51..90: fades back to 93 (negative close).
        closes = [100.0]
        for i in range(1, 16):
            closes.append(100.0 - 0.55 * i)  # down to ~91.75
        for i in range(1, 36):
            closes.append(91.75 + 0.70 * i)  # up to ~116.25
        for i in range(1, 41):
            closes.append(116.25 - 0.58 * i)  # down to ~93.05
        bars = _make_daily_bars("2025-01-01", closes)

        res = ee.evaluate_price_path_horizons(
            bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=95.0,
            direction="long",
            horizons=(30, 90),
        )
        h90 = res["horizons"]["90d"]
        assert h90["status"] == "resolved"
        assert h90["stop_hit_before_mfe"] is True
        # True signed negative return & R (never clamped to 0)
        assert h90["return_pct"] < -5.0
        assert h90["r_multiple"] is not None and h90["r_multiple"] < -1.0
        assert h90["mae_r"] is not None and h90["mae_r"] < -1.0

    def test_evaluate_price_path_short_winner_and_loser(self) -> None:
        # Short winner: anchor 100, stop 105 (1R = 5). Declines to 82 (+18%, +3.6R).
        down_bars = _make_linear_bars("2025-01-01", 95, 100.0, 81.0, wiggle=0.2)
        win_res = ee.evaluate_price_path_horizons(
            down_bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=105.0,
            direction="short",
            horizons=(30, 90),
        )
        h90_win = win_res["horizons"]["90d"]
        assert h90_win["stop_hit_before_mfe"] is False
        assert h90_win["big_move_hit"] is True
        assert h90_win["return_pct"] > 15.0
        assert h90_win["r_multiple"] is not None and h90_win["r_multiple"] > 3.0

        # Short loser: anchor 100, stop 105 (1R = 5). Rallies steadily to 112 (-12%, -2.4R).
        up_bars = _make_linear_bars("2025-01-01", 95, 100.0, 112.0, wiggle=0.0)
        lose_res = ee.evaluate_price_path_horizons(
            up_bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=105.0,
            direction="short",
            horizons=(30, 90),
        )
        h90_lose = lose_res["horizons"]["90d"]
        assert h90_lose["stop_hit_before_mfe"] is True
        assert h90_lose["return_pct"] < -10.0
        assert h90_lose["r_multiple"] is not None and h90_lose["r_multiple"] < -2.0

    def test_evaluate_price_path_horizon_status_and_no_lookahead(self) -> None:
        # 200 days of bars; huge spike occurs ONLY on day 60 (well after day 45 as_of_date).
        closes = [100.0 + (0.1 * i if i < 60 else 50.0) for i in range(201)]
        bars = _make_daily_bars("2025-01-01", closes)

        # Only 45 days elapsed after 2025-01-01
        res_45 = ee.evaluate_price_path_horizons(
            bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=95.0,
            direction="long",
            horizons=(30, 90, 180),
            as_of_date="2025-02-15",
        )
        assert res_45["all_resolved"] is False
        assert res_45["horizons"]["30d"]["status"] == "resolved"
        assert res_45["horizons"]["90d"]["status"] == "in_progress"
        assert res_45["horizons"]["180d"]["status"] == "in_progress"
        # Strict no-lookahead: day-60 +50% spike must NOT leak into 90d/180d MFE
        assert res_45["horizons"]["90d"]["mfe_pct"] < 10.0
        assert res_45["horizons"]["180d"]["end_close"] < 110.0

        # 0 days elapsed -> all horizons pending
        res_0 = ee.evaluate_price_path_horizons(
            bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=95.0,
            direction="long",
            horizons=(30, 90, 180),
            as_of_date="2025-01-01",
        )
        for h_key in ("30d", "90d", "180d"):
            assert res_0["horizons"][h_key]["status"] == "pending"
            assert res_0["horizons"][h_key]["bars_count"] == 0

    def test_evaluate_price_path_leader_alpha_against_benchmark(self) -> None:
        # Long: stock +20% over 90d, benchmark +8% over 90d -> leader_alpha_pct == +12.0
        stock_bars = _make_linear_bars("2025-01-01", 90, 100.0, 120.0)
        bm_bars = _make_linear_bars("2025-01-01", 90, 100.0, 108.0)
        res_long = ee.evaluate_price_path_horizons(
            stock_bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=95.0,
            direction="long",
            horizons=(90,),
            benchmark_bars=bm_bars,
        )
        h90 = res_long["horizons"]["90d"]
        assert h90["return_pct"] == pytest.approx(20.0, abs=1e-4)
        assert h90["benchmark_return_pct"] == pytest.approx(8.0, abs=1e-4)
        assert h90["leader_alpha_pct"] == pytest.approx(12.0, abs=1e-4)

        # Short: stock -15% (signed return +15%), benchmark -5% -> leader_alpha_pct == +10.0
        short_bars = _make_linear_bars("2025-01-01", 90, 100.0, 85.0)
        bm_down = _make_linear_bars("2025-01-01", 90, 100.0, 95.0)
        res_short = ee.evaluate_price_path_horizons(
            short_bars,
            anchor_date="2025-01-01",
            anchor_price=100.0,
            stop_price=105.0,
            direction="short",
            horizons=(90,),
            benchmark_bars=bm_down,
        )
        h90_s = res_short["horizons"]["90d"]
        assert h90_s["return_pct"] == pytest.approx(15.0, abs=1e-4)
        assert h90_s["benchmark_return_pct"] == pytest.approx(-5.0, abs=1e-4)
        assert h90_s["leader_alpha_pct"] == pytest.approx(10.0, abs=1e-4)

    def test_run_outcome_backfill_end_to_end_dry_run_and_brier_score(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio")
        db_file = str(tmp_path / "evo.db")
        empty_research = str(tmp_path / "empty_research")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")

        # Seed Track C opportunities
        opp_win = pm.log_opportunity(
            symbol="NVDA",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )
        opp_lose = pm.log_opportunity(
            symbol="AMD",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )
        opp_abs = pm.log_opportunity(
            symbol="INTC",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_abstention",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )

        # Seed L3 prediction ledger entries
        store = es.get_evolution_store(db_file)
        p_win = store.record_l3_prediction(
            {
                "prediction_id": "l3_nvda_r1",
                "symbol": "NVDA",
                "market": "US",
                "archive_revision": 1,
                "recorded_at_utc": "2025-01-01T00:00:00Z",
                "direction_bias": "long",
                "confidence": "high",
                "predicted_prob": 0.80,
                "anchor_price": 100.0,
                "benchmark_symbol": "SMH",
            }
        )
        p_lose = store.record_l3_prediction(
            {
                "prediction_id": "l3_amd_r1",
                "symbol": "AMD",
                "market": "US",
                "archive_revision": 1,
                "recorded_at_utc": "2025-01-01T00:00:00Z",
                "direction_bias": "long",
                "confidence": "medium",
                "predicted_prob": 0.65,
                "anchor_price": 100.0,
                "benchmark_symbol": "SMH",
            }
        )

        price_map = {
            "NVDA": _make_linear_bars("2025-01-01", 190, 100.0, 140.0),
            "AMD": _make_linear_bars("2025-01-01", 190, 100.0, 75.0),
            "INTC": _make_linear_bars("2025-01-01", 190, 100.0, 80.0),
            "SMH": _make_linear_bars("2025-01-01", 190, 100.0, 115.0),
        }

        def _fetcher(sym: str) -> list[dict[str, Any]]:
            return price_map[sym]

        # 1. dry_run=True must NOT mutate opportunities, predictions, or backfill_runs
        dry_res = ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=_fetcher,
            dry_run=True,
            as_of_date="2025-07-15",
            research_root=empty_research,
        )
        assert dry_res["opportunities_checked"] == 3
        assert dry_res["opportunities_updated"] == 3
        assert dry_res["predictions_checked"] == 2
        assert dry_res["predictions_updated"] == 2
        assert dry_res["errors_count"] == 0
        assert store.list_backfill_runs() == []
        for opp in pm.load_opportunities(portfolio_dir=pdir):
            assert not opp.get("backfill")
        for pred in store.list_l3_predictions():
            assert pred["brier_score_90d"] is None

        # 2. Real run persists backfill data and exact Brier scores
        real_res = ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=_fetcher,
            dry_run=False,
            as_of_date="2025-07-15",
            research_root=empty_research,
        )
        assert real_res["errors_count"] == 0
        assert real_res["opportunities_updated"] == 3
        assert real_res["predictions_updated"] == 2
        assert len(store.list_backfill_runs()) == 1

        opps_by_id = {
            o["opportunity_id"]: o for o in pm.load_opportunities(portfolio_dir=pdir)
        }
        nvda_opp = opps_by_id[opp_win["opportunity_id"]]
        amd_opp = opps_by_id[opp_lose["opportunity_id"]]
        intc_opp = opps_by_id[opp_abs["opportunity_id"]]

        assert nvda_opp["status"] == "reviewed"
        assert nvda_opp["backfill"]["horizons"]["90d"]["return_pct"] > 15.0
        assert nvda_opp["backfill"]["horizons"]["90d"]["leader_alpha_pct"] > 0.0
        assert amd_opp["backfill"]["horizons"]["90d"]["return_pct"] < 0.0
        assert intc_opp["backfill"]["horizons"]["90d"]["return_pct"] < 0.0

        preds_by_id = {p["prediction_id"]: p for p in store.list_l3_predictions()}
        # NVDA: predicted_prob=0.80, outcome=1.0 -> (0.80 - 1.0)^2 = 0.04
        assert preds_by_id[p_win["prediction_id"]]["brier_score_90d"] == pytest.approx(0.04, abs=1e-6)
        # AMD: predicted_prob=0.65, outcome=0.0 -> (0.65 - 0.0)^2 = 0.4225
        assert preds_by_id[p_lose["prediction_id"]]["brier_score_90d"] == pytest.approx(
            0.4225, abs=1e-6
        )

    def test_run_outcome_backfill_isolates_failing_symbol(self, tmp_path: Path) -> None:
        pdir = str(tmp_path / "portfolio")
        db_file = str(tmp_path / "evo.db")
        empty_research = str(tmp_path / "empty_research")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")

        ok_opp = pm.log_opportunity(
            symbol="NVDA",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )
        bad_opp = pm.log_opportunity(
            symbol="BROKEN_SYM",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )

        def _flaky_fetcher(sym: str) -> list[dict[str, Any]]:
            if sym == "BROKEN_SYM":
                raise RuntimeError("simulated upstream 503")
            return _make_linear_bars("2025-01-01", 100, 100.0, 120.0)

        res = ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=_flaky_fetcher,
            dry_run=False,
            as_of_date="2025-04-15",
            research_root=empty_research,
        )
        assert res["errors_count"] == 1
        assert res["opportunities_checked"] == 2
        assert res["opportunities_updated"] == 1

        opps = {o["opportunity_id"]: o for o in pm.load_opportunities(portfolio_dir=pdir)}
        assert opps[ok_opp["opportunity_id"]].get("backfill") is not None
        assert not opps[bad_opp["opportunity_id"]].get("backfill")


# ---------------------------------------------------------------------------
# 3. Decoupled L0–L4 Scorecard & Attribution
# ---------------------------------------------------------------------------


class TestEvolutionScorecard:
    def test_compute_evolution_scorecard_decoupled_layers(self, tmp_path: Path) -> None:
        pdir = str(tmp_path / "portfolio")
        db_file = str(tmp_path / "evo.db")
        empty_research = str(tmp_path / "empty_research")
        pm.init_portfolio(
            portfolio_dir=pdir,
            equity=1_000_000.0,
            base_currency="USD",
            default_risk_per_trade_pct=2.0,
        )
        camp_1r = 10_000.0

        # 1) L1 loss: -1.0R
        _open_and_close_trade(
            pdir,
            symbol="XLE",
            sector_theme="energy",
            entry_price=100.0,
            stop_price=90.0,
            exit_price=90.0,
            quantity=1_000,
            campaign_1r_amount=camp_1r,
            attribution_tag="l1_regime_headwind",
        )
        # 2) L2 weak leader loss: -0.8R
        _open_and_close_trade(
            pdir,
            symbol="INTC",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            stop_price=92.0,
            exit_price=92.0,
            quantity=1_000,
            campaign_1r_amount=camp_1r,
            attribution_tag="l2_weak_leader",
        )
        # 3) L3 thesis falsified loss: -1.0R
        _open_and_close_trade(
            pdir,
            symbol="MRNA",
            sector_theme="biotech",
            entry_price=100.0,
            stop_price=90.0,
            exit_price=90.0,
            quantity=1_000,
            campaign_1r_amount=camp_1r,
            attribution_tag="l3_thesis_falsified",
        )
        # 4) L4 shaken out 30m noise: -0.5R
        shaken_pos = _open_and_close_trade(
            pdir,
            symbol="CEG",
            sector_theme="power_grid",
            entry_price=100.0,
            stop_price=95.0,
            exit_price=95.0,
            quantity=1_000,
            campaign_1r_amount=camp_1r,
            attribution_tag="shaken_out_30m_noise",
            exit_category="stop_loss",
        )
        # Linked shaken_out opportunity
        pm.log_opportunity(
            symbol="CEG",
            market="US",
            sector_theme="power_grid",
            direction="long",
            kind="shaken_out",
            anchor_price=100.0,
            planned_stop_price=95.0,
            subsequent_extreme_price=125.0,
            linked_position_id=shaken_pos["position_id"],
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )
        # 5) Normal pilot cost: -0.4R
        _open_and_close_trade(
            pdir,
            symbol="FCX",
            sector_theme="copper",
            entry_price=100.0,
            stop_price=96.0,
            exit_price=96.0,
            quantity=1_000,
            campaign_1r_amount=camp_1r,
            attribution_tag="normal_pilot_cost",
            exit_category="stop_loss",
        )
        # 6) Clean pyramid win (+3.0R, 2 tranches via scale_in_position)
        pyr_open = pm.open_position(
            symbol="PWR",
            direction="long",
            sector_theme="power_grid",
            entry_price=100.0,
            tactical_stop_30m=90.0,
            quantity=500,  # 0.5R initial risk ($5,000)
            campaign_1r_amount=camp_1r,
            portfolio_dir=pdir,
        )
        pyr_pid = pyr_open["position"]["position_id"]
        pm.scale_in_position(
            pyr_pid,
            add_price=120.0,
            add_quantity=500,
            new_stop_loss=110.0,  # blended entry=110, breakeven locked
            portfolio_dir=pdir,
        )
        pm.close_position(
            pyr_pid,
            exit_price=140.0,  # (140-100)*500 + (140-120)*500 = 20k + 10k = +30k (+3.0R)
            exit_reason="target reached after pyramid",
            exit_category="target",
            attribution_tag="clean_pyramid_win",
            portfolio_dir=pdir,
        )
        # 7) Full main wave ride (+4.0R, single tranche)
        _open_and_close_trade(
            pdir,
            symbol="NVDA",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            stop_price=90.0,
            exit_price=140.0,
            quantity=1_000,
            campaign_1r_amount=camp_1r,
            attribution_tag="full_main_wave_ride",
            exit_category="trailing_stop",
        )

        # Seed L1 opportunities & L3 predictions and run backfill
        pm.log_opportunity(
            symbol="NVDA",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )
        pm.log_opportunity(
            symbol="INTC",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )
        pm.log_opportunity(
            symbol="MRNA",
            market="US",
            sector_theme="biotech",
            direction="long",
            kind="l1_abstention",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2025-01-01"},
            portfolio_dir=pdir,
        )

        store = es.get_evolution_store(db_file)
        store.record_l3_prediction(
            {
                "prediction_id": "l3_nvda_sc",
                "symbol": "NVDA",
                "market": "US",
                "archive_revision": 1,
                "recorded_at_utc": "2025-01-01T00:00:00Z",
                "direction_bias": "long",
                "confidence": "high",
                "predicted_prob": 0.80,
                "anchor_price": 100.0,
                "benchmark_symbol": "SMH",
            }
        )
        store.record_l3_prediction(
            {
                "prediction_id": "l3_intc_sc",
                "symbol": "INTC",
                "market": "US",
                "archive_revision": 1,
                "recorded_at_utc": "2025-01-01T00:00:00Z",
                "direction_bias": "long",
                "confidence": "medium",
                "predicted_prob": 0.65,
                "anchor_price": 100.0,
                "benchmark_symbol": "SMH",
            }
        )

        bars_map = {
            "NVDA": _make_linear_bars("2025-01-01", 190, 100.0, 150.0),
            "INTC": _make_linear_bars("2025-01-01", 190, 100.0, 70.0),
            "MRNA": _make_linear_bars("2025-01-01", 190, 100.0, 80.0),
            "CEG": _make_linear_bars("2025-01-01", 190, 100.0, 130.0),
            "SMH": _make_linear_bars("2025-01-01", 190, 100.0, 110.0),
            "XLU": _make_linear_bars("2025-01-01", 190, 100.0, 105.0),
            "XLV": _make_linear_bars("2025-01-01", 190, 100.0, 100.0),
        }
        ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=lambda s: bars_map[s],
            dry_run=False,
            as_of_date="2025-07-15",
            research_root=empty_research,
        )

        sc = ee.compute_evolution_scorecard(portfolio_dir=pdir, db_path=db_file)

        # North Star: total_r = -1.0 -0.8 -1.0 -0.5 -0.4 +3.0 +4.0 = +3.3R across 7 trades
        ns = sc["north_star"]
        assert ns["closed_trades_count"] == 7
        assert ns["total_realized_r"] == pytest.approx(3.3, abs=1e-2)
        assert ns["expectancy_r"] == pytest.approx(3.3 / 7.0, abs=1e-2)
        assert ns["payoff_ratio_r"] is not None and ns["payoff_ratio_r"] > 2.5
        assert ns["multi_r_winners_count"] == 2

        # L1 metrics
        l1 = sc["layers"]["l1"]
        assert l1["direction_calls_total"] == 2
        assert l1["direction_calls_resolved_90d"] == 2
        assert l1["avg_return_90d_pct"] is not None
        assert l1["avg_r_90d"] is not None
        assert l1["big_move_recall_pct"] == pytest.approx(50.0, abs=1e-2)
        assert l1["trap_rate_pct"] == pytest.approx(50.0, abs=1e-2)
        assert l1["abstentions_total"] == 1
        assert l1["abstention_validation_rate_pct"] == pytest.approx(100.0, abs=1e-2)

        # L2 metrics
        l2 = sc["layers"]["l2"]
        assert l2["leader_samples_count"] > 0
        assert l2["avg_leader_alpha_90d_pct"] is not None
        assert l2["weak_leader_drag_r"] == pytest.approx(-0.8, abs=1e-4)
        assert l2["weak_leader_count"] == 1

        # L3 metrics
        l3 = sc["layers"]["l3"]
        assert l3["predictions_resolved_90d"] == 2
        # Mean Brier of (0.04, 0.4225) = 0.23125
        assert l3["brier_score_90d"] == pytest.approx(0.23125, abs=1e-3)
        buckets = {b["tier"]: b for b in l3["calibration_buckets"]}
        assert buckets["high"]["count"] == 1
        assert buckets["high"]["empirical_hit_rate"] == pytest.approx(1.0, abs=1e-4)
        assert buckets["medium"]["count"] == 1
        assert buckets["medium"]["empirical_hit_rate"] == pytest.approx(0.0, abs=1e-4)
        assert l3["thesis_falsified_drag_r"] == pytest.approx(-1.0, abs=1e-4)

        # L4 metrics
        l4 = sc["layers"]["l4"]
        assert l4["noise_stop_out_rate_pct"] == pytest.approx(100.0 / 7.0, abs=0.05)
        assert l4["pyramided_trades_count"] == 1
        assert l4["pyramided_avg_r"] == pytest.approx(3.0, abs=1e-4)
        assert l4["pyramiding_lift_r"] is not None and l4["pyramiding_lift_r"] > 0.0
        assert l4["execution_drag_r"] == pytest.approx(-0.5, abs=1e-4)
        assert "capture_ratio_pct" in l4

        # Decoupled attribution_by_layer sums
        by_layer = {row["layer"]: row for row in sc["attribution_by_layer"]}
        assert by_layer["L1"]["total_r"] == pytest.approx(-1.0, abs=1e-4)
        assert by_layer["L2"]["total_r"] == pytest.approx(-0.8, abs=1e-4)
        assert by_layer["L3"]["total_r"] == pytest.approx(-1.0, abs=1e-4)
        assert by_layer["L4"]["total_r"] == pytest.approx(-0.5, abs=1e-4)
        assert by_layer["pilot_cost"]["total_r"] == pytest.approx(-0.4, abs=1e-4)
        assert by_layer["alpha_win"]["total_r"] == pytest.approx(7.0, abs=1e-4)


# ---------------------------------------------------------------------------
# 4. Middle Ring — Episodic Memory & Anti-Anchoring Sanitization
# ---------------------------------------------------------------------------


class TestEpisodicMemory:
    def test_seed_default_episodes_idempotent_and_preserves_user_edits(
        self, tmp_path: Path
    ) -> None:
        db_file = str(tmp_path / "evo.db")
        first = em.seed_default_episodes(db_path=db_file)
        assert first["seeded_count"] == len(em.SEED_EPISODES)
        assert first["skipped_count"] == 0

        target_id = em.SEED_EPISODES[0]["episode_id"]
        custom_note = "User refined macro lesson after Q4 review."
        em.update_episode(target_id, {"lesson_summary": custom_note}, db_path=db_file)

        second = em.seed_default_episodes(db_path=db_file)
        assert second["seeded_count"] == 0
        assert second["skipped_count"] == len(em.SEED_EPISODES)

        store = es.get_evolution_store(db_file)
        saved = store.get_episode(target_id)
        assert saved is not None
        assert saved["lesson_summary"] == custom_note

    def test_sanitize_for_l1_injection_strips_tickers_and_omits_anchoring_fields(
        self,
    ) -> None:
        dirty_episode = {
            "episode_id": "ep-dirty-1",
            "case_type": "painful_postmortem",
            "title": "NVDA and CU0 broke ZD while 600519 and GC=F diverged from USDJPY=X",
            "sector_theme": "us_semis_ai",
            "evidence_refs": ["position:pos_123", "symbol:NVDA"],
            "regime_signature": {
                "tags": ["tightening_2y_shock", "NVDA crowding"],
                "pool": "us_semis_ai",
            },
            "failure_mode": "Chased NVDA and 600519.SS inside us_semis_ai despite VIX spike",
            "trigger_pattern": "DXY surged with FOMC hawkish turn while GC=F and CU0 fell",
            "lesson_summary": "Never anchor on NVDA, CU0, 600519, GC=F, or USDJPY=X; watch ZD, ZG, and HY OAS.",
            "leading_indicators": ["NVDA margin", "VIX level", "USDJPY=X carry", "CPI YoY"],
        }

        clean = em.sanitize_for_l1_injection(dirty_episode)
        assert "evidence_refs" not in clean
        assert "sector_theme" not in clean

        serialized = str(clean)
        for forbidden_ticker in ("NVDA", "CU0", "600519", "GC=F", "USDJPY=X", "us_semis_ai"):
            assert forbidden_ticker not in serialized, f"Leaked {forbidden_ticker} in {serialized}"

        # Macro-safe acronyms remain intact
        for safe_macro in ("VIX", "DXY", "FOMC", "ZD", "ZG", "HY", "OAS", "CPI"):
            assert safe_macro in serialized

    def test_retrieve_episodes_for_l1_deterministic_and_recall_counter(
        self, tmp_path: Path
    ) -> None:
        db_file = str(tmp_path / "evo.db")
        em.seed_default_episodes(db_path=db_file)
        custom = em.add_episode(
            layer="L1",
            case_type="painful_postmortem",
            title="NVDA crowding under tightening_2y_shock",
            lesson_summary="Avoid chasing NVDA when real yields surge.",
            asset_class="macro",
            sector_theme="us_semis_ai",
            direction="short",
            regime_signature={
                "denominator_states": ["real_yield_tightening"],
                "inflection_signals": ["tightening_2y_shock"],
            },
            evidence_refs=["position:pos_999"],
            db_path=db_file,
        )

        diag = {
            "article1_denominator_truth": {"state": "real_yield_tightening"},
            "article2_credit_and_crowding": {"credit_stress_level": "stress_widening"},
            "macro_inflection_radar": {"tightening_2y_shock": True},
            "offensive_structure_signals": {"post_boom_zd_breakdown_alerts": ["SMH"]},
        }

        r1 = em.retrieve_episodes_for_l1(diag, top_k=2, db_path=db_file, record_recall=False)
        r2 = em.retrieve_episodes_for_l1(diag, top_k=2, db_path=db_file, record_recall=False)
        assert len(r1) == 2
        assert [x["episode_id"] for x in r1] == [x["episode_id"] for x in r2]
        assert "NVDA" not in str(r1)
        assert all("evidence_refs" not in x and "sector_theme" not in x for x in r1)

        # Recall counter must remain 0 when record_recall=False
        store = es.get_evolution_store(db_file)
        for ep_item in store.list_episodes(layer="L1"):
            assert ep_item["times_recalled"] == 0

        # Recall counter increments ONLY for selected episodes when record_recall=True
        r3 = em.retrieve_episodes_for_l1(diag, top_k=2, db_path=db_file, record_recall=True)
        selected_ids = {x["episode_id"] for x in r3}
        for ep_item in store.list_episodes(layer="L1"):
            expected_recalls = 1 if ep_item["episode_id"] in selected_ids else 0
            assert ep_item["times_recalled"] == expected_recalls
        assert custom["episode_id"] in {e["episode_id"] for e in store.list_episodes(layer="L1")}

    def test_retrieve_episodes_for_l3_matches_asset_theme_and_direction(
        self, tmp_path: Path
    ) -> None:
        db_file = str(tmp_path / "evo.db")
        em.seed_default_episodes(db_path=db_file)
        lithium_ep = em.add_episode(
            layer="L3",
            case_type="painful_postmortem",
            title="Lithium carbonate oversupply short squeeze trap",
            lesson_summary="Track lepidolite cash cost floor before shorting lithium.",
            asset_class="commodity",
            sector_theme="lithium_battery_metals",
            direction="short",
            leading_indicators=["lepidolite cash cost", "spodumene inventory"],
            db_path=db_file,
        )

        res_comm = em.retrieve_episodes_for_l3(
            asset_class="commodity",
            sector_theme="lithium_battery_metals",
            direction_bias="short",
            top_k=2,
            db_path=db_file,
        )
        assert len(res_comm) == 2
        assert res_comm[0]["episode_id"] == lithium_ep["episode_id"]

        res_eq = em.retrieve_episodes_for_l3(
            asset_class="us_equity",
            sector_theme="growth_tech_capex_supply_chain",
            direction_bias="short",
            top_k=2,
            db_path=db_file,
        )
        assert res_eq[0]["episode_id"] == "ep-seed-l3-growth-capex-double-kill"

    def test_distill_episode_from_trade(self, tmp_path: Path) -> None:
        db_file = str(tmp_path / "evo.db")

        # L3 thesis falsified closed trade
        ep_l3 = em.distill_episode_from_trade(
            {
                "position_id": "pos_l3_001",
                "symbol": "PWR",
                "market": "US",
                "sector_theme": "power_grid",
                "direction": "long",
                "attribution_tag": "l3_thesis_falsified",
                "campaign_r_multiple": -1.1,
                "exit_reason": "Backlog growth decelerated sharply",
                "exit_red_lines": ["quarterly backlog YoY < 10%"],
            },
            db_path=db_file,
        )
        assert ep_l3["layer"] == "L3"
        assert ep_l3["case_type"] == "painful_postmortem"
        assert ep_l3["asset_class"] == "us_equity"
        assert ep_l3["r_multiple"] == pytest.approx(-1.1)
        assert ep_l3["evidence_refs"] == ["position:pos_l3_001"]

        # L1 headwind trade strips explicit ticker from title & lesson_summary
        ep_l1 = em.distill_episode_from_trade(
            {
                "position_id": "pos_l1_002",
                "symbol": "NVDA",
                "market": "US",
                "sector_theme": "us_semis_ai",
                "direction": "long",
                "attribution_tag": "l1_regime_headwind",
                "r_multiple": -0.9,
                "lesson_note": "Bought NVDA into real_yield_tightening",
            },
            db_path=db_file,
        )
        assert ep_l1["layer"] == "L1"
        assert "NVDA" not in ep_l1["title"]
        assert "NVDA" not in ep_l1["lesson_summary"]

        # L4 big move win
        ep_l4 = em.distill_episode_from_trade(
            {
                "position_id": "pos_l4_003",
                "symbol": "CU0",
                "market": "CN_FUTURES",
                "sector_theme": "commodities_base",
                "direction": "short",
                "attribution_tag": "full_main_wave_ride",
                "campaign_r_multiple": 4.2,
            },
            db_path=db_file,
        )
        assert ep_l4["layer"] == "L4"
        assert ep_l4["case_type"] == "big_move_win"
        assert ep_l4["asset_class"] == "commodity"


# ---------------------------------------------------------------------------
# 5. Outer Ring — Blind-Spot Detection & Human-Gated Proposal Lifecycle
# ---------------------------------------------------------------------------


class TestOuterRingProposals:
    def test_detect_recurring_blind_spots_respects_occurrence_and_symbol_thresholds(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio")
        db_file = str(tmp_path / "evo.db")
        pm.init_portfolio(
            portfolio_dir=pdir,
            equity=1_000_000.0,
            base_currency="USD",
            default_risk_per_trade_pct=1.0,
        )

        # 2 trades across 2 symbols -> below min_occurrences=3
        _open_and_close_trade(
            pdir,
            symbol="NVDA",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            stop_price=95.0,
            exit_price=95.0,
            quantity=1_000,
            campaign_1r_amount=10_000.0,
            attribution_tag="shaken_out_30m_noise",
        )
        _open_and_close_trade(
            pdir,
            symbol="NVDA",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            stop_price=95.0,
            exit_price=95.0,
            quantity=1_000,
            campaign_1r_amount=10_000.0,
            attribution_tag="shaken_out_30m_noise",
        )
        f_two = ep.detect_recurring_blind_spots(
            portfolio_dir=pdir, db_path=db_file, min_occurrences=3, min_distinct_symbols=2
        )
        assert len(f_two) == 1
        assert f_two[0]["occurrences"] == 2
        assert f_two[0]["meets_threshold"] is False

        # 3 trades all on the SAME single symbol NVDA -> below min_distinct_symbols=2
        _open_and_close_trade(
            pdir,
            symbol="NVDA",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            stop_price=95.0,
            exit_price=95.0,
            quantity=1_000,
            campaign_1r_amount=10_000.0,
            attribution_tag="shaken_out_30m_noise",
        )
        f_same_sym = ep.detect_recurring_blind_spots(
            portfolio_dir=pdir, db_path=db_file, min_occurrences=3, min_distinct_symbols=2
        )
        assert f_same_sym[0]["occurrences"] == 3
        assert f_same_sym[0]["distinct_symbols"] == 1
        assert f_same_sym[0]["meets_threshold"] is False

        # Add a trade on a 2nd distinct symbol PWR -> now meets both thresholds!
        _open_and_close_trade(
            pdir,
            symbol="PWR",
            sector_theme="power_grid",
            entry_price=100.0,
            stop_price=95.0,
            exit_price=95.0,
            quantity=1_000,
            campaign_1r_amount=10_000.0,
            attribution_tag="shaken_out_30m_noise",
        )
        f_met = ep.detect_recurring_blind_spots(
            portfolio_dir=pdir, db_path=db_file, min_occurrences=3, min_distinct_symbols=2
        )
        assert f_met[0]["pattern_key"] == "shaken_out_30m_noise"
        assert f_met[0]["occurrences"] == 4
        assert f_met[0]["distinct_symbols"] == 2
        assert f_met[0]["symbols"] == ["NVDA", "PWR"]
        assert f_met[0]["meets_threshold"] is True
        assert f_met[0]["recommended_parameter_key"] == "l4.stop_atr30m_min_band"

    def test_proposal_full_human_gated_lifecycle_and_rollback(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio")
        db_file = str(tmp_path / "evo.db")
        pm.init_portfolio(
            portfolio_dir=pdir,
            equity=1_000_000.0,
            base_currency="USD",
            default_risk_per_trade_pct=1.0,
        )

        # Seed 12 closed trades (6 noise shakeouts + 6 winners) so widening stop_atr30m_min_band
        # from 0.5 -> 0.7 strictly improves projected expectancy without violating max DD guard.
        for i in range(6):
            _open_and_close_trade(
                pdir,
                symbol=f"SYM{i}",
                sector_theme=f"sector_{i}",
                entry_price=100.0,
                stop_price=95.0,
                exit_price=95.0,
                quantity=1_000,
                campaign_1r_amount=10_000.0,
                attribution_tag="shaken_out_30m_noise",
            )
            _open_and_close_trade(
                pdir,
                symbol=f"WIN{i}",
                sector_theme=f"wsector_{i}",
                entry_price=100.0,
                stop_price=95.0,
                exit_price=115.0,
                quantity=1_000,
                campaign_1r_amount=10_000.0,
                attribution_tag="full_main_wave_ride",
            )

        default_band = ep.EVOLVABLE_PARAMETER_BOUNDS["l4.stop_atr30m_min_band"]["default_value"]
        assert ep.get_active_parameter_overrides(db_path=db_file)["l4.stop_atr30m_min_band"] == default_band

        # 1. Create draft proposal
        draft = ep.create_proposal(
            target_layer="L4",
            category="l4_geometry",
            title="Widen 30m ATR stop minimum band",
            rationale="Repeated 30m noise shakeouts across 6 distinct symbols eroded expectancy.",
            parameter_key="l4.stop_atr30m_min_band",
            proposed_value=0.7,
            evidence_refs=["position:p1", "position:p2", "position:p3"],
            db_path=db_file,
        )
        pid = draft["proposal_id"]
        assert draft["status"] == "draft"
        assert draft["current_value"] == default_band
        assert draft["proposed_value"] == 0.7

        # Cannot apply directly from draft
        with pytest.raises(ValueError, match="explicit human approval"):
            ep.decide_proposal(pid, action="apply", db_path=db_file)

        # 2. Verify proposal
        verified = ep.verify_proposal(
            pid, portfolio_dir=pdir, db_path=db_file, min_sample_floor=10
        )
        assert verified["status"] == "verified"
        assert verified["gate_passed"] is True
        assert verified["verification_report"]["method"] == "chronological_holdout_bootstrap"
        assert verified["verification_report"]["delta_expectancy_r"] >= 0.0

        # Cannot apply from verified before explicit approve
        with pytest.raises(ValueError, match="explicit human approval"):
            ep.decide_proposal(pid, action="apply", db_path=db_file)

        # 3. Approve proposal
        approved = ep.decide_proposal(
            pid, action="approve", reviewer_note="Reviewed bootstrap report, approve.", db_path=db_file
        )
        assert approved["status"] == "approved"
        assert approved["approved_at_utc"] is not None
        # Still not active until applied
        assert ep.get_active_parameter_overrides(db_path=db_file)["l4.stop_atr30m_min_band"] == default_band

        # 4. Apply proposal
        applied = ep.decide_proposal(
            pid, action="apply", reviewer_note="Activating new L4 stop band.", db_path=db_file
        )
        assert applied["status"] == "applied"
        assert applied["applied_at_utc"] is not None
        assert ep.get_active_parameter_overrides(db_path=db_file)["l4.stop_atr30m_min_band"] == 0.7

        # 5. Rollback proposal -> reverts cleanly to default
        rolled_back = ep.decide_proposal(
            pid, action="rollback", reviewer_note="Reverting to baseline.", db_path=db_file
        )
        assert rolled_back["status"] == "rolled_back"
        assert ep.get_active_parameter_overrides(db_path=db_file)["l4.stop_atr30m_min_band"] == default_band

        # Cannot rollback twice
        with pytest.raises(ValueError, match="Invalid proposal transition|Cannot rollback"):
            ep.decide_proposal(pid, action="rollback", db_path=db_file)

    def test_verify_proposal_gate_rejects_when_sample_below_floor(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio")
        db_file = str(tmp_path / "evo.db")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")

        draft = ep.create_proposal(
            target_layer="L4",
            category="l4_geometry",
            title="Premature stop band tweak",
            rationale="Only 0 closed trades exist, so sample floor gate must reject.",
            parameter_key="l4.stop_atr30m_min_band",
            proposed_value=0.7,
            db_path=db_file,
        )
        rejected = ep.verify_proposal(
            draft["proposal_id"], portfolio_dir=pdir, db_path=db_file, min_sample_floor=10
        )
        assert rejected["status"] == "gate_rejected"
        assert rejected["gate_passed"] is False

        # Cannot approve a gate_rejected proposal without force_override + non-empty note
        with pytest.raises(ValueError, match="Invalid proposal transition|Cannot approve"):
            ep.decide_proposal(draft["proposal_id"], action="approve", db_path=db_file)
        with pytest.raises(ValueError, match="non-empty reviewer_note"):
            ep.decide_proposal(
                draft["proposal_id"],
                action="approve",
                force_override=True,
                reviewer_note="",
                db_path=db_file,
            )


# ---------------------------------------------------------------------------
# 6. Codex Review Regression Suite (Core Findings #1, #2, #3, #5, #6, #7, #8, #10)
# ---------------------------------------------------------------------------


class TestCodexReviewCoreRegressions:
    """Explicit regression guards for core evolution, backfill, sanitization, and schema fixes."""

    def test_f1_store_upsert_guards_and_applied_overrides_only(
        self, tmp_path: Path
    ) -> None:
        db_file = str(tmp_path / "evo_f1.db")
        store = es.get_evolution_store(db_file)

        # Direct upsert with status="applied" must fail
        with pytest.raises(ValueError, match="draft"):
            store.upsert_proposal(
                {
                    "title": "Bypass lifecycle",
                    "target_layer": "L4",
                    "category": "l4_geometry",
                    "parameter_key": "l4.be_lock_trigger_r",
                    "proposed_value": 1.15,
                    "status": "applied",
                }
            )

        # Direct upsert with L0 parameter_key must fail
        with pytest.raises(ValueError, match="L0"):
            store.upsert_proposal(
                {
                    "title": "Mutate L0 guard",
                    "target_layer": "L4",
                    "category": "l4_geometry",
                    "parameter_key": "l0_max_dd_veto",
                    "proposed_value": 1.0,
                    "status": "draft",
                }
            )

        # Even if raw DB rows exist without approval or outside whitelist, get_applied_overrides_only ignores them
        import sqlite3

        conn = sqlite3.connect(db_file)
        try:
            conn.execute(
                """
                INSERT INTO evolution_proposals (
                    proposal_id, created_at_utc, updated_at_utc, target_layer, category,
                    title, rationale, parameter_key, current_value_json, proposed_value_json,
                    status, evidence_sample_count, evidence_refs_json, verification_report_json,
                    gate_passed, reviewer_note, approved_at_utc, applied_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "prop_unapproved_raw",
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:00Z",
                    "L4",
                    "l4_geometry",
                    "Unapproved raw row",
                    "test",
                    "l4.be_lock_trigger_r",
                    "1.0",
                    "1.25",
                    "applied",
                    0,
                    "[]",
                    "{}",
                    1,
                    "",
                    None,
                    "2026-01-01T00:00:00Z",
                ),
            )
            conn.execute(
                """
                INSERT INTO evolution_proposals (
                    proposal_id, created_at_utc, updated_at_utc, target_layer, category,
                    title, rationale, parameter_key, current_value_json, proposed_value_json,
                    status, evidence_sample_count, evidence_refs_json, verification_report_json,
                    gate_passed, reviewer_note, approved_at_utc, applied_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "prop_non_whitelisted_raw",
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:00Z",
                    "L4",
                    "l4_geometry",
                    "Non-whitelisted raw row",
                    "test",
                    "l4.unlisted_param",
                    "1.0",
                    "2.0",
                    "applied",
                    0,
                    "[]",
                    "{}",
                    1,
                    "ok",
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:00Z",
                ),
            )
            conn.commit()
        finally:
            conn.close()

        assert ep.get_applied_overrides_only(db_path=db_file) == {}

    def test_f2_verify_proposal_blocks_approved_and_applied_without_reverting(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio_f2")
        db_file = str(tmp_path / "evo_f2.db")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")

        draft = ep.create_proposal(
            target_layer="L4",
            category="l4_geometry",
            title="Adjust BE lock trigger",
            rationale="Protect approved/applied state against re-verification.",
            parameter_key="l4.be_lock_trigger_r",
            proposed_value=1.2,
            db_path=db_file,
        )
        pid = draft["proposal_id"]
        ep.verify_proposal(pid, portfolio_dir=pdir, db_path=db_file, min_sample_floor=10)
        ep.decide_proposal(
            pid,
            action="approve",
            force_override=True,
            reviewer_note="Approved for pilot",
            db_path=db_file,
        )

        # Calling verify_proposal on approved proposal raises and preserves status="approved"
        with pytest.raises(ValueError, match="Cannot verify proposal in status 'approved'"):
            ep.verify_proposal(pid, portfolio_dir=pdir, db_path=db_file, min_sample_floor=10)
        store = es.get_evolution_store(db_file)
        assert store.get_proposal(pid)["status"] == "approved"

        # Apply proposal and verify override is active
        ep.decide_proposal(pid, action="apply", reviewer_note="Apply pilot", db_path=db_file)
        assert ep.get_applied_overrides_only(db_path=db_file)["l4.be_lock_trigger_r"]["value"] == 1.2

        # Calling verify_proposal on applied proposal raises and keeps status + active override intact
        with pytest.raises(ValueError, match="Cannot verify proposal in status 'applied'"):
            ep.verify_proposal(pid, portfolio_dir=pdir, db_path=db_file, min_sample_floor=10)
        assert store.get_proposal(pid)["status"] == "applied"
        assert ep.get_applied_overrides_only(db_path=db_file)["l4.be_lock_trigger_r"]["value"] == 1.2

    def test_f3_fake_evidence_refs_with_inflated_sample_count_fail_verification(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio_f3")
        db_file = str(tmp_path / "evo_f3.db")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")

        store = es.get_evolution_store(db_file)
        prop = store.upsert_proposal(
            {
                "target_layer": "L3",
                "category": "l3_checklist",
                "title": "Add fabricated L3 checklist rule",
                "rationale": "Claims 999 samples but only references nonexistent evidence.",
                "status": "draft",
                "evidence_refs": ["fake-id-999"],
                "evidence_sample_count": 999,
            }
        )
        verified = ep.verify_proposal(
            prop["proposal_id"], portfolio_dir=pdir, db_path=db_file, min_sample_floor=3
        )
        assert verified["gate_passed"] is False
        assert verified["status"] == "gate_rejected"
        assert verified["verification_report"]["verified_evidence_count"] == 0

    def test_f5_stale_data_status_and_no_resolved_downgrade_on_earlier_as_of(
        self, tmp_path: Path
    ) -> None:
        # Part A: Jan 1 anchor, only Jan 2 bar, as_of_date=2026-02-05 -> stale_data (NOT resolved)
        short_bars = _make_daily_bars("2026-01-01", [100.0, 102.0])
        res = ee.evaluate_price_path_horizons(
            short_bars,
            anchor_date="2026-01-01",
            anchor_price=100.0,
            stop_price=92.0,
            direction="long",
            horizons=(30,),
            as_of_date="2026-02-05",
        )
        assert res["horizons"]["30d"]["status"] == "stale_data"

        # Part B: Resolved horizons on opportunities & L3 predictions must never downgrade on earlier as_of_date
        pdir = str(tmp_path / "portfolio_f5")
        db_file = str(tmp_path / "evo_f5.db")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")

        opp_res = pm.log_opportunity(
            symbol="NVDA",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=90.0,
            provenance={"anchor_date": "2026-01-01"},
            portfolio_dir=pdir,
        )
        opp_id = opp_res["opportunity"]["opportunity_id"]

        store = es.get_evolution_store(db_file)
        pred = store.record_l3_prediction(
            {
                "prediction_id": "l3:NVDA:f5",
                "symbol": "NVDA",
                "market": "US",
                "archive_revision": 1,
                "recorded_at_utc": "2026-01-01T00:00:00Z",
                "direction_bias": "long",
                "confidence": "high",
                "predicted_prob": 0.75,
                "anchor_price": 100.0,
                "benchmark_symbol": "SPY",
            }
        )
        pred_id = pred["prediction_id"]

        full_bars = _make_linear_bars("2026-01-01", 130, 100.0, 130.0)
        bm_bars = _make_linear_bars("2026-01-01", 130, 100.0, 108.0)

        def _fetcher(sym: str) -> list[dict[str, Any]]:
            return bm_bars if sym.upper() == "SPY" else full_bars

        ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=_fetcher,
            as_of_date="2026-05-10",
        )
        opp_after = next(o for o in pm.load_opportunities(portfolio_dir=pdir) if o["opportunity_id"] == opp_id)
        pred_after = next(p for p in store.list_l3_predictions(limit=50) if p["prediction_id"] == pred_id)
        assert opp_after["backfill"]["horizons"]["30d"]["status"] == "resolved"
        assert opp_after["backfill"]["horizons"]["90d"]["status"] == "resolved"
        assert pred_after["horizon_outcomes"]["horizons"]["30d"]["status"] == "resolved"
        assert pred_after["horizon_outcomes"]["horizons"]["90d"]["status"] == "resolved"
        brier_before = pred_after["brier_score_90d"]
        assert brier_before is not None

        # Re-run with earlier as_of_date -> MUST NOT downgrade resolved horizons or alter brier_score_90d
        ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=_fetcher,
            as_of_date="2026-01-15",
        )
        opp_rerun = next(o for o in pm.load_opportunities(portfolio_dir=pdir) if o["opportunity_id"] == opp_id)
        pred_rerun = next(p for p in store.list_l3_predictions(limit=50) if p["prediction_id"] == pred_id)
        assert opp_rerun["backfill"]["horizons"]["30d"]["status"] == "resolved"
        assert opp_rerun["backfill"]["horizons"]["90d"]["status"] == "resolved"
        assert pred_rerun["horizon_outcomes"]["horizons"]["30d"]["status"] == "resolved"
        assert pred_rerun["horizon_outcomes"]["horizons"]["90d"]["status"] == "resolved"
        assert pred_rerun["brier_score_90d"] == brier_before

    def test_f6_l1_sanitization_strips_lowercase_custom_pools_and_nested_dicts(self) -> None:
        import json

        raw_episode = {
            "episode_id": "ep-f6",
            "case_type": "trap_avoided",
            "title": "Avoid chasing nvda in custom_new_pool",
            "regime_signature": {
                "TSLA": {"ticker": "MSFT"},
                "denominator_state": "tightening",
                "nested_bad": {"symbol": "NVDA"},
            },
            "failure_mode": "Blindly repeating nvda or custom_new_pool exposure.",
            "trigger_pattern": "Crowded positioning in custom_new_pool",
            "lesson_summary": "Never anchor to nvda or custom_new_pool when liquidity tightens.",
            "leading_indicators": ["nvda margin", "real_yield_10y"],
        }
        cleaned = em.sanitize_for_l1_injection(raw_episode)
        assert cleaned["regime_signature"] == {"denominator_state": "tightening"}

        dumped = json.dumps(cleaned, ensure_ascii=False).lower()
        for forbidden in ("tsla", "msft", "nvda", "custom_new_pool"):
            assert forbidden not in dumped, f"Sanitized L1 output leaked token: {forbidden}"

    def test_f7_backfill_max_items_prioritizes_older_unresolved_over_newer_resolved(
        self, tmp_path: Path
    ) -> None:
        pdir = str(tmp_path / "portfolio_f7")
        db_file = str(tmp_path / "evo_f7.db")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")

        bars = _make_linear_bars("2025-10-01", 320, 100.0, 140.0)
        resolved_bf = ee.evaluate_price_path_horizons(
            bars,
            anchor_date="2025-12-01",
            anchor_price=100.0,
            stop_price=90.0,
            direction="long",
            horizons=(30, 90, 180),
            as_of_date="2026-08-01",
        )

        # Older unresolved opportunity + newer already-resolved opportunity
        opp_old = pm.log_opportunity(
            symbol="NVDA",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=90.0,
            provenance={"anchor_date": "2025-11-01"},
            portfolio_dir=pdir,
        )["opportunity"]["opportunity_id"]
        opp_new = pm.log_opportunity(
            symbol="AAPL",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=90.0,
            provenance={"anchor_date": "2025-12-01"},
            portfolio_dir=pdir,
        )["opportunity"]["opportunity_id"]
        pm.update_opportunity_backfill(opp_new, resolved_bf, portfolio_dir=pdir)

        # Older unresolved L3 prediction + newer already-resolved L3 prediction
        store = es.get_evolution_store(db_file)
        store.record_l3_prediction(
            {
                "prediction_id": "l3:OLD:1",
                "symbol": "NVDA",
                "market": "US",
                "archive_revision": 1,
                "recorded_at_utc": "2025-11-01T00:00:00Z",
                "direction_bias": "long",
                "confidence": "high",
                "predicted_prob": 0.7,
                "anchor_price": 100.0,
            }
        )
        store.record_l3_prediction(
            {
                "prediction_id": "l3:NEW:1",
                "symbol": "AAPL",
                "market": "US",
                "archive_revision": 1,
                "recorded_at_utc": "2025-12-01T00:00:00Z",
                "direction_bias": "long",
                "confidence": "high",
                "predicted_prob": 0.7,
                "anchor_price": 100.0,
                "horizon_outcomes": resolved_bf,
            }
        )

        res = ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=lambda _sym: bars,
            max_items=1,
            as_of_date="2026-08-01",
        )
        assert res["opportunities_checked"] == 1
        assert res["opportunities_updated"] == 1
        assert res["predictions_checked"] == 1
        assert res["predictions_updated"] == 1

        old_opp_after = next(o for o in pm.load_opportunities(portfolio_dir=pdir) if o["opportunity_id"] == opp_old)
        assert old_opp_after["backfill"]["horizons"]["90d"]["status"] == "resolved"
        old_pred_after = next(p for p in store.list_l3_predictions(limit=50) if p["prediction_id"] == "l3:OLD:1")
        assert old_pred_after["horizon_outcomes"]["horizons"]["90d"]["status"] == "resolved"

    def test_f8_same_bar_stop_and_mfe_ambiguous_not_counted_as_confirmed_trap(
        self, tmp_path: Path
    ) -> None:
        # Day 1: anchor 100, stop 95. Day 2: single bar hits BOTH low=94 (<=stop) AND high=115 (MFE).
        closes = [100.0, 105.0] + [105.0] * 95
        highs = [100.0, 115.0] + [106.0] * 95
        lows = [100.0, 94.0] + [104.0] * 95
        bars = _make_daily_bars("2026-01-01", closes, highs=highs, lows=lows)

        eval_res = ee.evaluate_price_path_horizons(
            bars,
            anchor_date="2026-01-01",
            anchor_price=100.0,
            stop_price=95.0,
            direction="long",
            horizons=(30, 90),
            as_of_date="2026-04-15",
        )
        h90 = eval_res["horizons"]["90d"]
        assert h90["status"] == "resolved"
        assert h90["stop_hit_before_mfe"] is None
        assert h90["same_bar_order_ambiguous"] is True

        # Verify scorecard does NOT count same-bar ambiguity as a confirmed trap
        pdir = str(tmp_path / "portfolio_f8")
        db_file = str(tmp_path / "evo_f8.db")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")
        pm.log_opportunity(
            symbol="NVDA",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=95.0,
            provenance={"anchor_date": "2026-01-01"},
            portfolio_dir=pdir,
        )
        ee.run_outcome_backfill(
            portfolio_dir=pdir,
            db_path=db_file,
            price_fetcher=lambda _sym: bars,
            as_of_date="2026-04-15",
        )
        sc = ee.compute_evolution_scorecard(portfolio_dir=pdir, db_path=db_file)
        assert sc["layers"]["l1"]["ambiguous_stop_mfe_count"] == 1
        assert sc["layers"]["l1"]["trap_rate_pct"] == 0.0

    def test_f10_portfolio_schema_accepts_l2_weak_leader_and_opportunity_backfill(
        self, tmp_path: Path
    ) -> None:
        import json

        schema_path = Path(__file__).resolve().parents[1] / "portfolio" / "schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))

        trim_enum = schema["$defs"]["trim_record"]["properties"]["attribution_tag"]["enum"]
        pos_enum = schema["$defs"]["position"]["properties"]["attribution_tag"]["enum"]
        opp_props = schema["$defs"]["opportunity_entry"]["properties"]

        assert "l2_weak_leader" in trim_enum
        assert "l2_weak_leader" in pos_enum
        assert "backfill" in opp_props
        assert "provenance" in opp_props

        # Exercise live portfolio_manager round-trip + jsonschema validation if available
        pdir = str(tmp_path / "portfolio_f10")
        pm.init_portfolio(portfolio_dir=pdir, equity=100_000.0, base_currency="USD")
        opened = pm.open_position(
            symbol="AMD",
            direction="long",
            sector_theme="us_semis_ai",
            entry_price=100.0,
            tactical_stop_30m=95.0,
            quantity=100,
            campaign_1r_amount=500.0,
            portfolio_dir=pdir,
        )
        pid = opened["position"]["position_id"]
        pm.trim_position(
            pid,
            trim_price=98.0,
            trim_quantity=40,
            reason="Lagged true leader",
            attribution_tag="l2_weak_leader",
            portfolio_dir=pdir,
        )
        pm.close_position(
            pid,
            exit_price=97.0,
            exit_reason="Rotate to true leader",
            attribution_tag="l2_weak_leader",
            portfolio_dir=pdir,
        )
        opp_id = pm.log_opportunity(
            symbol="NVDA",
            market="US",
            sector_theme="us_semis_ai",
            direction="long",
            kind="l1_direction_call",
            anchor_price=100.0,
            planned_stop_price=92.0,
            provenance={"anchor_date": "2026-01-01", "source": "test"},
            portfolio_dir=pdir,
        )["opportunity"]["opportunity_id"]
        pm.update_opportunity_backfill(
            opp_id,
            {"horizons": {"30d": {"status": "resolved", "return_pct": 12.0}}, "backfilled_at_utc": "2026-02-05T00:00:00Z"},
            portfolio_dir=pdir,
        )

        positions_doc = json.loads((Path(pdir) / "positions.json").read_text(encoding="utf-8"))
        opp_lines = (Path(pdir) / "opportunities.jsonl").read_text(encoding="utf-8").strip().splitlines()
        opp_doc = json.loads(opp_lines[-1])
        assert opp_doc["provenance"]["anchor_date"] == "2026-01-01"
        assert opp_doc["backfill"]["horizons"]["30d"]["status"] == "resolved"

        try:
            import jsonschema  # type: ignore[import-untyped]
        except ImportError:
            jsonschema = None

        if jsonschema is not None:
            pos_validator = jsonschema.Draft202012Validator(
                {"$ref": "#/$defs/positions_document", "$defs": schema["$defs"]}
            )
            pos_validator.validate(positions_doc)
            opp_validator = jsonschema.Draft202012Validator(
                {"$ref": "#/$defs/opportunity_entry", "$defs": schema["$defs"]}
            )
            opp_validator.validate(opp_doc)

