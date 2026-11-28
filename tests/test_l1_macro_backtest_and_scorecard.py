from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import l1_compass_scorecard as cs
import l1_macro_backtest as l1b


def _make_fred_fixture() -> dict[str, tuple[list[str], dict[str, float]]]:
    dates = [f"2022-01-{d:02d}" for d in range(1, 29)] + [f"2022-02-{d:02d}" for d in range(1, 29)] + [
        f"2022-03-{d:02d}" for d in range(1, 29)
    ]
    # 84 observations; 63-obs jump in DFII10 = +0.90%, DGS10 = +1.00%
    dfii = {dt: -0.9 + (0.015 * i) for i, dt in enumerate(dates)}
    dgs = {dt: 1.5 + (0.016 * i) for i, dt in enumerate(dates)}
    hy = {dt: 3.5 + (0.01 * i) for i, dt in enumerate(dates)}
    return {
        "DFII10": (dates, dfii),
        "DGS10": (dates, dgs),
        "BAMLH0A0HYM2": (dates, hy),
    }


def test_causal_l1_macro_state_triggers_2022_rate_shock_and_postures() -> None:
    fred = _make_fred_fixture()

    # Rate shock active when DFII10 jumps >= +0.55 over 63 obs and QQQ is below MA120
    st_shock = l1b.classify_causal_l1_macro_state(
        "2022-03-25",
        fred_sorted=fred,
        breadth_ratio=0.25,
        spy_below_ma120=True,
        qqq_below_ma120=True,
    )
    assert st_shock["rate_shock_us_short_active"] is True
    assert st_shock["macro_offense_posture"] == "offensive"

    # Choppy / directionless tape without rate shock -> defensive_wait (1.0x cap)
    st_chop = l1b.classify_causal_l1_macro_state(
        "2022-01-10",
        fred_sorted=fred,
        breadth_ratio=0.38,
        spy_below_ma120=False,
        qqq_below_ma120=False,
    )
    assert st_chop["rate_shock_us_short_active"] is False
    assert st_chop["macro_offense_posture"] == "defensive_wait"

    # Strong trend breadth -> offensive (3.0x cap)
    st_bull = l1b.classify_causal_l1_macro_state(
        "2022-01-10",
        fred_sorted=fred,
        breadth_ratio=0.72,
        spy_below_ma120=False,
        qqq_below_ma120=False,
    )
    assert st_bull["macro_offense_posture"] == "offensive"


def test_slot_portfolio_respects_concurrency_and_compounds() -> None:
    trades = [
        {"symbol": "A", "entry_date": "2020-01-02", "exit_date": "2020-06-01", "realized_return_pct": 50.0, "was_pyramided": True},
        {"symbol": "B", "entry_date": "2020-01-03", "exit_date": "2020-06-02", "realized_return_pct": -10.0, "was_pyramided": False},
        {"symbol": "C", "entry_date": "2020-01-04", "exit_date": "2020-06-03", "realized_return_pct": 100.0, "was_pyramided": True},
    ]
    res = l1b._simulate_slot_portfolio(trades, max_slots=2, start_year=2020, end_year=2020)
    assert res["trades_taken"] == 2  # C blocked because 2 slots already open
    assert res["pyramided_trades"] == 1
    assert res["win_rate_pct"] == 50.0
    assert res["total_multiple"] > 1.0


def test_compass_forward_scorecard_long_short_and_aggregation() -> None:
    bars_up = [
        {"date": f"2026-10-{d:02d}", "open": 100 + d, "high": 101 + d, "low": 99 + d, "close": 100 + d}
        for d in range(1, 28)
    ]
    bars_down = [
        {"date": f"2026-10-{d:02d}", "open": 130 - d, "high": 131 - d, "low": 129 - d, "close": 130 - d}
        for d in range(1, 28)
    ]

    ev_long = cs.evaluate_leader_forward_performance("NVDA", "long", "2026-10-01", bars_up)
    assert ev_long["status"] == "settled_30d"
    assert ev_long["ret_now_pct"] > 0
    assert ev_long["ret_30d_pct"] is not None
    assert ev_long["mfe_pct"] > 0

    ev_short = cs.evaluate_leader_forward_performance("QQQ", "short", "2026-10-01", bars_down)
    assert ev_short["status"] == "settled_30d"
    assert ev_short["ret_now_pct"] > 0  # Short on falling asset is positive return
    assert ev_short["mfe_pct"] > 0

    class _FakeStore:
        def list_compass_runs(self, limit: int = 50):
            return [{"run_id": "run_1", "finished_at_utc": "2026-10-01T12:00:00Z", "regime_title": "Test Regime"}]

        def get_compass_run(self, run_id: str):
            return {
                "run_id": run_id,
                "finished_at_utc": "2026-10-01T12:00:00Z",
                "result": {
                    "regime_title": "Test Regime",
                    "macro_offense_posture": "offensive",
                    "abstained": False,
                    "directions": [
                        {
                            "title": "AI算力龙头",
                            "direction": "long",
                            "conviction": "high",
                            "cycle_stage": "stage2_continuation",
                            "primary_driver": {"dimension": "技术与产业迭代"},
                            "leaders": [{"symbol": "NVDA", "leg": "long"}],
                        },
                        {
                            "title": "高估值双杀做空",
                            "direction": "short",
                            "conviction": "high",
                            "cycle_stage": "stage1_inflection",
                            "primary_driver": {"dimension": "宏观双核"},
                            "leaders": [{"symbol": "QQQ", "leg": "short"}],
                        },
                    ],
                },
            }

    sc = cs.compute_compass_forward_scorecard(
        store=_FakeStore(),
        bars_provider=lambda sym: bars_up if sym == "NVDA" else bars_down,
    )
    assert sc["total_runs"] == 1
    assert sc["total_direction_cards"] == 2
    assert sc["overall"]["hit_rate_pct"] == 100.0
    assert sc["by_macro_offense_posture"]["offensive"]["scored_count"] == 2
    assert "技术与产业迭代" in sc["by_driver_dimension"]
    assert "宏观双核" in sc["by_driver_dimension"]
