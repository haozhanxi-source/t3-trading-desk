from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import trade_planner as tp


def test_heavy_logic_base_respects_single_position_cap_instead_of_blind_3x() -> None:
    """High margin-of-safety 25% base with 35% cap -> only 10% remaining headroom (1 Chanlun add), never 75%."""
    plan = tp.calculate_position_plan(
        symbol="NVDA",
        direction="long",
        entry_price=100.0,
        tactical_stop_30m=95.0,
        structural_stop_daily=90.0,
        target_price=130.0,
        account_equity=1_000_000.0,
        account_currency="USD",
        l1_conviction="high",
        l1_cycle_stage="stage2_continuation",
        macro_offense_posture="offensive",
        base_position_pct=25.0,
        max_position_pct=35.0,
        margin_of_safety="high",
    )
    mw = plan["offensive_campaign"]["main_wave_pyramid_plan"]
    assert mw["base_sizing_mode"] == "logic_position_pct"
    assert mw["base_position_pct_actual"] == 25.0
    assert mw["max_position_pct_cap"] == 35.0
    assert mw["remaining_pyramid_headroom_pct"] == 10.0
    assert mw["implied_base_stop_loss_pct"] == 1.25  # 25% position * 5% stop distance = 1.25% equity risk
    # Never blindly multiplies 25% by 3x (=75%); capped cleanly at 1.4x (35% total) in 2 tranches (T1 base + T2 fill)
    assert mw["effective_max_multiple"] == 1.4
    assert len(mw["tranches"]) == 2
    assert mw["total_planned_qty"] == 3500


def test_light_trial_base_splits_remaining_headroom_across_chanlun_adds() -> None:
    """Low margin-of-safety 8% trial base with 35% cap -> splits remaining headroom across T2 + T3."""
    plan = tp.calculate_position_plan(
        symbol="NVDA",
        direction="long",
        entry_price=100.0,
        tactical_stop_30m=95.0,
        structural_stop_daily=90.0,
        target_price=130.0,
        account_equity=1_000_000.0,
        account_currency="USD",
        l1_conviction="high",
        l1_cycle_stage="stage1_inflection",
        macro_offense_posture="offensive",
        margin_of_safety="low",
        max_position_pct=35.0,
    )
    mw = plan["offensive_campaign"]["main_wave_pyramid_plan"]
    assert mw["base_position_pct_actual"] == 8.0
    assert mw["remaining_pyramid_headroom_pct"] == 27.0
    assert mw["implied_base_stop_loss_pct"] == 0.4
    # Bounded jointly by L1 3.0x and 35% cap -> 24% (3.0x of 8%) across 3 tranches (T1 base + T2 + T3)
    assert len(mw["tranches"]) == 3
    assert mw["total_planned_qty"] == 2400
    assert mw["effective_max_multiple"] == 3.0


def test_defensive_wait_still_locks_pyramiding_even_with_max_position_cap() -> None:
    plan = tp.calculate_position_plan(
        symbol="NVDA",
        direction="long",
        entry_price=100.0,
        tactical_stop_30m=95.0,
        structural_stop_daily=90.0,
        target_price=130.0,
        account_equity=1_000_000.0,
        account_currency="USD",
        macro_offense_posture="defensive_wait",
        base_position_pct=12.0,
        max_position_pct=35.0,
    )
    mw = plan["offensive_campaign"]["main_wave_pyramid_plan"]
    assert mw["base_position_pct_actual"] == 12.0
    assert mw["effective_max_multiple"] == 1.0
    assert len(mw["tranches"]) == 1
