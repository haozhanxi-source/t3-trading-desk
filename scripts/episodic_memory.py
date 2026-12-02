"""Middle Ring: Structured Episodic Memory Casebook & Non-Anchoring Retriever.

Stores institutional lessons across L1–L4 (macro regimes, leader selection, deep research
traps, and 30m/daily execution geometry) in ``evolution_store`` and retrieves them with
strict anti-anchoring sanitization before injecting into Layer-1 macro reasoning.
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

try:
    from scripts.evolution_store import (
        L0_CONSTITUTIONAL_INVARIANTS,
        EvolutionStore,
        get_evolution_store,
    )
except ImportError:
    from evolution_store import (  # type: ignore[no-redef]
        L0_CONSTITUTIONAL_INVARIANTS,
        EvolutionStore,
        get_evolution_store,
    )

VALID_LAYERS: tuple[str, ...] = ("L1", "L2", "L3", "L4")
VALID_CASE_TYPES: tuple[str, ...] = (
    "big_move_win",
    "painful_postmortem",
    "trap_avoided",
    "leading_indicator",
)
VALID_ASSET_CLASSES: tuple[str, ...] = (
    "macro",
    "us_equity",
    "a_share",
    "commodity",
    "fx",
    "crypto",
    "multi_asset",
)
VALID_DIRECTIONS: tuple[str, ...] = ("long", "short", "neutral", "both")

ALLOWED_L1_REGIME_KEYS: frozenset[str] = frozenset(
    {
        "denominator_state",
        "credit_stress",
        "credit_stress_level",
        "inflection_signal",
        "inflection_signals",
        "offensive_signal",
        "offensive_signals",
        "systemic_panic",
        "curve_regime",
        "rate_shock",
        "inflation_regime",
        "growth_regime",
        "liquidity_regime",
        "macro_regime",
        "cycle_phase",
    }
)

# Known local universe names that must never leak into unanchored L1 prompts.
_LOCAL_UNIVERSE_NAMES: tuple[str, ...] = (
    "commodities_energy",
    "commodities_precious",
    "commodities_base",
    "commodities_ferrous",
    "commodities_grains_oilseeds",
    "commodities_softs",
    "commodities_livestock",
    "commodities_chem_newenergy",
    "metals_equities",
    "us_sectors",
    "us_power_grid",
    "us_semis_ai",
    "us_megacap_cashflow",
    "a_shares_etfs",
    "a_shares_themes",
    "crypto_majors",
    "fx_majors",
)

# Macro, structural, and financial acronyms that are safe to preserve in L1 text.
_MACRO_SAFE_ACRONYMS: frozenset[str] = frozenset(
    {
        "10Y",
        "1Q",
        "1Y",
        "2Y",
        "30M",
        "30Y",
        "AI",
        "ATR",
        "ATM",
        "AUD",
        "BCI",
        "BCTI",
        "BDI",
        "BDTI",
        "BE",
        "BOJ",
        "BPS",
        "BSI",
        "CAD",
        "CAPEX",
        "CFTC",
        "CN",
        "CNY",
        "CPI",
        "DD",
        "DGS",
        "DIF",
        "DXY",
        "ECB",
        "EIA",
        "EPS",
        "ETF",
        "EUR",
        "EV",
        "FCF",
        "FED",
        "FOMC",
        "FRED",
        "FX",
        "GAAP",
        "GBP",
        "GDP",
        "HY",
        "HYG",
        "IV",
        "JPY",
        "KPI",
        "L0",
        "L1",
        "L2",
        "L3",
        "L4",
        "LME",
        "LNG",
        "LOI",
        "LQD",
        "MACD",
        "MAE",
        "MFE",
        "MOM",
        "NRE",
        "OAS",
        "OCF",
        "OI",
        "OPEC",
        "PB",
        "PBOC",
        "PCE",
        "PE",
        "PMI",
        "PPI",
        "PV",
        "QOQ",
        "R",
        "RPO",
        "RR",
        "RSI",
        "SBC",
        "SEC",
        "SHFE",
        "SOFR",
        "TFF",
        "TIPS",
        "TTM",
        "US",
        "USD",
        "USDA",
        "UST",
        "VIX",
        "WASDE",
        "YOY",
        "ZD",
        "ZG",
    }
)

_COMMON_KNOWN_TICKERS: frozenset[str] = frozenset(
    {
        "nvda",
        "tsla",
        "msft",
        "aapl",
        "amzn",
        "goog",
        "googl",
        "meta",
        "amd",
        "avgo",
        "tsm",
        "intc",
        "pltr",
        "smci",
        "vrt",
        "pwr",
        "etn",
        "gev",
        "ceg",
        "vst",
        "fcx",
        "scco",
        "nem",
        "btc",
        "eth",
        "sol",
        "bnb",
        "xrp",
        "doge",
        "spy",
        "qqq",
        "iwm",
        "smh",
        "xlk",
        "xlu",
        "xle",
        "xli",
        "xlf",
        "xlv",
        "xlb",
        "xlp",
        "xly",
        "ita",
        "gld",
        "slv",
        "copx",
        "gdx",
        "xme",
        "bdry",
        "usdjpy",
        "eurusd",
        "gbpusd",
        "audusd",
        "usdcny",
        "usdcad",
    }
)

_ENGLISH_STOPWORDS_SHORT: frozenset[str] = frozenset(
    {
        "a",
        "am",
        "an",
        "as",
        "at",
        "be",
        "by",
        "do",
        "go",
        "he",
        "if",
        "in",
        "is",
        "it",
        "me",
        "my",
        "no",
        "of",
        "on",
        "or",
        "so",
        "to",
        "up",
        "us",
        "we",
        "all",
        "and",
        "are",
        "but",
        "for",
        "not",
        "now",
        "off",
        "out",
        "the",
    }
)


def _load_dynamic_universe_artifacts() -> tuple[frozenset[str], frozenset[str]]:
    """Load pool names and bare equity/crypto tickers dynamically from universes.json."""
    pools: set[str] = {name.lower() for name in _LOCAL_UNIVERSE_NAMES}
    tickers: set[str] = set(_COMMON_KNOWN_TICKERS)
    universes_path = os.path.join(os.path.dirname(_SCRIPTS_DIR), "universes.json")
    try:
        with open(universes_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            for pool_name, entry in data.items():
                if isinstance(pool_name, str) and pool_name.strip():
                    pools.add(pool_name.strip().lower())
                if isinstance(entry, dict) and isinstance(entry.get("symbols"), list):
                    for raw_sym in entry["symbols"]:
                        sym = str(raw_sym or "").strip()
                        if re.fullmatch(r"[A-Za-z]{2,6}", sym):
                            low = sym.lower()
                            if (
                                sym.upper() not in _MACRO_SAFE_ACRONYMS
                                and low not in _ENGLISH_STOPWORDS_SHORT
                            ):
                                tickers.add(low)
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return frozenset(pools), frozenset(tickers)


_DYNAMIC_UNIVERSE_POOLS, _DYNAMIC_KNOWN_TICKERS = _load_dynamic_universe_artifacts()

_RE_YFINANCE_DERIV = re.compile(r"\b[A-Za-z]{2,8}=(?:F|X)\b", re.IGNORECASE)
_RE_DXY_INDEX = re.compile(r"\bDX-Y\.NYB\b", re.IGNORECASE)
_RE_A_SHARE_CODE = re.compile(r"\b\d{6}(?:\.(?:SS|SZ|BJ))?\b", re.IGNORECASE)
_RE_CN_FUTURE = re.compile(r"\b(?:CN:[A-Za-z]{1,4}|[A-Za-z]{1,2}0)\b", re.IGNORECASE)
_RE_CRYPTO_PAIR = re.compile(r"\b[A-Za-z]{2,6}/(?:USDT|USD|BTC|ETH)\b", re.IGNORECASE)
_RE_DOLLAR_TICKER = re.compile(r"\$[A-Za-z]{1,6}\b")
_RE_UPPER_TOKEN = re.compile(r"\b[A-Z]{2,5}\b")
_RE_POOL_PREFIX = re.compile(
    r"\b(?:us|cn|a_shares|commodities|fx|crypto|metals)_[a-z0-9_]+\b",
    re.IGNORECASE,
)
_RE_POOL_SUFFIX = re.compile(r"\b[a-z0-9_]+_pool\b", re.IGNORECASE)
_RE_UNIVERSE_NAMES = re.compile(
    r"\b(?:" + "|".join(re.escape(name) for name in sorted(_DYNAMIC_UNIVERSE_POOLS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_RE_KNOWN_TICKERS = re.compile(
    r"\b(?:" + "|".join(re.escape(t) for t in sorted(_DYNAMIC_KNOWN_TICKERS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

# 6 deterministic institutional baseline episodes spanning L1, L3, and L4.
SEED_EPISODES: tuple[dict[str, Any], ...] = (
    {
        "episode_id": "ep-seed-l1-2y-tightening-shock",
        "layer": "L1",
        "case_type": "painful_postmortem",
        "title": "短端2Y利率3M急升紧缩冲击：高估值久期与大涨透支破ZD严禁惯性抄底",
        "regime_signature": {
            "denominator_states": [
                "real_yield_tightening",
                "unanchored_inflation_nominal_pressure",
            ],
            "credit_stress_levels": ["stress_widening", "stress_crisis"],
            "inflection_signals": ["tightening_2y_shock"],
            "offensive_signals": ["post_boom_zd_breakdown"],
            "tags": ["tightening_2y_shock", "real_yield_tightening", "duration_compression"],
        },
        "asset_class": "macro",
        "sector_theme": "macro_rates_tightening",
        "direction": "short",
        "structure_pattern": "post_boom_zd_breakdown_under_tightening",
        "trigger_pattern": "2Y国债收益率3M上行>=40bps且实际利率走高，叠加前期大涨透支板块跌破日线大中枢ZD",
        "failure_mode": "在短端紧缩冲击初期仍沿用旧降息叙事，对跌破ZD的高估值长久期或强周期品种左侧抄底",
        "lesson_summary": (
            "当2Y短端利率在3个月内出现显著上行紧缩冲击且实际利率压制分母时，若板块定价锚在大涨透支后实质跌破日线ZD，"
            "必须立即撤销做多豁免权；无非线性分子爆发护盾的高久期资产严禁凭回调幅度抄底，符合戴维斯双杀或供需过剩者应顺势评估空头。"
        ),
        "leading_indicators": [
            "2Y国债收益率3M变动幅度(bps)",
            "10Y实际利率与通胀盈亏平衡点差",
            "高收益债信贷利差(HY OAS)走阔斜率",
            "板块基准定价锚是否跌破日线ZD",
        ],
        "evidence_refs": ["seed:constitutional_article_1_and_2"],
        "r_multiple": -1.8,
        "active": True,
        "times_recalled": 0,
    },
    {
        "episode_id": "ep-seed-l1-backwardation-divergence",
        "layer": "L1",
        "case_type": "trap_avoided",
        "title": "大宗商品大B结构(强现实)与远期过剩(弱预期)劈叉：近月低库存绝不否决做空",
        "regime_signature": {
            "denominator_states": [
                "real_yield_tightening",
                "reflation_or_benign",
                "easing_or_accommodative",
            ],
            "credit_stress_levels": ["normal", "stress_widening"],
            "inflection_signals": ["tightening_2y_shock"],
            "offensive_signals": ["post_boom_zd_breakdown"],
            "tags": [
                "backwardation",
                "strong_reality_weak_expectation",
                "supply_surplus_pricing",
                "commodity_divergence",
            ],
        },
        "asset_class": "commodity",
        "sector_theme": "industrial_commodities_curve_divergence",
        "direction": "short",
        "structure_pattern": "daily_zd_breakdown_despite_backwardation",
        "trigger_pattern": "近月维持升水与低显性库存，但未来Q+1至Q+4新产能投产爬坡叠加下游需求转弱且日线确认卖点",
        "failure_mode": "误把短期低库存与近月Backwardation当成做空硬否决条件，错失顺势空头或逆势逢低接飞刀",
        "lesson_summary": (
            "商品价格定价未来供需预期，短期低库存与近月升水仅反映当下强现实。"
            "当市场开始交易未来过剩预期并出现日线破ZD卖点时，价格完全可以顶着大B结构持续下跌；"
            "期限结构与年化展期收益应用于权衡近远月合约表达与挤仓成本，而非一票否决空头方向。"
        ),
        "leading_indicators": [
            "未来Q+1至Q+4新增产能投产与爬坡表",
            "显性库存去库斜率边际钝化与隐性库存累库信号",
            "近远月月差与年化展期收益率(Roll Yield)",
            "高成本产能现金成本支撑位",
        ],
        "evidence_refs": ["seed:strong_reality_weak_expectation_principle"],
        "r_multiple": 2.4,
        "active": True,
        "times_recalled": 0,
    },
    {
        "episode_id": "ep-seed-l3-cyclical-low-pe-trap",
        "layer": "L3",
        "case_type": "trap_avoided",
        "title": "强周期股景气顶峰低PE陷阱：暴利期4~8倍静态PE往往对应远期过剩与日线三卖",
        "regime_signature": {
            "tags": ["cyclical_pe_paradox", "capex_peak", "supply_wave_ahead"],
        },
        "asset_class": "us_equity",
        "sector_theme": "cyclical_resources_shipping_chemicals",
        "direction": "short",
        "structure_pattern": "peak_margin_low_pe_daily_sell_point",
        "trigger_pattern": "当期利润创历史新高使静态PE跌至4~8倍，同时全行业CapEx/新产能投产表显示未来1~2年供给放量",
        "failure_mode": "用静态低PE与高股息率作为安全边际，在强周期股日线跌破ZD后逆势抄底接飞刀",
        "lesson_summary": (
            "强周期股遵循买在高PE微利拐点、卖在低PE暴利顶点的定价规律。"
            "景气顶峰的超低静态PE反映的是不可持续的峰值利润率，市场已提前1~3年定价新增产能过剩；"
            "一旦日线顶背驰一卖或跌破ZD形成三卖，静态低PE绝非护城河，严禁接飞刀。"
        ),
        "leading_indicators": [
            "行业在建产能与未来1~3年投产爬坡清单",
            "核心产品现货毛利/加工费分位",
            "渠道与终端补库周期位置(防重复下单)",
            "头部企业CapEx同比增速拐点",
        ],
        "evidence_refs": ["seed:cyclical_pe_paradox"],
        "r_multiple": 2.1,
        "active": True,
        "times_recalled": 0,
    },
    {
        "episode_id": "ep-seed-l3-growth-capex-double-kill",
        "layer": "L3",
        "case_type": "painful_postmortem",
        "title": "成长股戴维斯双杀：远期CapEx/订单证伪叠高实际利率引发EPS与PE同步下杀",
        "regime_signature": {
            "tags": ["davis_double_kill", "capex_deceleration", "h2_weighting_miss"],
        },
        "asset_class": "us_equity",
        "sector_theme": "growth_tech_capex_supply_chain",
        "direction": "short",
        "structure_pattern": "daily_zd_breakdown_with_eps_revision_down",
        "trigger_pattern": "剥离软订单/NRE后真实可放量增速下修，H2放量指引承压或大客户自研替代抬头，日线跌破ZD形成三卖",
        "failure_mode": "仅看当期尚可的GAAP财报与历史高增速，忽视未来1~3年增长叙事证伪与估值中枢回归风险",
        "lesson_summary": (
            "成长股定价公式为P = EPS x PE。一旦远期增长曲线拐头、大客户自研绕过或下半年放量桥无法兑现，"
            "即便当期财报未崩，也会触发杀估值叠加杀业绩的戴维斯双杀；"
            "必须用订单七阶段与压力测试熊情景(EPS持平+PE回5年中枢)前置检验，日线走坏后绝不抄底。"
        ),
        "leading_indicators": [
            "订单七阶段转化率与不可撤销订单占比",
            "上下半年收入指引桥(H2 Weighting)兑现度",
            "核心大客户CapEx指引与自研替代进展",
            "卖方EPS一致预期修正斜率(eps_trend)与空头比例",
        ],
        "evidence_refs": ["seed:growth_davis_double_kill"],
        "r_multiple": -1.5,
        "active": True,
        "times_recalled": 0,
    },
    {
        "episode_id": "ep-seed-l3-resource-nationalism-rush",
        "layer": "L3",
        "case_type": "leading_indicator",
        "title": "资源国出口禁令/配额政策两阶段错配：生效前抢出口短松 vs 生效后永久减量长紧",
        "regime_signature": {
            "tags": ["resource_nationalism", "export_ban", "front_loaded_supply"],
        },
        "asset_class": "commodity",
        "sector_theme": "resource_nationalism_supply_shock",
        "direction": "both",
        "structure_pattern": "policy_announcement_whipsaw_then_trend",
        "trigger_pattern": "主产国宣布出口禁令、配额收紧或矿业税费调整，生效窗口前港口出货量激增",
        "failure_mode": "在政策生效前的抢出口冲库期误判政策失效而过早止损，或在未核实落地概率时追高透支涨幅",
        "lesson_summary": (
            "资源国政策叙事必须严格拆分为两阶段：生效前矿企抢出口会造成短期显性库存回升与现货偏松，"
            "生效后才兑现永久性供给减量。须按落地概率将减量加权写入Q+1~Q+4供需平衡表，"
            "紧盯主产国港口发运与海关月度出口数据，等待30m缠论结构确认再介入。"
        ),
        "leading_indicators": [
            "主产国政策立法/行政落地时间表与豁免条款",
            "生效前港口发运量与海关抢出口同比增速",
            "消费国保税区/港口显性库存突增幅度",
            "替代产区复产弹性与现金成本曲线",
        ],
        "evidence_refs": ["seed:resource_nationalism_two_stage"],
        "r_multiple": 3.2,
        "active": True,
        "times_recalled": 0,
    },
    {
        "episode_id": "ep-seed-l4-30m-noise-vs-daily-handover",
        "layer": "L4",
        "case_type": "big_move_win",
        "title": "L4 30m战术止损向日线结构防线交接：达2R浮盈后切日线防线避免被30m噪音洗飞主升浪",
        "regime_signature": {
            "tags": ["main_wave_handover", "30m_noise_shakeout", "asymmetric_payoff"],
        },
        "asset_class": "multi_asset",
        "sector_theme": "execution_stop_regime_handover",
        "direction": "both",
        "structure_pattern": "30m_pilot_entry_to_daily_main_wave_ride",
        "trigger_pattern": "30m缠论买点精准试仓并保本推仓后，账面浮盈突破2.0R且日线离开段未背驰",
        "failure_mode": "在已经脱离成本区进入日线主升浪后仍死守过紧的30m战术止损，被正常日内洗盘震出后错过5R+大波段",
        "lesson_summary": (
            "30m缠论的核心使命是压缩试仓阶段的日线噪点浮亏损耗；"
            "一旦头寸完成保本锁仓并推进至2.0R以上主升阶段、且日线结构未见背驰或逻辑松动，"
            "应将活跃防线从30m战术止损交接至日线结构防线(ZD/ZG或日线笔底)，让右偏大波段充分奔跑。"
        ),
        "leading_indicators": [
            "头寸Campaign R倍数是否达到主升交接阈值",
            "日线离开段MACD力度与是否出现顶/底背驰",
            "30m波动率(ATR30m)相对日线中枢宽度占比",
            "核心基本面/交易结构撤离红线是否完好",
        ],
        "evidence_refs": ["seed:l4_30m_to_daily_handover"],
        "r_multiple": 4.5,
        "active": True,
        "times_recalled": 0,
    },
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")  # noqa: UP017


def _validate_enum(value: str, valid: tuple[str, ...], field_name: str) -> str:
    cleaned = str(value or "").strip()
    if cleaned not in valid:
        raise ValueError(f"Invalid {field_name}={value!r}; must be one of {list(valid)}")
    return cleaned


def _strip_tickers_text(text: str) -> str:
    """Replace concrete tickers and local universe names with unanchored placeholders."""
    if not text:
        return ""
    out = str(text)
    out = _RE_DXY_INDEX.sub("[ASSET]", out)
    out = _RE_YFINANCE_DERIV.sub("[ASSET]", out)
    out = _RE_CRYPTO_PAIR.sub("[ASSET]", out)
    out = _RE_A_SHARE_CODE.sub("[ASSET]", out)
    out = _RE_CN_FUTURE.sub("[ASSET]", out)
    out = _RE_DOLLAR_TICKER.sub("[ASSET]", out)
    out = _RE_UNIVERSE_NAMES.sub("[SECTOR_POOL]", out)
    out = _RE_POOL_PREFIX.sub("[SECTOR_POOL]", out)
    out = _RE_POOL_SUFFIX.sub("[SECTOR_POOL]", out)

    def _replace_known_ticker(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok.upper() in _MACRO_SAFE_ACRONYMS:
            return tok
        return "[ASSET]"

    out = _RE_KNOWN_TICKERS.sub(_replace_known_ticker, out)

    def _replace_upper(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok in _MACRO_SAFE_ACRONYMS:
            return tok
        return "[ASSET]"

    out = _RE_UPPER_TOKEN.sub(_replace_upper, out)
    return out


def sanitize_for_l1_injection(episode: dict[str, Any]) -> dict[str, Any]:
    """Sanitize an episode for Layer-1 prompt injection with strict whitelist anti-anchoring.

    Filters ``regime_signature`` strictly to ``ALLOWED_L1_REGIME_KEYS`` (dropping arbitrary
    keys and nested dicts), scrubs concrete tickers/codes and local universe pools
    case-insensitively across all text fields, and omits ``evidence_refs`` and ``sector_theme``.
    """
    raw_indicators = episode.get("leading_indicators")
    clean_indicators: list[str] = []
    if isinstance(raw_indicators, (list, tuple)):
        for item in raw_indicators:
            if isinstance(item, (str, int, float, bool)):
                s = _strip_tickers_text(str(item)).strip()
                if s:
                    clean_indicators.append(s)

    raw_sig = episode.get("regime_signature")
    clean_sig: dict[str, Any] = {}
    if isinstance(raw_sig, dict):
        for raw_k, v in raw_sig.items():
            k = str(raw_k).strip()
            if k not in ALLOWED_L1_REGIME_KEYS:
                continue
            if isinstance(v, str):
                clean_sig[k] = _strip_tickers_text(v)
            elif isinstance(v, (bool, int, float)):
                clean_sig[k] = v
            elif isinstance(v, (list, tuple)):
                flat_items: list[Any] = []
                for x in v:
                    if isinstance(x, str):
                        scrubbed = _strip_tickers_text(x).strip()
                        if scrubbed:
                            flat_items.append(scrubbed)
                    elif isinstance(x, (bool, int, float)):
                        flat_items.append(x)
                clean_sig[k] = flat_items
            # Drop nested dicts or non-scalar objects

    return {
        "episode_id": str(episode.get("episode_id") or ""),
        "case_type": str(episode.get("case_type") or ""),
        "title": _strip_tickers_text(str(episode.get("title") or "")),
        "regime_signature": clean_sig,
        "failure_mode": _strip_tickers_text(str(episode.get("failure_mode") or "")),
        "trigger_pattern": _strip_tickers_text(str(episode.get("trigger_pattern") or "")),
        "lesson_summary": _strip_tickers_text(str(episode.get("lesson_summary") or "")),
        "leading_indicators": clean_indicators,
        "usage_note": (
            "历史情景教训仅用于宏观政体与风险边界自检，严禁锚定具体代码或默认复用历史标的。"
        ),
    }


def seed_default_episodes(db_path: str | None = None) -> dict[str, Any]:
    """Idempotently insert missing institutional baseline episodes without overwriting edits."""
    store: EvolutionStore = get_evolution_store(db_path)
    now = _utc_now_iso()
    seeded_ids: list[str] = []
    skipped_count = 0

    for seed in SEED_EPISODES:
        ep_id = seed["episode_id"]
        if store.get_episode(ep_id) is not None:
            skipped_count += 1
            continue
        record = deepcopy(seed)
        record.setdefault("created_at_utc", now)
        record.setdefault("updated_at_utc", now)
        store.upsert_episode(record)
        seeded_ids.append(ep_id)

    return {
        "seeded_count": len(seeded_ids),
        "skipped_count": skipped_count,
        "total_seed_episodes": len(SEED_EPISODES),
        "seeded_ids": seeded_ids,
    }


def add_episode(
    *,
    layer: str,
    case_type: str,
    title: str,
    lesson_summary: str,
    asset_class: str = "multi_asset",
    sector_theme: str = "",
    direction: str = "neutral",
    regime_signature: dict[str, Any] | None = None,
    structure_pattern: str = "",
    trigger_pattern: str = "",
    failure_mode: str = "",
    leading_indicators: list[str] | tuple[str, ...] | None = None,
    evidence_refs: list[str] | tuple[str, ...] | None = None,
    r_multiple: float | None = None,
    active: bool = True,
    episode_id: str | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Validate and persist a structured episodic memory record."""
    norm_layer = _validate_enum(layer.upper(), VALID_LAYERS, "layer")
    norm_case_type = _validate_enum(case_type.lower(), VALID_CASE_TYPES, "case_type")
    norm_asset_class = _validate_enum(asset_class.lower(), VALID_ASSET_CLASSES, "asset_class")
    norm_direction = _validate_enum(direction.lower(), VALID_DIRECTIONS, "direction")

    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("title must be a non-empty string")
    clean_lesson = str(lesson_summary or "").strip()
    if not clean_lesson:
        raise ValueError("lesson_summary must be a non-empty string")

    ep_id = (str(episode_id).strip() if episode_id else "") or (
        f"ep-{norm_layer.lower()}-{uuid.uuid4().hex[:10]}"
    )
    now = _utc_now_iso()
    record: dict[str, Any] = {
        "episode_id": ep_id,
        "layer": norm_layer,
        "case_type": norm_case_type,
        "title": clean_title,
        "regime_signature": dict(regime_signature) if isinstance(regime_signature, dict) else {},
        "asset_class": norm_asset_class,
        "sector_theme": str(sector_theme or "").strip(),
        "direction": norm_direction,
        "structure_pattern": str(structure_pattern or "").strip(),
        "trigger_pattern": str(trigger_pattern or "").strip(),
        "failure_mode": str(failure_mode or "").strip(),
        "lesson_summary": clean_lesson,
        "leading_indicators": [
            str(x).strip() for x in (leading_indicators or []) if str(x).strip()
        ],
        "evidence_refs": [str(x).strip() for x in (evidence_refs or []) if str(x).strip()],
        "r_multiple": float(r_multiple) if r_multiple is not None else None,
        "active": bool(active),
        "times_recalled": 0,
        "created_at_utc": now,
        "updated_at_utc": now,
    }

    store = get_evolution_store(db_path)
    return store.upsert_episode(record)


def update_episode(
    episode_id: str,
    patch: dict[str, Any],
    db_path: str | None = None,
) -> dict[str, Any]:
    """Validate enum fields in ``patch`` and update an existing episodic memory record."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("patch must be a non-empty dict")

    clean_patch = dict(patch)
    if "layer" in clean_patch and clean_patch["layer"] is not None:
        clean_patch["layer"] = _validate_enum(
            str(clean_patch["layer"]).upper(), VALID_LAYERS, "layer"
        )
    if "case_type" in clean_patch and clean_patch["case_type"] is not None:
        clean_patch["case_type"] = _validate_enum(
            str(clean_patch["case_type"]).lower(), VALID_CASE_TYPES, "case_type"
        )
    if "asset_class" in clean_patch and clean_patch["asset_class"] is not None:
        clean_patch["asset_class"] = _validate_enum(
            str(clean_patch["asset_class"]).lower(), VALID_ASSET_CLASSES, "asset_class"
        )
    if "direction" in clean_patch and clean_patch["direction"] is not None:
        clean_patch["direction"] = _validate_enum(
            str(clean_patch["direction"]).lower(), VALID_DIRECTIONS, "direction"
        )
    if "title" in clean_patch and not str(clean_patch["title"] or "").strip():
        raise ValueError("title cannot be empty")
    if "lesson_summary" in clean_patch and not str(clean_patch["lesson_summary"] or "").strip():
        raise ValueError("lesson_summary cannot be empty")

    clean_patch["updated_at_utc"] = _utc_now_iso()
    store = get_evolution_store(db_path)
    return store.update_episode(str(episode_id).strip(), clean_patch)


def list_episodes(
    *,
    layer: str | None = None,
    case_type: str | None = None,
    asset_class: str | None = None,
    active_only: bool = True,
    limit: int = 200,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    """List episodic memory records with optional layer, case_type, and asset_class filters."""
    norm_layer = _validate_enum(layer.upper(), VALID_LAYERS, "layer") if layer else None
    norm_case = _validate_enum(case_type.lower(), VALID_CASE_TYPES, "case_type") if case_type else None
    norm_asset = (
        _validate_enum(asset_class.lower(), VALID_ASSET_CLASSES, "asset_class")
        if asset_class
        else None
    )
    store = get_evolution_store(db_path)
    return store.list_episodes(
        layer=norm_layer,
        case_type=norm_case,
        asset_class=norm_asset,
        active_only=active_only,
        limit=limit,
    )


def _extract_l1_regime_tokens(constitutional_diagnostics: dict[str, Any] | None) -> tuple[set[str], bool, bool]:
    """Extract normalized regime tokens plus (is_stress, is_offensive) flags from diagnostics."""
    diag = constitutional_diagnostics if isinstance(constitutional_diagnostics, dict) else {}
    tokens: set[str] = set()

    art1 = diag.get("article1_denominator_truth")
    denom_state = ""
    if isinstance(art1, dict):
        denom_state = str(art1.get("state") or "").strip().lower()
    if denom_state:
        tokens.add(denom_state)

    art2_cc = diag.get("article2_credit_and_crowding")
    credit_level = ""
    if isinstance(art2_cc, dict) and art2_cc.get("credit_stress_level"):
        credit_level = str(art2_cc.get("credit_stress_level") or "").strip().lower()
    elif diag.get("credit_stress_level"):
        credit_level = str(diag.get("credit_stress_level") or "").strip().lower()
    if credit_level:
        tokens.add(credit_level)

    art3 = diag.get("article3_panic_pendulum_gate")
    systemic_panic = False
    if isinstance(art3, dict) and "systemic_panic_active" in art3:
        systemic_panic = bool(art3.get("systemic_panic_active"))
    elif "systemic_panic_active" in diag:
        systemic_panic = bool(diag.get("systemic_panic_active"))
    if systemic_panic:
        tokens.add("systemic_panic_active")

    radar = diag.get("macro_inflection_radar")
    has_inflection = False
    if isinstance(radar, dict):
        for key in ("active_signals", "inflection_signals"):
            vals = radar.get(key)
            if isinstance(vals, (list, tuple)):
                for item in vals:
                    tok = str(item).strip().lower()
                    if tok:
                        tokens.add(tok)
                        has_inflection = True
        if radar.get("tightening_2y_shock"):
            tokens.add("tightening_2y_shock")
            has_inflection = True
        if radar.get("easing_or_steepening_active"):
            tokens.add("easing_or_steepening_active")
            has_inflection = True

    off = diag.get("offensive_structure_signals")
    has_offensive = False
    if isinstance(off, dict):
        active_off = off.get("active_signals")
        if isinstance(active_off, (list, tuple)):
            for item in active_off:
                tok = str(item).strip().lower()
                if tok:
                    tokens.add(tok)
                    has_offensive = True
        if isinstance(off.get("high_breakout_intact_leaders"), list) and off["high_breakout_intact_leaders"]:
            tokens.add("high_breakout_intact")
            has_offensive = True
        if isinstance(off.get("post_boom_zd_breakdown_alerts"), list) and off["post_boom_zd_breakdown_alerts"]:
            tokens.add("post_boom_zd_breakdown")
            has_offensive = True

    is_stress = (
        systemic_panic
        or credit_level in {"stress_widening", "stress_crisis"}
        or denom_state in {"real_yield_tightening", "unanchored_inflation_nominal_pressure"}
        or "tightening_2y_shock" in tokens
    )
    is_offensive = has_offensive or has_inflection
    return tokens, is_stress, is_offensive


def _episode_regime_tokens(episode: dict[str, Any]) -> set[str]:
    sig = episode.get("regime_signature")
    tokens: set[str] = set()
    if isinstance(sig, dict):
        for val in sig.values():
            if isinstance(val, str):
                tok = val.strip().lower()
                if tok:
                    tokens.add(tok)
            elif isinstance(val, (list, tuple)):
                for item in val:
                    tok = str(item).strip().lower()
                    if tok:
                        tokens.add(tok)
    return tokens


def retrieve_episodes_for_l1(
    constitutional_diagnostics: dict[str, Any],
    *,
    top_k: int = 3,
    db_path: str | None = None,
    record_recall: bool = False,
    use_seed_fallback: bool = True,
) -> list[dict[str, Any]]:
    """Retrieve and sanitize active L1 episodes matched against current macro diagnostics.

    Uses read-only fallback to ``SEED_EPISODES`` when the store has no episodes yet so
    Layer-1 works out-of-the-box without surprising DB writes.
    """
    eff_k = max(0, int(top_k))
    if eff_k == 0:
        return []

    store = get_evolution_store(db_path)
    db_episodes = store.list_episodes(layer="L1", active_only=True, limit=200)
    from_db = bool(db_episodes)

    if db_episodes:
        candidates = db_episodes
    elif use_seed_fallback:
        candidates = [deepcopy(ep) for ep in SEED_EPISODES if ep.get("layer") == "L1" and ep.get("active", True)]
    else:
        candidates = []

    if not candidates:
        return []

    regime_tokens, is_stress, is_offensive = _extract_l1_regime_tokens(constitutional_diagnostics)

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for ep in candidates:
        ep_tokens = _episode_regime_tokens(ep)
        overlap = len(regime_tokens & ep_tokens)
        score = float(overlap) * 3.0

        # Substring fallback for compound signal labels (e.g. "tightening_2y_shock_45bps")
        if overlap == 0 and regime_tokens and ep_tokens:
            partial_hits = sum(
                1
                for rt in regime_tokens
                if any((et in rt or rt in et) for et in ep_tokens if len(et) >= 4)
            )
            score += float(partial_hits) * 1.5

        case_type = str(ep.get("case_type") or "")
        if is_stress and case_type in {"painful_postmortem", "trap_avoided"}:
            score += 2.0
        elif is_offensive and case_type in {"big_move_win", "leading_indicator"}:
            score += 1.5
        elif case_type in {"painful_postmortem", "trap_avoided"}:
            score += 0.5

        scored.append((score, str(ep.get("episode_id") or ""), ep))

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected = [item[2] for item in scored[:eff_k]]

    if record_recall and from_db and selected:
        store.increment_episode_recall([str(ep["episode_id"]) for ep in selected if ep.get("episode_id")])

    return [sanitize_for_l1_injection(ep) for ep in selected]


def _tokenize_keywords(text: str) -> set[str]:
    cleaned = re.sub(r"[^a-zA-Z0-9一-鿿]+", " ", str(text or "").lower())
    return {tok for tok in cleaned.split() if len(tok) >= 2}


def retrieve_episodes_for_l3(
    *,
    asset_class: str,
    sector_theme: str = "",
    direction_bias: str = "neutral",
    top_k: int = 4,
    db_path: str | None = None,
    record_recall: bool = False,
    use_seed_fallback: bool = True,
) -> list[dict[str, Any]]:
    """Retrieve active L3 (and relevant L2/L4) episodes for Layer-3 Deep Research prompts."""
    eff_k = max(0, int(top_k))
    if eff_k == 0:
        return []

    norm_asset = _validate_enum(asset_class.lower(), VALID_ASSET_CLASSES, "asset_class")
    norm_dir = str(direction_bias or "neutral").strip().lower()
    if norm_dir not in VALID_DIRECTIONS:
        norm_dir = "neutral"

    store = get_evolution_store(db_path)
    all_db = store.list_episodes(active_only=True, limit=300)
    db_filtered = [ep for ep in all_db if ep.get("layer") in {"L3", "L2", "L4"}]
    from_db = bool(db_filtered)

    if db_filtered:
        candidates = db_filtered
    elif use_seed_fallback:
        candidates = [
            deepcopy(ep)
            for ep in SEED_EPISODES
            if ep.get("layer") in {"L3", "L2", "L4"} and ep.get("active", True)
        ]
    else:
        candidates = []

    if not candidates:
        return []

    theme_tokens = _tokenize_keywords(sector_theme)
    layer_bonus = {"L3": 4.0, "L2": 1.5, "L4": 1.5}
    case_bonus = {
        "painful_postmortem": 1.0,
        "trap_avoided": 0.9,
        "leading_indicator": 0.8,
        "big_move_win": 0.6,
    }

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for ep in candidates:
        score = layer_bonus.get(str(ep.get("layer") or ""), 0.0)
        ep_asset = str(ep.get("asset_class") or "").lower()
        if ep_asset == norm_asset:
            score += 5.0
        elif ep_asset == "multi_asset":
            score += 2.0

        ep_dir = str(ep.get("direction") or "neutral").lower()
        if ep_dir == norm_dir:
            score += 2.0
        elif ep_dir == "both" or norm_dir == "both":
            score += 1.0

        if theme_tokens:
            haystack = " ".join(
                [
                    str(ep.get("sector_theme") or ""),
                    str(ep.get("title") or ""),
                    str(ep.get("failure_mode") or ""),
                    str(ep.get("lesson_summary") or ""),
                    str(ep.get("trigger_pattern") or ""),
                ]
            )
            ep_kw = _tokenize_keywords(haystack)
            kw_hits = len(theme_tokens & ep_kw)
            # Substring check for Chinese sector themes without whitespace
            if kw_hits == 0:
                low_hay = haystack.lower()
                kw_hits = sum(1 for tok in theme_tokens if tok in low_hay)
            score += min(6.0, float(kw_hits) * 1.5)

        score += case_bonus.get(str(ep.get("case_type") or ""), 0.0)
        scored.append((score, str(ep.get("episode_id") or ""), ep))

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected = [item[2] for item in scored[:eff_k]]

    if record_recall and from_db and selected:
        store.increment_episode_recall([str(ep["episode_id"]) for ep in selected if ep.get("episode_id")])

    return [
        {
            "episode_id": str(ep.get("episode_id") or ""),
            "layer": str(ep.get("layer") or ""),
            "case_type": str(ep.get("case_type") or ""),
            "title": str(ep.get("title") or ""),
            "failure_mode": str(ep.get("failure_mode") or ""),
            "lesson_summary": str(ep.get("lesson_summary") or ""),
            "leading_indicators": list(ep.get("leading_indicators") or []),
            "r_multiple": ep.get("r_multiple"),
        }
        for ep in selected
    ]


def _infer_asset_class_from_position(position: dict[str, Any]) -> str:
    explicit = str(position.get("asset_class") or "").strip().lower()
    if explicit in VALID_ASSET_CLASSES:
        return explicit

    market = str(position.get("market") or "").strip().lower()
    market_map = {
        "us": "us_equity",
        "us_equity": "us_equity",
        "us_stock": "us_equity",
        "a_share": "a_share",
        "cn_equity": "a_share",
        "cn_futures": "commodity",
        "commodity": "commodity",
        "futures": "commodity",
        "overseas_futures": "commodity",
        "fx": "fx",
        "forex": "fx",
        "crypto": "crypto",
        "macro": "macro",
    }
    if market in market_map:
        return market_map[market]

    sym = str(position.get("symbol") or "").strip().upper()
    if _RE_A_SHARE_CODE.fullmatch(sym):
        return "a_share"
    if sym.endswith("=X") or sym == "DX-Y.NYB":
        return "fx"
    if sym.endswith("=F") or _RE_CN_FUTURE.fullmatch(sym):
        return "commodity"
    if "/USDT" in sym or sym in {"BTC", "ETH", "SOL"}:
        return "crypto"
    if sym:
        return "us_equity"
    return "multi_asset"


def _classify_layer_from_attribution(attribution_tag: str | None) -> str:
    tag = str(attribution_tag or "").strip().lower()
    if tag == "l1_regime_headwind":
        return "L1"
    if tag in {"l3_thesis_falsified", "thesis_target_reached"}:
        return "L3"
    if tag == "leader_rotation_upgrade":
        return "L2"
    return "L4"


def _classify_case_type_from_trade(
    attribution_tag: str | None,
    r_value: float | None,
) -> str:
    tag = str(attribution_tag or "").strip().lower()
    if tag in {"full_main_wave_ride", "clean_pyramid_win", "thesis_target_reached"}:
        return "big_move_win"
    if r_value is not None and r_value >= 2.0:
        return "big_move_win"
    if tag in {
        "l1_regime_headwind",
        "l3_thesis_falsified",
        "l4_chased_extended",
        "shaken_out_30m_noise",
        "premature_profit_taking",
        "discipline_rule_breach",
    }:
        return "painful_postmortem"
    if r_value is not None and r_value <= -0.5:
        return "painful_postmortem"
    if tag in {"disciplined_trailing_exit", "leader_rotation_upgrade"} or (
        r_value is not None and r_value >= 0.0
    ):
        return "trap_avoided"
    return "leading_indicator"


def distill_episode_from_trade(
    position: dict[str, Any],
    *,
    lesson_override: str | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Convert a closed portfolio position into a persisted episodic memory record."""
    if not isinstance(position, dict):
        raise TypeError("position must be a dict")

    pos_id = str(position.get("position_id") or position.get("id") or "").strip()
    symbol = str(position.get("symbol") or "UNKNOWN").strip()
    sector_theme = str(position.get("sector_theme") or "").strip()
    direction = str(position.get("direction") or "neutral").strip().lower()
    if direction not in VALID_DIRECTIONS:
        direction = "neutral"

    attr_tag = str(position.get("attribution_tag") or "").strip() or None
    raw_camp_r = position.get("campaign_r_multiple")
    raw_r = position.get("r_multiple")
    r_val: float | None = None
    if raw_camp_r is not None:
        r_val = float(raw_camp_r)
    elif raw_r is not None:
        r_val = float(raw_r)

    layer = _classify_layer_from_attribution(attr_tag)
    case_type = _classify_case_type_from_trade(attr_tag, r_val)
    asset_class = _infer_asset_class_from_position(position)

    exit_reason = str(position.get("exit_reason") or "").strip()
    lesson_note = str(lesson_override or position.get("lesson_note") or "").strip()
    if not lesson_note:
        r_str = f"{r_val:+.2f}R" if r_val is not None else "N/A"
        lesson_note = (
            f"Trade {symbol} ({direction}, sector={sector_theme or 'unclassified'}) closed at {r_str} "
            f"with attribution={attr_tag or 'untagged'}"
            + (f"; exit_reason={exit_reason}" if exit_reason else ".")
        )

    title_tag = attr_tag or case_type
    r_suffix = f" ({r_val:+.2f}R)" if r_val is not None else ""
    title = f"[{layer}] {sector_theme or asset_class} · {title_tag}{r_suffix}"
    if layer == "L1":
        # Keep L1 titles unanchored from specific symbols at creation time as well.
        title = _strip_tickers_text(title)
        lesson_note = _strip_tickers_text(lesson_note)

    ep_id = f"ep-trade-{pos_id}" if pos_id else f"ep-trade-{uuid.uuid4().hex[:10]}"
    evidence_refs = [f"position:{pos_id}"] if pos_id else [f"symbol:{symbol}"]
    red_lines = position.get("exit_red_lines")
    indicators = [str(x).strip() for x in red_lines if str(x).strip()] if isinstance(red_lines, list) else []

    return add_episode(
        episode_id=ep_id,
        layer=layer,
        case_type=case_type,
        title=title,
        lesson_summary=lesson_note,
        asset_class=asset_class,
        sector_theme=sector_theme,
        direction=direction,
        regime_signature={
            "attribution_tag": attr_tag or "",
            "lifecycle_stage": str(position.get("lifecycle_stage") or ""),
            "active_stop_regime": str(position.get("active_stop_regime") or ""),
        },
        structure_pattern=str(position.get("active_stop_regime") or ""),
        trigger_pattern=exit_reason,
        failure_mode=attr_tag or "",
        leading_indicators=indicators,
        evidence_refs=evidence_refs,
        r_multiple=r_val,
        active=True,
        db_path=db_path,
    )


_ASSET_CLASS_ALIAS_MAP: dict[str, str] = {
    "us_stock": "us_equity",
    "us_stock_or_etf": "us_equity",
    "us_stocks": "us_equity",
    "us_etf": "us_equity",
    "cn_equity": "a_share",
    "a_shares": "a_share",
    "cn_stock": "a_share",
    "cn_futures": "commodity",
    "overseas_futures": "commodity",
    "commodities": "commodity",
    "futures": "commodity",
    "forex": "fx",
    "cryptocurrency": "crypto",
}


def _normalize_asset_class_safe(raw: str | None) -> str:
    val = str(raw or "").strip().lower()
    if val in VALID_ASSET_CLASSES:
        return val
    return _ASSET_CLASS_ALIAS_MAP.get(val, "multi_asset")


def retrieve_episodes_for_l4(
    *,
    asset_class: str = "multi_asset",
    sector_theme: str = "",
    direction: str = "neutral",
    structure_pattern: str = "",
    symbol: str = "",
    top_k: int = 5,
    db_path: str | None = None,
    record_recall: bool = False,
    use_seed_fallback: bool = True,
) -> list[dict[str, Any]]:
    """Retrieve active L4/L3/L2/L1 episodes relevant to a pre-decision / L4 execution check."""
    eff_k = max(0, int(top_k))
    if eff_k == 0:
        return []

    norm_asset = _normalize_asset_class_safe(asset_class)
    norm_dir = str(direction or "neutral").strip().lower()
    if norm_dir not in VALID_DIRECTIONS:
        norm_dir = "neutral"

    store = get_evolution_store(db_path)
    all_db = store.list_episodes(active_only=True, limit=400)
    from_db = bool(all_db)
    if all_db:
        candidates = all_db
    elif use_seed_fallback:
        candidates = [deepcopy(ep) for ep in SEED_EPISODES if ep.get("active", True)]
    else:
        candidates = []

    if not candidates:
        return []

    query_tokens = _tokenize_keywords(f"{sector_theme} {structure_pattern} {symbol}")
    sym_upper = str(symbol or "").strip().upper()
    layer_bonus = {"L4": 4.0, "L3": 3.0, "L2": 2.5, "L1": 1.0}
    case_bonus = {
        "painful_postmortem": 1.4,
        "trap_avoided": 1.2,
        "leading_indicator": 0.9,
        "big_move_win": 0.8,
    }

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for ep in candidates:
        score = layer_bonus.get(str(ep.get("layer") or ""), 0.0)
        ep_asset = str(ep.get("asset_class") or "").lower()
        if ep_asset == norm_asset:
            score += 5.0
        elif ep_asset == "multi_asset":
            score += 2.0

        ep_dir = str(ep.get("direction") or "neutral").lower()
        if ep_dir == norm_dir:
            score += 2.0
        elif ep_dir == "both" or norm_dir == "both":
            score += 1.0

        refs = ep.get("evidence_refs") or []
        if sym_upper and any(sym_upper in str(r).upper() for r in refs):
            score += 4.5

        if query_tokens:
            haystack = " ".join(
                [
                    str(ep.get("sector_theme") or ""),
                    str(ep.get("title") or ""),
                    str(ep.get("structure_pattern") or ""),
                    str(ep.get("trigger_pattern") or ""),
                    str(ep.get("failure_mode") or ""),
                    str(ep.get("lesson_summary") or ""),
                ]
            )
            ep_kw = _tokenize_keywords(haystack)
            kw_hits = len(query_tokens & ep_kw)
            if kw_hits == 0:
                low_hay = haystack.lower()
                kw_hits = sum(1 for tok in query_tokens if tok in low_hay)
            score += min(6.0, float(kw_hits) * 1.5)

        score += case_bonus.get(str(ep.get("case_type") or ""), 0.0)
        scored.append((score, str(ep.get("episode_id") or ""), ep))

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected = [item[2] for item in scored[:eff_k]]

    if record_recall and from_db and selected:
        store.increment_episode_recall([str(ep["episode_id"]) for ep in selected if ep.get("episode_id")])

    return [
        {
            "episode_id": str(ep.get("episode_id") or ""),
            "layer": str(ep.get("layer") or ""),
            "case_type": str(ep.get("case_type") or ""),
            "title": str(ep.get("title") or ""),
            "sector_theme": str(ep.get("sector_theme") or ""),
            "direction": str(ep.get("direction") or "neutral"),
            "failure_mode": str(ep.get("failure_mode") or ""),
            "lesson_summary": str(ep.get("lesson_summary") or ""),
            "leading_indicators": list(ep.get("leading_indicators") or []),
            "r_multiple": ep.get("r_multiple"),
            "times_recalled": int(ep.get("times_recalled") or 0),
        }
        for ep in selected
    ]


def distill_episode_from_decision(
    decision: dict[str, Any],
    *,
    lesson_override: str | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Convert a reviewed TRADE / NO_TRADE / WATCH decision into an episodic memory record."""
    if not isinstance(decision, dict):
        raise TypeError("decision must be a dict")

    did = str(decision.get("decision_id") or "").strip()
    symbol = str(decision.get("symbol") or "UNKNOWN").strip().upper()
    sector_theme = str(decision.get("sector_theme") or "").strip()
    decision_type = str(decision.get("decision_type") or "WATCH").strip().upper()
    direction = str(decision.get("direction") or "neutral").strip().lower()
    if direction not in VALID_DIRECTIONS:
        direction = "neutral"

    thesis_v = str(decision.get("thesis_verdict") or "unclear").strip().lower()
    timing_v = str(decision.get("timing_execution_verdict") or "right").strip().lower()
    cf_v = str(decision.get("counterfactual_verdict") or "pending").strip().lower()
    reason_tag = str(decision.get("reason_tag") or "").strip()
    reason_summary = str(decision.get("reason_summary") or "").strip()
    review_note = str(lesson_override or decision.get("review_note") or "").strip()

    # Determine layer from where the edge or error lived
    if thesis_v == "wrong":
        layer = "L3"
    elif timing_v in {"too_early", "too_late", "shaken_out", "over_conservative"}:
        layer = "L4" if decision_type == "TRADE" else "L2"
    elif decision_type == "NO_TRADE" and cf_v == "correct_restraint":
        layer = "L3" if "l3" in reason_tag or "thesis" in reason_tag else "L2"
    else:
        layer = "L4" if decision_type == "TRADE" else "L3"

    # Determine case_type from counterfactual & 2D verdicts
    if cf_v == "correct_restraint" or timing_v == "disciplined_pass":
        case_type = "trap_avoided"
    elif cf_v in {"missed_big_move", "trade_loss", "triggered_not_taken"} or thesis_v == "wrong" or timing_v in {
        "too_early",
        "too_late",
        "shaken_out",
        "over_conservative",
    }:
        case_type = "painful_postmortem"
    elif cf_v == "trade_win" or (thesis_v == "right" and timing_v == "right"):
        case_type = "big_move_win"
    else:
        case_type = "leading_indicator"

    # Extract latest checkpoint R multiple if available
    r_val: float | None = None
    ckpts = decision.get("checkpoints")
    if isinstance(ckpts, list) and ckpts:
        for ck in reversed(ckpts):
            if isinstance(ck, dict):
                if ck.get("mfe_r") is not None and cf_v in {"trade_win", "missed_big_move"}:
                    r_val = float(ck["mfe_r"])
                    break
                if ck.get("mae_r") is not None and cf_v in {"trade_loss", "correct_restraint"}:
                    r_val = float(ck["mae_r"])
                    break

    frozen_raw = decision.get("frozen_snapshot")
    frozen: dict[str, Any] = frozen_raw if isinstance(frozen_raw, dict) else {}
    chanlun_raw = frozen.get("chanlun")
    chanlun_ctx: dict[str, Any] = chanlun_raw if isinstance(chanlun_raw, dict) else {}
    structure_pattern = str(
        chanlun_ctx.get("daily_signal")
        or chanlun_ctx.get("daily_structure")
        or frozen.get("structure_pattern")
        or reason_tag
        or decision_type
    ).strip()
    trigger_pattern = str(
        chanlun_ctx.get("trigger_30m")
        or ", ".join(str(x) for x in (frozen.get("trigger_conditions") or [])[:2])
        or reason_tag
    ).strip()
    invalidation_list = [
        str(x).strip()
        for x in (frozen.get("invalidation_conditions") or [])
        if str(x).strip()
    ]

    if not review_note:
        review_note = (
            f"[{decision_type}] {symbol} ({direction}) 复盘: 逻辑={thesis_v}, 节奏/执行={timing_v}, "
            f"反事实={cf_v}。"
            + (f" 原判断理由: {reason_summary}" if reason_summary else "")
        )

    asset_class = _normalize_asset_class_safe(decision.get("asset_class"))
    label_map = {
        "correct_restraint": "正确克制避坑",
        "missed_big_move": "过度保守错失",
        "trade_win": "顺势兑现",
        "trade_loss": "止损复盘",
        "triggered_not_taken": "触发未执行",
    }
    cf_cn = label_map.get(cf_v, cf_v)
    title = f"[{layer}/{decision_type}] {symbol} ({sector_theme or asset_class}) · {cf_cn} (逻辑:{thesis_v}/节奏:{timing_v})"
    if did:
        ep_id = f"ep-{did}" if did.startswith("dec-") else f"ep-dec-{did}"
    else:
        ep_id = f"ep-dec-{uuid.uuid4().hex[:10]}"
    evidence_refs = [f"decision:{did}"] if did else []
    evidence_refs.append(f"symbol:{symbol}")
    if decision.get("linked_position_id"):
        evidence_refs.append(f"position:{decision['linked_position_id']}")

    return add_episode(
        episode_id=ep_id,
        layer=layer,
        case_type=case_type,
        title=title,
        lesson_summary=review_note,
        asset_class=asset_class,
        sector_theme=sector_theme,
        direction=direction,
        regime_signature={
            "decision_type": decision_type,
            "reason_tag": reason_tag,
            "thesis_verdict": thesis_v,
            "timing_execution_verdict": timing_v,
            "counterfactual_verdict": cf_v,
            "sample_regime": str(decision.get("sample_regime") or "oos_forward"),
        },
        structure_pattern=structure_pattern,
        trigger_pattern=trigger_pattern,
        failure_mode=f"{reason_tag}|thesis:{thesis_v}|timing:{timing_v}",
        leading_indicators=invalidation_list,
        evidence_refs=evidence_refs,
        r_multiple=r_val,
        active=True,
        db_path=db_path,
    )


__all__ = [
    "ALLOWED_L1_REGIME_KEYS",
    "L0_CONSTITUTIONAL_INVARIANTS",
    "SEED_EPISODES",
    "VALID_ASSET_CLASSES",
    "VALID_CASE_TYPES",
    "VALID_DIRECTIONS",
    "VALID_LAYERS",
    "add_episode",
    "distill_episode_from_decision",
    "distill_episode_from_trade",
    "list_episodes",
    "retrieve_episodes_for_l1",
    "retrieve_episodes_for_l3",
    "retrieve_episodes_for_l4",
    "sanitize_for_l1_injection",
    "seed_default_episodes",
    "update_episode",
]
