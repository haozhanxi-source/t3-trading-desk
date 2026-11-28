"""Layer 1 2.0 Multi-Agent Engine & 4-Layer Self-Verification System.

Architecture:
  Stage 0: Deterministic hard data + Cross-Asset Pricing Divergence Radar (0 LLM)
  Stage 1: Dual Orthogonal Blind Proposers (2 parallel LLMs, 60D/20D/5D tape physically masked)
           - Agent 1: Macro Liquidity & Policy Strategist
           - Agent 2: Physical Supply-Demand & Industry CapEx Specialist
  Stage 2: Independent Red Team Final Judge (1 LLM, prefers heterogeneous engine)
           - Unmasks real 60D tape + CFTC crowding + Polymarket odds + 14D prior runs
           - Enforces Main-Wave Exemption, priced-in vs unpriced-gap teardown, 1-sigma stress test,
             4-factor concentration pruning, margin_of_safety tiering, and strategic abstention.

4-Layer Self-Verification:
  1. Pre-input Blind Isolation Audit (zero tape/return leakage into Stage 1)
  2. In-flight Red Team & Main-Wave Exemption Audit
  3. Deterministic Constitutional & 4-Factor Hard Gate (reuses macro_compass.normalize_compass_output)
  4. Post-hoc 14-Day Drift Lock + Forward Scorecard integration
"""
from __future__ import annotations

import copy
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import deep_research

VALID_PIPELINE_MODES = ("v2_multi_agent", "v1_single")
VALID_MARGIN_OF_SAFETY = ("high", "medium", "low")

# Keys strictly forbidden inside the blind proposer brief to prevent chart-driven storytelling
_FORBIDDEN_BLIND_KEYS = frozenset(
    {
        "tape_movers",
        "ret_5d_pct",
        "ret_20d_pct",
        "ret_60d_pct",
        "return_5d_pct",
        "return_20d_pct",
        "return_60d_pct",
        "price_52w_pct",
        "high_breakout_intact_leaders",
        "post_boom_zd_breakdown_alerts",
        "deep_hole_short_chase_ban",
    }
)


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _parse_iso_dt(raw: str | None) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Stage 0: Deterministic Cross-Asset Pricing Divergence Radar (0 LLM)
# ---------------------------------------------------------------------------
def compute_cross_asset_divergences(macro_overview: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Detect deterministic cross-asset pricing divergences without LLM inference.

    Returns qualitative/structural divergence alerts (without leaking individual 60D leader
    rankings) so Stage 1 proposers can investigate *why* asset classes disagree.
    """
    if not isinstance(macro_overview, dict):
        return []
    anchors = ((macro_overview.get("anchors") or {}).get("items") or [])
    by_sym: dict[str, dict[str, Any]] = {}
    for it in anchors:
        if isinstance(it, dict) and it.get("status") == "ok":
            sym = str(it.get("symbol") or "").upper().strip()
            if sym:
                by_sym[sym] = it

    metrics: dict[str, float] = {}
    for hm in macro_overview.get("headline_metrics") or []:
        if isinstance(hm, dict):
            k = str(hm.get("key") or "").upper().strip()
            v = _to_float(hm.get("value"))
            if k and v is not None:
                metrics[k] = v

    def _ret(sym: str, field: str = "ret_60d_pct") -> float | None:
        item = by_sym.get(sym)
        if not item:
            return None
        return _to_float(item.get(field))

    divergences: list[dict[str, Any]] = []

    # 1. Real/Nominal Rates vs Long-Duration Tech/Equities
    us10y = metrics.get("US10Y") or metrics.get("DGS10")
    qqq_60 = _ret("QQQ")
    xlu_60 = _ret("XLU")
    if us10y is not None and qqq_60 is not None:
        if us10y >= 4.4 and qqq_60 >= 8.0:
            divergences.append(
                {
                    "id": "rates_vs_growth_divergence",
                    "pair": "US10Y vs 成长科技权益",
                    "regime": "numerator_dominates_denominator",
                    "summary": f"长端美债利率维持高位({us10y:.2f}%)但成长科技权益仍保持正趋势，显示分子端盈利/CapEx预期暂压过分母利率压制，需核验盈利二阶导是否持续加速。",
                }
            )
        elif us10y >= 4.4 and qqq_60 <= -8.0:
            divergences.append(
                {
                    "id": "rates_crushing_duration",
                    "pair": "US10Y vs 成长科技权益",
                    "regime": "denominator_davis_double_kill_risk",
                    "summary": f"高利率({us10y:.2f}%)与长久期科技权益走弱共振，需核验是否进入高利率紧缩+盈利/CapEx证伪的戴维斯双杀区间。",
                }
            )
    if xlu_60 is not None and qqq_60 is not None and (xlu_60 - qqq_60) >= 12.0:
        divergences.append(
            {
                "id": "defensive_utilities_outperforming_tech",
                "pair": "电力公用 vs 成长科技",
                "regime": "power_bottleneck_or_defensive_rotation",
                "summary": "电力公用显著跑赢科技成长，需区分是AI缺电物理瓶颈重估，还是资金从高估值成长转向防御避险。",
            }
        )

    # 2. USD vs Gold / Sovereign Reserve Assets
    dxy_60 = _ret("DX-Y.NYB") or _ret("DXY")
    gold_60 = _ret("GC=F")
    if dxy_60 is not None and gold_60 is not None:
        if dxy_60 >= 2.0 and gold_60 >= 6.0:
            divergences.append(
                {
                    "id": "usd_and_gold_co_rally",
                    "pair": "美元指数 vs 黄金",
                    "regime": "sovereign_de_dollarization_or_geopolitical_hedge",
                    "summary": "美元走强与黄金同涨打破古典负相关，指向主权央行外储买盘、地缘风险溢价或财政信用担忧主导定价。",
                }
            )
        elif dxy_60 <= -2.0 and gold_60 <= -4.0:
            divergences.append(
                {
                    "id": "usd_weak_gold_weak",
                    "pair": "美元指数 vs 黄金",
                    "regime": "crowded_long_unwind_or_real_rate_shock",
                    "summary": "美元走弱但黄金未涨反跌，警惕多头拥挤度踩踏或实际利率预期上修。",
                }
            )

    # 3. Industrial Metals (Copper) vs Broad Equities (Physical Demand vs Paper Risk Appetite)
    hg_60 = _ret("HG=F") or _ret("CU0")
    spy_60 = _ret("SPY")
    if hg_60 is not None and spy_60 is not None:
        if spy_60 >= 5.0 and hg_60 <= -8.0:
            divergences.append(
                {
                    "id": "equities_up_copper_down",
                    "pair": "权益大盘 vs 工业金属(铜)",
                    "regime": "paper_risk_on_vs_physical_demand_warning",
                    "summary": "权益大盘偏强但工业金属(铜)显著走弱，存在金融资产乐观与实体制造/中国内需需求偏弱的劈叉。",
                }
            )
        elif spy_60 <= -5.0 and hg_60 >= 8.0:
            divergences.append(
                {
                    "id": "equities_down_copper_up",
                    "pair": "权益大盘 vs 工业金属(铜)",
                    "regime": "supply_shock_or_late_cycle_catch_down_risk",
                    "summary": "权益走弱而工业金属独强，须核验是真实矿端刚性供给冲击，还是晚周期需求坍塌前的补跌诱多(Catch-down)。",
                }
            )

    # 4. Energy (Crude) vs Industrial Metals (Geopolitical Supply Shock vs Growth)
    cl_60 = _ret("CL=F") or _ret("SC0")
    if cl_60 is not None and hg_60 is not None:
        if cl_60 >= 10.0 and hg_60 <= -5.0:
            divergences.append(
                {
                    "id": "oil_up_metals_down_stagflation_tilt",
                    "pair": "原油 vs 工业金属",
                    "regime": "geopolitical_energy_supply_shock",
                    "summary": "能源独强而工业金属偏弱，典型地缘供给冲击/类滞胀信号，需警惕高油价对中下游制造与通胀预期的二次挤压。",
                }
            )
        elif cl_60 <= -10.0 and hg_60 >= 5.0:
            divergences.append(
                {
                    "id": "oil_down_metals_up_electrification_split",
                    "pair": "原油 vs 工业金属",
                    "regime": "fossil_oversupply_vs_electrification_demand",
                    "summary": "原油走弱而工业金属偏强，显示化石能源供给过剩与电气化/矿端约束之间的结构性分化。",
                }
            )

    return divergences


# ---------------------------------------------------------------------------
# Self-Verification Gate 1: Blind Proposer Input Isolation
# ---------------------------------------------------------------------------
def build_blind_proposer_brief(full_brief: dict[str, Any]) -> dict[str, Any]:
    """Build a physically tape-masked brief for Stage 1 blind proposers.

    Strips 5D/20D/60D return rankings, tape_movers, and momentum-derived breakout/breakdown
    lists so Stage 1 proposers MUST derive 1Q~1Y theses from macro/policy/physical fundamentals
    and cross-asset structural divergences rather than reverse-engineering recent winners/losers.
    """
    blind = copy.deepcopy(full_brief)
    blind.pop("tape_movers", None)

    # Strip price/return figures from cross_asset_anchors while preserving metadata
    macro_ov = blind.get("macro_overview")
    if isinstance(macro_ov, dict):
        raw_anchors = macro_ov.get("cross_asset_anchors")
        if isinstance(raw_anchors, list):
            sanitized_anchors = []
            for item in raw_anchors:
                if not isinstance(item, dict):
                    continue
                sanitized_anchors.append(
                    {
                        "symbol": item.get("symbol"),
                        "name": item.get("name"),
                        "group": item.get("group"),
                        "tier": item.get("tier"),
                        "status": item.get("status"),
                        "as_of": item.get("as_of"),
                    }
                )
            macro_ov["cross_asset_anchors"] = sanitized_anchors

    # Recursively strip any forbidden return/momentum keys nested anywhere in the brief
    def _strip_forbidden(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: _strip_forbidden(v)
                for k, v in node.items()
                if str(k) not in _FORBIDDEN_BLIND_KEYS
            }
        if isinstance(node, list):
            return [_strip_forbidden(item) for item in node]
        return node

    blind = _strip_forbidden(blind)
    blind["blind_isolation_mode"] = True
    blind["blind_isolation_note"] = (
        "Stage 1 盲推隔离模式：已物理遮蔽标的近 5D/20D/60D 涨跌幅与盘面领涨领跌榜。"
        "请严格基于宏观双核、跨资产劈叉、政策/地缘/供需与实时联网检索独立推演未来 1Q~1Y 大机会。"
    )
    return blind


def verify_blind_isolation(blind_brief: dict[str, Any]) -> dict[str, Any]:
    """Deterministically verify zero forbidden return/tape keys leaked into blind brief."""
    leaked: list[str] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                ks = str(k)
                cur = f"{path}.{ks}" if path else ks
                if ks in _FORBIDDEN_BLIND_KEYS:
                    leaked.append(cur)
                _walk(v, cur)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(blind_brief, "")
    return {
        "passed": len(leaked) == 0,
        "leaked_keys": leaked[:20],
        "checked_forbidden_count": len(_FORBIDDEN_BLIND_KEYS),
    }


# ---------------------------------------------------------------------------
# Stage 1: Dual Orthogonal Blind Proposer Prompts & Parsers
# ---------------------------------------------------------------------------
def _format_scopes_and_focus(focus_scopes: list[str], focus_prompt: str, scope_map: dict[str, Any]) -> tuple[str, str]:
    scopes_block = ""
    if focus_scopes:
        lines = [
            f"- **{scope_map[sid]['label']}**：{scope_map[sid]['prompt_hint']}"
            for sid in focus_scopes
            if sid in scope_map
        ]
        if lines:
            scopes_block = (
                "\n【用户锁定的重点深挖战场】\n"
                "提案必须严格聚焦在以下战场内（无高赔率机会允许输出空数组 proposals: []）：\n"
                + "\n".join(lines)
                + "\n"
            )
    focus_block = f"\n【用户补充说明】\n{focus_prompt.strip()}\n" if focus_prompt.strip() else ""
    return scopes_block, focus_block


def build_macro_strategist_prompt(
    *,
    blind_brief_path: str,
    focus_prompt: str = "",
    focus_scopes: list[str] | None = None,
    scope_map: dict[str, Any] | None = None,
) -> str:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    scopes_block, focus_block = _format_scopes_and_focus(
        focus_scopes or [], focus_prompt, scope_map or {}
    )
    return (
        f"你是 T3 Trading Desk L1 2.0 的【盲推专家 A：宏观流动性、政策与跨资产策略师】。今天是 {today}。\n"
        f"请先用 Read 工具读取盲推简报 `{blind_brief_path}`，再通过实时 WebSearch / WebFetch 检索全球最新宏观、央行路径、财政/关税、地缘与资金流变化。\n\n"
        "【你的正交定位与隔离规则】\n"
        "1. 简报已物理屏蔽近 60D 涨跌幅榜，严禁看图编故事；你只从**宏观双核（美国利率/通胀/美元 + 中国财政/地产/社融）、地缘与资源国政策、产业监管、资金流结构、跨资产定价劈叉**推演未来 **1 个季度 ~ 1 年（1Q~1Y）** 赔率最大的 **0~4 个**多空/配对方向。\n"
        "2. 严格遵守宪法硬红线：A 股严禁做空及作配对空头腿；美股/ETF 唯有具备“高利率紧缩 + 未来1~3年盈利/CapEx证伪”戴维斯双杀前提方可做空；商品/外汇/加密多空对称且商品大 B 结构不否决做空；严禁使用 RSI/均线回归。\n"
        "3. 每条提案必须具备 **≥2 个不同 7 维驱动共振**，且附带 **≥2 条真实联网证据（至少 1 条 L1/L2 硬证据，带 YYYY-MM-DD 日期与来源）**。\n"
        "4. 若当前宏观信号剧烈撕裂、缺乏高赔率错配，允许输出 `\"proposals\": []` 并说明原因。\n"
        f"{scopes_block}{focus_block}\n"
        "【输出格式】仅输出一个合法 JSON 对象：\n"
        "```json\n"
        "{\n"
        '  "proposer_role": "macro_liquidity_strategist",\n'
        '  "macro_regime_view": "2~3句概括当下中美宏观双核象限与资金主脉络",\n'
        '  "proposals": [\n'
        "    {\n"
        '      "id": "snake_case_id",\n'
        '      "title": "核心板块/方向名称（<=24字）",\n'
        '      "direction": "long | short | pair",\n'
        '      "horizon": "1Q | 1Q~2Q | 2Q~1Y | 1Q~1Y",\n'
        '      "asset_scope": "commodities | us_equities | a_shares | fx | crypto | cross_asset",\n'
        '      "primary_driver": {"dimension": "7维规范名", "summary": "主驱动逻辑（1句）"},\n'
        '      "secondary_driver": {"dimension": "另1个不同7维规范名", "summary": "次驱动共振（1句）"},\n'
        '      "thesis": "2~3句讲透未来1Q~1Y核心预期差与二阶传导",\n'
        '      "unpriced_gap": "1句明确市场尚未定价的增量预期差",\n'
        '      "value_chain_focus": "1句明确产业链切入环节与龙头标准",\n'
        '      "long_leg_sector": "仅pair必填",\n'
        '      "short_leg_sector": "仅pair必填（A股个股/ETF禁空，可用股指期货IF0/IH0/IC0/IM0表达空腿）",\n'
        '      "reference_anchors": ["0~2个基准锚代码"],\n'
        '      "sector_keywords": ["关键词1", "关键词2"],\n'
        '      "key_catalyst": "未来1~3个月关键催化节点",\n'
        '      "invalidation": "可量化证伪红线",\n'
        '      "evidence": [{"fact": "带数字/时间的硬事实", "level": "L1|L2|L3|L4", "date": "YYYY-MM-DD", "source": "机构名", "url": "https://..."}]\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "```\n"
    )


def build_supply_demand_prompt(
    *,
    blind_brief_path: str,
    focus_prompt: str = "",
    focus_scopes: list[str] | None = None,
    scope_map: dict[str, Any] | None = None,
) -> str:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    scopes_block, focus_block = _format_scopes_and_focus(
        focus_scopes or [], focus_prompt, scope_map or {}
    )
    return (
        f"你是 T3 Trading Desk L1 2.0 的【盲推专家 B：物理供需平衡与产业 CapEx 专家】。今天是 {today}。\n"
        f"请先用 Read 工具读取盲推简报 `{blind_brief_path}`，再通过实时 WebSearch / WebFetch 核查全球商品投产表/库存/资源国政策、以及科技/制造业 CapEx 与技术迭代瓶颈。\n\n"
        "【你的正交定位与按资产分流轻量硬约束】\n"
        "1. 简报已物理屏蔽近 60D 涨跌幅榜，严禁看 K 线猜稀缺或过剩！只从**物理供需时钟、产业瓶颈久期与资本开支二阶导**推演未来 **1Q~1Y** 最大的 **0~4 个**多空/配对方向。\n"
        "2. **按资产类别填轻量硬核约束（不强行套用无关指标）**：\n"
        "   - **大宗商品**：必须核查未来 1Q~1Y 新增产能投产爬坡表 vs 需求增量、资源国政策时滞（抢出口短松 vs 永久减量长紧）、行业成本曲线，并明确大 B 结构（强现实弱预期劈叉）永不否决做空。\n"
        "   - **美股 / A 股**：必须核查产业链真实瓶颈久期（材料/工艺5~10年 > 客户验证2~5年 > 纯产能1~3年按强周期股处理）及核心大厂 CapEx/订单二阶导（加速还是拐头证伪）；A 股严禁做空，美股仅戴维斯双杀可空。\n"
        "   - **外汇 / 加密**：聚焦利差路径、经常账户/贸易冲击或稳定币与 ETF 净流。\n"
        "3. 每条提案必须具备 **≥2 个不同 7 维驱动共振**，且附带 **≥2 条真实联网证据（至少 1 条 L1/L2 硬证据）**。\n"
        "4. 若当前物理供需与产业周期无显著 1Q~1Y 非对称错配，允许输出 `\"proposals\": []`。\n"
        f"{scopes_block}{focus_block}\n"
        "【输出格式】仅输出一个合法 JSON 对象：\n"
        "```json\n"
        "{\n"
        '  "proposer_role": "physical_supply_demand_specialist",\n'
        '  "physical_cycle_view": "2~3句概括当前全球物理供给瓶颈、过剩周期与科技/制造 CapEx 主脉络",\n'
        '  "proposals": [\n'
        "    {\n"
        '      "id": "snake_case_id",\n'
        '      "title": "核心板块/方向名称（<=24字）",\n'
        '      "direction": "long | short | pair",\n'
        '      "horizon": "1Q | 1Q~2Q | 2Q~1Y | 1Q~1Y",\n'
        '      "asset_scope": "commodities | us_equities | a_shares | fx | crypto | cross_asset",\n'
        '      "primary_driver": {"dimension": "7维规范名", "summary": "主驱动逻辑（1句）"},\n'
        '      "secondary_driver": {"dimension": "另1个不同7维规范名", "summary": "次驱动共振（1句）"},\n'
        '      "thesis": "2~3句讲透未来1Q~1Y供需缺口/过剩表或CapEx二阶导预期差",\n'
        '      "physical_or_capex_anchor": "1句给出关键投产表/成本线/瓶颈久期或CapEx二阶导硬锚",\n'
        '      "unpriced_gap": "1句明确市场尚未定价的增量预期差",\n'
        '      "value_chain_focus": "1句明确产业链切入环节与龙头标准",\n'
        '      "long_leg_sector": "仅pair必填",\n'
        '      "short_leg_sector": "仅pair必填（A股个股/ETF禁空，可用股指期货IF0/IH0/IC0/IM0表达空腿）",\n'
        '      "reference_anchors": ["0~2个基准锚代码"],\n'
        '      "sector_keywords": ["关键词1", "关键词2"],\n'
        '      "key_catalyst": "未来1~3个月关键催化节点",\n'
        '      "invalidation": "可机检物理/基本面证伪红线",\n'
        '      "evidence": [{"fact": "带数字/时间的硬事实", "level": "L1|L2|L3|L4", "date": "YYYY-MM-DD", "source": "机构名", "url": "https://..."}]\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "```\n"
    )


DOMAIN_PROPOSERS: tuple[dict[str, Any], ...] = (
    {
        "id": "us_equities_tech",
        "domain_key": "us_equities",
        "label": "美股与产业迭代专家",
        "asset_scope": "us_equities",
        "scopes": frozenset({"us_equities"}),
        "mandate": (
            "专注美股板块、行业 ETF 与 1~3 年产业技术/CapEx 周期（算力硬件、电力电网与燃气轮机、医药创新、军工航天、软件/金融/工业制造）。"
            "景气上行或硬瓶颈加速期做多；在高利率紧缩叠加未来 1~3 年盈利/CapEx 证伪（戴维斯双杀）或强周期景气见顶时允许顺势做空美股行业 ETF 或构建行业多空配对。"
            "重点核查产业链真实瓶颈久期（材料/工艺 5~10 年 > 客户验证 2~5 年 > 纯产能 1~3 年按强周期处理）与大厂 CapEx/订单二阶导，并参考简报中的美股市场宽度（20D/50D/200D >85% 过热或 <15% 冰点）及 AAII/CNN 情绪温度计校准追高风险。"
        ),
    },
    {
        "id": "commodities_physical",
        "domain_key": "commodities",
        "label": "大宗商品全品类供需专家",
        "asset_scope": "commodities",
        "scopes": frozenset(
            {
                "commodities_energy_shipping",
                "commodities_metals",
                "commodities_ferrous_chem",
                "commodities_agri",
            }
        ),
        "mandate": (
            "系统扫描全球大宗商品全品类：能源与航运（原油/LNG/油运/集运）、有色与贵金属（金/银/铜/铝/锡/镍）、黑色与新能源化工（铁矿/双焦/碳酸锂/多晶硅）、"
            "以及农产品油脂与畜牧（豆粕/油脂/糖/咖啡/可可/生猪）。"
            "多空完全对称！必须核查未来 1Q~1Y 真实物理新增产能投产爬坡 vs 需求增量、资源国政策时滞（抢出口短松 vs 永久减量长紧）、天气/生柴政策与行业成本曲线；"
            "明确大 B 结构（强现实弱预期劈叉）永不否决做空。"
        ),
    },
    {
        "id": "fx_crypto_macro",
        "domain_key": "fx_crypto",
        "label": "外汇（FX）与加密货币流动性专家",
        "asset_scope": "fx",
        "scopes": frozenset({"fx_rates", "crypto_liquidity"}),
        "mandate": (
            "系统扫描外汇主要货币对（DXY、USDJPY、EURUSD、GBPUSD、AUDUSD、USDCAD、USDCNY 及交叉盘）与加密货币（BTC/ETH/SOL）。"
            "多空完全对称！外汇重点核查双方央行政策路径重定价、2Y/10Y 国债利差变化、贸易条件/能源冲击、央行干预红线与套息拥挤度；"
            "加密货币重点核查全球美元流动性、现货 ETF 资金净流、稳定币总市值扩张/收缩与监管催化。"
        ),
    },
    {
        "id": "a_shares_china",
        "domain_key": "a_shares",
        "label": "A 股与中国周期/出海专家",
        "asset_scope": "a_shares",
        "scopes": frozenset({"a_shares"}),
        "mandate": (
            "专注 A 股与中国信用/产业周期（高股息央国企红利、电网设备/制造业全球出海、国内反内卷产能整合、自主可控与政策催化，以及宽基/大小盘风格分化）。"
            "【分级多空权限】A 股个股与行业 ETF 仍严格仅做多（受融券限制）；但**中金所股指期货（`IF0` 沪深300 / `IH0` 上证50 / `IC0` 中证500 / `IM0` 中证1000）全面开放单边顺势做空与风格多空配对**（例如国内信用收缩/小微盘估值双杀做空 `IM0`/`IC0`，或“多红利/`IH0` + 空 `IM0`”风格配对；做空或配对空头腿必须明确使用股指期货表达并在 `reference_anchors` 写入 `IF0/IH0/IC0/IM0`）。"
            "锚定中国国内信用周期、财政/货币工具、出海订单景气与产业政策，绝不机械外推美联储。"
            "若当前缺乏清晰的 1Q~1Y 非对称预期差，允许输出空 proposals 并在 domain_verdict 如实说明原因。"
        ),
    },
)


def select_active_proposers(focus_scopes: list[str] | None = None) -> list[dict[str, Any]]:
    """Select active Stage 1 domain proposers.

    When focus_scopes is empty (full-market scan), runs ALL 4 domain proposers in parallel so
    no asset class (US equities, commodities, FX/crypto, A-shares) is ever crowded out.
    When specific focus_scopes are selected, prunes to matching domains only.
    """
    clean = {str(s).strip().lower() for s in (focus_scopes or []) if str(s).strip()}
    if not clean:
        return list(DOMAIN_PROPOSERS)
    matched = [spec for spec in DOMAIN_PROPOSERS if bool(spec["scopes"] & clean)]
    return matched or list(DOMAIN_PROPOSERS)


def build_domain_proposer_prompt(
    *,
    role_spec: dict[str, Any],
    blind_brief_path: str,
    focus_prompt: str = "",
    focus_scopes: list[str] | None = None,
    scope_map: dict[str, Any] | None = None,
) -> str:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    scopes_block, focus_block = _format_scopes_and_focus(
        focus_scopes or [], focus_prompt, scope_map or {}
    )
    role_id = role_spec["id"]
    role_label = role_spec["label"]
    mandate = role_spec["mandate"]
    return (
        f"你是 T3 Trading Desk L1 2.0 的【盲推领域专家：{role_label}（{role_id}）】。今天是 {today}。\n"
        f"请先用 Read 工具读取盲推简报 `{blind_brief_path}`，再通过实时 WebSearch / WebFetch 检索你所负责领域的最新一手政策、供需、利差、资金流与产业催化。\n\n"
        "【你的专属职责领域】\n"
        f"{mandate}\n\n"
        "【盲推隔离与纪律红线】\n"
        "1. 简报已物理屏蔽近 5D/20D/60D 涨跌幅榜，严禁看图编故事；必须从宏观/政策/供需/利差/资金流独立推演本领域未来 **1 个季度 ~ 1 年（1Q~1Y）** 赔率最大的 **0~2 个**方向。\n"
        "2. 宁缺毋滥：若本领域当前确实缺乏清晰的 1Q~1Y 非对称预期差，直接输出 `\"proposals\": []`，并在 `domain_verdict` 中用 1~2 句实话讲清为何本领域暂不建议出手。\n"
        "3. 每条提案必须具备 **≥2 个不同 7 维驱动共振**，且附带 **≥2 条真实联网证据（至少 1 条 L1/L2 硬证据，带 YYYY-MM-DD 日期与来源）**；严禁使用 RSI/均线回归。\n"
        f"{scopes_block}{focus_block}\n"
        "【输出格式】仅输出一个合法 JSON 对象：\n"
        "```json\n"
        "{\n"
        f'  "proposer_role": "{role_id}",\n'
        f'  "domain_key": "{role_spec["domain_key"]}",\n'
        '  "domain_verdict": "1~2句给出本领域未来1Q~1Y的清晰现状定论（有无大机会、核心矛盾是什么）",\n'
        '  "proposals": [\n'
        "    {\n"
        '      "id": "snake_case_id",\n'
        '      "title": "核心板块/品种方向名称（<=24字）",\n'
        '      "direction": "long | short | pair",\n'
        '      "horizon": "1Q | 1Q~2Q | 2Q~1Y | 1Q~1Y",\n'
        '      "asset_scope": "commodities | us_equities | a_shares | fx | crypto | cross_asset",\n'
        '      "primary_driver": {"dimension": "7维规范名", "summary": "主驱动逻辑（1句）"},\n'
        '      "secondary_driver": {"dimension": "另1个不同7维规范名", "summary": "次驱动共振（1句）"},\n'
        '      "thesis": "2~3句讲透未来1Q~1Y核心预期差与传导链",\n'
        '      "unpriced_gap": "1句明确市场尚未定价的增量预期差",\n'
        '      "value_chain_focus": "1句明确产业链切入环节/品种表达与龙头标准",\n'
        '      "long_leg_sector": "仅pair必填",\n'
        '      "short_leg_sector": "仅pair必填（A股个股/ETF禁空，可用股指期货IF0/IH0/IC0/IM0表达空腿）",\n'
        '      "reference_anchors": ["0~2个基准锚代码"],\n'
        '      "sector_keywords": ["关键词1", "关键词2"],\n'
        '      "key_catalyst": "未来1~3个月关键催化节点",\n'
        '      "invalidation": "可机检证伪红线",\n'
        '      "evidence": [{"fact": "带数字/时间的硬事实", "level": "L1|L2|L3|L4", "date": "YYYY-MM-DD", "source": "机构名", "url": "https://..."}]\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "```\n"
    )


def extract_proposer_candidates(raw_text: str, role: str) -> dict[str, Any]:
    """Parse Stage 1 blind proposer output defensively (supports proposals or legacy directions)."""
    try:
        payload = deep_research.extract_json_payload(raw_text)
    except Exception as exc:  # noqa: BLE001
        return {
            "role": role,
            "status": "parse_error",
            "error": str(exc)[:240],
            "summary": "",
            "domain_verdict": "",
            "proposals": [],
        }
    raw_list = payload.get("proposals")
    if not isinstance(raw_list, list):
        raw_list = payload.get("directions")
    proposals = [p for p in (raw_list or []) if isinstance(p, dict)][:4]
    domain_verdict = str(payload.get("domain_verdict") or "").strip()
    summary = str(
        domain_verdict
        or payload.get("macro_regime_view")
        or payload.get("physical_cycle_view")
        or payload.get("regime_summary")
        or ""
    ).strip()
    return {
        "role": role,
        "status": "ok",
        "error": "",
        "summary": summary,
        "domain_verdict": domain_verdict or summary,
        "proposals": proposals,
    }


# ---------------------------------------------------------------------------
# Stage 2: Independent Red Team Final Judge
# ---------------------------------------------------------------------------
def resolve_judge_engine(primary_engine: str, requested_judge_engine: str = "") -> str:
    """Pick the Stage 2 Red Team Judge engine.

    Prefers a heterogeneous engine (e.g., codex when primary is claude) if available,
    otherwise cleanly falls back to the primary engine.
    """
    req = str(requested_judge_engine or "").strip().lower()
    if req in deep_research.VALID_ENGINES and deep_research.resolve_engine_binary(req):
        return req
    alt = "codex" if primary_engine == "claude" else "claude"
    if deep_research.resolve_engine_binary(alt):
        return alt
    return primary_engine


def build_recent_14d_context(recent_runs: list[dict[str, Any]], now_utc: datetime | None = None) -> list[dict[str, Any]]:
    """Summarize directional calls made within the past 14 days for drift-lock inspection."""
    now = now_utc or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=14)
    summary_items: list[dict[str, Any]] = []
    for run in recent_runs or []:
        if not isinstance(run, dict):
            continue
        run_dt = _parse_iso_dt(run.get("finished_at_utc") or run.get("created_at_utc"))
        if run_dt is None or run_dt < cutoff:
            continue
        res_raw = run.get("result")
        res = res_raw if isinstance(res_raw, dict) else {}
        dirs_raw = res.get("directions")
        dirs = dirs_raw if isinstance(dirs_raw, list) else []
        compact_dirs = []
        for d in dirs:
            if not isinstance(d, dict):
                continue
            compact_dirs.append(
                {
                    "id": d.get("id"),
                    "title": d.get("title"),
                    "direction": d.get("direction"),
                    "asset_scope": d.get("asset_scope"),
                    "reference_anchors": d.get("reference_anchors") or [],
                    "sector_keywords": d.get("sector_keywords") or [],
                }
            )
        if compact_dirs:
            summary_items.append(
                {
                    "run_id": run.get("run_id"),
                    "date_utc": run_dt.strftime("%Y-%m-%d"),
                    "directions": compact_dirs,
                }
            )
    return summary_items[:8]


def build_red_team_judge_prompt(
    *,
    full_brief_path: str,
    proposals_path: str,
    recent_context_path: str,
    base_compass_prompt: str,
) -> str:
    """Wrap the canonical L1 schema & constitutional rules with Stage 2 Red Team Judge mandate."""
    return (
        "【L1 2.0 架构指令 · 你现在担任 Stage 2：独立红队终审官（Red Team Final Judge）】\n"
        f"请先依次读取以下 3 份本地文件：\n"
        f"1. 完整未遮蔽的实时市场与宏观简报（含真实 5D/20D/60D 盘面、CFTC 拥挤度、Polymarket 赔率与宪法诊断）：`{full_brief_path}`\n"
        f"2. Stage 1 全市场 4 大领域专家（美股与产业迭代 / 大宗商品全品类 / 外汇与加密货币 / A股与中国周期）在**物理遮蔽 60D 涨跌幅**条件下独立提交的盲推提案与 `domain_verdict` 汇总：`{proposals_path}`\n"
        f"3. 过去 14 天内本系统已发布的既有罗盘主线（用于 14 天跨期漂移锁审查）：`{recent_context_path}`\n\n"
        "【你的 6 项红队终审铁律（全市场横向 PK、守住 L1 战略边界、优中选优）】\n"
        "1. **L1 vs L3 职责硬边界（严禁越权用 L3 财报显微镜误杀 L1 大主线！）**：\n"
        "   - L1 的使命是**从 4 大资产领域中横向比较、识别未来 1Q~1Y 真正具备宏大预期差、物理供需错配、央行利差拐点或产业瓶颈的 2~5 条正交主线，送入 L2/L3 验真**；拆单家公司的利润率弹性、具体合同条款与成本分布是 **L3 深度研究**的职责。\n"
        "   - 红队**只淘汰**以下 5 类劣质提案：① 伪逻辑/纯讲故事；② 缺 L1/L2 硬证据支撑；③ 极端拥挤（CFTC ≥90%）+ 核心增速拐头；④ 违宪（如直接做空 A 股个股/行业 ETF——注：中金所股指期货 `IF0/IH0/IC0/IM0` 做空与风格配对合规允许、无双杀空美股）；⑤ 与已有卡高度重叠同一宏观因子。\n"
        "   - 只要某条独立主线在板块/品种/货币对层面已有明确的物理瓶颈、利差重定价、订单加速或供需失衡 L1/L2 硬证据且盘面护盾完好，**严禁以“单家公司利润率/具体合同定价缺口尚未完全证实”为由直接枪毙**——应放行进 `directions`（可将 `conviction`/`margin_of_safety` 定为 `medium` 或 `low`），把精细财务验真交给 L3。\n"
        "2. **盲推 vs 盘面揭牌交叉核验 & 中期方向与短期节奏分离**：把 Stage 1 4 大领域盲推提案与完整简报里的真实 60D 盘面、CFTC 52 周分位、Polymarket 赔率逐一对照：\n"
        "   - 盲推看多/空 + 盘面刚启动或低拥挤 → `stage1_inflection`（赔率最高）；\n"
        "   - 盲推看多/空 + 盘面已大涨/大跌但未极端拥挤、分子/供需/利差仍在加速 → `stage2_continuation`（主升/主跌中继）；\n"
        "   - **中期方向 vs 短期深坑分离**：对未来 1Q~1Y 供需过剩或宏观双杀逻辑极硬、但短期已落入深坑区（如近 20D/60D 急跌）的独立大主线，**不要因为“今天不能市价追空”就把它直接踢出 `directions`**；允许保留在 `directions` 中（`cycle_stage: stage2_continuation`），但必须在 `execution_posture` 与 `value_chain_focus` 中硬性注明“**严禁市价追空，等待日线/30min 反抽二卖/三卖结构入场**”。\n"
        "   - 若完整简报的 `tape_movers` 出现重大异动而 4 路盲推均遗漏，允许你补充联网查证后吸收进候选。\n"
        "3. **主升豁免铁律（严防误杀超级主升浪）**：**绝对禁止仅凭过去涨幅大就把一条提案判为 `stage3_crowded`！** 唯有同时满足“① CFTC/资金拥挤度极端（≥90%分位）或估值叙事严重透支 AND ② 核心基本面/盈利/供需边际增速出现拐头迹象”双条件时，才可判 `stage3_crowded` 并降权或移入 `avoid_sectors`。\n"
        "4. **硬核红队拆解与 1σ 反向压测**：对每一条拟放行的方向卡，必须写清 `priced_in_already`、`unpriced_gap`、`red_team_stress_test`（假设宏观或基本面反向波动 1σ 时的核心证伪链），以及 `falsification_metric`（可机检的领先指标阈值）。\n"
        "5. **逻辑定底仓衔接（`margin_of_safety`）与 4 因子裁剪**：每条最终放行的方向卡必须输出 `margin_of_safety`（`high` 高安全边际高把握对应重底仓 / `medium` 标准底仓 / `low` 高分歧试错轻底仓），直接对接第四层“逻辑定底仓 + 单只封顶推仓”（若简报显示美股宽度 `>85%` 过热或情绪极端贪婪，须在 `execution_posture` 中提示禁止无结构追高并允许核心主升底仓采用指数/期权对冲短期 Beta；若 `<15%` 冰点则禁止恐慌追空并提示等待缠论底背驰）。同时严控美元、美债实际利率、中国信用、AI CapEx 四大隐性宏大因子同向叠仓，在多条正交独立主线成立时输出 **2~5 条**最锋利方向卡（若全市场确实均不达标，仍保留输出 `directions: []` 的战略留白权）。\n"
        "6. **14 天跨期漂移锁 & 全领域覆盖透明账本（`domain_coverage`）**：若你要对过去 14 天内已给出的同一主题翻转方向（`long ↔ short`），必须在 `evidence` 中提供日期晚于上一轮的新 `L1` 或 `L2` 硬证据；无新硬证据严禁翻烧饼。同时，**必须在顶层输出 `domain_coverage` 对象**，逐一交代 `us_equities`、`commodities`、`fx_crypto`、`a_shares` 四个领域本轮的状态（`selected` / `watchlist` / `abstained`）及 1 句清晰原因——让用户一眼看懂“哪个领域放行了什么、哪个领域为什么今天不建议出手”。\n\n"
        "【额外输出字段要求】在下方标准 JSON schema 的每条 `directions[]` 元素中，请额外包含：\n"
        '  - `"margin_of_safety": "high | medium | low"`（逻辑安全边际与把握度，直连 L4 底仓轻重）\n'
        '  - `"red_team_stress_test": "1~2句给出反向1σ压测与红队质疑后为何仍成立"\n'
        '  - `"falsification_metric": "1句可机检领先指标与精确证伪阈值"\n'
        '  - `"blind_consensus_source": "us_equities_tech | commodities_physical | fx_crypto_macro | a_shares_china | multi_domain | judge_added"`\n'
        "并且在顶层必须输出：\n"
        '  - `"domain_coverage": {"us_equities": {"status": "selected|watchlist|abstained", "summary": "1句交代本领域结论"}, "commodities": {...}, "fx_crypto": {...}, "a_shares": {...}}`\n'
        '  - `"red_team_rejected_summary": ["被红队淘汰的提案与一句淘汰原因"]`\n\n'
        "以下为宪法准则与完整输出 JSON Schema（严格遵守，最终仅输出一个合法 JSON 对象）：\n"
        "---\n"
        f"{base_compass_prompt}"
    )


# ---------------------------------------------------------------------------
# Self-Verification Gate 2: Red Team & Main-Wave Exemption Audit
# ---------------------------------------------------------------------------
def audit_red_team_output(
    normalized: dict[str, Any],
    proposer_bundle: dict[str, Any],
    full_brief: dict[str, Any],
) -> dict[str, Any]:
    """Audit Stage 2 Red Team output for completeness and Main-Wave Exemption compliance."""
    directions = normalized.get("directions") or []
    warnings: list[str] = []
    missing_stress_test: list[str] = []
    main_wave_exemption_warnings: list[str] = []

    cftc_items = ((full_brief.get("cftc_crowding") or {}).get("items") or [])
    crowded_syms = {
        str(it.get("symbol") or "").upper()
        for it in cftc_items
        if isinstance(it, dict) and (_to_float(it.get("percentile_52w")) or 0.0) >= 90.0
    }
    rollover_re = re.compile(r"(拐头|放缓|见顶|下修|证伪|萎缩|透支|拥挤|crowded|rollover|slowdown|peak)", re.IGNORECASE)

    for card in directions:
        if not isinstance(card, dict):
            continue
        cid = str(card.get("id") or card.get("title") or "")
        if not str(card.get("red_team_stress_test") or "").strip():
            missing_stress_test.append(cid)
        if card.get("cycle_stage") == "stage3_crowded":
            anchors = {str(a).upper() for a in (card.get("reference_anchors") or [])}
            has_cftc_extreme = bool(anchors & crowded_syms)
            blob = f"{card.get('priced_in_already', '')} {card.get('thesis', '')} {card.get('red_team_stress_test', '')}"
            has_rollover_reason = bool(rollover_re.search(blob))
            if not has_cftc_extreme and not has_rollover_reason:
                msg = f"主升豁免提醒：【{card.get('title')}】被标为 stage3_crowded，但未见 CFTC ≥90% 极端拥挤或基本面边际拐头依据，请核查是否误杀主升浪"
                main_wave_exemption_warnings.append(msg)

    if missing_stress_test:
        warnings.append(f"有 {len(missing_stress_test)} 张卡缺少红队 1σ 反向压测说明（{', '.join(missing_stress_test[:3])}）")
    warnings.extend(main_wave_exemption_warnings)

    proposer_counts: dict[str, int] = {}
    total_raw = 0
    proposers_map = proposer_bundle.get("proposers") if isinstance(proposer_bundle.get("proposers"), dict) else None
    if proposers_map is not None:
        for pid, pres in proposers_map.items():
            cnt = len((pres or {}).get("proposals") or []) if isinstance(pres, dict) else 0
            proposer_counts[str(pid)] = cnt
            total_raw += cnt
    else:
        for legacy_key in ("macro_strategist", "supply_demand_specialist"):
            if legacy_key in proposer_bundle:
                cnt = len((proposer_bundle.get(legacy_key) or {}).get("proposals") or [])
                proposer_counts[legacy_key] = cnt
                total_raw += cnt
    proposer_counts["total_raw_proposals"] = total_raw

    return {
        "passed": len(main_wave_exemption_warnings) == 0,
        "proposer_counts": proposer_counts,
        "final_directions_count": len(directions),
        "abstained": bool(normalized.get("abstained")),
        "domain_coverage_present": bool(normalized.get("domain_coverage")),
        "missing_stress_test_ids": missing_stress_test,
        "main_wave_exemption_warnings": main_wave_exemption_warnings,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Self-Verification Gate 4: 14-Day Cross-Run Drift Lock
# ---------------------------------------------------------------------------
def _card_match_tokens(card: dict[str, Any]) -> tuple[set[str], set[str]]:
    anchors = {
        str(a).upper().strip()
        for a in (card.get("reference_anchors") or [])
        if str(a).strip()
    }
    kws: set[str] = set()
    for raw in [card.get("title") or "", *(card.get("sector_keywords") or [])]:
        for tok in re.findall(r"[A-Za-z0-9]{2,}|[一-鿿]{2,}", str(raw).lower()):
            if tok not in ("板块", "机会", "主线", "方向", "周期", "产业链", "龙头", "做多", "做空"):
                kws.add(tok)
    return anchors, kws


def evaluate_14d_drift_lock(
    directions: list[dict[str, Any]],
    recent_runs: list[dict[str, Any]],
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Check whether any direction flips long<->short vs a recent (<14d) run without fresh L1/L2 evidence.

    Mutates offending cards in place by capping conviction to 'medium' and appending a
    constitutional flag so emotional flip-flopping is deterministically damped.
    """
    now = now_utc or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=14)
    prior_cards: list[tuple[datetime, str, dict[str, Any]]] = []

    for run in recent_runs or []:
        if not isinstance(run, dict):
            continue
        run_dt = _parse_iso_dt(run.get("finished_at_utc") or run.get("created_at_utc"))
        if run_dt is None or run_dt < cutoff or run_dt > now + timedelta(minutes=5):
            continue
        res_raw = run.get("result")
        res = res_raw if isinstance(res_raw, dict) else {}
        for d in res.get("directions") or []:
            if isinstance(d, dict) and d.get("direction") in ("long", "short"):
                prior_cards.append((run_dt, str(run.get("run_id") or ""), d))

    violations: list[dict[str, Any]] = []
    warnings: list[str] = []

    for card in directions:
        if not isinstance(card, dict):
            continue
        cur_dir = str(card.get("direction") or "")
        if cur_dir not in ("long", "short"):
            continue
        cur_anchors, cur_kws = _card_match_tokens(card)

        for prev_dt, prev_run_id, prev in prior_cards:
            prev_dir = str(prev.get("direction") or "")
            if prev_dir not in ("long", "short") or prev_dir == cur_dir:
                continue
            prev_anchors, prev_kws = _card_match_tokens(prev)
            anchor_overlap = cur_anchors & prev_anchors
            kw_overlap = cur_kws & prev_kws
            if not anchor_overlap and len(kw_overlap) < 2:
                continue

            # Matched an opposite-direction call within 14 days: require strictly newer L1/L2 evidence
            prev_date = prev_dt.date()
            has_fresh_hard_evidence = False
            for ev in card.get("evidence") or []:
                if not isinstance(ev, dict):
                    continue
                lvl = str(ev.get("level") or "").upper()
                if lvl not in ("L1", "L2"):
                    continue
                ev_dt = _parse_iso_dt(ev.get("date"))
                if ev_dt is not None and ev_dt.date() > prev_date:
                    has_fresh_hard_evidence = True
                    break

            if not has_fresh_hard_evidence:
                prev_title = str(prev.get("title") or "")
                cur_title = str(card.get("title") or "")
                days_apart = max(0, (now.date() - prev_date).days)
                if card.get("conviction") == "high":
                    card["conviction"] = "medium"
                if card.get("margin_of_safety") == "high":
                    card["margin_of_safety"] = "medium"
                flag_msg = (
                    f"14天漂移锁触发：{days_apart}天前({prev_date.isoformat()})对【{prev_title}】方向为 {prev_dir}，"
                    f"本次翻转为 {cur_dir} 但缺少晚于 {prev_date.isoformat()} 的 L1/L2 新硬证据，已自动降档确信度"
                )
                flags = card.setdefault("constitutional_flags", [])
                if isinstance(flags, list) and flag_msg not in flags:
                    flags.append(flag_msg)
                violations.append(
                    {
                        "card_id": card.get("id"),
                        "card_title": cur_title,
                        "new_direction": cur_dir,
                        "prior_run_id": prev_run_id,
                        "prior_date": prev_date.isoformat(),
                        "prior_title": prev_title,
                        "prior_direction": prev_dir,
                        "matched_anchors": sorted(anchor_overlap),
                        "matched_keywords": sorted(kw_overlap)[:5],
                        "action": "downgraded_to_medium",
                    }
                )
                warnings.append(flag_msg)
                break

    return {
        "passed": len(violations) == 0,
        "checked_prior_cards": len(prior_cards),
        "violations_count": len(violations),
        "violations": violations,
        "warnings": warnings,
    }


def build_self_verification_report(
    *,
    pipeline_mode: str,
    blind_isolation: dict[str, Any] | None,
    red_team_audit: dict[str, Any] | None,
    constitutional_audit: dict[str, Any] | None,
    factor_concentration: dict[str, Any] | None,
    drift_lock: dict[str, Any] | None,
) -> dict[str, Any]:
    """Assemble the unified 4-layer self-verification audit summary."""
    g1_ok = True if blind_isolation is None else bool(blind_isolation.get("passed"))
    g2_ok = True if red_team_audit is None else bool(red_team_audit.get("passed"))
    g3_ok = bool((constitutional_audit or {}).get("enforced", True))
    g4_ok = True if drift_lock is None else bool(drift_lock.get("passed"))

    return {
        "pipeline_mode": pipeline_mode,
        "all_gates_passed": bool(g1_ok and g2_ok and g3_ok and g4_ok),
        "gate1_blind_isolation": blind_isolation or {"passed": True, "skipped": pipeline_mode == "v1_single"},
        "gate2_red_team_audit": red_team_audit or {"passed": True, "skipped": pipeline_mode == "v1_single"},
        "gate3_constitutional_and_4factor": {
            "passed": g3_ok,
            "rejected_count": int((constitutional_audit or {}).get("rejected_count") or 0),
            "flagged_cards_count": int((constitutional_audit or {}).get("flagged_cards_count") or 0),
            "factor_concentrated": bool((factor_concentration or {}).get("concentrated")),
        },
        "gate4_drift_lock_14d": drift_lock or {"passed": True, "violations_count": 0, "violations": []},
    }
