from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from backend import deep_research, l1_v2_engine, macro_compass


def _sample_macro_overview() -> dict:
    return {
        "fetched_at_utc": "2026-11-28T03:00:00+00:00",
        "sources_status": {"live_macro": "ok"},
        "stale_sources": {},
        "regime_tags": ["高利率"],
        "headline_metrics": [
            {"key": "US10Y", "value": 4.65},
            {"key": "VIX", "value": 16.2},
            {"key": "DXY", "value": 106.5},
        ],
        "china_macro": {"pmi": {"latest": 50.8}},
        "anchors": {
            "status": "ok",
            "items": [
                {"symbol": "QQQ", "name": "纳指100", "group": "us_equities", "status": "ok", "last": 520.0, "ret_5d_pct": 2.1, "ret_20d_pct": 6.0, "ret_60d_pct": 14.5, "as_of": "2026-11-27"},
                {"symbol": "SPY", "name": "标普500", "group": "us_equities", "status": "ok", "last": 605.0, "ret_5d_pct": 1.2, "ret_20d_pct": 4.0, "ret_60d_pct": 9.2, "as_of": "2026-11-27"},
                {"symbol": "DX-Y.NYB", "name": "美元指数", "group": "macro_core", "status": "ok", "last": 106.5, "ret_5d_pct": 0.6, "ret_20d_pct": 1.8, "ret_60d_pct": 4.1, "as_of": "2026-11-27"},
                {"symbol": "GC=F", "name": "COMEX黄金", "group": "commodities", "status": "ok", "last": 2780.0, "ret_5d_pct": 1.5, "ret_20d_pct": 5.5, "ret_60d_pct": 11.8, "as_of": "2026-11-27"},
                {"symbol": "HG=F", "name": "COMEX铜", "group": "commodities", "status": "ok", "last": 3.95, "ret_5d_pct": -2.2, "ret_20d_pct": -7.5, "ret_60d_pct": -11.4, "as_of": "2026-11-27"},
                {"symbol": "CL=F", "name": "WTI原油", "group": "commodities", "status": "ok", "last": 84.0, "ret_5d_pct": 3.0, "ret_20d_pct": 8.0, "ret_60d_pct": 12.6, "as_of": "2026-11-27"},
            ],
        },
        "cftc_crowding": {
            "status": "ok",
            "latest_report_date": "2026-11-24",
            "items": [
                {"symbol": "GC=F", "label": "黄金", "cohort": "Managed Money", "net_pct_oi": 24.0, "percentile_52w": 72.0, "crowding_state": "neutral", "latest_date": "2026-11-24"},
            ],
        },
    }


def test_cross_asset_divergences_and_blind_isolation():
    ov = _sample_macro_overview()
    divs = l1_v2_engine.compute_cross_asset_divergences(ov)
    ids = {d["id"] for d in divs}
    assert "rates_vs_growth_divergence" in ids
    assert "usd_and_gold_co_rally" in ids
    assert "equities_up_copper_down" in ids
    assert "oil_up_metals_down_stagflation_tilt" in ids

    full_brief = macro_compass.build_compass_brief(macro_overview=ov, record_episode_recall=False)
    assert len(full_brief.get("cross_asset_divergences") or []) >= 4
    assert "tape_movers" in full_brief

    blind_brief = l1_v2_engine.build_blind_proposer_brief(full_brief)
    iso = l1_v2_engine.verify_blind_isolation(blind_brief)
    assert iso["passed"] is True
    assert iso["leaked_keys"] == []
    assert "tape_movers" not in blind_brief

    # Inject a forbidden return key and confirm isolation audit catches it
    blind_brief["macro_overview"]["cross_asset_anchors"][0]["ret_60d_pct"] = 14.5
    iso_bad = l1_v2_engine.verify_blind_isolation(blind_brief)
    assert iso_bad["passed"] is False
    assert any("ret_60d_pct" in k for k in iso_bad["leaked_keys"])


def test_red_team_main_wave_exemption_audit():
    ov = _sample_macro_overview()
    full_brief = macro_compass.build_compass_brief(macro_overview=ov, record_episode_recall=False)
    proposer_bundle = {
        "macro_strategist": {"proposals": [{"id": "gold_long"}]},
        "supply_demand_specialist": {"proposals": [{"id": "grid_long"}]},
    }
    # Flagged stage3_crowded WITHOUT CFTC >=90% and WITHOUT rollover rationale -> triggers exemption warning
    normalized_bad = {
        "abstained": False,
        "directions": [
            {
                "id": "gold_long",
                "title": "黄金主升",
                "cycle_stage": "stage3_crowded",
                "reference_anchors": ["GC=F"],
                "priced_in_already": "过去涨幅较大",
                "thesis": "央行持续购金",
                "red_team_stress_test": "若美元走强可能震荡",
            }
        ],
    }
    audit_bad = l1_v2_engine.audit_red_team_output(normalized_bad, proposer_bundle, full_brief)
    assert audit_bad["passed"] is False
    assert len(audit_bad["main_wave_exemption_warnings"]) == 1

    # With genuine rollover rationale -> passes exemption audit
    normalized_ok = {
        "abstained": False,
        "directions": [
            {
                "id": "gold_long",
                "title": "黄金主升",
                "cycle_stage": "stage3_crowded",
                "reference_anchors": ["GC=F"],
                "priced_in_already": "央行购金预期透支且边际增速拐头放缓",
                "thesis": "拥挤度高企",
                "red_team_stress_test": "实际利率上行1sigma触发回撤",
            }
        ],
    }
    audit_ok = l1_v2_engine.audit_red_team_output(normalized_ok, proposer_bundle, full_brief)
    assert audit_ok["passed"] is True


def test_14d_drift_lock_enforces_fresh_hard_evidence():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    recent_runs = [
        {
            "run_id": "prior_run_1",
            "finished_at_utc": "2026-11-21T10:00:00+00:00",
            "result": {
                "directions": [
                    {
                        "id": "gold_sovereign_long",
                        "title": "黄金主权买盘",
                        "direction": "long",
                        "reference_anchors": ["GC=F"],
                        "sector_keywords": ["黄金", "央行购金"],
                    }
                ]
            },
        }
    ]

    # Flip long -> short with stale L1 evidence dated BEFORE prior run -> triggers drift lock downgrade
    cards_stale = [
        {
            "id": "gold_short_flip",
            "title": "黄金高位回落",
            "direction": "short",
            "conviction": "high",
            "margin_of_safety": "high",
            "reference_anchors": ["GC=F"],
            "sector_keywords": ["黄金"],
            "constitutional_flags": [],
            "evidence": [
                {"fact": "旧数据", "level": "L1", "date": "2026-11-18", "source": "WGC", "url": ""},
                {"fact": "媒体评论", "level": "L4", "date": "2026-11-27", "source": "News", "url": ""},
            ],
        }
    ]
    res_stale = l1_v2_engine.evaluate_14d_drift_lock(cards_stale, recent_runs, now_utc=now)
    assert res_stale["passed"] is False
    assert res_stale["violations_count"] == 1
    assert cards_stale[0]["conviction"] == "medium"
    assert cards_stale[0]["margin_of_safety"] == "medium"
    assert any("14天漂移锁" in f for f in cards_stale[0]["constitutional_flags"])

    # Flip long -> short WITH fresh L1 evidence dated AFTER prior run -> allowed without downgrade
    cards_fresh = [
        {
            "id": "gold_short_fresh",
            "title": "黄金高位回落",
            "direction": "short",
            "conviction": "high",
            "margin_of_safety": "high",
            "reference_anchors": ["GC=F"],
            "sector_keywords": ["黄金"],
            "constitutional_flags": [],
            "evidence": [
                {"fact": "央行官方最新公布停止购金并减持", "level": "L1", "date": "2026-11-26", "source": "IMF/PBOC", "url": "https://imf.org/x"},
            ],
        }
    ]
    res_fresh = l1_v2_engine.evaluate_14d_drift_lock(cards_fresh, recent_runs, now_utc=now)
    assert res_fresh["passed"] is True
    assert cards_fresh[0]["conviction"] == "high"
    assert cards_fresh[0]["margin_of_safety"] == "high"


def test_run_macro_compass_v2_multi_agent_end_to_end():
    ov = _sample_macro_overview()
    calls: list[dict] = []

    proposer_macro_json = {
        "proposer_role": "macro_liquidity_strategist",
        "macro_regime_view": "美债高利率与主权黄金买盘并行",
        "proposals": [
            {
                "id": "gold_sovereign",
                "title": "黄金主权配置与去美元",
                "direction": "long",
                "horizon": "2Q~1Y",
                "asset_scope": "commodities",
                "primary_driver": {"dimension": "宏观双核", "summary": "主权财政信用与实际利率锚重估"},
                "secondary_driver": {"dimension": "地缘与资源国政策", "summary": "新兴市场央行持续增配黄金外储"},
                "thesis": "美元与黄金同涨打破古典负相关，央行刚性配置驱动1Q~1Y趋势。",
                "unpriced_gap": "市场仍低估央行年度购金持续性",
                "value_chain_focus": "优先期货主连与低成本金矿龙头",
                "reference_anchors": ["GC=F"],
                "sector_keywords": ["黄金", "央行购金"],
                "key_catalyst": "各国央行月度外储数据",
                "invalidation": "央行连续2季度净卖出黄金",
                "evidence": [
                    {"fact": "WGC 2026Q3 全球央行净购金 240 吨", "level": "L1", "date": "2026-11-15", "source": "WGC", "url": "https://gold.org/q3"},
                    {"fact": "COMEX 黄金未出现极端散户杠杆拥挤", "level": "L2", "date": "2026-11-24", "source": "CFTC", "url": "https://cftc.gov/cot"},
                ],
            }
        ],
    }

    judge_final_json = {
        "regime_title": "高利率与主权避险并行，精选独立供给与分子主线",
        "regime_summary": "美国长端利率维持高位但科技盈利与主权购金形成独立分子支撑，铜弱油强指向实体分化。",
        "macro_offense_posture": "selective",
        "macro_offense_rationale": "精选独立逻辑高安全边际主线，避免同质化宏观因子堆叠。",
        "macro_signals": {
            "us_macro": "美债长端高位运行。",
            "china_macro": "中国PMI温和扩张但内需分化。",
            "geopolitics_supply": "央行购金与能源地缘溢价支撑实物资产。",
            "tech_industry": "AI CapEx持续聚焦电力与算力瓶颈。",
        },
        "avoid_sectors": [
            {
                "sector": "无盈利支撑的高估值长久期软件",
                "reason": "高利率压制估值且AI变现滞后",
                "derived_strategy": "规避或通过美股高估值ETF做空表达",
                "short_proxy_possible": True,
                "short_proxy_hint": "美股软件ETF空头",
            }
        ],
        "directions": [
            {
                "id": "gold_sovereign",
                "rank": 1,
                "title": "黄金主权外储配置",
                "direction": "long",
                "cycle_stage": "stage2_continuation",
                "horizon": "2Q~1Y",
                "conviction": "high",
                "margin_of_safety": "high",
                "asset_scope": "commodities",
                "primary_driver": {"dimension": "宏观双核", "summary": "美债高利率下黄金逆势走强，主权财政信用重估"},
                "secondary_driver": {"dimension": "地缘与资源国政策", "summary": "全球央行持续增持黄金储备"},
                "thesis": "美元与黄金同涨显示主权配置主导，CFTC仅72%分位未过热，主升未背驰。",
                "card_headline_gap": "央行刚性买盘主导，未现极端拥挤",
                "priced_in_already": "市场已计价部分地缘溢价",
                "unpriced_gap": "未来4季度新兴市场外储多元化配置量仍被低估",
                "red_team_stress_test": "若美国实际利率单季飙升+60bp(1sigma)，金价或回踩日线中枢ZG但不改央行中长线买盘。",
                "falsification_metric": "WGC 季度央行净购金跌破 120 吨或 CFTC 拥挤度 >=95% 且日线破 ZD",
                "blind_consensus_source": "both_proposers",
                "execution_posture": "日线护盾完好，等30min回踩二买/三买顺势上车",
                "value_chain_focus": "优先黄金期货主力或低成本金矿龙头",
                "sector_keywords": ["黄金", "央行购金"],
                "reference_anchors": ["GC=F"],
                "key_catalyst": "下月各国央行外储披露与FOMC纪要",
                "invalidation": "央行连续两季大幅减持且日线有效跌破ZD",
                "invalidation_short": "央行净卖金且破日线ZD",
                "evidence": [
                    {"fact": "WGC 2026Q3 全球央行净购金 240 吨", "level": "L1", "date": "2026-11-15", "source": "WGC", "url": "https://gold.org/q3"},
                    {"fact": "CFTC 黄金基金净多头52周分位仅72%", "level": "L1", "date": "2026-11-24", "source": "CFTC", "url": "https://cftc.gov/cot"},
                ],
            }
        ],
        "domain_coverage": {
            "us_equities": {"status": "watchlist", "summary": "高利率下估值承压，暂观望电力设备回调买点"},
            "commodities": {"status": "selected", "summary": "放行黄金主权外储多头"},
            "fx_crypto": {"status": "abstained", "summary": "利差暂处均衡区间，无高赔率错配"},
            "a_shares": {"status": "watchlist", "summary": "红利资产抗跌但缺增量资金共振"},
        },
        "red_team_rejected_summary": ["淘汰纯跟风白银杠杆多头：与黄金同属贵金属因子且波动噪点更大"],
        "risk_warnings": [],
    }

    def fake_cli(**kwargs):
        calls.append({"engine": kwargs["engine"], "stage": kwargs["stage"], "cwd": kwargs["cwd"]})
        if kwargs["stage"].startswith("proposer_"):
            # Verify blind brief file on disk physically excludes tape_movers & ret_60d_pct
            blind_file = Path(kwargs["cwd"]) / "compass_brief_blind.json"
            blind_data = json.loads(blind_file.read_text(encoding="utf-8"))
            assert "tape_movers" not in blind_data
            assert l1_v2_engine.verify_blind_isolation(blind_data)["passed"] is True
            return json.dumps(proposer_macro_json, ensure_ascii=False), {"engine": kwargs["engine"], "elapsed_s": 0.4}
        return json.dumps(judge_final_json, ensure_ascii=False), {"engine": kwargs["engine"], "elapsed_s": 0.6}

    events: list[tuple[str, dict]] = []
    with (
        patch.object(macro_compass, "collect_macro_overview", return_value=ov),
        patch.object(macro_compass, "_load_recent_compass_runs_for_drift_lock", return_value=[]),
        patch.object(deep_research, "resolve_engine_binary", side_effect=lambda eng: f"/usr/bin/{eng}"),
        patch.object(deep_research, "_run_agent_cli", side_effect=fake_cli),
        patch.object(macro_compass, "persist_compass_run", side_effect=lambda **kw: {"run_id": kw["run_id"], "result": kw["result"]}),
    ):
        saved = macro_compass.run_macro_compass(
            {"engine": "claude", "effort": "medium", "pipeline_mode": "v2_multi_agent"},
            lambda ev, data: events.append((ev, data)),
            task_id="test_l1_v2_run",
        )

    assert len(calls) == 5
    stages = {c["stage"] for c in calls}
    assert stages == {
        "proposer_us_equities_tech",
        "proposer_commodities_physical",
        "proposer_fx_crypto_macro",
        "proposer_a_shares_china",
        "red_team_judge",
    }
    judge_call = next(c for c in calls if c["stage"] == "red_team_judge")
    assert judge_call["engine"] == "codex"  # Heterogeneous judge automatically selected

    res = saved["result"]
    assert res["pipeline_mode"] == "v2_multi_agent"
    assert res["l1_v2_meta"]["heterogeneous_judge"] is True
    assert set(res["l1_v2_meta"]["active_domains"]) == {"us_equities", "commodities", "fx_crypto", "a_shares"}
    assert res["self_verification"]["all_gates_passed"] is True
    assert res["self_verification"]["gate1_blind_isolation"]["passed"] is True
    assert res["self_verification"]["gate2_red_team_audit"]["passed"] is True
    assert res["self_verification"]["gate2_red_team_audit"]["domain_coverage_present"] is True
    assert res["self_verification"]["gate4_drift_lock_14d"]["passed"] is True
    assert res["directions"][0]["margin_of_safety"] == "high"
    assert "实际利率" in res["directions"][0]["red_team_stress_test"]
    assert len(res["red_team_rejected_summary"]) == 1
    assert set(res["domain_coverage"].keys()) == {"us_equities", "commodities", "fx_crypto", "a_shares"}
    assert res["domain_coverage"]["commodities"]["status"] == "selected"


def test_select_active_proposers_prunes_for_focus_scopes():
    all_four = l1_v2_engine.select_active_proposers([])
    assert [p["id"] for p in all_four] == [
        "us_equities_tech",
        "commodities_physical",
        "fx_crypto_macro",
        "a_shares_china",
    ]
    fx_only = l1_v2_engine.select_active_proposers(["fx_rates"])
    assert [p["id"] for p in fx_only] == ["fx_crypto_macro"]
    a_and_metals = l1_v2_engine.select_active_proposers(["a_shares", "commodities_metals"])
    assert [p["id"] for p in a_and_metals] == ["commodities_physical", "a_shares_china"]


def test_cn_index_futures_short_and_style_pair_allowed_while_a_share_stock_short_blocked():
    import market_snapshot
    import trade_planner

    # 1. Normalization & contract specs for IF0/IH0/IC0/IM0
    for alias, expected, mult in [
        ("IF0", "IF0", 300.0),
        ("上证50期货", "IH0", 300.0),
        ("IC", "IC0", 200.0),
        ("中证1000期货", "IM0", 200.0),
    ]:
        sym, ac = market_snapshot.normalize_symbol(alias)
        assert sym == expected
        assert ac == "cn_future"
        spec = trade_planner.get_contract_spec(sym, asset_class=ac)
        assert spec["multiplier"] == mult
        assert spec["currency"] == "CNY"

    # 2. L1 normalize_compass_output allows CFFEX index futures short & style pair, still rejects raw A-share stock short
    base_evidence = [
        {"fact": "10月社融与小微盘盈利预期走弱", "level": "L1", "date": "2026-11-20", "source": "PBOC", "url": "https://pbc.gov.cn"},
        {"fact": "中证1000估值分位偏高且日线破ZD", "level": "L2", "date": "2026-11-27", "source": "CFFEX", "url": "https://cffex.com.cn"},
    ]
    payload = {
        "regime_title": "中国信用分化，股指风格配对与小微盘空头",
        "regime_summary": "宽基分化明显，测试中金所股指期货放行与个股禁空边界。",
        "macro_signals": {"us_macro": "高利率", "china_macro": "内需分化", "geopolitics_supply": "平稳", "tech_industry": "分化"},
        "avoid_sectors": [],
        "directions": [
            {
                "id": "short_im0_smallcap",
                "rank": 1,
                "title": "中证1000股指期货顺势做空",
                "direction": "short",
                "cycle_stage": "stage2_continuation",
                "horizon": "1Q~2Q",
                "conviction": "medium",
                "asset_scope": "a_shares",
                "primary_driver": {"dimension": "宏观双核", "summary": "国内信用脉冲偏弱"},
                "secondary_driver": {"dimension": "资金流与市场结构", "summary": "小微盘杠杆筹码出清"},
                "thesis": "通过中金所IM0股指期货表达小微盘盈利下修与估值回归。",
                "value_chain_focus": "使用中金所IM0中证1000股指期货空头表达，量化年化贴水成本",
                "reference_anchors": ["IM0"],
                "sector_keywords": ["中证1000", "股指期货"],
                "key_catalyst": "季报业绩预告窗口",
                "invalidation": "社融增速连续回升且IM0收复日线ZG",
                "evidence": base_evidence,
            },
            {
                "id": "pair_ih0_im0_style",
                "rank": 2,
                "title": "A股大盘价值对冲小盘风格配对",
                "direction": "pair",
                "cycle_stage": "stage1_inflection",
                "horizon": "1Q~1Y",
                "conviction": "medium",
                "asset_scope": "a_shares",
                "primary_driver": {"dimension": "宏观双核", "summary": "低利率环境利好高股息大盘"},
                "secondary_driver": {"dimension": "产业政策与监管", "summary": "央国企分红与回购再贷款支持"},
                "thesis": "多上证50期货IH0/高股息红利 + 空IM0中证1000股指期货。",
                "value_chain_focus": "多IH0空IM0风格配对",
                "long_leg_sector": "上证50期货IH0与高股息央国企",
                "short_leg_sector": "中证1000股指期货IM0",
                "reference_anchors": ["IH0", "IM0"],
                "sector_keywords": ["红利", "股指期货"],
                "key_catalyst": "年报分红落地",
                "invalidation": "小盘盈利增速反超大盘",
                "evidence": base_evidence,
            },
            {
                "id": "illegal_a_share_stock_short",
                "rank": 3,
                "title": "做空A股白酒个股",
                "direction": "short",
                "cycle_stage": "stage2_continuation",
                "horizon": "1Q",
                "conviction": "medium",
                "asset_scope": "a_shares",
                "primary_driver": {"dimension": "宏观双核", "summary": "消费偏弱"},
                "secondary_driver": {"dimension": "资金流与市场结构", "summary": "北向流出"},
                "thesis": "直接做空A股白酒个股",
                "value_chain_focus": "直接融券做空600519.SS",
                "reference_anchors": ["600519.SS"],
                "sector_keywords": ["白酒"],
                "key_catalyst": "渠道批价下滑",
                "invalidation": "批价反弹",
                "evidence": base_evidence,
            },
        ],
        "risk_warnings": [],
    }
    norm = macro_compass.normalize_compass_output(payload, valid_universes=set())
    ids = [d["id"] for d in norm["directions"]]
    assert "short_im0_smallcap" in ids
    assert "pair_ih0_im0_style" in ids
    assert "illegal_a_share_stock_short" not in ids
    assert norm["rejected_cards_count"] == 1


def test_l1_blind_isolation_preserves_us_sentiment_breadth_and_prompts_include_thermometer():
    ov = _sample_macro_overview()
    ov["us_sentiment_breadth"] = {
        "status": "ok",
        "composite_state": "extreme_greed_overheated",
        "guidance": "美股宽度 >=85% 过热区，禁止无结构追高。",
        "breadth": {"status": "ok", "sample_size": 500, "above_sma20_pct": 88.2, "above_sma50_pct": 86.0, "above_sma200_pct": 79.5},
        "aaii": {"status": "ok", "bullish_pct": 51.0, "neutral_pct": 25.0, "bearish_pct": 24.0, "bull_bear_spread_pp": 27.0},
        "cnn_fear_greed": {"status": "ok", "score": 83.0, "rating": "extreme greed"},
    }
    full_brief = macro_compass.build_compass_brief(macro_overview=ov, record_episode_recall=False)
    blind_brief = l1_v2_engine.build_blind_proposer_brief(full_brief)
    assert blind_brief["us_sentiment_breadth"]["composite_state"] == "extreme_greed_overheated"
    assert blind_brief["us_sentiment_breadth"]["breadth"]["above_sma20_pct"] == 88.2

    us_mandate = next(d for d in l1_v2_engine.DOMAIN_PROPOSERS if d["id"] == "us_equities_tech")
    assert "85%" in us_mandate["mandate"]
    assert "15%" in us_mandate["mandate"]
    assert "AAII/CNN" in us_mandate["mandate"]

    judge_prompt = l1_v2_engine.build_red_team_judge_prompt(
        full_brief_path="/tmp/compass_brief.json",
        proposals_path="/tmp/proposals.json",
        recent_context_path="/tmp/recent.json",
        base_compass_prompt=macro_compass.build_compass_prompt(brief_path="/tmp/compass_brief.json"),
    )
    assert "us_equity_breadth_and_sentiment" in judge_prompt
    assert "85%" in judge_prompt
    assert "期权" in judge_prompt

