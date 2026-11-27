"""Offline FastAPI & pipeline integration tests for the Three-Ring Self-Evolving Investment System.

Covers:
  1. All 13 `/api/evolution/*` FastAPI endpoints with full isolation (`tmp_path` + `EVOLUTION_DB_PATH`
     + isolated `portfolio_dir` & `research_root`, zero production DB or live network calls).
  2. `GET /api/portfolio/opportunities` top-level flattening of `backfill.horizons`.
  3. Pipeline hooks:
     - `backend.macro_compass.build_compass_brief()` & `build_compass_prompt()`
     - `backend.deep_research.build_research_brief()`, `build_research_prompt()`, &
       `normalize_research_output()`
     - `scripts.daily_sentinel.run_daily_sentinel(..., run_evolution_backfill=True)` &
       `format_sentinel_markdown()`
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
for _p in (ROOT_DIR, SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend import app as backend_app
from backend import deep_research, macro_compass
from backend.app import create_app
from backend.cache import CACHE
from scripts import daily_sentinel
from scripts import episodic_memory as scripts_em
from scripts import evolution_engine as scripts_ee
from scripts import evolution_store as scripts_es
from scripts import portfolio_manager as scripts_pm
from scripts import research_archive as scripts_ra

# ---------------------------------------------------------------------------
# Isolation Fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def evo_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Build an isolated TestClient with tmp_path SQLite DBs and zero live network calls."""
    evo_db = tmp_path / "evolution" / "evolution.db"
    portfolio_dir = tmp_path / "portfolio"
    research_dir = tmp_path / "research"
    portfolio_dir.mkdir(parents=True, exist_ok=True)
    research_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EVOLUTION_DB_PATH", str(evo_db))

    # Isolate portfolio & research directories on both backend.app aliases and scripts.* modules
    monkeypatch.setattr(backend_app.pm, "DEFAULT_PORTFOLIO_DIR", str(portfolio_dir))
    monkeypatch.setattr(scripts_pm, "DEFAULT_PORTFOLIO_DIR", str(portfolio_dir))
    monkeypatch.setattr(backend_app.ra, "DEFAULT_RESEARCH_DIR", str(research_dir))
    monkeypatch.setattr(scripts_ra, "DEFAULT_RESEARCH_DIR", str(research_dir))

    # Clear cached EvolutionStore instances and backend TTL cache
    backend_app.evo_store._STORE_CACHE.clear()
    scripts_es._STORE_CACHE.clear()
    CACHE.clear()

    # Initialize an empty portfolio account so portfolio operations never fail on missing account
    backend_app.pm.init_portfolio(portfolio_dir=str(portfolio_dir), equity=100_000.0, base_currency="USD")

    app = create_app(frontend_dist=str(tmp_path / "no_frontend"))
    client = TestClient(app)

    return {
        "client": client,
        "evo_db": evo_db,
        "portfolio_dir": portfolio_dir,
        "research_dir": research_dir,
    }


def _make_linear_bars(start_date: str, days: int, start_price: float, end_price: float) -> list[dict[str, Any]]:
    start_dt = date.fromisoformat(start_date)
    bars: list[dict[str, Any]] = []
    for i in range(days + 1):
        cur_dt = start_dt + timedelta(days=i)
        px = start_price + (end_price - start_price) * (i / max(1, days))
        bars.append(
            {
                "date": cur_dt.isoformat(),
                "open": round(px, 4),
                "high": round(px * 1.01, 4),
                "low": round(px * 0.99, 4),
                "close": round(px, 4),
            }
        )
    return bars


# ---------------------------------------------------------------------------
# 1. Scorecard Endpoint
# ---------------------------------------------------------------------------


def test_scorecard_endpoint_schema(evo_client: dict[str, Any]) -> None:
    client: TestClient = evo_client["client"]
    resp = client.get("/api/evolution/scorecard")
    assert resp.status_code == 200
    data = resp.json()

    assert isinstance(data["l0_invariants"], list)
    assert len(data["l0_invariants"]) == 7
    assert isinstance(data["l0_survival_gates"], dict)
    assert isinstance(data["north_star"], dict)
    assert isinstance(data["layers"], dict)
    for layer_key in ("l1", "l2", "l3", "l4"):
        assert layer_key in data["layers"], f"missing layers.{layer_key}"
    assert isinstance(data["attribution_by_layer"], list)
    assert len(data["attribution_by_layer"]) >= 4
    assert isinstance(data["ring_status"], dict)
    assert isinstance(data["active_parameter_overrides"], dict)


# ---------------------------------------------------------------------------
# 2. Episodic Memory Seed, List, Create, Patch, Retrieve Endpoints
# ---------------------------------------------------------------------------


def test_episodes_seed_idempotent_and_filtering(evo_client: dict[str, Any]) -> None:
    client: TestClient = evo_client["client"]

    # First seed inserts all 6 institutional episodes
    r1 = client.post("/api/evolution/episodes/seed")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["seeded_count"] == 6
    assert d1["total_active"] == 6
    assert len(d1["episodes"]) == 6

    # Second seed is strictly idempotent
    r2 = client.post("/api/evolution/episodes/seed")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["seeded_count"] == 0
    assert d2["total_active"] == 6

    # Filter by layer and active_only
    r_l1 = client.get("/api/evolution/episodes", params={"layer": "L1", "active_only": True})
    assert r_l1.status_code == 200
    l1_eps = r_l1.json()["episodes"]
    assert len(l1_eps) >= 1
    assert all(ep["layer"] == "L1" and ep["active"] is True for ep in l1_eps)

    r_l3 = client.get("/api/evolution/episodes", params={"layer": "L3", "active_only": True})
    assert r_l3.status_code == 200
    l3_eps = r_l3.json()["episodes"]
    assert len(l3_eps) >= 1
    assert all(ep["layer"] == "L3" and ep["active"] is True for ep in l3_eps)


def test_episodes_create_aliases_canonical_and_patch_lifecycle(evo_client: dict[str, Any]) -> None:
    client: TestClient = evo_client["client"]

    # Create using frontend alias fields (pattern_summary, lesson_rule, anti_pattern, regime_tags, direction_bias)
    alias_payload = {
        "layer": "L3",
        "case_type": "trap_warning",
        "title": "H2 放量指引陷阱案例",
        "asset_class": "us_equity",
        "sector_theme": "AI 光模块",
        "direction_bias": "long",
        "regime_tags": ["rate_high", "h2_weighting"],
        "pattern_summary": "H1 营收仅完成全年指引 30%，隐含 H2 环比翻倍却无 PO 支撑。",
        "lesson_rule": "凡 H2 隐含环比增速 >40% 且缺乏法律约束力 PO 的成长股，降级观察并红蓝对抗审计。",
        "anti_pattern": "轻信管理层口头框架协议并外推全年高增。",
        "leading_indicators": ["book_to_bill", "quarterly_po_backlog"],
        "source_symbol": "NVDA",
    }
    r_alias = client.post("/api/evolution/episodes", json=alias_payload)
    assert r_alias.status_code == 200
    ep_alias = r_alias.json()["episode"]
    ep_id = ep_alias["episode_id"]
    assert ep_alias["case_type"] == "trap_avoided"
    assert ep_alias["pattern_summary"] == alias_payload["pattern_summary"]
    assert ep_alias["lesson_rule"] == alias_payload["lesson_rule"]
    assert ep_alias["anti_pattern"] == alias_payload["anti_pattern"]
    assert ep_alias["active"] is True

    # Create using canonical fields (core_pattern, decision_rule, falsification_signal, regime_signature)
    canonical_payload = {
        "layer": "L4",
        "case_type": "big_move_win",
        "title": "30m 三买推仓放大右尾",
        "asset_class": "commodity",
        "sector_theme": "铜矿供给缺口",
        "direction": "long",
        "regime_signature": ["easing_steepening"],
        "core_pattern": "日线突破 ZG 后 30m 缩量回踩不破前低，保本后在 1.5R 处推仓。",
        "decision_rule": "确认保本锁仓且利润垫回撤不超上限后，沿 30m 二买/三买顺势加仓。",
        "falsification_signal": "30m 跌破中枢下沿且日线收破 ZG。",
    }
    r_canon = client.post("/api/evolution/episodes", json=canonical_payload)
    assert r_canon.status_code == 200
    ep_canon = r_canon.json()["episode"]
    assert ep_canon["structure_pattern"] == canonical_payload["core_pattern"]
    assert ep_canon["lesson_summary"] == canonical_payload["decision_rule"]
    assert ep_canon["failure_mode"] == canonical_payload["falsification_signal"]

    # PATCH: update title/rule and archive (active=False)
    r_arch = client.patch(
        f"/api/evolution/episodes/{ep_id}",
        json={
            "active": False,
            "title": "H2 放量指引陷阱案例（已归档）",
            "lesson_rule": "已修订：要求至少两季度 PO 连续兑现。",
        },
    )
    assert r_arch.status_code == 200
    archived = r_arch.json()["episode"]
    assert archived["active"] is False
    assert "已归档" in archived["title"]
    assert "PO 连续兑现" in archived["lesson_rule"]

    # Verify active_only=True excludes the archived episode
    r_active = client.get("/api/evolution/episodes", params={"active_only": True})
    assert r_active.status_code == 200
    active_ids = {e["episode_id"] for e in r_active.json()["episodes"]}
    assert ep_id not in active_ids

    # PATCH: reactivate (active=True)
    r_react = client.patch(f"/api/evolution/episodes/{ep_id}", json={"active": True})
    assert r_react.status_code == 200
    assert r_react.json()["episode"]["active"] is True

    # PATCH unknown ID -> 404
    r_404 = client.patch("/api/evolution/episodes/nonexistent-ep-999", json={"active": False})
    assert r_404.status_code == 404


def test_episodes_retrieve_l1_ticker_stripped_and_l3(evo_client: dict[str, Any]) -> None:
    client: TestClient = evo_client["client"]
    assert client.post("/api/evolution/episodes/seed").status_code == 200

    # Inject an L1 episode deliberately containing tickers & universe names to verify strict stripping
    r_add = client.post(
        "/api/evolution/episodes",
        json={
            "layer": "L1",
            "case_type": "trap_avoided",
            "title": "高通胀滞胀期 NVDA 与 CU0 错配警示",
            "asset_class": "macro",
            "sector_theme": "us_semis_ai",
            "direction": "both",
            "regime_tags": ["stagflation", "inflation_unanchored"],
            "pattern_summary": "恶性高通胀失锚期，长久期科技股 NVDA、AAPL 与 600519.SS 估值承压，GC=F 实物抗滞胀。",
            "lesson_rule": "通胀失锚时剥离长久期估值幻想，严禁照抄 us_semis_ai 历史代码。",
            "source_symbol": "NVDA",
        },
    )
    assert r_add.status_code == 200

    # Retrieve mode="l1"
    r_l1 = client.post(
        "/api/evolution/episodes/retrieve",
        json={"mode": "l1", "regime_preset": "stagflation", "top_k": 5},
    )
    assert r_l1.status_code == 200
    l1_body = r_l1.json()
    assert l1_body["mode"] == "l1"
    assert len(l1_body["cases"]) >= 1

    serialized_l1 = json.dumps(l1_body["cases"], ensure_ascii=False)
    for forbidden_token in ("NVDA", "AAPL", "CU0", "GC=F", "600519", "us_semis_ai"):
        assert forbidden_token not in serialized_l1, f"L1 retrieved case leaked ticker/universe token: {forbidden_token}"

    # Retrieve mode="l3"
    r_l3 = client.post(
        "/api/evolution/episodes/retrieve",
        json={
            "mode": "l3",
            "asset_class": "commodity",
            "sector_theme": "有色金属",
            "direction_bias": "short",
            "top_k": 4,
        },
    )
    assert r_l3.status_code == 200
    l3_body = r_l3.json()
    assert l3_body["mode"] == "l3"
    assert isinstance(l3_body["cases"], list)
    assert len(l3_body["cases"]) >= 1
    assert all("lesson_rule" in c and "warning_text" in c for c in l3_body["cases"])


# ---------------------------------------------------------------------------
# 3. Proposals: L0 Veto, Bounds Guard, Detect, and Full Human-Gated Lifecycle
# ---------------------------------------------------------------------------


def test_proposals_validation_guards_and_detect(evo_client: dict[str, Any]) -> None:
    client: TestClient = evo_client["client"]

    # 1) target_layer="L0" -> 400
    r_l0 = client.post(
        "/api/evolution/proposals",
        json={
            "target_layer": "L0",
            "title": "尝试修改 L0 宪法",
            "rationale": "非法修改 L0",
            "parameter_key": "l0.rule",
            "proposed_value": 1,
        },
    )
    assert r_l0.status_code == 400

    # 2) L0 forbidden keyword ("disable_stop_loss") -> 400
    r_kw = client.post(
        "/api/evolution/proposals",
        json={
            "target_layer": "L4",
            "category": "l4_geometry",
            "title": "尝试 disable_stop_loss 提高胜率",
            "rationale": "测试 L0 禁用关键词拦截",
            "parameter_key": "l4.be_lock_trigger_r",
            "proposed_value": 1.15,
        },
    )
    assert r_kw.status_code == 400

    # 3) Out-of-bounds parameter value -> 400 (l4.be_lock_trigger_r bounds are [0.8, 100.0])
    r_oob = client.post(
        "/api/evolution/proposals",
        json={
            "target_layer": "L4",
            "category": "l4_geometry",
            "title": "越界参数测试",
            "rationale": "超过最大上界 100.0",
            "parameter_key": "l4.be_lock_trigger_r",
            "proposed_value": 150.0,
        },
    )
    assert r_oob.status_code == 400

    # 4) Valid L4 proposal -> 200
    r_ok = client.post(
        "/api/evolution/proposals",
        json={
            "target_layer": "L4",
            "category": "l4_geometry",
            "title": "微调保本锁仓阈值至 1.15R",
            "rationale": "减少 30m 正常回踩导致的过早保本扫出，保留右侧主升仓位。",
            "parameter_key": "l4.be_lock_trigger_r",
            "proposed_value": 1.15,
        },
    )
    assert r_ok.status_code == 200
    prop = r_ok.json()["proposal"]
    assert prop["target_layer"] == "L4"
    assert prop["parameter_key"] == "l4.be_lock_trigger_r"
    assert prop["proposed_value"] == 1.15
    assert prop["status"] == "draft"
    assert prop["verification_status"] == "pending"

    # 5) GET /api/evolution/proposals & POST /api/evolution/proposals/detect
    r_list = client.get("/api/evolution/proposals")
    assert r_list.status_code == 200
    list_body = r_list.json()
    assert len(list_body["proposals"]) == 1
    assert "l4.be_lock_trigger_r" in list_body["parameter_bounds"]
    assert isinstance(list_body["active_overrides"], dict)
    assert isinstance(list_body["blind_spots"], list)

    r_det = client.post("/api/evolution/proposals/detect")
    assert r_det.status_code == 200
    assert isinstance(r_det.json()["blind_spots"], list)


def test_proposal_full_human_gated_lifecycle(evo_client: dict[str, Any]) -> None:
    client: TestClient = evo_client["client"]

    # Create valid L4 proposal
    r_create = client.post(
        "/api/evolution/proposals",
        json={
            "target_layer": "L4",
            "category": "l4_geometry",
            "title": "保本锁仓微调 1.15R",
            "rationale": "防止 1.0R 处频繁被 30m 噪点震出",
            "parameter_key": "l4.be_lock_trigger_r",
            "proposed_value": 1.15,
        },
    )
    assert r_create.status_code == 200
    pid = r_create.json()["proposal"]["proposal_id"]

    # Step 1: Verify (with 0 closed trades, gate will fail due to insufficient sample)
    r_ver = client.post(f"/api/evolution/proposals/{pid}/verify")
    assert r_ver.status_code == 200
    verified = r_ver.json()["proposal"]
    assert isinstance(verified.get("verification_report"), dict)
    assert verified["gate_passed"] is False
    assert verified["verification_status"] == "failed"

    # Step 2: Attempting action="apply" before approve MUST return 400
    r_premature_apply = client.post(
        f"/api/evolution/proposals/{pid}/decision",
        json={"action": "apply", "reviewer_note": "try bypass"},
    )
    assert r_premature_apply.status_code == 400

    # Step 3: Attempting force_override=True with empty reviewer_note MUST return 400
    r_no_note = client.post(
        f"/api/evolution/proposals/{pid}/decision",
        json={"action": "approve", "force_override": True, "reviewer_note": ""},
    )
    assert r_no_note.status_code == 400

    # Step 4: Approve with force_override=True and explicit reviewer_note -> 200
    r_approve = client.post(
        f"/api/evolution/proposals/{pid}/decision",
        json={
            "action": "approve",
            "force_override": True,
            "reviewer_note": "样本仍在积累中，人工核准先行小步试点 1.15R。",
        },
    )
    assert r_approve.status_code == 200
    assert r_approve.json()["proposal"]["status"] == "approved"

    # Step 5: Apply -> reflected in active_overrides & scorecard active_parameter_overrides
    r_apply = client.post(
        f"/api/evolution/proposals/{pid}/decision",
        json={"action": "apply", "reviewer_note": "生效执行"},
    )
    assert r_apply.status_code == 200
    apply_body = r_apply.json()
    assert apply_body["proposal"]["status"] == "applied"
    assert apply_body["active_overrides"]["l4.be_lock_trigger_r"]["value"] == 1.15
    assert apply_body["active_overrides"]["l4.be_lock_trigger_r"]["source"] == "applied_proposal"

    r_sc = client.get("/api/evolution/scorecard")
    assert r_sc.status_code == 200
    sc_overrides = r_sc.json()["active_parameter_overrides"]
    assert sc_overrides["l4.be_lock_trigger_r"]["value"] == 1.15
    assert sc_overrides["l4.be_lock_trigger_r"]["source"] == "applied_proposal"

    # Step 6: Rollback -> restores default (source reverts to "default")
    r_rb = client.post(
        f"/api/evolution/proposals/{pid}/decision",
        json={"action": "rollback", "reviewer_note": "回滚至默认 1.0R"},
    )
    assert r_rb.status_code == 200
    rb_body = r_rb.json()
    assert rb_body["proposal"]["status"] == "rolled_back"
    assert rb_body["active_overrides"]["l4.be_lock_trigger_r"]["value"] == 1.0
    assert rb_body["active_overrides"]["l4.be_lock_trigger_r"]["source"] == "default"


# ---------------------------------------------------------------------------
# 4. Backfill, Backfill-History, and Flattened Portfolio Opportunities
# ---------------------------------------------------------------------------


def test_backfill_endpoints_and_opportunity_flattening(
    evo_client: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = evo_client["client"]
    portfolio_dir = str(evo_client["portfolio_dir"])

    # Log a Track C opportunity dated 120 days ago so 30d and 90d horizons resolve deterministically
    logged_day = (date.today() - timedelta(days=120)).isoformat()
    log_res = backend_app.pm.log_opportunity(
        symbol="NVDA",
        market="US",
        sector_theme="us_semis_ai",
        direction="long",
        kind="l1_direction_call",
        anchor_price=100.0,
        planned_stop_price=90.0,
        root_cause_tag="l2_entry_hesitation",
        lesson_note="错失主升浪",
        provenance={"anchor_date": logged_day},
        portfolio_dir=portfolio_dir,
    )
    opp_id = log_res["opportunity"]["opportunity_id"]

    # Deterministic offline price_fetcher returning linear bars for NVDA (+40%) and benchmark SPY (+10%)
    def _fake_price_fetcher(sym: str) -> list[dict[str, Any]]:
        if sym.upper() == "SPY":
            return _make_linear_bars(logged_day, 125, 100.0, 110.0)
        return _make_linear_bars(logged_day, 125, 100.0, 140.0)

    # Patch run_outcome_backfill on backend_app.evo_engine to inject our offline price_fetcher
    orig_run_backfill = backend_app.evo_engine.run_outcome_backfill

    def _offline_backfill(**kwargs: Any) -> dict[str, Any]:
        kwargs["price_fetcher"] = _fake_price_fetcher
        return orig_run_backfill(**kwargs)

    monkeypatch.setattr(backend_app.evo_engine, "run_outcome_backfill", _offline_backfill)

    # POST /api/evolution/backfill
    r_bf = client.post("/api/evolution/backfill", json={"dry_run": False, "max_items": 50})
    assert r_bf.status_code == 200
    bf_body = r_bf.json()
    assert "run" in bf_body and "scorecard" in bf_body
    assert bf_body["run"]["opportunities_checked"] >= 1
    assert bf_body["run"]["opportunities_updated"] >= 1

    # GET /api/evolution/backfill-history
    r_hist = client.get("/api/evolution/backfill-history", params={"limit": 10})
    assert r_hist.status_code == 200
    hist_body = r_hist.json()
    assert isinstance(hist_body["runs"], list) and len(hist_body["runs"]) >= 1
    assert isinstance(hist_body["l3_predictions"], list)

    # GET /api/portfolio/opportunities flattens backfill.horizons to top-level keys
    r_opps = client.get("/api/portfolio/opportunities")
    assert r_opps.status_code == 200
    opps = r_opps.json()["opportunities"]
    target = next(o for o in opps if o["opportunity_id"] == opp_id)
    assert target["return_30d_pct"] is not None and target["return_30d_pct"] > 0
    assert target["return_90d_pct"] is not None and target["return_90d_pct"] > target["return_30d_pct"]
    assert target["r_30d"] is not None and target["r_90d"] is not None
    assert target["mfe_pct"] is not None and target["mae_pct"] is not None
    assert "stop_hit_first" in target
    assert target["backfill"]["horizons"]["90d"]["stop_hit_before_mfe"] is False
    assert target["backfill_status"] in ("partial", "resolved")
    assert target["resolved_at_utc"] is not None


# ---------------------------------------------------------------------------
# 5. Pipeline Hooks: Macro Compass (L1), Deep Research (L3), Daily Sentinel (L4)
# ---------------------------------------------------------------------------


def test_macro_compass_hook_includes_ticker_stripped_warnings_and_prompt_rule(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVOLUTION_DB_PATH", str(tmp_path / "evo_l1.db"))
    scripts_es._STORE_CACHE.clear()
    backend_app.evo_store._STORE_CACHE.clear()

    # Pass explicit episodic warnings containing raw tickers/universes to prove brief sanitizes them
    raw_warnings = [
        {
            "episode_id": "ep-test-l1",
            "layer": "L1",
            "case_type": "trap_avoided",
            "title": "滞胀期 NVDA 与 CU0 教训",
            "structure_pattern": "高通胀失锚期 NVDA 与 600519.SS 估值承压，不要锚定 us_semis_ai。",
            "lesson_summary": "先核查通胀锚与实际利率成因，不照搬 AAPL 历史涨幅。",
            "evidence_refs": ["NVDA", "CU0"],
        }
    ]
    minimal_macro_overview = {
        "fetched_at_utc": "2026-11-27T00:00:00Z",
        "sources_status": {"live_macro": "ok"},
        "regime_tags": ["stagflation_risk"],
        "headline_metrics": {"vix": 22.0, "us10y": 4.6, "dxy": 105.0},
        "china_macro": {},
        "anchors": {"items": []},
    }
    brief = macro_compass.build_compass_brief(
        macro_overview=minimal_macro_overview,
        episodic_warnings=raw_warnings,
    )
    warnings = brief["historical_regime_warnings"]
    assert isinstance(warnings, list) and len(warnings) == 1
    serialized = json.dumps(warnings, ensure_ascii=False)
    for forbidden in ("NVDA", "AAPL", "CU0", "600519", "us_semis_ai"):
        assert forbidden not in serialized

    prompt = macro_compass.build_compass_prompt(brief_path="brief.json")
    assert "historical_regime_warnings" in prompt
    assert "去锚定" in prompt


def test_deep_research_hook_episodes_and_confidence_normalization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVOLUTION_DB_PATH", str(tmp_path / "evo_l3.db"))
    scripts_es._STORE_CACHE.clear()
    backend_app.evo_store._STORE_CACHE.clear()
    scripts_em.seed_default_episodes()

    archive_loaded = {
        "state": {
            "revision": 1,
            "status": "watchlist",
            "direction_bias": "short",
            "thesis_summary": "铜矿供给过剩预期",
            "layer1_drivers": {"primary": "商品供需平衡与库存周期", "secondary": "宏观双核"},
            "instrument": {"name": "沪铜", "subtype": "base_metal"},
            "triggers": [],
            "events": [],
        },
        "thesis_md": "# 沪铜研究档案\n",
        "recent_evidence": [],
    }
    brief = deep_research.build_research_brief(
        symbol="CU0",
        market="CN_FUTURES",
        asset_class="commodity",
        archive_loaded=archive_loaded,
        research_bundle=None,
        dual_snapshot=None,
    )
    assert "historical_episodic_cases" in brief
    assert isinstance(brief["historical_episodic_cases"], list)
    assert len(brief["historical_episodic_cases"]) >= 1

    prompt = deep_research.build_research_prompt(
        brief_path="brief.json",
        symbol="CU0",
        market="CN_FUTURES",
        asset_class="commodity",
        name="沪铜",
    )
    assert '"confidence"' in prompt
    assert "historical_episodic_cases" in prompt

    long_md = "# 深度研报\n\n" + ("这是一段用于测试的结构化投研正文，包含供需平衡表与红蓝对抗分析。" * 5)
    existing_state = {"status": "watchlist"}

    for valid_conf in ("high", "medium", "low"):
        norm = deep_research.normalize_research_output(
            {"thesis_md": long_md, "direction_bias": "short", "status": "watchlist", "confidence": valid_conf.upper()},
            existing_state=existing_state,
            symbol="CU0",
        )
        assert norm["confidence"] == valid_conf

    # Invalid confidence falls back cleanly to "medium"
    norm_invalid = deep_research.normalize_research_output(
        {"thesis_md": long_md, "direction_bias": "short", "status": "watchlist", "confidence": "ultra_certain"},
        existing_state=existing_state,
        symbol="CU0",
    )
    assert norm_invalid["confidence"] == "medium"


def test_daily_sentinel_hook_attaches_and_renders_evolution_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evo_db = tmp_path / "evo_sentinel.db"
    portfolio_dir = tmp_path / "portfolio"
    research_dir = tmp_path / "research"
    portfolio_dir.mkdir(parents=True, exist_ok=True)
    research_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EVOLUTION_DB_PATH", str(evo_db))
    scripts_es._STORE_CACHE.clear()
    backend_app.evo_store._STORE_CACHE.clear()
    scripts_em.seed_default_episodes()

    scripts_pm.init_portfolio(portfolio_dir=str(portfolio_dir), equity=100_000.0, base_currency="USD")

    # Stub evolution_engine.run_outcome_backfill on both module aliases so zero network fetches occur
    fake_bf = {
        "run_id": "bf-sentinel-test-001",
        "opportunities_checked": 3,
        "opportunities_updated": 2,
        "predictions_checked": 1,
        "predictions_updated": 1,
        "errors": [],
    }
    monkeypatch.setattr(scripts_ee, "run_outcome_backfill", lambda **kwargs: fake_bf)
    monkeypatch.setattr(backend_app.evo_engine, "run_outcome_backfill", lambda **kwargs: fake_bf)

    report = daily_sentinel.run_daily_sentinel(
        portfolio_dir=str(portfolio_dir),
        research_root=str(research_dir),
        ref_date=date(2026, 11, 27),
        snapshot_fetcher=lambda _sym: None,
        research_fetcher=lambda _sym: None,
        run_evolution_backfill=True,
    )

    assert "evolution_summary" in report
    evo = report["evolution_summary"]
    assert evo["backfill_run_id"] == "bf-sentinel-test-001"
    assert evo["opportunities_checked"] == 3
    assert evo["opportunities_updated"] == 2
    assert evo["predictions_checked"] == 1
    assert evo["predictions_updated"] == 1
    assert evo["active_episodes_count"] >= 6

    md = daily_sentinel.format_sentinel_markdown(report)
    assert "【内环自进化回填与记分卡摘要】" in md
    assert "价格路径回填" in md
    assert "北极星记分卡" in md
    assert "记忆库与外环提案" in md


# ---------------------------------------------------------------------------
# 6. Codex Review Regression Suite (API & Pipeline Findings #4, #9, #11, #12, #13)
# ---------------------------------------------------------------------------


def test_f4_deep_research_extract_entry_price_and_record_l3_shape(
    tmp_path: Path,
) -> None:
    extracted = deep_research._extract_entry_price(
        {"daily": {"technicals": {"last_close": 142.5}}},
        {},
    )
    assert extracted == 142.5

    store = scripts_es.get_evolution_store(str(tmp_path / "evo_f4.db"))
    # Exact dict shape emitted by backend/deep_research.py
    record_dict = {
        "prediction_id": "l3:NVDA:rev2",
        "symbol": "NVDA",
        "market": "US",
        "archive_revision": 2,
        "recorded_at_utc": scripts_ra.utc_now_str(),
        "direction_bias": "long",
        "confidence": "high",
        "predicted_prob": 0.75,
        "anchor_price": extracted,
        "benchmark_symbol": "SMH",
        "leading_kpis": ["hyperscaler_capex", "rack_shipments"],
        "red_team_risks": ["Gross margin compression below 70%"],
    }
    saved = store.record_l3_prediction(record_dict)
    assert saved["prediction_id"] == "l3:NVDA:rev2"
    assert saved["anchor_price"] == 142.5
    assert saved["predicted_prob"] == 0.75
    assert saved["leading_kpis"] == ["hyperscaler_capex", "rack_shipments"]
    assert saved["red_team_risks"] == ["Gross margin compression below 70%"]


def test_f9_default_source_and_applied_min_rr_floor_enforced_by_trade_planner(
    evo_client: dict[str, Any],
) -> None:
    from scripts import trade_planner

    client: TestClient = evo_client["client"]

    # Untouched default params have source == "default" in both scorecard and proposals endpoints
    sc_overrides = client.get("/api/evolution/scorecard").json()["active_parameter_overrides"]
    prop_overrides = client.get("/api/evolution/proposals").json()["active_overrides"]
    assert sc_overrides["l4.min_rr_floor"]["value"] == 2.5
    assert sc_overrides["l4.min_rr_floor"]["source"] == "default"
    assert prop_overrides["l4.min_rr_floor"]["value"] == 2.5
    assert prop_overrides["l4.min_rr_floor"]["source"] == "default"

    aligned_long = {
        "alignment_status": "aligned_trigger",
        "daily_bias": "long",
        "intraday_action": "entry_long",
    }

    # Baseline gate allows rr_ratio=2.6 under default 2.5 floor
    gate_default = trade_planner.evaluate_four_quadrant_gate(
        direction="long",
        asset_class="us_stock_or_etf",
        has_l1_l2_evidence=True,
        daily_alignment=aligned_long,
        rr_ratio=2.6,
        min_rr=None,
        total_quantity=100,
    )
    assert gate_default["actionable"] is True

    # Create -> verify -> approve -> apply l4.min_rr_floor = 2.8
    r_create = client.post(
        "/api/evolution/proposals",
        json={
            "target_layer": "L4",
            "category": "l4_geometry",
            "title": "提高最小盈亏比门槛至 2.8",
            "rationale": "过滤低赔率交易，提升右偏收益分布。",
            "parameter_key": "l4.min_rr_floor",
            "proposed_value": 2.8,
        },
    )
    assert r_create.status_code == 200
    pid = r_create.json()["proposal"]["proposal_id"]

    assert client.post(f"/api/evolution/proposals/{pid}/verify").status_code == 200
    assert (
        client.post(
            f"/api/evolution/proposals/{pid}/decision",
            json={"action": "approve", "force_override": True, "reviewer_note": "批准试点 2.8R 门槛"},
        ).status_code
        == 200
    )
    r_apply = client.post(
        f"/api/evolution/proposals/{pid}/decision",
        json={"action": "apply", "reviewer_note": "生效执行"},
    )
    assert r_apply.status_code == 200
    assert r_apply.json()["active_overrides"]["l4.min_rr_floor"]["value"] == 2.8
    assert r_apply.json()["active_overrides"]["l4.min_rr_floor"]["source"] == "applied_proposal"

    # Trade planner now enforces 2.8 floor when min_rr=None -> rr_ratio=2.6 is blocked
    gate_tight = trade_planner.evaluate_four_quadrant_gate(
        direction="long",
        asset_class="us_stock_or_etf",
        has_l1_l2_evidence=True,
        daily_alignment=aligned_long,
        rr_ratio=2.6,
        min_rr=None,
        total_quantity=100,
    )
    assert gate_tight["actionable"] is False

    # Rollback reverts l4.min_rr_floor back to 2.5 -> rr_ratio=2.6 passes again
    r_rb = client.post(
        f"/api/evolution/proposals/{pid}/decision",
        json={"action": "rollback", "reviewer_note": "回滚至默认 2.5"},
    )
    assert r_rb.status_code == 200
    assert r_rb.json()["active_overrides"]["l4.min_rr_floor"]["value"] == 2.5
    assert r_rb.json()["active_overrides"]["l4.min_rr_floor"]["source"] == "default"

    gate_reverted = trade_planner.evaluate_four_quadrant_gate(
        direction="long",
        asset_class="us_stock_or_etf",
        has_l1_l2_evidence=True,
        daily_alignment=aligned_long,
        rr_ratio=2.6,
        min_rr=None,
        total_quantity=100,
    )
    assert gate_reverted["actionable"] is True


def test_f11_daily_sentinel_forwards_research_root_and_evolution_db_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_pdir = tmp_path / "custom_portfolio"
    custom_research = tmp_path / "custom_research"
    custom_db = tmp_path / "custom_evo" / "sentinel_custom.db"
    custom_pdir.mkdir(parents=True, exist_ok=True)
    custom_research.mkdir(parents=True, exist_ok=True)
    scripts_pm.init_portfolio(portfolio_dir=str(custom_pdir), equity=100_000.0, base_currency="USD")

    captured: dict[str, Any] = {}

    def _spy_backfill(**kwargs: Any) -> dict[str, Any]:
        captured["backfill"] = dict(kwargs)
        return {
            "run_id": "bf-spy-f11",
            "opportunities_checked": 0,
            "opportunities_updated": 0,
            "predictions_checked": 0,
            "predictions_updated": 0,
            "errors": [],
        }

    def _spy_scorecard(**kwargs: Any) -> dict[str, Any]:
        captured["scorecard"] = dict(kwargs)
        return {
            "north_star": {"closed_trades_count": 0},
            "layers": {"l3": {}},
            "ring_status": {"active_episodes_count": 0, "pending_proposals_count": 0},
        }

    import evolution_engine as top_evo_engine

    for mod in (scripts_ee, backend_app.evo_engine, top_evo_engine):
        monkeypatch.setattr(mod, "run_outcome_backfill", _spy_backfill)
        monkeypatch.setattr(mod, "compute_evolution_scorecard", _spy_scorecard)

    report = daily_sentinel.run_daily_sentinel(
        portfolio_dir=str(custom_pdir),
        research_root=str(custom_research),
        evolution_db_path=str(custom_db),
        ref_date=date(2026, 11, 27),
        snapshot_fetcher=lambda _sym: None,
        research_fetcher=lambda _sym: None,
        run_evolution_backfill=True,
    )
    assert report["evolution_summary"]["backfill_run_id"] == "bf-spy-f11"
    assert captured["backfill"]["portfolio_dir"] == str(custom_pdir)
    assert captured["backfill"]["research_root"] == str(custom_research)
    assert captured["backfill"]["db_path"] == str(custom_db)
    assert captured["scorecard"]["portfolio_dir"] == str(custom_pdir)
    assert captured["scorecard"]["research_root"] == str(custom_research)
    assert captured["scorecard"]["db_path"] == str(custom_db)


def test_f12_proposals_endpoint_rejects_unsupported_category(
    evo_client: dict[str, Any],
) -> None:
    client: TestClient = evo_client["client"]
    resp = client.post(
        "/api/evolution/proposals",
        json={
            "target_layer": "L3",
            "category": "workflow_rule",
            "title": "不支持的分类测试",
            "rationale": "应返回 HTTP 400 拒绝非法 category",
        },
    )
    assert resp.status_code == 400


def test_f13_l3_backfill_writes_backfilled_at_utc_and_exposes_resolved_at_utc(
    evo_client: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = evo_client["client"]
    evo_db = str(evo_client["evo_db"])

    logged_day = (date.today() - timedelta(days=120)).isoformat()
    store = scripts_es.get_evolution_store(evo_db)
    store.record_l3_prediction(
        {
            "prediction_id": "l3:NVDA:f13",
            "symbol": "NVDA",
            "market": "US",
            "archive_revision": 1,
            "recorded_at_utc": f"{logged_day}T00:00:00Z",
            "direction_bias": "long",
            "confidence": "high",
            "predicted_prob": 0.75,
            "anchor_price": 100.0,
            "benchmark_symbol": "SPY",
        }
    )

    def _fake_price_fetcher(sym: str) -> list[dict[str, Any]]:
        if sym.upper() == "SPY":
            return _make_linear_bars(logged_day, 125, 100.0, 108.0)
        return _make_linear_bars(logged_day, 125, 100.0, 135.0)

    orig_run_backfill = backend_app.evo_engine.run_outcome_backfill

    def _offline_backfill(**kwargs: Any) -> dict[str, Any]:
        kwargs["price_fetcher"] = _fake_price_fetcher
        return orig_run_backfill(**kwargs)

    monkeypatch.setattr(backend_app.evo_engine, "run_outcome_backfill", _offline_backfill)

    r_bf = client.post("/api/evolution/backfill", json={"dry_run": False, "max_items": 50})
    assert r_bf.status_code == 200
    assert r_bf.json()["run"]["predictions_updated"] >= 1

    r_hist = client.get("/api/evolution/backfill-history", params={"limit": 10})
    assert r_hist.status_code == 200
    preds = r_hist.json()["l3_predictions"]
    target = next(p for p in preds if p["prediction_id"] == "l3:NVDA:f13")
    assert target["resolved_at_utc"] is not None
    assert isinstance(target["resolved_at_utc"], str) and len(target["resolved_at_utc"]) > 0


# ---------------------------------------------------------------------------
# 7. Phase 2 Offline API Routes: sync-compass & walkforward/latest & walkforward/run
# ---------------------------------------------------------------------------


def _build_temp_desk_db_for_api(db_path: Path) -> Path:
    """Create a lightweight synthetic desk.db with 1d OHLCV bars and a completed compass run."""
    import math
    import sqlite3

    from scripts import data_store

    db_path.parent.mkdir(parents=True, exist_ok=True)
    data_store.DeskDataStore(db_path=str(db_path))

    # Generate 280 weekday bars with deterministic swings for Chanlun signal extraction
    start_dt = date(2024, 1, 2)
    bars: list[dict[str, Any]] = []
    cur_dt = start_dt
    prev_close = 100.0
    for i in range(280):
        while cur_dt.weekday() >= 5:
            cur_dt += timedelta(days=1)
        wave = 14.0 * math.sin(2.0 * math.pi * i / 34.0) + 6.0 * math.sin(2.0 * math.pi * i / 17.0)
        close_px = max(10.0, 100.0 + 0.08 * i + wave)
        open_px = prev_close if i > 0 else close_px * 0.995
        spread = max(0.7, abs(close_px - open_px) * 0.5 + close_px * 0.012)
        bars.append(
            {
                "date": cur_dt.isoformat(),
                "open": round(open_px, 4),
                "high": round(max(open_px, close_px) + spread, 4),
                "low": round(max(1.0, min(open_px, close_px) - spread), 4),
                "close": round(close_px, 4),
                "volume": 1_000_000.0,
            }
        )
        prev_close = close_px
        cur_dt += timedelta(days=1)

    compass_result = {
        "generated_at_utc": "2026-10-01T08:00:00Z",
        "macro_snapshot_summary": {
            "fetched_at_utc": "2026-10-01T08:00:00Z",
            "anchors_items": [
                {"symbol": "SMH", "last": 250.0, "chanlun_hint": {"latest_zd": 232.0, "latest_zg": 260.0}},
                {"symbol": "XLE", "last": 89.0, "chanlun_hint": {"latest_zd": 83.0, "latest_zg": 95.0}},
            ],
        },
        "directions": [
            {
                "id": "api_semis_long",
                "title": "半导体算力多头主线",
                "direction": "long",
                "conviction": "high",
                "horizon": "1Q~2Q",
                "reference_anchors": ["SMH"],
                "primary_driver": {"dimension": "技术与产业迭代"},
                "secondary_driver": {"dimension": "宏观双核"},
                "unpriced_gap": "AI 资本开支上修",
            }
        ],
        "avoid_sectors": [
            {
                "sector": "energy",
                "symbol": "XLE",
                "direction": "long",
                "reason": "供给偏松回避追多",
            }
        ],
    }

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO ohlcv_series (
                series_id, asset_class, symbol, interval, data_source, adjust_kind,
                bar_count, earliest_bar_key, latest_bar_key, latest_closed_bar_key,
                covered_days, last_synced_at_utc
            ) VALUES (?, ?, ?, '1d', 'yfinance', 'raw', ?, ?, ?, ?, ?, '2026-11-20T00:00:00Z')
            """,
            (
                "us_equity:SMH:1d:yfinance:raw",
                "us_equity",
                "SMH",
                len(bars),
                bars[0]["date"],
                bars[-1]["date"],
                bars[-1]["date"],
                len(bars),
            ),
        )
        for b in bars:
            conn.execute(
                """
                INSERT OR REPLACE INTO ohlcv_bars (
                    series_id, bar_key, bar_ts_iso, open, high, low, close, volume,
                    raw_high, raw_low, envelope_repaired, is_flat, fetched_at_utc, is_closed
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, '2026-11-20T00:00:00Z', 1)
                """,
                (
                    "us_equity:SMH:1d:yfinance:raw",
                    b["date"],
                    f"{b['date']}T00:00:00Z",
                    b["open"],
                    b["high"],
                    b["low"],
                    b["close"],
                    b["volume"],
                    b["high"],
                    b["low"],
                ),
            )
        conn.execute(
            """
            INSERT OR REPLACE INTO macro_compass_runs (
                run_id, task_id, created_at_utc, finished_at_utc, status,
                engine, effort, focus_prompt, regime_title, directions_count, result_json
            ) VALUES (?, '', '2026-10-01T08:00:00Z', '2026-10-01T08:05:00Z', 'completed',
                      'claude', 'medium', '', 'API Test Regime', 1, ?)
            """,
            ("mc-api-001", json.dumps(compass_result, ensure_ascii=False)),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_evolution_sync_compass_endpoint(
    evo_client: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import data_store as top_data_store

    from scripts import data_store as scripts_data_store

    client: TestClient = evo_client["client"]
    desk_db = _build_temp_desk_db_for_api(tmp_path / "desk_api_compass.db")

    monkeypatch.setenv("TRADING_DESK_DB_PATH", str(desk_db))
    monkeypatch.setattr(scripts_data_store, "DEFAULT_DB_PATH", str(desk_db))
    monkeypatch.setattr(top_data_store, "DEFAULT_DB_PATH", str(desk_db))

    r1 = client.post("/api/evolution/sync-compass")
    assert r1.status_code == 200
    body1 = r1.json()
    assert "sync" in body1 and "scorecard" in body1
    assert body1["sync"]["runs_scanned"] == 1
    assert body1["sync"]["logged_count"] == 2
    assert body1["sync"]["errors"] == []

    # Second call is idempotent: 0 newly logged, 2 skipped
    r2 = client.post("/api/evolution/sync-compass")
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["sync"]["logged_count"] == 0
    assert body2["sync"]["skipped_count"] == 2


def test_evolution_walkforward_latest_and_run_endpoints(
    evo_client: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import evolution_walkforward as top_wf

    from scripts import evolution_walkforward as scripts_wf

    client: TestClient = evo_client["client"]
    desk_db = _build_temp_desk_db_for_api(tmp_path / "desk_api_wf.db")

    monkeypatch.setenv("TRADING_DESK_DB_PATH", str(desk_db))
    top_wf._SIGNALS_CACHE.clear()
    scripts_wf._SIGNALS_CACHE.clear()

    # 1) Before any run: unified DTO has has_run=False, run=None
    r_before = client.get("/api/evolution/walkforward/latest")
    assert r_before.status_code == 200
    before_body = r_before.json()
    assert before_body["has_run"] is False
    assert before_body["run"] is None

    # 2) Trigger offline walk-forward run against synthetic temp desk.db
    r_run = client.post(
        "/api/evolution/walkforward/run",
        json={"distill_episodes": True, "propose_winners": False},
    )
    assert r_run.status_code == 200
    run_body = r_run.json()
    assert run_body["has_run"] is True
    assert "run" in run_body and "scorecard" in run_body
    run_info = run_body["run"]
    assert run_info["run_id"].startswith("wf_")
    assert run_info["symbols_count"] == 1
    assert run_info["signals_count"] >= 1
    assert "candidates" in run_info
    assert run_info["candidates_tested"] == sum(len(v) for v in scripts_wf.CURATED_L4_GRID.values())

    # 3) After run: latest reflects the persisted walk-forward run using the exact same DTO
    r_after = client.get("/api/evolution/walkforward/latest")
    assert r_after.status_code == 200
    after_body = r_after.json()
    assert after_body["has_run"] is True
    assert after_body["run"] is not None
    assert after_body["run"]["run_id"] == run_info["run_id"]
    assert after_body["run"]["symbols_count"] == 1
    assert after_body["run"]["candidates_tested"] == run_info["candidates_tested"]
    assert len(after_body["run"]["candidates"]) == run_info["candidates_tested"]


