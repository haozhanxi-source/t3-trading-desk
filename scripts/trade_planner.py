#!/usr/bin/env python3
"""Layer-4 trade expression, carry analysis, four-quadrant gate, and position sizing engine.

Pure, deterministic execution planning built on top of Layer 2 (Daily Chanlun direction +
30min Chanlun entry/stop) and Layer 3 (fundamental / supply-demand / rate-diff research).

Key survival rules codified here:
  1. Backwardation (大B结构 / 短期低库存) is NEVER a veto on shorting commodities.
     When fundamentals point to future oversupply ("强现实 vs 弱预期"劈叉), shorts remain
     actionable while term-structure carry quantifies roll drag and guides front vs far-month
     contract selection.
  2. Equities are structurally long-biased (outright shorts blocked unless explicitly marked
     hedge_only or pair_trade); commodities, FX, and crypto are fully symmetric long/short.
  3. 30min Chanlun tactical stops size the trade with strict floor-rounded lot discipline
     (oversized single contracts/lots are NEVER rounded up to breach risk budgets), and
     tranches 2+ enforce "仅允许浮盈确认后顺势加仓，严禁浮亏摊平".
"""
from __future__ import annotations

import argparse
import inspect
import json
import math
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal
from fractions import Fraction
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))
from market_snapshot import normalize_symbol

UTC = timezone.utc  # noqa: UP017


def _load_applied_l4_override(param_key: str, default: float) -> float:
    """Return an applied & approved L4 parameter override if present, else default."""
    try:
        import evolution_proposals as _evo_prop

        applied_fn = getattr(_evo_prop, "get_applied_overrides_only", None)
        if not callable(applied_fn):
            return float(default)
        applied = applied_fn()
        if isinstance(applied, dict) and param_key in applied:
            entry = applied[param_key]
            raw_val = entry.get("value") if isinstance(entry, dict) else entry
            if raw_val is not None and not isinstance(raw_val, bool):
                val = float(raw_val)
                if math.isfinite(val):
                    return val
    except Exception:  # noqa: BLE001
        return float(default)
    return float(default)


# ---------------------------------------------------------------------------
# 1. Exact Quote-Unit Contract Specifications
# ---------------------------------------------------------------------------

CN_FUTURE_SPECS: dict[str, dict[str, Any]] = {
    # Non-ferrous & Precious Metals (SHFE)
    "CU": {
        "root": "CU",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (SHFE 沪铜)",
    },
    "AL": {
        "root": "AL",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (SHFE 沪铝)",
    },
    "ZN": {
        "root": "ZN",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (SHFE 沪锌)",
    },
    "NI": {
        "root": "NI",
        "asset_class": "cn_future",
        "multiplier": 1.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.14,
        "fractional": False,
        "unit_note": "CNY/mt * 1 mt/hand (SHFE 沪镍)",
    },
    "SN": {
        "root": "SN",
        "asset_class": "cn_future",
        "multiplier": 1.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.14,
        "fractional": False,
        "unit_note": "CNY/mt * 1 mt/hand (SHFE 沪锡)",
    },
    "PB": {
        "root": "PB",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (SHFE 沪铅)",
    },
    "AU": {
        "root": "AU",
        "asset_class": "cn_future",
        "multiplier": 1000.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/g * 1,000 g/hand (SHFE 沪金)",
    },
    "AG": {
        "root": "AG",
        "asset_class": "cn_future",
        "multiplier": 15.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.14,
        "fractional": False,
        "unit_note": "CNY/kg * 15 kg/hand (SHFE 沪银)",
    },
    # Ferrous (SHFE / DCE)
    "RB": {
        "root": "RB",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (SHFE 螺纹钢)",
    },
    "HC": {
        "root": "HC",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (SHFE 热轧卷板)",
    },
    "I": {
        "root": "I",
        "asset_class": "cn_future",
        "multiplier": 100.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.15,
        "fractional": False,
        "unit_note": "CNY/mt * 100 mt/hand (DCE 铁矿石)",
    },
    "J": {
        "root": "J",
        "asset_class": "cn_future",
        "multiplier": 100.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.15,
        "fractional": False,
        "unit_note": "CNY/mt * 100 mt/hand (DCE 焦炭)",
    },
    "JM": {
        "root": "JM",
        "asset_class": "cn_future",
        "multiplier": 60.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.15,
        "fractional": False,
        "unit_note": "CNY/mt * 60 mt/hand (DCE 焦煤)",
    },
    "SF": {
        "root": "SF",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (CZCE 硅铁)",
    },
    "SM": {
        "root": "SM",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (CZCE 锰硅)",
    },
    # New Energy Metals (GFEX)
    "LC": {
        "root": "LC",
        "asset_class": "cn_future",
        "multiplier": 1.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.15,
        "fractional": False,
        "unit_note": "CNY/mt * 1 mt/hand (GFEX 碳酸锂)",
    },
    "SI": {
        "root": "SI",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.14,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (GFEX 工业硅)",
    },
    "PS": {
        "root": "PS",
        "asset_class": "cn_future",
        "multiplier": 3.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.14,
        "fractional": False,
        "unit_note": "CNY/mt * 3 mt/hand (GFEX 多晶硅)",
    },
    # Energy & Chemicals (INE / CZCE / DCE / SHFE)
    "SC": {
        "root": "SC",
        "asset_class": "cn_future",
        "multiplier": 1000.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/bbl * 1,000 bbl/hand (INE 上海原油)",
    },
    "TA": {
        "root": "TA",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (CZCE PTA)",
    },
    "MA": {
        "root": "MA",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (CZCE 甲醇)",
    },
    "V": {
        "root": "V",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (DCE PVC)",
    },
    "SA": {
        "root": "SA",
        "asset_class": "cn_future",
        "multiplier": 20.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 20 mt/hand (CZCE 纯碱)",
    },
    "FG": {
        "root": "FG",
        "asset_class": "cn_future",
        "multiplier": 20.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 20 mt/hand (CZCE 玻璃)",
    },
    "RU": {
        "root": "RU",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (SHFE 天然橡胶)",
    },
    "FU": {
        "root": "FU",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (SHFE 燃料油)",
    },
    "PG": {
        "root": "PG",
        "asset_class": "cn_future",
        "multiplier": 20.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 20 mt/hand (DCE 液化石油气)",
    },
    # China Equity Index Futures (CFFEX 中金所股指期货：多空双向对称，支持宽基做空与风格配对)
    "IF": {
        "root": "IF",
        "asset_class": "cn_future",
        "multiplier": 300.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/pt * 300 CNY/pt (CFFEX 沪深300股指期货)",
    },
    "IH": {
        "root": "IH",
        "asset_class": "cn_future",
        "multiplier": 300.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/pt * 300 CNY/pt (CFFEX 上证50股指期货)",
    },
    "IC": {
        "root": "IC",
        "asset_class": "cn_future",
        "multiplier": 200.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/pt * 200 CNY/pt (CFFEX 中证500股指期货)",
    },
    "IM": {
        "root": "IM",
        "asset_class": "cn_future",
        "multiplier": 200.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/pt * 200 CNY/pt (CFFEX 中证1000股指期货)",
    },
    # Livestock & Agriculture (DCE / CZCE)
    "LH": {
        "root": "LH",
        "asset_class": "cn_future",
        "multiplier": 16.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "CNY/mt * 16 mt/hand (DCE 生猪)",
    },
    "M": {
        "root": "M",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (DCE 豆粕)",
    },
    "Y": {
        "root": "Y",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (DCE 豆油)",
    },
    "P": {
        "root": "P",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (DCE 棕榈油)",
    },
    "OI": {
        "root": "OI",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (CZCE 菜油)",
    },
    "SR": {
        "root": "SR",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (CZCE 白糖)",
    },
    "CF": {
        "root": "CF",
        "asset_class": "cn_future",
        "multiplier": 5.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 5 mt/hand (CZCE 棉花)",
    },
    "C": {
        "root": "C",
        "asset_class": "cn_future",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "CNY/mt * 10 mt/hand (DCE 玉米)",
    },
    # Shipping (INE)
    "EC": {
        "root": "EC",
        "asset_class": "cn_future",
        "multiplier": 50.0,
        "lot_size": 1,
        "currency": "CNY",
        "margin_rate": 0.18,
        "fractional": False,
        "unit_note": "Index pts * 50 CNY/pt (INE 集运欧线)",
    },
}

OVERSEAS_FUTURE_SPECS: dict[str, dict[str, Any]] = {
    "CL=F": {
        "root": "CL",
        "asset_class": "commodity",
        "multiplier": 1000.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "USD/bbl * 1,000 bbl = 1,000.0 USD per 1.00 quote point (NYMEX WTI Crude Oil)",
    },
    "BZ=F": {
        "root": "BZ",
        "asset_class": "commodity",
        "multiplier": 1000.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "USD/bbl * 1,000 bbl = 1,000.0 USD per 1.00 quote point (Brent Crude Oil)",
    },
    "NG=F": {
        "root": "NG",
        "asset_class": "commodity",
        "multiplier": 10000.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.15,
        "fractional": False,
        "unit_note": "USD/MMBtu * 10,000 MMBtu = 10,000.0 USD per 1.00 quote point (NYMEX Natural Gas)",
    },
    "HG=F": {
        "root": "HG",
        "asset_class": "commodity",
        "multiplier": 25000.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "USD/lb * 25,000 lb = 25,000.0 USD per 1.00 quote point (COMEX Copper)",
    },
    "GC=F": {
        "root": "GC",
        "asset_class": "commodity",
        "multiplier": 100.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.08,
        "fractional": False,
        "unit_note": "USD/troy oz * 100 oz = 100.0 USD per 1.00 quote point (COMEX Gold)",
    },
    "SI=F": {
        "root": "SI",
        "asset_class": "commodity",
        "multiplier": 5000.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "USD/troy oz * 5,000 oz = 5,000.0 USD per 1.00 quote point (COMEX Silver)",
    },
    "ALI=F": {
        "root": "ALI",
        "asset_class": "commodity",
        "multiplier": 25.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "USD/mt * 25 mt = 25.0 USD per 1.00 quote point (COMEX Aluminum)",
    },
    "ZC=F": {
        "root": "ZC",
        "asset_class": "commodity",
        "multiplier": 50.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.08,
        "fractional": False,
        "unit_note": "Quoted in US cents/bu, 5,000 bu/contract => 50.0 USD per 1.00 quote point (CBOT Corn)",
    },
    "ZS=F": {
        "root": "ZS",
        "asset_class": "commodity",
        "multiplier": 50.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.08,
        "fractional": False,
        "unit_note": "Quoted in US cents/bu, 5,000 bu/contract => 50.0 USD per 1.00 quote point (CBOT Soybeans)",
    },
    "ZW=F": {
        "root": "ZW",
        "asset_class": "commodity",
        "multiplier": 50.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.08,
        "fractional": False,
        "unit_note": "Quoted in US cents/bu, 5,000 bu/contract => 50.0 USD per 1.00 quote point (CBOT SRW Wheat)",
    },
    "SB=F": {
        "root": "SB",
        "asset_class": "commodity",
        "multiplier": 1120.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "Quoted in US cents/lb, 112,000 lb/contract => 1,120.0 USD per 1.00 quote point (ICE Sugar No. 11)",
    },
    "CT=F": {
        "root": "CT",
        "asset_class": "commodity",
        "multiplier": 500.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.10,
        "fractional": False,
        "unit_note": "Quoted in US cents/lb, 50,000 lb/contract => 500.0 USD per 1.00 quote point (ICE Cotton No. 2)",
    },
    "KC=F": {
        "root": "KC",
        "asset_class": "commodity",
        "multiplier": 375.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.12,
        "fractional": False,
        "unit_note": "Quoted in US cents/lb, 37,500 lb/contract => 375.0 USD per 1.00 quote point (ICE Coffee C)",
    },
    "CC=F": {
        "root": "CC",
        "asset_class": "commodity",
        "multiplier": 10.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.15,
        "fractional": False,
        "unit_note": "USD/mt * 10 mt = 10.0 USD per 1.00 quote point (ICE Cocoa)",
    },
    "LE=F": {
        "root": "LE",
        "asset_class": "commodity",
        "multiplier": 400.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.08,
        "fractional": False,
        "unit_note": "Quoted in US cents/lb, 40,000 lb/contract => 400.0 USD per 1.00 quote point (CME Live Cattle)",
    },
    "HE=F": {
        "root": "HE",
        "asset_class": "commodity",
        "multiplier": 400.0,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": 0.08,
        "fractional": False,
        "unit_note": "Quoted in US cents/lb, 40,000 lb/contract => 400.0 USD per 1.00 quote point (CME Lean Hogs)",
    },
}

for _spec_map in (CN_FUTURE_SPECS, OVERSEAS_FUTURE_SPECS):
    for _spec_entry in _spec_map.values():
        _step = _spec_entry.get("lot_step", _spec_entry.get("lot_size", 1))
        _spec_entry.setdefault("min_order_qty", _step)
        _spec_entry.setdefault("lot_step", _step)
        _spec_entry["lot_size"] = _spec_entry["lot_step"]
        _spec_entry.setdefault("quote_currency", _spec_entry["currency"])

CONTRACT_SPECS: dict[str, dict[str, Any]] = {
    **CN_FUTURE_SPECS,
    **OVERSEAS_FUTURE_SPECS,
}

_CN_DATED_CONTRACT_RE = re.compile(r"^([A-Z]{1,2})(0|\d{3,4})$")
_OVERSEAS_DATED_CONTRACT_RE = re.compile(r"^([A-Z]{2,3})([FGHJKMNQUVXZ])(\d{2})\.(NYM|CMX|CBT|NYB|CME|ICE)$")
_BARE_OVERSEAS_FUTURE_RE = re.compile(r"^([A-Z]{2,3})([FGHJKMNQUVXZ])(\d{2})$")

VALID_DIRECTIONS = {"long", "short"}
VALID_RESEARCH_DIRECTIONS = {"long", "short", "neutral", "pair"}
VALID_ASSET_CLASSES = {"us_stock_or_etf", "a_share", "cn_future", "commodity", "fx", "crypto", "macro"}


def _enrich_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Ensure every contract spec exposes min_order_qty, lot_step, lot_size, currency, and quote_currency."""
    out = dict(spec)
    step = out.get("lot_step", out.get("lot_size", 1))
    min_qty = out.get("min_order_qty", step)
    out["min_order_qty"] = min_qty
    out["lot_step"] = step
    out["lot_size"] = step
    ccy = out.get("quote_currency") or out.get("currency")
    if ccy:
        out["currency"] = ccy
        out["quote_currency"] = ccy
    return out


def _resolve_fx_currencies(norm_sym: str) -> tuple[str | None, str]:
    """Resolve (base_currency, quote_currency) from normalized FX ticker like EURUSD=X or USDJPY=X."""
    cleaned = (norm_sym or "").strip().upper()
    cleaned = cleaned.removesuffix("=X")
    cleaned = cleaned.replace("/", "").replace("-", "")
    if re.fullmatch(r"[A-Z]{6}", cleaned):
        return cleaned[:3], cleaned[3:]
    if re.fullmatch(r"[A-Z]{3}", cleaned):
        # Yahoo 3-letter FX shorthand (e.g. JPY=X -> USD/JPY, quote currency is JPY)
        return "USD", cleaned
    return None, "UNKNOWN_QUOTE"


def _require_finite_float(val: Any, name: str, *, positive: bool = False, non_negative: bool = False) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a finite number, got {val!r}")  # noqa: TRY004
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"{name} must be finite, got {val!r}")
    if positive and fval <= 0:
        raise ValueError(f"{name} must be > 0, got {val!r}")
    if non_negative and fval < 0:
        raise ValueError(f"{name} must be >= 0, got {val!r}")
    return fval


def _opt_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    try:
        fval = float(str(val).strip().rstrip("%"))
        return fval if math.isfinite(fval) else None
    except ValueError:
        return None


def _extract_cn_future_root(sym: str) -> str | None:
    """Extract CN future root from continuous (CU0) or dated (CU2701 / TA609) symbol."""
    upper = (sym or "").strip().upper()
    if upper.startswith("CN:"):
        upper = upper[3:].strip()
    m = _CN_DATED_CONTRACT_RE.fullmatch(upper)
    if not m:
        return None
    root, suffix = m.group(1), m.group(2)
    if suffix == "0":
        return root
    mm = int(suffix[-2:])
    if 1 <= mm <= 12:
        return root
    return None


def resolve_fx_to_account(
    spec: dict[str, Any],
    account_currency: str,
    fx_to_account: float | None,
) -> float:
    """Resolve quote->account FX conversion rate; fail closed on cross-currency trades without explicit rate."""
    acct_ccy = (account_currency or "").strip().upper()
    if not acct_ccy:
        raise ValueError("account_currency must be a non-empty string")
    quote_ccy = str(spec.get("quote_currency") or spec.get("currency") or "").strip().upper()
    if quote_ccy and quote_ccy == acct_ccy:
        if fx_to_account is not None:
            rate = _require_finite_float(fx_to_account, "fx_to_account", positive=True)
            if abs(rate - 1.0) > 1e-9:
                raise ValueError(
                    f"Same-currency trade ({quote_ccy} == {acct_ccy}) must use fx_to_account=1.0 (got {rate})"
                )
        return 1.0
    if fx_to_account is not None:
        return _require_finite_float(fx_to_account, "fx_to_account", positive=True)
    raise ValueError(
        f"Cross-currency trade ({quote_ccy or 'UNKNOWN'} -> {acct_ccy}) requires explicit fx_to_account"
    )


def validate_order_quantity(
    quantity: float,
    spec: dict[str, Any],
    *,
    field_name: str = "quantity",
    enforce_min_order_qty: bool = True,
) -> int | float:
    """Validate quantity against spec min_order_qty and lot_step using exact Decimal math."""
    qty_f = _require_finite_float(quantity, field_name, positive=True)
    dec_qty = Decimal(str(qty_f))
    min_qty = spec.get("min_order_qty", spec.get("lot_step", spec.get("lot_size", 1)))
    lot_step = spec.get("lot_step", spec.get("lot_size", 1))
    dec_min = Decimal(str(min_qty))
    dec_step = Decimal(str(lot_step))

    if enforce_min_order_qty and dec_qty < dec_min:
        raise ValueError(
            f"invalid_quantity_granularity: {field_name} ({qty_f}) is below min_order_qty ({min_qty}) "
            f"for {spec.get('symbol')!r} (asset_class={spec.get('asset_class')})"
        )

    if enforce_min_order_qty:
        delta = dec_qty - dec_min
        if delta % dec_step != 0:
            raise ValueError(
                f"invalid_quantity_granularity: {field_name} ({qty_f}) must satisfy "
                f"min_order_qty={min_qty} + k * lot_step={lot_step} for {spec.get('symbol')!r}"
            )
    else:
        if dec_qty % dec_step != 0:
            raise ValueError(
                f"invalid_quantity_granularity: {field_name} ({qty_f}) must be a multiple of "
                f"lot_step={lot_step} for {spec.get('symbol')!r}"
            )

    if not spec.get("fractional", False):
        if dec_qty != int(dec_qty):
            raise ValueError(
                f"invalid_quantity_granularity: {field_name} ({qty_f}) must be an integer for {spec.get('symbol')!r}"
            )
        return int(dec_qty)
    return float(dec_qty.normalize())


def get_contract_spec(symbol: str, asset_class: str | None = None) -> dict[str, Any]:
    """Return exact quote-unit contract specification for a symbol.

    For unknown or ambiguous futures contracts (including bare overseas futures codes
    without exchange suffix such as ``CLZ26``), returns ``known_spec=False`` and
    ``multiplier=None`` so callers must supply an exchange-suffixed symbol or explicit
    multiplier instead of silently falling back to equity multiplier 1.0.
    """
    raw = (symbol or "").strip()
    if not raw:
        raise ValueError("symbol must be a non-empty string")

    raw_upper = raw.upper()
    explicit_ac = str(asset_class).strip().lower() if asset_class is not None else None
    if explicit_ac is not None and explicit_ac not in VALID_ASSET_CLASSES:
        raise ValueError(f"Unsupported asset_class {asset_class!r}; expected one of {sorted(VALID_ASSET_CLASSES)}")

    # Strip explicit CN: prefix for dated CN contracts like CN:CU2701
    cn_prefixed = raw_upper.startswith("CN:")
    norm_sym, detected_ac = normalize_symbol(raw)
    resolved_ac = explicit_ac or detected_ac

    # Explicit A-share symbols MUST NOT be reclassified as US equities or other classes (protects A-share short ban)
    if detected_ac == "a_share" and explicit_ac is not None and explicit_ac != "a_share":
        return _enrich_spec({
            "symbol": norm_sym,
            "root": norm_sym,
            "asset_class": "a_share",
            "multiplier": None,
            "min_order_qty": 100,
            "lot_step": 100,
            "lot_size": 100,
            "currency": "CNY",
            "margin_rate": 1.0,
            "fractional": False,
            "known_spec": False,
            "warning": f"Conflicting asset_class={explicit_ac!r} for A-share symbol {norm_sym!r}.",
            "unit_note": f"Conflicting asset_class={explicit_ac!r} for A-share symbol {norm_sym!r}",
        })

    # Detect dated CN futures contracts (e.g. CU2701, TA609, CN:CU2701) even when normalize_symbol
    # did not match ^[A-Z]{1,2}0$
    cn_root_candidate = _extract_cn_future_root(raw_upper if cn_prefixed else norm_sym)
    if (
        cn_root_candidate
        and cn_root_candidate in CN_FUTURE_SPECS
        and explicit_ac is not None
        and explicit_ac != "cn_future"
    ):
        clean_sym = raw_upper[3:].strip() if cn_prefixed else norm_sym.upper()
        return _enrich_spec({
            "symbol": clean_sym,
            "root": cn_root_candidate,
            "asset_class": "cn_future",
            "multiplier": None,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "CNY",
            "margin_rate": None,
            "fractional": False,
            "known_spec": False,
            "warning": f"Conflicting asset_class={explicit_ac!r} for CN futures contract {raw_upper!r}.",
            "unit_note": f"Conflicting asset_class={explicit_ac!r} for CN futures contract {raw_upper!r}",
        })
    if cn_root_candidate and (
        explicit_ac == "cn_future"
        or (
            explicit_ac is None
            and (cn_prefixed or detected_ac == "cn_future" or cn_root_candidate in CN_FUTURE_SPECS)
        )
    ):
        resolved_ac = "cn_future"
        clean_sym = raw_upper[3:].strip() if cn_prefixed else norm_sym.upper()
        spec = CN_FUTURE_SPECS.get(cn_root_candidate)
        if spec is not None:
            return _enrich_spec({"symbol": clean_sym, "known_spec": True, **spec})
        return _enrich_spec({
            "symbol": clean_sym,
            "root": cn_root_candidate,
            "asset_class": "cn_future",
            "multiplier": None,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "CNY",
            "margin_rate": None,
            "fractional": False,
            "known_spec": False,
            "unit_note": f"Unknown CN futures root {cn_root_candidate!r}; explicit multiplier required.",
        })

    # Explicit cn_future with bare root like get_contract_spec("CU", asset_class="cn_future")
    if resolved_ac == "cn_future":
        bare = raw_upper[3:].strip() if cn_prefixed else norm_sym.upper()
        root = _extract_cn_future_root(bare) or bare
        spec = CN_FUTURE_SPECS.get(root)
        if spec is not None:
            return _enrich_spec({"symbol": bare, "known_spec": True, **spec})
        return _enrich_spec({
            "symbol": bare,
            "root": root,
            "asset_class": "cn_future",
            "multiplier": None,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "CNY",
            "margin_rate": None,
            "fractional": False,
            "known_spec": False,
            "unit_note": f"Unknown CN futures contract {bare!r}; explicit multiplier required.",
        })

    # Reject bare overseas futures contract codes without exchange suffix (e.g. CLZ26, BZG27, HGZ26, ALIZ26)
    # BEFORE honoring any asset_class override (such as asset_class="us_stock_or_etf") so they NEVER
    # silently fall through to equity multiplier=1.0.
    m_bare_ov = _BARE_OVERSEAS_FUTURE_RE.fullmatch(raw_upper)
    if m_bare_ov and not cn_prefixed:
        bare_root = m_bare_ov.group(1)
        return _enrich_spec({
            "symbol": raw_upper,
            "root": bare_root,
            "asset_class": "commodity",
            "multiplier": None,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "USD",
            "margin_rate": None,
            "fractional": False,
            "known_spec": False,
            "warning": (
                f"Bare overseas futures contract {raw_upper!r} lacks exchange suffix "
                "(e.g. .NYM/.CMX/.CBT/.NYB/.CME); provide exchange suffix or explicit --multiplier."
            ),
            "unit_note": (
                f"Bare overseas futures contract {raw_upper!r} without exchange suffix; "
                "supply exchange-suffixed contract code or explicit multiplier."
            ),
        })

    # Detect dated overseas futures WITH exchange suffix (e.g. CLZ26.NYM, HGH27.CMX, ALIZ26.CMX)
    # Also guard against misclassifying dated overseas futures as equities via asset_class override.
    m_dated_ov = _OVERSEAS_DATED_CONTRACT_RE.fullmatch(raw_upper)
    if m_dated_ov:
        ov_root = m_dated_ov.group(1)
        ov_key = f"{ov_root}=F"
        if explicit_ac not in (None, "commodity"):
            return _enrich_spec({
                "symbol": raw_upper,
                "root": ov_root,
                "asset_class": "commodity",
                "multiplier": None,
                "min_order_qty": 1,
                "lot_step": 1,
                "lot_size": 1,
                "currency": "USD",
                "margin_rate": None,
                "fractional": False,
                "known_spec": False,
                "warning": (
                    f"Dated overseas futures contract {raw_upper!r} cannot be overridden to asset_class={explicit_ac!r}."
                ),
                "unit_note": (
                    f"Dated overseas futures contract {raw_upper!r} conflicts with asset_class={explicit_ac!r}."
                ),
            })
        resolved_ac = "commodity"
        spec = OVERSEAS_FUTURE_SPECS.get(ov_key)
        if spec is not None:
            return _enrich_spec({"symbol": raw_upper, "known_spec": True, **spec})
        return _enrich_spec({
            "symbol": raw_upper,
            "root": ov_root,
            "asset_class": "commodity",
            "multiplier": None,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "USD",
            "margin_rate": None,
            "fractional": False,
            "known_spec": False,
            "unit_note": f"Unknown overseas futures contract {raw_upper!r}; explicit multiplier required.",
        })

    # Guard continuous overseas futures symbols ending in =F against non-commodity asset_class overrides
    if raw_upper.endswith("=F") and explicit_ac not in (None, "commodity"):
        root = raw_upper[:-2]
        return _enrich_spec({
            "symbol": raw_upper,
            "root": root,
            "asset_class": "commodity",
            "multiplier": None,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "USD",
            "margin_rate": None,
            "fractional": False,
            "known_spec": False,
            "warning": f"Futures symbol {raw_upper!r} cannot be overridden to asset_class={explicit_ac!r}.",
            "unit_note": f"Futures symbol {raw_upper!r} conflicts with asset_class={explicit_ac!r}.",
        })

    if resolved_ac == "commodity":
        key = norm_sym.upper()
        if not key.endswith("=F") and f"{key}=F" in OVERSEAS_FUTURE_SPECS:
            key = f"{key}=F"
        spec = OVERSEAS_FUTURE_SPECS.get(key)
        if spec is not None:
            return _enrich_spec({"symbol": key, "known_spec": True, **spec})
        root = key.removesuffix("=F")
        return _enrich_spec({
            "symbol": key,
            "root": root,
            "asset_class": "commodity",
            "multiplier": None,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "USD",
            "margin_rate": None,
            "fractional": False,
            "known_spec": False,
            "unit_note": f"Unknown overseas futures symbol {key!r}; explicit multiplier required.",
        })

    if resolved_ac == "a_share":
        a_code = norm_sym.split(".", 1)[0]
        if a_code.startswith("688") and (norm_sym.endswith(".SS") or "." not in norm_sym):
            min_qty = 200
            step = 1
            note = "A-share STAR Market equity (CNY/share, min 200 shares, 1-share increment)"
        elif norm_sym.endswith(".BJ") or a_code.startswith(("4", "8", "92")):
            min_qty = 100
            step = 1
            note = "A-share BSE equity (CNY/share, min 100 shares, 1-share increment)"
        else:
            min_qty = 100
            step = 100
            note = "A-share cash equity (CNY/share, 100-share board lot)"
        return _enrich_spec({
            "symbol": norm_sym,
            "root": norm_sym,
            "asset_class": "a_share",
            "multiplier": 1.0,
            "min_order_qty": min_qty,
            "lot_step": step,
            "lot_size": step,
            "currency": "CNY",
            "margin_rate": 1.0,
            "fractional": False,
            "known_spec": True,
            "unit_note": note,
        })

    if resolved_ac == "us_stock_or_etf":
        return _enrich_spec({
            "symbol": norm_sym,
            "root": norm_sym,
            "asset_class": "us_stock_or_etf",
            "multiplier": 1.0,
            "min_order_qty": 1,
            "lot_step": 1,
            "lot_size": 1,
            "currency": "USD",
            "margin_rate": 1.0,
            "fractional": False,
            "known_spec": True,
            "unit_note": "US equity/ETF (USD/share, 1-share lot)",
        })

    if resolved_ac == "fx":
        base_ccy, quote_ccy = _resolve_fx_currencies(norm_sym)
        return _enrich_spec({
            "symbol": norm_sym,
            "root": norm_sym,
            "asset_class": "fx",
            "multiplier": 1.0,
            "min_order_qty": 1000,
            "lot_step": 1000,
            "lot_size": 1000,
            "base_currency": base_ccy,
            "currency": quote_ccy,
            "quote_currency": quote_ccy,
            "margin_rate": 0.05,
            "fractional": False,
            "known_spec": True,
            "unit_note": (
                f"FX spot/CFD notional base units (1,000-unit micro lot; PnL denominated in {quote_ccy})"
            ),
        })

    if resolved_ac == "crypto":
        return _enrich_spec({
            "symbol": norm_sym,
            "root": norm_sym.replace("-USD", ""),
            "asset_class": "crypto",
            "multiplier": 1.0,
            "min_order_qty": 0.001,
            "lot_step": 0.001,
            "lot_size": 0.001,
            "currency": "USD",
            "margin_rate": 1.0,
            "fractional": True,
            "known_spec": True,
            "unit_note": "Crypto spot/linear contract (USD/coin, 0.001 fractional lot)",
        })

    # Macro indices (e.g. DX-Y.NYB, ^VIX) require explicit trading vehicle multiplier
    return _enrich_spec({
        "symbol": norm_sym,
        "root": norm_sym,
        "asset_class": resolved_ac,
        "multiplier": None,
        "min_order_qty": 1,
        "lot_step": 1,
        "lot_size": 1,
        "currency": "USD",
        "margin_rate": None,
        "fractional": False,
        "known_spec": False,
        "unit_note": f"Macro index {norm_sym!r} is not directly tradeable; specify vehicle multiplier explicitly.",
    })


# ---------------------------------------------------------------------------
# 2. Trade Expression & Carry Analysis (Backwardation NEVER Vetoes Shorting)
# ---------------------------------------------------------------------------

def _normalize_curve_structure(raw_structure: Any, roll_yield_pct: float | None) -> str:
    s = str(raw_structure or "").strip().lower()
    if "backwardation" in s or "现货升水" in s:
        return "Backwardation"
    if "contango" in s or "远月升水" in s:
        return "Contango"
    if "flat" in s or "平坦" in s:
        return "Flat"
    if roll_yield_pct is not None:
        if roll_yield_pct > 0.2:
            return "Backwardation"
        if roll_yield_pct < -0.2:
            return "Contango"
        return "Flat"
    return "unknown"


def _opt_exact_fraction(value: Any) -> Fraction | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Fraction):
        return value
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return Fraction(s)
        except (ValueError, ZeroDivisionError):
            return None
    try:
        return _to_exact_fraction(value, "exact_fraction")
    except (TypeError, ValueError):
        return None


def _extract_crypto_annualized_funding(crypto_funding: dict[str, Any] | None) -> tuple[Fraction | None, list[str]]:
    if not isinstance(crypto_funding, dict) or not crypto_funding:
        return None, []
    direct_raw = _opt_finite_float(crypto_funding.get("funding_annualized_pct_raw"))
    if direct_raw is not None:
        return Fraction(str(direct_raw)), ["direct"]
    direct_8h_raw = _opt_finite_float(crypto_funding.get("funding_rate_8h_pct_raw"))
    if direct_8h_raw is not None:
        return Fraction(str(direct_8h_raw)) * Fraction(1095), ["direct_8h"]
    direct_rate_raw = _opt_finite_float(crypto_funding.get("funding_rate_raw"))
    if direct_rate_raw is not None:
        return Fraction(str(direct_rate_raw)) * Fraction(109500), ["direct_rate"]
    direct = _opt_finite_float(crypto_funding.get("funding_annualized_pct"))
    if direct is not None:
        return Fraction(str(direct)), ["direct"]
    direct_8h = _opt_finite_float(crypto_funding.get("funding_rate_8h_pct"))
    if direct_8h is not None:
        return Fraction(str(direct_8h)) * Fraction(1095), ["direct_8h"]

    vals: list[Fraction] = []
    exchanges: list[str] = []
    for ex_name, payload in crypto_funding.items():
        if not isinstance(payload, dict) or payload.get("error"):
            continue
        ann: Fraction | None = None
        ann_f = _opt_finite_float(payload.get("funding_annualized_pct_raw"))
        if ann_f is not None:
            ann = Fraction(str(ann_f))
        if ann is None:
            r8_raw = _opt_finite_float(payload.get("funding_rate_8h_pct_raw"))
            if r8_raw is not None:
                ann = Fraction(str(r8_raw)) * Fraction(1095)
        if ann is None:
            rate_raw = _opt_finite_float(payload.get("funding_rate_raw"))
            if rate_raw is not None:
                ann = Fraction(str(rate_raw)) * Fraction(109500)
        if ann is None:
            ann_disp = _opt_finite_float(payload.get("funding_annualized_pct"))
            if ann_disp is not None:
                ann = Fraction(str(ann_disp))
        if ann is None:
            r8 = _opt_finite_float(payload.get("funding_rate_8h_pct"))
            if r8 is not None:
                ann = Fraction(str(r8)) * Fraction(1095)
        if ann is not None:
            vals.append(ann)
            exchanges.append(str(ex_name))
    if not vals:
        return None, []
    return sum(vals, Fraction(0)) / len(vals), exchanges


def _extract_fx_rate_diff_pct(rate_diff: dict[str, Any] | None) -> tuple[float | None, str | None]:
    if not isinstance(rate_diff, dict) or not rate_diff:
        return None, None
    # Prefer unrounded raw differentials first, then shorter-tenor / policy differential, then 10Y benchmark
    pct_keys = (
        ("policy_rate_diff_pct_raw", "policy_rate_diff_pct"),
        ("base_minus_quote_2y_pct_raw", "base_minus_quote_2y_pct"),
        ("us_minus_cn_2y_pct_raw", "us_minus_cn_2y_pct"),
        ("base_minus_quote_10y_pct_raw", "base_minus_quote_10y_pct"),
        ("us_minus_cn_10y_pct_raw", "us_minus_cn_10y_pct"),
        ("rate_diff_pct_raw", "rate_diff_pct"),
    )
    for raw_k, disp_k in pct_keys:
        val_raw = _opt_finite_float(rate_diff.get(raw_k))
        if val_raw is not None:
            return val_raw, disp_k
        val = _opt_finite_float(rate_diff.get(disp_k))
        if val is not None:
            return val, disp_k
    bp_keys = (
        "base_minus_quote_2y_bp",
        "us_minus_cn_2y_bp",
        "base_minus_quote_10y_bp",
        "us_minus_cn_10y_bp",
        "rate_diff_bp",
    )
    for k in bp_keys:
        val = _opt_finite_float(rate_diff.get(k))
        if val is not None:
            return val / 100.0, k
    return None, None


def _to_exact_fraction(value: Any, name: str, *, positive: bool = False, non_negative: bool = False) -> Fraction:
    """Convert numeric input (Fraction/Decimal/int/float) into an exact Fraction with range checks."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric, got bool {value!r}")
    if isinstance(value, Fraction):
        frac = value
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{name} must be finite, got {value!r}")
        frac = Fraction(value)
    elif isinstance(value, int):
        frac = Fraction(value)
    else:
        fval = _require_finite_float(value, name, positive=positive, non_negative=non_negative)
        frac = Fraction(str(fval))
    if positive and frac <= 0:
        raise ValueError(f"{name} must be > 0, got {value!r}")
    if non_negative and frac < 0:
        raise ValueError(f"{name} must be >= 0, got {value!r}")
    return frac


def _fraction_to_raw_float_preserving_bound(frac: Fraction) -> float:
    """Convert exact Fraction to float without rounding an exact sub-threshold value UP onto a decimal boundary."""
    val = float(frac)
    if math.isfinite(val) and frac < Fraction(str(val)):
        return math.nextafter(val, -math.inf)
    return val


def evaluate_expression_and_carry(
    direction: str,
    asset_class: str,
    term_structure: dict[str, Any] | None = None,
    rate_diff: dict[str, Any] | None = None,
    crypto_funding: dict[str, Any] | None = None,
    holding_horizon_days: int = 90,
    expected_move_pct: float | Decimal | Fraction | None = None,
    stop_distance_pct: float | Decimal | Fraction | None = None,
    nominal_rr_ratio: float | Decimal | Fraction | None = None,
) -> dict[str, Any]:
    """Evaluate carry / roll-yield impact and optimal contract/instrument expression.

    HARD SURVIVAL RULE: Commodity Backwardation (大B结构 / 短期低库存) is NEVER a veto
    on shorting. It explicitly tags ``divergence_regime='strong_reality_weak_expectation'``,
    quantifies roll drag over ``holding_horizon_days`` using front-aware / most-binding
    carry, guards stale/error curve data, and recommends front vs far-month expression.
    """
    norm_dir = str(direction or "").strip().lower()
    if norm_dir not in VALID_DIRECTIONS:
        raise ValueError(f"direction must be 'long' or 'short', got {direction!r}")
    norm_ac = str(asset_class or "").strip().lower()
    if norm_ac not in VALID_ASSET_CLASSES:
        raise ValueError(f"Unsupported asset_class {asset_class!r}")
    horizon_days = _require_finite_float(holding_horizon_days, "holding_horizon_days", positive=True)
    horizon_days_frac = _to_exact_fraction(holding_horizon_days, "holding_horizon_days", positive=True)
    exp_move_frac = (
        _to_exact_fraction(expected_move_pct, "expected_move_pct", positive=True)
        if expected_move_pct is not None
        else None
    )
    exp_move = float(exp_move_frac) if exp_move_frac is not None else None
    stop_dist_frac = (
        _to_exact_fraction(stop_distance_pct, "stop_distance_pct", positive=True)
        if stop_distance_pct is not None
        else None
    )
    nominal_rr_frac = (
        _to_exact_fraction(nominal_rr_ratio, "nominal_rr_ratio", non_negative=True)
        if nominal_rr_ratio is not None
        else None
    )

    def _finish_carry(
        ann_carry: float | Fraction | None,
    ) -> tuple[float | None, float | None, float | None, float | None, float | None]:
        if ann_carry is None:
            return None, None, None, None, None
        ann_frac = ann_carry if isinstance(ann_carry, Fraction) else Fraction(str(float(ann_carry)))
        ann_raw = float(ann_frac)
        ann_rounded = round(ann_raw, 4)
        hor_frac = ann_frac * horizon_days_frac / Fraction(365)
        hor_raw = float(hor_frac)
        hor = round(hor_raw, 4)
        ratio = round(hor_raw / exp_move, 4) if (exp_move is not None and exp_move > 0) else None
        if exp_move_frac is not None and stop_dist_frac is not None and stop_dist_frac > 0:
            if nominal_rr_frac is not None:
                carry_adj_frac = (
                    nominal_rr_frac if ann_frac == 0 else (nominal_rr_frac + hor_frac / stop_dist_frac)
                )
            else:
                carry_adj_frac = (exp_move_frac + hor_frac) / stop_dist_frac
            carry_adj_rr_raw = _fraction_to_raw_float_preserving_bound(carry_adj_frac)
        else:
            carry_adj_rr_raw = None
        carry_adj_rr = round(carry_adj_rr_raw, 4) if carry_adj_rr_raw is not None else None
        return ann_rounded, hor, ratio, carry_adj_rr, carry_adj_rr_raw

    # --- Commodities (CN futures & overseas futures) ---
    if norm_ac in {"commodity", "cn_future"}:
        ts = term_structure if isinstance(term_structure, dict) else {}
        ts_status = str(ts.get("status") or "").strip().lower()
        warnings: list[str] = []
        monitoring_points: list[str] = []
        curve_data_warning: str | None = None

        if ts_status in {"error", "stale"}:
            curve_data_warning = (
                f"curve_data_warning: term_structure status={ts_status!r}"
                + (f" ({ts.get('error') or ts.get('warning')})" if (ts.get("error") or ts.get("warning")) else "")
                + " — 期限结构数据异常或陈旧，严禁视作新鲜实时曲线"
            )
            warnings.append(curve_data_warning)
            return {
                "asset_class": norm_ac,
                "direction": norm_dir,
                "vetoed": False,
                "curve_data_status": ts_status,
                "curve_data_warning": curve_data_warning,
                "curve_structure": "unknown",
                "divergence_regime": "unknown_curve",
                "annualized_carry_pct": None,
                "near_annualized_carry_pct": None,
                "curve_annualized_carry_pct": None,
                "holding_horizon_days": horizon_days,
                "horizon_carry_pct": None,
                "near_horizon_carry_pct": None,
                "curve_horizon_carry_pct": None,
                "carry_to_target_ratio": None,
                "carry_adjusted_rr_ratio": None,
                "carry_adjusted_rr_ratio_raw": None,
                "curve_carry_adjusted_rr_ratio": None,
                "curve_carry_adjusted_rr_ratio_raw": None,
                "near_carry_stress_rr_ratio": None,
                "near_carry_stress_rr_ratio_raw": None,
                "expression_recommendation": "data_stale_refresh_required",
                "contract_guidance": (
                    "期限结构数据异常或已过期（stale/error），拒绝基于陈旧曲线计算展期收益或推荐具体近远月合约，"
                    "请先刷新实时期货曲线后再做合约表达决策。"
                ),
                "monitoring_points": [
                    "刷新实时期货期限结构曲线并核验近远月活跃合约报价后再评估合约表达与展期损益"
                ],
                "warnings": warnings,
                "front_contract": None,
                "far_contract": None,
            }

        # Guard against stale/unaligned quote dates: if display roll field was explicitly nulled
        # (e.g. _null_misaligned_curve_spreads) or curve dates are unaligned, do not fall back to _raw.
        curve_dates_unaligned = (
            ts.get("quote_dates_aligned") is False
            or str(ts.get("structure") or "").strip().lower() == "unaligned_dates"
        )
        near_explicitly_nulled = (
            "annualized_roll_yield_near_pct" in ts and ts.get("annualized_roll_yield_near_pct") is None
        )
        curve_explicitly_nulled = (
            "annualized_roll_yield_curve_pct" in ts and ts.get("annualized_roll_yield_curve_pct") is None
        )
        if near_explicitly_nulled:
            roll_near_frac: Fraction | None = None
        else:
            roll_near_frac = _opt_exact_fraction(ts.get("annualized_roll_yield_near_pct_exact"))
            if roll_near_frac is None:
                roll_near_f = _opt_finite_float(ts.get("annualized_roll_yield_near_pct_raw"))
                if roll_near_f is None:
                    roll_near_f = _opt_finite_float(ts.get("annualized_roll_yield_near_pct"))
                roll_near_frac = Fraction(str(roll_near_f)) if roll_near_f is not None else None
        if curve_explicitly_nulled or curve_dates_unaligned:
            roll_curve_frac: Fraction | None = None
        else:
            roll_curve_frac = _opt_exact_fraction(ts.get("annualized_roll_yield_curve_pct_exact"))
            if roll_curve_frac is None:
                roll_curve_f = _opt_finite_float(ts.get("annualized_roll_yield_curve_pct_raw"))
                if roll_curve_f is None:
                    roll_curve_f = _opt_finite_float(ts.get("annualized_roll_yield_curve_pct"))
                roll_curve_frac = Fraction(str(roll_curve_f)) if roll_curve_f is not None else None
        if roll_near_frac is None and roll_curve_frac is None and not (
            near_explicitly_nulled or curve_explicitly_nulled or curve_dates_unaligned
        ):
            roll_fb = _opt_finite_float(ts.get("roll_yield_pct"))
            roll_curve_frac = Fraction(str(roll_fb)) if roll_fb is not None else None
        raw_struct = ts.get("structure")

        primary_roll_frac = roll_curve_frac if roll_curve_frac is not None else roll_near_frac
        primary_roll = float(primary_roll_frac) if primary_roll_frac is not None else None
        norm_struct = _normalize_curve_structure(raw_struct, primary_roll)

        # Positive roll yield = Backwardation (tailwind for long, headwind/drag for short)
        sign_frac = Fraction(1) if norm_dir == "long" else Fraction(-1)
        near_carry_raw = sign_frac * roll_near_frac if roll_near_frac is not None else None
        curve_carry_raw = sign_frac * roll_curve_frac if roll_curve_frac is not None else None
        near_carry, near_horizon_carry, _, near_carry_stress_rr, near_carry_stress_rr_raw = _finish_carry(near_carry_raw)
        curve_carry, curve_horizon_carry, _, curve_carry_adj_rr, curve_carry_adj_rr_raw = _finish_carry(curve_carry_raw)

        # Survival Rule #1 ("大B结构绝不否决做空"): for 1Q~1Y medium-frequency trades,
        # evaluate carry-adjusted R:R using full-curve/far-month carry (falling back to near_carry
        # only when curve_carry is unavailable), while exposing near_carry_stress_rr_ratio as an
        # explicit front-month squeeze stress test so a 1-month near squeeze (e.g. CU0 -39.8% front
        # vs -5.4% curve) guides the trader into far-month contracts instead of vetoing the short!
        primary_carry_raw = curve_carry_raw if curve_carry_raw is not None else near_carry_raw
        ann_carry, horizon_carry, carry_to_target, carry_adj_rr, carry_adj_rr_raw = _finish_carry(primary_carry_raw)

        # Explicitly tag "强现实 vs 弱预期" / "弱现实 vs 强预期" divergence regimes
        if norm_dir == "short" and norm_struct == "Backwardation":
            divergence_regime = "strong_reality_weak_expectation"
        elif norm_dir == "long" and norm_struct == "Contango":
            divergence_regime = "weak_reality_strong_expectation"
        elif norm_dir == "long" and norm_struct == "Backwardation":
            divergence_regime = "aligned_strong_reality_and_expectation"
        elif norm_dir == "short" and norm_struct == "Contango":
            divergence_regime = "aligned_weak_reality_and_expectation"
        elif norm_struct == "Flat":
            if norm_dir == "short" and near_carry is not None and near_carry <= -8.0:
                divergence_regime = "strong_reality_weak_expectation"
            elif norm_dir == "long" and near_carry is not None and near_carry <= -8.0:
                divergence_regime = "weak_reality_strong_expectation"
            else:
                divergence_regime = "flat_curve_neutral_carry"
        else:
            divergence_regime = "unknown_curve"

        drags = [abs(x) for x in (ann_carry, near_carry, curve_carry) if x is not None and x < 0]
        max_ann_drag = max(drags) if drags else 0.0

        front_steep_short_back = (
            norm_dir == "short" and near_carry is not None and near_carry <= -8.0
        )
        front_steep_long_contango = (
            norm_dir == "long" and near_carry is not None and near_carry <= -8.0
        )

        if divergence_regime == "strong_reality_weak_expectation":
            if max_ann_drag >= 8.0 or front_steep_short_back:
                expr_rec = "prefer_far_month_short_or_bear_spread"
                if norm_struct == "Flat" and front_steep_short_back:
                    guidance = (
                        f"全曲线整体平坦但近月端陡峭大B结构（近月空头年化展期损耗 {near_carry:+.2f}%/年）："
                        "绝不因近月大B结构否决做空，但前段移仓损耗与近月低库存挤仓风险高，"
                        "优先评估【空远月合约】或熊市价差直接定价未来过剩并规避近月挤仓。"
                    )
                else:
                    guidance = (
                        f"强现实（大B结构/短期低库存）vs 弱预期劈叉：绝不因大B结构否决做空，"
                        f"但当前空头年化展期损耗偏陡（最紧约束 {ann_carry:+.2f}%/年，最大段约 -{max_ann_drag:.2f}%/年）。"
                        "优先评估【空远月合约】直接定价未来供需过剩并规避近月低库存挤仓与前段移仓损耗，"
                        "或在下跌动能占优时使用主力合约并预留显性展期成本预算。"
                        if ann_carry is not None
                        else "强现实（大B结构）vs 弱预期劈叉：绝不否决做空，优先评估空远月合约以规避近月挤仓与移仓损耗。"
                    )
            else:
                expr_rec = "short_active_or_far_month_with_carry_budget"
                guidance = (
                    f"强现实（大B结构）vs 弱预期劈叉：绝不因大B结构否决做空；"
                    f"当前年化展期损耗温和（{ann_carry:+.2f}%/年），可在主力合约或次远月表达空头并跟踪月差收敛。"
                    if ann_carry is not None
                    else "强现实（大B结构）vs 弱预期劈叉：绝不否决做空，缺失年化月差数值时优先核对近远月价差后再定合约月份。"
                )
            if front_steep_short_back:
                warnings.append(
                    f"steep_front_backwardation_squeeze_risk: 近月空头年化展期损耗达 {near_carry:+.2f}%/年，"
                    "警惕近月低库存挤仓与前段高移仓成本，优先评估远月空头或熊市价差"
                )
            monitoring_points = [
                "若大B结构向平水/Contango收敛，视为弱预期逐步兑现为弱现实的顺风确认",
                "若近月库存继续骤降且近远月大B价差暴力走阔，立即警惕近月挤仓风险（考虑移仓远月或降杠杆）",
            ]
            if carry_to_target is not None and carry_to_target <= -0.35:
                warnings.append(
                    f"周期展期损耗占目标跌幅比例达 {abs(carry_to_target) * 100:.1f}%，建议优先空远月或等待更佳30min反抽卖点"
                )
        elif divergence_regime == "weak_reality_strong_expectation":
            if max_ann_drag >= 8.0 or front_steep_long_contango:
                expr_rec = "prefer_far_month_long_or_bull_spread"
                guidance = (
                    f"弱现实（Contango/库存宽松）vs 强预期劈叉：多头面临较陡负展期损耗（约 -{max_ann_drag:.2f}%/年），"
                    "建议评估远月合约、跨期正套或等待现货端出现去库拐点再放大仓位。"
                )
                if front_steep_long_contango:
                    warnings.append(
                        f"steep_front_contango_roll_drag: 近月多头年化展期损耗达 {near_carry:+.2f}%/年，警惕前段移仓磨损"
                    )
            else:
                expr_rec = "long_active_or_far_month_with_carry_budget"
                guidance = "弱现实（Contango）vs 强预期：多头存在温和展期损耗，需将其计入持有周期收益门槛。"
            monitoring_points = ["跟踪显性库存去化与基差走强，验证Contango是否向Backwardation收敛"]
        elif divergence_regime == "aligned_strong_reality_and_expectation":
            expr_rec = "long_active_contract_positive_carry"
            guidance = "现货升水（大B结构）与多头方向一致，移仓提供正展期顺风，优先使用流动性最好的近/主力合约表达。"
            monitoring_points = ["若大B结构突然坍塌转Contango，警惕现货紧张证伪"]
        elif divergence_regime == "aligned_weak_reality_and_expectation":
            if front_steep_short_back:
                expr_rec = "prefer_far_month_short_or_bear_spread"
                guidance = (
                    f"虽远端呈Contango，但近月存在陡峭大B结构（近月空头年化损耗 {near_carry:+.2f}%/年），"
                    "警惕近月挤仓与移仓成本，优先空远月或熊市价差。"
                )
                warnings.append(
                    f"steep_front_backwardation_squeeze_risk: 近月空头年化展期损耗达 {near_carry:+.2f}%/年，警惕近月挤仓"
                )
            else:
                expr_rec = "short_active_contract_positive_carry"
                guidance = "远月升水（Contango）与空头方向一致，移仓提供正展期顺风，主力合约顺势做空表达清晰。"
            monitoring_points = ["若库存骤降导致Contango快速收窄转大B，警惕供给冲击"]
        elif divergence_regime == "flat_curve_neutral_carry":
            expr_rec = f"{norm_dir}_active_contract_neutral_carry"
            guidance = "期限结构整体平坦，展期损益影响轻微，优先选流动性最优的主力合约。"
        else:
            expr_rec = f"{norm_dir}_active_contract_verify_curve"
            guidance = "暂缺完整期限结构曲线数据，默认跟踪主力合约并在下单前人工核对近远月升贴水。"
            warnings.append("missing_term_structure_data")

        return {
            "asset_class": norm_ac,
            "direction": norm_dir,
            "vetoed": False,
            "curve_data_status": ts_status or ("ok" if ts else "missing"),
            "curve_data_warning": curve_data_warning,
            "curve_structure": norm_struct,
            "divergence_regime": divergence_regime,
            "annualized_carry_pct": ann_carry,
            "near_annualized_carry_pct": near_carry,
            "curve_annualized_carry_pct": curve_carry,
            "holding_horizon_days": horizon_days,
            "horizon_carry_pct": horizon_carry,
            "near_horizon_carry_pct": near_horizon_carry,
            "curve_horizon_carry_pct": curve_horizon_carry,
            "carry_to_target_ratio": carry_to_target,
            "carry_adjusted_rr_ratio": carry_adj_rr,
            "carry_adjusted_rr_ratio_raw": carry_adj_rr_raw,
            "curve_carry_adjusted_rr_ratio": curve_carry_adj_rr,
            "curve_carry_adjusted_rr_ratio_raw": curve_carry_adj_rr_raw,
            "near_carry_stress_rr_ratio": near_carry_stress_rr,
            "near_carry_stress_rr_ratio_raw": near_carry_stress_rr_raw,
            "expression_recommendation": expr_rec,
            "contract_guidance": guidance,
            "monitoring_points": monitoring_points,
            "warnings": warnings,
            "front_contract": ts.get("front_contract"),
            "far_contract": ts.get("far_contract") or ts.get("back_contract"),
        }

    # --- Foreign Exchange (FX) ---
    if norm_ac == "fx":
        rd = rate_diff if isinstance(rate_diff, dict) else {}
        rd_status = str(rd.get("status") or "").strip().lower()
        if rd_status in {"error", "stale"}:
            rd_warn = (
                f"curve_data_warning: rate_differential status={rd_status!r}"
                + (f" ({rd.get('error') or rd.get('warning')})" if (rd.get("error") or rd.get("warning")) else "")
                + " — 国债/政策利差数据异常或陈旧，严禁基于陈旧利差计算 Carry"
            )
            return {
                "asset_class": norm_ac,
                "direction": norm_dir,
                "vetoed": False,
                "curve_data_status": rd_status,
                "curve_data_warning": rd_warn,
                "rate_diff_source_key": None,
                "base_minus_quote_rate_pct": None,
                "annualized_carry_pct": None,
                "holding_horizon_days": horizon_days,
                "horizon_carry_pct": None,
                "carry_to_target_ratio": None,
                "carry_adjusted_rr_ratio": None,
                "carry_adjusted_rr_ratio_raw": None,
                "expression_recommendation": "data_stale_refresh_required",
                "contract_guidance": "外汇利差数据异常或已过期（stale/error），请刷新实时国债与政策利差后再做 Carry 与直盘/交叉盘决策。",
                "warnings": [rd_warn],
            }
        raw_diff_pct, diff_key = _extract_fx_rate_diff_pct(rate_diff)
        sign = 1.0 if norm_dir == "long" else -1.0
        ann_carry, horizon_carry, carry_to_target, carry_adj_rr, carry_adj_rr_raw = _finish_carry(
            sign * raw_diff_pct if raw_diff_pct is not None else None
        )
        warnings = []
        if ann_carry is None:
            expr_rec = f"{norm_dir}_fx_verify_carry_and_cross"
            guidance = "暂缺国债/政策利差数据；下单前核对隔夜掉期 Carry 及直盘 vs 交叉盘（是否需剔除美元 Beta）。"
            warnings.append("missing_fx_rate_differential")
        elif ann_carry >= 0:
            expr_rec = f"{norm_dir}_direct_or_cross_positive_carry"
            guidance = (
                f"当前方向享有约 {ann_carry:+.2f}%/年 正利差顺风（基于 {diff_key}）。"
                "若主逻辑为非美货币独立周期而非美元单边因子，可对比交叉盘以剔除美元 Beta 噪点。"
            )
        elif ann_carry <= -3.0:
            expr_rec = f"{norm_dir}_prefer_cross_or_catalyst_window"
            guidance = (
                f"当前方向承受较明显负 Carry 损耗（约 {ann_carry:+.2f}%/年，基于 {diff_key}）。"
                "建议优先评估交叉盘（降低对高息基准货币的隔夜贴水损耗）、聚焦央行议息/数据催化窗口，"
                "或结合期权控制时间损耗，同时紧盯 CFTC 杠杆基金套息踩踏信号。"
            )
            warnings.append("steep_negative_fx_carry")
        else:
            expr_rec = f"{norm_dir}_direct_pair_manageable_carry"
            guidance = (
                f"当前方向存在温和负 Carry（约 {ann_carry:+.2f}%/年，基于 {diff_key}），"
                "在趋势动能充足时可接受，同时评估直盘与交叉盘的波动率与相关性。"
            )

        return {
            "asset_class": norm_ac,
            "direction": norm_dir,
            "vetoed": False,
            "rate_diff_source_key": diff_key,
            "base_minus_quote_rate_pct": round(raw_diff_pct, 4) if raw_diff_pct is not None else None,
            "annualized_carry_pct": ann_carry,
            "holding_horizon_days": horizon_days,
            "horizon_carry_pct": horizon_carry,
            "carry_to_target_ratio": carry_to_target,
            "carry_adjusted_rr_ratio": carry_adj_rr,
            "carry_adjusted_rr_ratio_raw": carry_adj_rr_raw,
            "expression_recommendation": expr_rec,
            "contract_guidance": guidance,
            "warnings": warnings,
        }

    # --- Crypto ---
    if norm_ac == "crypto":
        ann_funding_frac, exchanges_used = _extract_crypto_annualized_funding(crypto_funding)
        ann_funding = float(ann_funding_frac) if ann_funding_frac is not None else None
        # Positive funding => longs pay shorts
        sign_frac = Fraction(-1) if norm_dir == "long" else Fraction(1)
        ann_carry, horizon_carry, carry_to_target, carry_adj_rr, carry_adj_rr_raw = _finish_carry(
            sign_frac * ann_funding_frac if ann_funding_frac is not None else None
        )
        warnings = []
        if ann_carry is None:
            expr_rec = f"{norm_dir}_crypto_verify_funding"
            guidance = "暂缺永续资金费率数据；做多优先现货，做空/杠杆前核对永续费率与 OI 拥挤度。"
            warnings.append("missing_crypto_funding")
        elif norm_dir == "long" and ann_funding is not None and ann_funding >= 15.0:
            expr_rec = "long_spot_avoid_crowded_perp"
            guidance = (
                f"永续年化资金费率高达 {ann_funding:+.2f}%（做多永续年化损耗约 {ann_carry:+.2f}%），"
                "杠杆多头拥挤，优先采用现货分批表达而非高费率永续合约。"
            )
            warnings.append("crowded_long_perp_funding")
        elif norm_dir == "short" and ann_funding is not None and ann_funding <= -15.0:
            expr_rec = "short_cautious_crowded_negative_funding"
            guidance = (
                f"永续年化资金费率深度转负（{ann_funding:+.2f}%，空头反付约 {ann_carry:+.2f}%/年），"
                "空头交易拥挤、逼空风险升高，需严格控制杠杆并收紧 30min 止损。"
            )
            warnings.append("crowded_short_negative_funding")
        elif ann_carry >= 0:
            expr_rec = f"{norm_dir}_perp_or_spot_positive_carry"
            guidance = f"永续资金费率方向构成正 Carry 顺风（约 {ann_carry:+.2f}%/年），同时持续监控 OI 与 ETF 净流。"
        else:
            expr_rec = f"{norm_dir}_spot_or_low_leverage_perp"
            guidance = f"永续资金费率构成温和负 Carry（约 {ann_carry:+.2f}%/年），做多优先现货以消除资金费率摩擦。"

        return {
            "asset_class": norm_ac,
            "direction": norm_dir,
            "vetoed": False,
            "funding_annualized_pct": round(ann_funding, 4) if ann_funding is not None else None,
            "exchanges_used": exchanges_used,
            "annualized_carry_pct": ann_carry,
            "holding_horizon_days": horizon_days,
            "horizon_carry_pct": horizon_carry,
            "carry_to_target_ratio": carry_to_target,
            "carry_adjusted_rr_ratio": carry_adj_rr,
            "carry_adjusted_rr_ratio_raw": carry_adj_rr_raw,
            "expression_recommendation": expr_rec,
            "contract_guidance": guidance,
            "warnings": warnings,
        }

    # --- Equities & Macro ---
    _, _, _, eq_carry_adj_rr, eq_carry_adj_rr_raw = _finish_carry(0.0)
    return {
        "asset_class": norm_ac,
        "direction": norm_dir,
        "vetoed": False,
        "annualized_carry_pct": 0.0,
        "holding_horizon_days": horizon_days,
        "horizon_carry_pct": 0.0,
        "carry_to_target_ratio": 0.0 if exp_move is not None else None,
        "carry_adjusted_rr_ratio": eq_carry_adj_rr,
        "carry_adjusted_rr_ratio_raw": eq_carry_adj_rr_raw,
        "expression_recommendation": (
            "cash_equity_staggered_long"
            if norm_dir == "long"
            else (
                "us_equity_davis_double_kill_short"
                if norm_ac == "us_stock_or_etf"
                else "a_share_short_forbidden"
            )
        ),
        "contract_guidance": (
            "正股分批顺势建仓为主；临近财报窗口可评估领口/保护性看跌期权对冲，不碰二三线跟风标的。"
            if norm_dir == "long"
            else (
                "美股/行业 ETF 仅在高利率紧缩+远期盈利/CapEx证伪（戴维斯双杀）或强周期见顶反转、且日线与30min空头结构共振时顺势做空，须盯紧借券费与财报跳空风险。"
                if norm_ac == "us_stock_or_etf"
                else "A 股受限严格禁止做空（含对冲与配对空头腿），看空观点请转译为合规商品期货、外汇或海外 ETF 代理。"
            )
        ),
        "warnings": (
            ["美股做空须具备 Layer 3 戴维斯双杀或周期见顶 L1/L2 证据，严禁仅凭静态高 PE 或逆日线裸空。"]
            if (norm_ac == "us_stock_or_etf" and norm_dir == "short")
            else []
        ),
    }


# ---------------------------------------------------------------------------
# 3. Four-Quadrant Final Execution Gate (Fail-Closed)
# ---------------------------------------------------------------------------

CROWDED_EXPECTATION_GAP_WARNING = (
    "L3 提示当前一阶共识高度拥挤(crowded)，严禁在无 30min 精确确认结构时追高/追空"
)


def _summarize_expectation_gap(
    expectation_gap: dict[str, Any] | None = None,
    archive_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract normalized Layer-3 expectation_gap summary from explicit dict or archive state.json."""
    raw_eg: dict[str, Any] | None = None
    if isinstance(expectation_gap, dict):
        raw_eg = expectation_gap
    elif isinstance(archive_state, dict) and isinstance(archive_state.get("expectation_gap"), dict):
        raw_eg = archive_state["expectation_gap"]

    if not isinstance(raw_eg, dict):
        return {
            "crowding_assessment": "unknown",
            "priced_in_consensus": "",
            "our_variant_view": "",
            "leading_kpis_count": 0,
        }

    crowding = str(raw_eg.get("crowding_assessment") or raw_eg.get("crowding") or "unknown").strip().lower()
    if not crowding:
        crowding = "unknown"
    priced_in = str(raw_eg.get("priced_in_consensus") or "").strip()
    variant = str(raw_eg.get("our_variant_view") or raw_eg.get("variant_view") or "").strip()

    kpis_count = 0
    if isinstance(raw_eg.get("leading_kpis_count"), int) and not isinstance(raw_eg.get("leading_kpis_count"), bool):
        kpis_count = max(0, raw_eg["leading_kpis_count"])
    else:
        for list_key in ("leading_kpis", "leading_verifiable_kpis", "verifiable_leading_kpis", "kpis"):
            val = raw_eg.get(list_key)
            if isinstance(val, list):
                count = 0
                for item in val:
                    if isinstance(item, dict):
                        if any(str(v).strip() for v in item.values() if v is not None):
                            count += 1
                    elif isinstance(item, str):
                        if item.strip():
                            count += 1
                    elif item is not None:
                        count += 1
                kpis_count = count
                break

    return {
        "crowding_assessment": crowding,
        "priced_in_consensus": priced_in,
        "our_variant_view": variant,
        "leading_kpis_count": kpis_count,
    }


def evaluate_four_quadrant_gate(
    direction: str,
    asset_class: str,
    has_l1_l2_evidence: bool,
    pending_verifications_count: int = 0,
    thesis_falsified: bool = False,
    daily_alignment: dict[str, Any] | None = None,
    rr_ratio: float | None = None,
    min_rr: float | None = None,
    hedge_only: bool = False,
    is_pair_trade: bool = False,
    total_quantity: float | None = None,
    within_capital_limits: bool = True,
    upstream_errors: list[str] | None = None,
    pair_leg_verified: bool = False,
    carry_adjusted_rr_ratio: float | None = None,
    curve_stale_or_error: bool = False,
    us_short_thesis_verified: bool | None = None,
    research_direction: str | None = None,
    pair_leg_asset_class: str | None = None,
    pair_leg_short_thesis_verified: bool | None = None,
    archive_state: dict[str, Any] | None = None,
    expectation_gap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Enforce fail-closed Layer-4 decision gate across thesis, direction, alignment, sizing, capital, carry, and R:R."""
    norm_dir = str(direction or "").strip().lower()
    if norm_dir == "pair":
        is_pair_trade = True
    elif norm_dir not in VALID_DIRECTIONS:
        raise ValueError(f"direction must be 'long', 'short', or 'pair', got {direction!r}")

    norm_ac = str(asset_class or "").strip().lower()
    if norm_ac not in VALID_ASSET_CLASSES:
        raise ValueError(f"Unsupported asset_class {asset_class!r}")

    norm_pair_leg_ac: str | None = None
    if pair_leg_asset_class is not None:
        raw_pl_ac = str(pair_leg_asset_class).strip().lower()
        if raw_pl_ac:
            if raw_pl_ac not in VALID_ASSET_CLASSES:
                raise ValueError(f"Unsupported pair_leg_asset_class {pair_leg_asset_class!r}")
            norm_pair_leg_ac = raw_pl_ac

    norm_research_dir: str | None = None
    if research_direction is not None:
        if not isinstance(research_direction, str):
            raise ValueError(
                f"research_direction must be one of {sorted(VALID_RESEARCH_DIRECTIONS)} or None, "
                f"got {research_direction!r}"
            )
        raw_rd = research_direction.strip().lower()
        if raw_rd:
            if raw_rd not in VALID_RESEARCH_DIRECTIONS:
                raise ValueError(
                    f"research_direction must be one of {sorted(VALID_RESEARCH_DIRECTIONS)} or None, "
                    f"got {research_direction!r}"
                )
            norm_research_dir = raw_rd

    direction_aligned: bool | None = None
    direction_conflict = False
    research_direction_pending = False
    research_direction_pair_mismatch = False
    if norm_research_dir is not None:
        if norm_research_dir == "neutral":
            direction_aligned = False
            research_direction_pending = True
        elif norm_research_dir == "pair":
            if is_pair_trade or norm_dir == "pair":
                direction_aligned = True
            else:
                direction_aligned = False
                research_direction_pair_mismatch = True
        elif norm_dir in VALID_DIRECTIONS:
            if norm_research_dir == norm_dir:
                direction_aligned = True
            else:
                direction_aligned = False
                direction_conflict = True
        else:
            direction_aligned = True

    if (
        isinstance(pending_verifications_count, bool)
        or not isinstance(pending_verifications_count, int)
        or pending_verifications_count < 0
    ):
        raise ValueError(
            f"pending_verifications_count must be a non-negative int, got {pending_verifications_count!r}"
        )
    eff_min_rr = (
        max(1.5, _load_applied_l4_override("l4.min_rr_floor", 2.5)) if min_rr is None else min_rr
    )
    min_rr_val = _require_finite_float(eff_min_rr, "min_rr", positive=True)
    rr_val = _require_finite_float(rr_ratio, "rr_ratio", non_negative=True) if rr_ratio is not None else None
    carry_adj_rr_val = (
        _require_finite_float(carry_adjusted_rr_ratio, "carry_adjusted_rr_ratio")
        if carry_adjusted_rr_ratio is not None
        else None
    )
    qty_val = (
        _require_finite_float(total_quantity, "total_quantity", non_negative=True)
        if total_quantity is not None
        else None
    )
    up_errors = [str(e).strip() for e in (upstream_errors or []) if str(e).strip()]
    if curve_stale_or_error and "curve_stale_or_error" not in up_errors:
        up_errors.append("curve_stale_or_error")

    alignment_dict = daily_alignment if isinstance(daily_alignment, dict) else None
    alignment_status = str(alignment_dict.get("alignment_status") or "").strip() if alignment_dict else ""
    daily_bias = str(alignment_dict.get("daily_bias") or "").strip().lower() if alignment_dict else ""
    intraday_action = str(alignment_dict.get("intraday_action") or "").strip().lower() if alignment_dict else ""
    intra_sig_meta = (
        alignment_dict.get("intraday_signal_meta")
        if isinstance(alignment_dict, dict) and isinstance(alignment_dict.get("intraday_signal_meta"), dict)
        else None
    )
    intraday_stroke_end_weakening = bool(
        (isinstance(alignment_dict, dict) and alignment_dict.get("intraday_stroke_end_weakening") is True)
        or (intra_sig_meta is not None and intra_sig_meta.get("stroke_end_weakening") is True)
    )
    intra_explicitly_unconfirmed = bool(
        intra_sig_meta is not None and intra_sig_meta.get("confirmed") is False
    )

    eg_summary = _summarize_expectation_gap(
        expectation_gap=expectation_gap,
        archive_state=archive_state,
    )
    crowding_assessment = eg_summary["crowding_assessment"]
    is_crowded = crowding_assessment == "crowded"
    gate_warnings: list[str] = [CROWDED_EXPECTATION_GAP_WARNING] if is_crowded else []

    # Fail-closed dual-timeframe verification: ALL THREE fields must be explicitly present & aligned
    # and 30min MUST NOT have an active Lesson-11 same-direction stroke-end weakening warning.
    if norm_dir in VALID_DIRECTIONS:
        daily_bias_matches = bool(daily_bias) and (daily_bias == norm_dir)
        intraday_action_matches = bool(intraday_action) and (intraday_action == f"entry_{norm_dir}")
    else:
        daily_bias_matches = daily_bias in VALID_DIRECTIONS
        intraday_action_matches = bool(daily_bias) and (intraday_action == f"entry_{daily_bias}")

    alignment_verified = (
        alignment_dict is not None
        and alignment_status == "aligned_trigger"
        and daily_bias_matches
        and intraday_action_matches
        and not intraday_stroke_end_weakening
        and not (is_crowded and intra_explicitly_unconfirmed)
    )
    sizing_ok = (qty_val is not None and qty_val > 0) and bool(within_capital_limits)

    primary_is_a_share_short = (norm_ac == "a_share" and norm_dir == "short")
    pair_leg_is_a_share_short = (is_pair_trade and norm_dir == "long" and norm_pair_leg_ac == "a_share")
    has_a_share_short_leg = primary_is_a_share_short or pair_leg_is_a_share_short

    primary_is_us_short = (norm_ac == "us_stock_or_etf" and norm_dir == "short")
    pair_leg_is_us_short = (is_pair_trade and norm_dir == "long" and norm_pair_leg_ac == "us_stock_or_etf")
    primary_us_short_ok = (not primary_is_us_short) or (us_short_thesis_verified is True)
    pair_leg_us_short_ok = (not pair_leg_is_us_short) or (pair_leg_short_thesis_verified is True)

    checks = {
        "thesis_falsified": bool(thesis_falsified),
        "equity_short_allowed": not has_a_share_short_leg,
        "us_short_thesis_verified": us_short_thesis_verified if primary_is_us_short else None,
        "pair_leg_asset_class": norm_pair_leg_ac if is_pair_trade else None,
        "pair_leg_short_thesis_verified": pair_leg_short_thesis_verified if pair_leg_is_us_short else None,
        "research_direction": norm_research_dir,
        "direction_aligned": direction_aligned,
        "crowding_assessment": crowding_assessment,
        "upstream_errors": up_errors,
        "curve_stale_or_error": bool(curve_stale_or_error),
        "upstream_ok": len(up_errors) == 0,
        "total_quantity": qty_val,
        "within_capital_limits": bool(within_capital_limits),
        "sizing_ok": sizing_ok,
        "has_l1_l2_evidence": bool(has_l1_l2_evidence),
        "pending_verifications_ok": pending_verifications_count < 2,
        "pair_leg_verified": bool(pair_leg_verified) if is_pair_trade else None,
        "daily_alignment_status": alignment_status or None,
        "daily_bias": daily_bias or None,
        "intraday_action": intraday_action or None,
        "intraday_stroke_end_weakening": intraday_stroke_end_weakening,
        "alignment_verified": alignment_verified,
        "rr_ratio": round(rr_val, 4) if rr_val is not None else None,
        "rr_ratio_raw": rr_val,
        "carry_adjusted_rr_ratio": round(carry_adj_rr_val, 4) if carry_adj_rr_val is not None else None,
        "carry_adjusted_rr_ratio_raw": carry_adj_rr_val,
        "min_rr": min_rr_val,
        "rr_ok": (rr_val >= min_rr_val) if rr_val is not None else False,
        "carry_adjusted_rr_ok": (carry_adj_rr_val >= min_rr_val) if carry_adj_rr_val is not None else None,
    }

    def _gate_result(decision: str, actionable: bool, reasons_list: list[str]) -> dict[str, Any]:
        eff_reasons = list(reasons_list)
        if (
            is_crowded
            and not actionable
            and not alignment_verified
            and decision.startswith("watchlist")
            and CROWDED_EXPECTATION_GAP_WARNING not in eff_reasons
        ):
            eff_reasons.append(CROWDED_EXPECTATION_GAP_WARNING)
        return {
            "decision": decision,
            "actionable": actionable,
            "direction": norm_dir,
            "asset_class": norm_ac,
            "research_direction": norm_research_dir,
            "direction_aligned": direction_aligned,
            "reason": "；".join(eff_reasons),
            "reasons": eff_reasons,
            "warnings": list(gate_warnings),
            "expectation_gap_summary": eg_summary,
            "checks": checks,
        }

    if thesis_falsified:
        return _gate_result("rejected", False, ["核心研究论点已被 L1 硬证据证伪，四象限终裁否决"])

    if has_a_share_short_leg:
        return _gate_result("rejected", False, ["A 股受限严格仅做多，无条件禁止直接做空（含对冲与配对空头腿）"])

    if direction_conflict:
        return _gate_result(
            "rejected_direction_conflict",
            False,
            [
                (
                    "第三层研究方向与拟执行方向冲突，请先在研报档案复核结论"
                    f"（档案研究方向：{norm_research_dir}，拟执行方向：{norm_dir}）"
                )
            ],
        )

    if up_errors:
        return _gate_result(
            "watchlist_upstream_error",
            False,
            [f"上游行情/缠论/曲线抓取存在异常（{len(up_errors)} 项），默认拒批以防脏数据误触发：{'；'.join(up_errors)}"],
        )

    if (qty_val is not None and qty_val <= 0) or not within_capital_limits:
        reasons_cap: list[str] = []
        if qty_val is not None and qty_val <= 0:
            reasons_cap.append("风控/资金约束下可执行数量归零（严禁向上取整突破预算）")
        if not within_capital_limits:
            reasons_cap.append("预计保证金或名义杠杆超出账户资金上限")
        return _gate_result("rejected_sizing_or_capital", False, reasons_cap)

    neutral_msg = "研报档案研究方向仍为中性（neutral），请先在「研报档案」明确做多/做空方向后再执行建仓"
    evidence_reasons: list[str] = []
    if not has_l1_l2_evidence:
        evidence_reasons.append("缺少 L1/L2 一手硬证据支撑，禁止直接放行建仓")
    if not primary_us_short_ok:
        evidence_reasons.append(
            "美股做空须经第三层研究裁决为看空（戴维斯双杀或周期见顶反转，direction_bias=short），当前档案尚未确认看空裁决，先入观察池"
        )
    if not pair_leg_us_short_ok:
        evidence_reasons.append(
            "配对反向美股空头腿须经第三层研究裁决为看空（L1/L2 证据 + direction_bias=short），当前反向腿档案尚未确认看空裁决，先入观察池"
        )
    if pending_verifications_count >= 2:
        evidence_reasons.append(f"尚有 {pending_verifications_count} 项关键核验未完成（>=2 项），先入观察池")
    if evidence_reasons:
        if research_direction_pending:
            evidence_reasons.append(neutral_msg)
        return _gate_result("watchlist", False, evidence_reasons)

    if research_direction_pending:
        return _gate_result("watchlist_research_pending", False, [neutral_msg])

    if research_direction_pair_mismatch:
        return _gate_result(
            "watchlist_research_pending",
            False,
            ["研报档案研究方向为配对（pair），请勾选同板块多空配对或在「研报档案」明确单边方向后再执行建仓"],
        )

    if is_pair_trade and not pair_leg_verified:
        return _gate_result(
            "watchlist_pair_incomplete",
            False,
            ["同板块配对交易需同时完成多/空双腿验证（pair_leg_verified=True），严禁凭单腿参数放行配对"],
        )

    if alignment_dict is None or not alignment_status:
        return _gate_result(
            "watchlist_unverified",
            False,
            ["缺少日线定方向 + 30min 缠论触发对齐验证（daily_alignment 缺失），默认拒绝放行"],
        )

    if alignment_status == "daily_opposes_direction":
        return _gate_result("watchlist", False, ["日线方向相反，严禁逆日线接飞刀/逆势硬扛"])

    if alignment_status in {"daily_ok_wait_30m", "neutral_wait"}:
        msg = (
            "日线方向确认，等待 30min 缠论结构诞生入场点，减少日线噪点浮亏"
            if alignment_status == "daily_ok_wait_30m"
            else "日线结构尚处中性震荡，继续等待日线方向与 30min 缠论结构共振"
        )
        return _gate_result("watchlist_wait_30m", False, [msg])

    if alignment_status == "data_quality_degraded":
        return _gate_result(
            "watchlist_data_quality_degraded",
            False,
            ["行情数据质量降级（高比例无波幅结算平K或异常坏点），严禁自动放行开仓，请切换同板块高流动性主力合约验证"],
        )

    if intraday_stroke_end_weakening:
        return _gate_result(
            "watchlist_wait_30m",
            False,
            ["30min 缠论已触发第11课反向K线破位/笔结束走弱警戒，与哨兵风控口径一致暂不放行建仓，等待 30min 结构重塑"],
        )

    if is_crowded and intra_explicitly_unconfirmed:
        return _gate_result(
            "watchlist_wait_30m",
            False,
            [CROWDED_EXPECTATION_GAP_WARNING],
        )

    if alignment_status != "aligned_trigger":
        return _gate_result(
            "watchlist_unverified",
            False,
            [f"未识别或未确认的日线/30min 对齐状态 {alignment_status!r}（仅 'aligned_trigger' 可放行），默认转入待核验观察池"],
        )

    if not daily_bias_matches or not intraday_action_matches:
        return _gate_result(
            "watchlist_unverified",
            False,
            [
                (
                    f"大小级别对齐方向缺失或与交易方向不一致：daily_bias={daily_bias or 'MISSING'}, "
                    f"intraday_action={intraday_action or 'MISSING'}, 计划方向={norm_dir}（必须三项齐全且一致）"
                )
            ],
        )

    def _fmt_rr_below(val: float, threshold: float, default_dp: int = 2) -> str:
        formatted = f"{val:.{default_dp}f}"
        if val < threshold and float(formatted) >= threshold:
            for dp in (4, 6, 8, 12):
                if dp <= default_dp:
                    continue
                cand = f"{val:.{dp}f}".rstrip("0").rstrip(".")
                if float(cand) < threshold:
                    return cand
            return repr(val)
        return formatted

    if rr_val is None:
        return _gate_result(
            "watchlist_missing_rr",
            False,
            [f"缺少明确目标位与盈亏比（rr_ratio=None），无法核验盈亏比 >= {min_rr_val:.2f}，默认拒绝放行"],
        )

    if rr_val < min_rr_val:
        rr_txt = _fmt_rr_below(rr_val, min_rr_val, default_dp=2)
        return _gate_result(
            "watchlist_poor_rr",
            False,
            [f"30min 紧凑止损下盈亏比 {rr_txt} 低于最低门槛 {min_rr_val:.2f}，等待更优入场位"],
        )

    if carry_adj_rr_val is not None and carry_adj_rr_val < min_rr_val:
        carry_txt = _fmt_rr_below(carry_adj_rr_val, min_rr_val, default_dp=4)
        return _gate_result(
            "watchlist_poor_carry_adjusted_rr",
            False,
            [
                (
                    f"计入展期/Carry 成本后的调整盈亏比 {carry_txt} 低于最低门槛 {min_rr_val:.2f} "
                    f"（名义盈亏比 {rr_val:.2f}），建议切换远月合约、熊/牛市价差或等待更佳 30min 入场位"
                )
            ],
        )

    if qty_val is None:
        return _gate_result(
            "watchlist_missing_sizing",
            False,
            ["缺少明确算仓数量（total_quantity=None），无法核验风险预算与最小交易手数，默认拒绝放行"],
        )

    if is_pair_trade:
        return _gate_result("pair_trade", True, ["同板块多空配对四象限与双腿核验全部通过，按配对风险预算执行"])
    if norm_dir == "long":
        return _gate_result("actionable_long", True, ["第三层 L1/L2 论据、日线方向、30min 触发与盈亏比全部通过，放行做多"])
    return _gate_result("actionable_short", True, ["第三层 L1/L2 论据、日线方向、30min 触发与盈亏比全部通过，放行做空"])


# ---------------------------------------------------------------------------
# 4. Risk + Capital/Margin + Leverage Position Sizing & Exact Tranche Splitter
# ---------------------------------------------------------------------------

def _hamilton_split(total_units: int, weights: tuple[float, ...]) -> list[int]:
    """Deterministically split integer units across normalized Decimal weights with exact sum == total_units."""
    if total_units <= 0:
        return [0 for _ in weights]
    dec_weights = [Decimal(str(w)) for w in weights]
    w_sum = sum(dec_weights, Decimal(0))
    raw = [(Decimal(total_units) * w) / w_sum for w in dec_weights]
    base = [int(x.to_integral_value(rounding=ROUND_FLOOR)) for x in raw]
    remainder = total_units - sum(base)
    if remainder > 0:
        order = sorted(range(len(weights)), key=lambda i: (-(raw[i] - base[i]), i))
        for idx in order[:remainder]:
            base[idx] += 1
    return base


def _split_steps_across_tranches(
    total_steps: int,
    min_steps: int,
    weights: tuple[float, ...],
) -> list[int]:
    """Split integer lot-step units across tranches so EVERY non-zero tranche >= min_steps,
    tranche 1 >= min_steps (whenever total_steps >= min_steps), and sum(result) == total_steps ALWAYS.
    """
    n = len(weights)
    if total_steps <= 0 or total_steps < min_steps:
        return [0 for _ in range(n)]

    # 1. Try direct proportional Hamilton split first
    direct = _hamilton_split(total_steps, weights)
    if direct[0] >= min_steps and all((x == 0 or x >= min_steps) for x in direct):
        return direct

    # 2. Collapse to the maximum executable number of active tranches (1..min(n, total_steps // min_steps))
    max_active = max(1, min(n, total_steps // min_steps))
    if max_active == 1:
        return [total_steps] + [0] * (n - 1)

    active_weights = weights[:max_active]
    active_prop = _hamilton_split(total_steps, active_weights)
    if all(x >= min_steps for x in active_prop):
        return active_prop + [0] * (n - max_active)

    # 3. Guarantee min_steps floor for each active tranche, distribute remaining surplus proportionally
    surplus = total_steps - max_active * min_steps
    surplus_split = _hamilton_split(surplus, active_weights)
    return [min_steps + s for s in surplus_split] + [0] * (n - max_active)


def _decimal_to_plain_str(val: Decimal) -> str:
    """Format a Decimal without scientific notation or redundant trailing zeros."""
    if val == 0:
        return "0"
    s = format(val.normalize(), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _lots_to_quantity_decimal(steps: int, lot_step: float) -> Decimal:
    return Decimal(steps) * Decimal(str(lot_step))


def _lots_to_quantity(steps: int, lot_step: float, fractional: bool) -> int | float:
    dec_qty = _lots_to_quantity_decimal(steps, lot_step)
    if not fractional:
        return int(dec_qty)
    return round(float(dec_qty), 8)


def calculate_position_plan(
    symbol: str,
    direction: str,
    entry_price: float,
    tactical_stop_30m: float,
    structural_stop_daily: float | None = None,
    target_price: float | None = None,
    account_equity: float = 1_000_000.0,
    account_currency: str = "USD",
    risk_budget_pct: float = 1.0,
    slot_risk_share: float = 1.0,
    tranche_weights: tuple[float, ...] | list[float] = (0.4, 0.4, 0.2),
    atr14_30m: float | None = None,
    atr14_daily: float | None = None,
    multiplier: float | None = None,
    margin_rate: float | None = None,
    fx_to_account: float | None = None,
    asset_class: str | None = None,
    max_margin_pct: float = 100.0,
    max_leverage: float | None = None,
    horizon_carry_pct: float | None = None,
    allow_equity_margin: bool = False,
    l1_conviction: str | None = None,
    l1_cycle_stage: str | None = None,
    macro_offense_posture: str | None = None,
    base_position_pct: float | None = None,
    max_position_pct: float | None = None,
    margin_of_safety: str | None = None,
) -> dict[str, Any]:
    """Calculate exact lot-safe position size bounded jointly by risk budget, margin cap, and leverage cap."""
    norm_dir = str(direction or "").strip().lower()
    if norm_dir not in VALID_DIRECTIONS:
        raise ValueError(f"direction must be 'long' or 'short', got {direction!r}")

    entry = _require_finite_float(entry_price, "entry_price", positive=True)
    stop_30m = _require_finite_float(tactical_stop_30m, "tactical_stop_30m", positive=True)
    equity = _require_finite_float(account_equity, "account_equity", positive=True)
    risk_pct = _require_finite_float(risk_budget_pct, "risk_budget_pct", positive=True)
    if risk_pct > 10.0:
        raise ValueError(f"risk_budget_pct must be <= 10.0, got {risk_budget_pct!r}")
    slot_share = _require_finite_float(slot_risk_share, "slot_risk_share", positive=True)
    if slot_share > 1.0:
        raise ValueError(f"slot_risk_share must be <= 1.0, got {slot_risk_share!r}")
    eff_max_margin_pct = _require_finite_float(max_margin_pct, "max_margin_pct", positive=True)
    if eff_max_margin_pct > 100.0:
        raise ValueError(f"max_margin_pct must be <= 100.0, got {max_margin_pct!r}")

    norm_mos = str(margin_of_safety or "").strip().lower()
    if norm_mos and norm_mos not in {"high", "medium", "low"}:
        raise ValueError(f"margin_of_safety must be 'high', 'medium', or 'low', got {margin_of_safety!r}")

    eff_base_pos_pct: float | None = None
    if base_position_pct is not None:
        eff_base_pos_pct = _require_finite_float(base_position_pct, "base_position_pct", positive=True)
        if eff_base_pos_pct > 100.0:
            raise ValueError(f"base_position_pct must be <= 100.0, got {base_position_pct!r}")
    elif norm_mos:
        eff_base_pos_pct = {"high": 22.0, "medium": 14.0, "low": 8.0}[norm_mos]

    eff_max_pos_pct: float | None = None
    if max_position_pct is not None:
        eff_max_pos_pct = _require_finite_float(max_position_pct, "max_position_pct", positive=True)
        if eff_max_pos_pct > 100.0:
            raise ValueError(f"max_position_pct must be <= 100.0, got {max_position_pct!r}")
    elif eff_base_pos_pct is not None:
        eff_max_pos_pct = max(35.0, eff_base_pos_pct)

    if eff_base_pos_pct is not None and eff_max_pos_pct is not None and eff_base_pos_pct > eff_max_pos_pct:
        eff_max_pos_pct = eff_base_pos_pct

    if norm_dir == "long" and not (entry > stop_30m):
        raise ValueError(f"Long position requires entry_price ({entry}) > tactical_stop_30m ({stop_30m})")
    if norm_dir == "short" and not (entry < stop_30m):
        raise ValueError(f"Short position requires entry_price ({entry}) < tactical_stop_30m ({stop_30m})")

    stop_daily: float | None = None
    if structural_stop_daily is not None:
        stop_daily = _require_finite_float(structural_stop_daily, "structural_stop_daily", positive=True)
        if norm_dir == "long" and not (stop_daily < entry):
            raise ValueError(f"Long structural_stop_daily ({stop_daily}) must be < entry_price ({entry})")
        if norm_dir == "short" and not (stop_daily > entry):
            raise ValueError(f"Short structural_stop_daily ({stop_daily}) must be > entry_price ({entry})")

    target: float | None = None
    if target_price is not None:
        target = _require_finite_float(target_price, "target_price", positive=True)
        if norm_dir == "long" and not (target > entry):
            raise ValueError(f"Long target_price ({target}) must be > entry_price ({entry})")
        if norm_dir == "short" and not (target < entry):
            raise ValueError(f"Short target_price ({target}) must be < entry_price ({entry})")

    if not tranche_weights:
        raise ValueError("tranche_weights must be a non-empty sequence")
    weights = tuple(_require_finite_float(w, "tranche_weight", positive=True) for w in tranche_weights)
    if abs(sum(weights) - 1.0) > 1e-6:
        raise ValueError(f"tranche_weights must sum to 1.0 (within 1e-6), got sum={sum(weights):.8f}")

    atr_30m = _require_finite_float(atr14_30m, "atr14_30m", positive=True) if atr14_30m is not None else None
    atr_d = _require_finite_float(atr14_daily, "atr14_daily", positive=True) if atr14_daily is not None else None
    carry_hor = (
        _require_finite_float(horizon_carry_pct, "horizon_carry_pct")
        if horizon_carry_pct is not None
        else None
    )

    spec = get_contract_spec(symbol, asset_class=asset_class)
    if multiplier is not None:
        eff_mult = _require_finite_float(multiplier, "multiplier", positive=True)
    else:
        if not spec.get("known_spec") or spec.get("multiplier") is None:
            raise ValueError(
                f"Unknown contract specification for {symbol!r} (asset_class={spec['asset_class']}); "
                "pass exchange-suffixed symbol or explicit --multiplier / multiplier instead of guessing."
            )
        eff_mult = float(spec["multiplier"])

    if margin_rate is not None:
        eff_margin = _require_finite_float(margin_rate, "margin_rate", positive=True)
        if eff_margin > 1.0:
            raise ValueError(f"margin_rate must be <= 1.0, got {margin_rate!r}")
    else:
        eff_margin = float(spec["margin_rate"]) if spec.get("margin_rate") is not None else 1.0

    # Cross-currency FX protection: fail closed when quote_currency != account_currency and fx_to_account omitted
    acct_ccy = (account_currency or "").strip().upper()
    fx_rate = resolve_fx_to_account(spec, acct_ccy, fx_to_account)
    quote_ccy = str(spec.get("quote_currency") or spec.get("currency") or "").strip().upper()

    # Leverage cap: default 1.0x for cash equities, unbounded (None) for margin derivatives unless specified
    if max_leverage is not None:
        eff_max_leverage: float | None = _require_finite_float(max_leverage, "max_leverage", positive=True)
    elif spec["asset_class"] in {"us_stock_or_etf", "a_share"}:
        eff_max_leverage = 1.0
    else:
        eff_max_leverage = None

    # Cash-equity margin/leverage guard: forbid implicit margin_rate < 1.0 or max_leverage > 1.0
    if (
        spec["asset_class"] in {"us_stock_or_etf", "a_share"}
        and (eff_margin < 1.0 or (eff_max_leverage is not None and eff_max_leverage > 1.0))
        and not allow_equity_margin
    ):
        raise ValueError(
            "equity_margin_forbidden: 现金股票严禁隐式使用 margin_rate < 1.0 或 max_leverage > 1.0，"
            "若确需融资请显式传 allow_equity_margin=True / --allow-equity-margin"
        )

    min_order_qty = spec["min_order_qty"]
    lot_step = spec["lot_step"]
    fractional = bool(spec["fractional"])

    base_sizing_mode = "logic_position_pct" if eff_base_pos_pct is not None else "risk_budget"
    base_notional_budget = (
        equity * (eff_base_pos_pct / 100.0) * slot_share if eff_base_pos_pct is not None else None
    )
    max_position_notional_cap = (
        equity * (eff_max_pos_pct / 100.0) * slot_share if eff_max_pos_pct is not None else None
    )

    risk_budget_amount = equity * (risk_pct / 100.0) * slot_share
    margin_budget_amount = equity * (eff_max_margin_pct / 100.0)
    leverage_budget_amount = (equity * eff_max_leverage) if eff_max_leverage is not None else None

    # Enforce 6-decimal ledger persistence precision up front so sizing, R:R, and gate agree bit-for-bit with serialized output.
    entry_r = round(entry, 6)
    stop_30m_r = round(stop_30m, 6)
    stop_precision_collapsed = not (
        entry_r > 0
        and stop_30m_r > 0
        and ((norm_dir == "long" and entry_r > stop_30m_r) or (norm_dir == "short" and entry_r < stop_30m_r))
    )

    # Quantize down to exact valid order quantity: 0 or (min_order_qty + k * lot_step)
    dec_min = Decimal(str(min_order_qty))
    dec_step = Decimal(str(lot_step))
    min_steps = int((dec_min / dec_step).to_integral_value())

    notional_per_unit_account = entry_r * eff_mult * fx_rate
    margin_per_unit_account = notional_per_unit_account * eff_margin

    entry_dec = Decimal(str(entry_r))
    stop_30m_dec = Decimal(str(stop_30m_r))
    stop_dist_30m_dec = Decimal(0) if stop_precision_collapsed else abs(entry_dec - stop_30m_dec)

    if stop_precision_collapsed:
        stop_distance_30m = 0.0
        stop_distance_30m_pct = 0.0
        risk_per_unit_account = 0.0
        single_lot_risk_amount = 0.0
        max_qty_by_risk = 0.0
        max_qty_by_margin = (margin_budget_amount / margin_per_unit_account) if margin_per_unit_account > 0 else 0.0
        max_qty_by_leverage = (
            ((leverage_budget_amount / notional_per_unit_account) if notional_per_unit_account > 0 else 0.0)
            if leverage_budget_amount is not None
            else None
        )
        total_steps = 0
    else:
        stop_distance_30m = float(stop_dist_30m_dec)
        stop_distance_30m_pct = float((stop_dist_30m_dec / entry_dec) * Decimal(100))
        risk_per_unit_account = stop_distance_30m * eff_mult * fx_rate
        single_lot_risk_amount = risk_per_unit_account * float(min_order_qty)

        # Joint sizing caps: logic base position % (when set) OR risk budget, plus margin/cash cap and leverage cap
        max_qty_by_risk = risk_budget_amount / risk_per_unit_account
        max_qty_by_base_pos = (
            (base_notional_budget / notional_per_unit_account)
            if (base_notional_budget is not None and notional_per_unit_account > 0)
            else None
        )
        max_qty_by_margin = margin_budget_amount / margin_per_unit_account
        max_qty_by_leverage = (
            (leverage_budget_amount / notional_per_unit_account)
            if leverage_budget_amount is not None
            else None
        )

        primary_qty_cap = max_qty_by_base_pos if max_qty_by_base_pos is not None else max_qty_by_risk
        cap_candidates = [primary_qty_cap, max_qty_by_margin]
        if max_qty_by_leverage is not None:
            cap_candidates.append(max_qty_by_leverage)
        effective_raw_qty = min(cap_candidates)

        if effective_raw_qty + 1e-12 < float(min_order_qty):
            total_steps = 0
        else:
            k_steps = math.floor(((effective_raw_qty - float(min_order_qty)) / float(lot_step)) + 1e-12)
            total_steps = (min_steps + k_steps) if k_steps >= 0 else 0

        def _steps_exceed_any_cap(steps_val: int) -> bool:
            if steps_val <= 0:
                return False
            q = float(_lots_to_quantity(steps_val, lot_step, fractional))
            if base_notional_budget is not None:
                if q * notional_per_unit_account > base_notional_budget * (1.0 + 1e-9):
                    return True
            elif q * risk_per_unit_account > risk_budget_amount * (1.0 + 1e-9):
                return True
            if q * margin_per_unit_account > margin_budget_amount * (1.0 + 1e-9):
                return True
            return bool(
                leverage_budget_amount is not None
                and q * notional_per_unit_account > leverage_budget_amount * (1.0 + 1e-9)
            )

        while total_steps > 0 and _steps_exceed_any_cap(total_steps):
            total_steps -= 1
            if total_steps < min_steps:
                total_steps = 0

    total_qty_dec = _lots_to_quantity_decimal(total_steps, lot_step)
    total_quantity = _lots_to_quantity(total_steps, lot_step, fractional)
    total_quantity_str = _decimal_to_plain_str(total_qty_dec)
    actual_risk_amount = 0.0 if stop_precision_collapsed else (float(total_qty_dec) * risk_per_unit_account)
    actual_risk_pct = (actual_risk_amount / equity) * 100.0
    notional_value_quote = 0.0 if stop_precision_collapsed else (float(total_qty_dec) * entry_r * eff_mult)
    notional_value_account = notional_value_quote * fx_rate
    estimated_margin_account = notional_value_account * eff_margin
    margin_pct_of_equity = (estimated_margin_account / equity) * 100.0

    within_capital_limits = (
        estimated_margin_account <= margin_budget_amount + 1e-6
        and (leverage_budget_amount is None or notional_value_account <= leverage_budget_amount + 1e-6)
    )

    warnings: list[str] = []
    oversized_single_lot = (total_steps == 0) and (not stop_precision_collapsed)
    if stop_precision_collapsed:
        sizing_binding_constraint = "stop_precision_collapsed"
        warnings.append(
            f"入场价 ({entry_r}) 与 30min 战术止损价 ({stop_30m_r}) 在 6 位记账精度下重合或无严格保护空间，"
            "可执行数量归零并禁止开仓。"
        )
    elif oversized_single_lot:
        sizing_binding_constraint = "oversized_single_lot"
        if max_qty_by_risk + 1e-12 < float(min_order_qty):
            warnings.append(
                f"最小交易单位（min_order_qty = {min_order_qty}）单笔风险 {single_lot_risk_amount:,.2f} "
                f"已超过本次风险预算 {risk_budget_amount:,.2f}，严禁向上取整突破风控，数量归零（放弃或换更小合约/收紧30min止损）。"
            )
        else:
            warnings.append(
                f"最小交易单位（min_order_qty = {min_order_qty}）所需保证金/名义价值超过账户资金/杠杆上限，"
                "严禁突破资金约束，数量归零。"
            )
    else:
        if max_qty_by_leverage is not None and max_qty_by_leverage < max_qty_by_risk - 1e-9 and max_qty_by_leverage < max_qty_by_margin - 1e-9:
            sizing_binding_constraint = "leverage_cap"
            warnings.append(
                f"仓位受最大杠杆上限（{eff_max_leverage:.2f}x）约束截断至 {total_quantity}，低于风控预算理论数量 {max_qty_by_risk:,.2f}。"
            )
        elif max_qty_by_margin < max_qty_by_risk - 1e-9:
            sizing_binding_constraint = "margin_cap"
            warnings.append(
                f"仓位受保证金/现金上限（{eff_max_margin_pct:.1f}% 权益）约束截断至 {total_quantity}，低于风控预算理论数量 {max_qty_by_risk:,.2f}。"
            )
        else:
            sizing_binding_constraint = "risk_budget"

    if margin_pct_of_equity > 50.0:
        warnings.append(
            f"预计保证金/资金占用达账户权益 {margin_pct_of_equity:.1f}%，注意流动性与组合保证金压力。"
        )

    stop_daily_out: float | None = None
    if stop_daily is not None:
        sd_r = round(stop_daily, 6)
        if sd_r > 0 and ((norm_dir == "long" and sd_r < entry_r) or (norm_dir == "short" and sd_r > entry_r)):
            stop_daily_out = sd_r
        else:
            warnings.append(
                f"日线结构止损 ({sd_r}) 与入场价 ({entry_r}) 在 6 位记账精度下无严格保护空间，已省略该日线止损输出。"
            )

    rr_ratio: float | None = None
    rr_ratio_raw: float | None = None
    expected_move_pct: float | None = None
    carry_adjusted_rr_ratio: float | None = None
    carry_adjusted_rr_ratio_raw: float | None = None
    target_out: float | None = None
    if target is not None:
        target_r = round(target, 6)
        target_precision_ok = (
            target_r > 0
            and entry_r > 0
            and (
                (norm_dir == "long" and target_r > entry_r)
                or (norm_dir == "short" and target_r < entry_r)
            )
        )
        if target_precision_ok:
            target_out = target_r
            entry_frac = Fraction(str(entry_r))
            stop_dist_frac = Fraction(0) if stop_precision_collapsed else abs(entry_frac - Fraction(str(stop_30m_r)))
            reward_dist_frac = abs(Fraction(str(target_r)) - entry_frac)
            rr_ratio_frac = (
                (reward_dist_frac / stop_dist_frac)
                if (not stop_precision_collapsed and stop_dist_frac > 0)
                else Fraction(0)
            )
            rr_ratio_raw = _fraction_to_raw_float_preserving_bound(rr_ratio_frac)
            rr_ratio = round(rr_ratio_raw, 4)
            expected_move_pct_frac = (reward_dist_frac / entry_frac) * Fraction(100)
            expected_move_pct = round(float(expected_move_pct_frac), 4)
            if carry_hor is not None:
                if not stop_precision_collapsed and stop_dist_frac > 0:
                    carry_hor_frac = Fraction(str(carry_hor))
                    carry_adj_frac = (
                        rr_ratio_frac
                        if carry_hor_frac == 0
                        else rr_ratio_frac + (carry_hor_frac * entry_frac) / (stop_dist_frac * Fraction(100))
                    )
                    carry_adjusted_rr_ratio_raw = _fraction_to_raw_float_preserving_bound(carry_adj_frac)
                else:
                    carry_adjusted_rr_ratio_raw = 0.0
                carry_adjusted_rr_ratio = round(carry_adjusted_rr_ratio_raw, 4)
        else:
            warnings.append(
                f"目标价 ({target_r}) 在 6 位记账精度下 <= 0 或未位于入场价 ({entry_r}) 盈利侧，已省略无效目标价并将盈亏比归零。"
            )
            rr_ratio = 0.0
            rr_ratio_raw = 0.0
            expected_move_pct = 0.0
            if carry_hor is not None:
                carry_adjusted_rr_ratio = 0.0
                carry_adjusted_rr_ratio_raw = 0.0

    daily_structural_risk_amount: float | None = None
    daily_vs_30m_risk_ratio: float | None = None
    noise_risk_saved_amount: float | None = None
    if stop_daily_out is not None and not stop_precision_collapsed and stop_distance_30m > 0:
        stop_distance_daily = abs(entry_r - stop_daily_out)
        daily_structural_risk_amount = round(float(total_quantity) * stop_distance_daily * eff_mult * fx_rate, 2)
        daily_vs_30m_risk_ratio = round(stop_distance_daily / stop_distance_30m, 4)
        noise_risk_saved_amount = round(max(0.0, daily_structural_risk_amount - actual_risk_amount), 2)
        if stop_distance_daily < stop_distance_30m:
            warnings.append("日线结构止损距窄于 30min 战术止损距，请核对两级缠论止损锚点是否正确。")

    be_lock_r = _load_applied_l4_override("l4.be_lock_trigger_r", 1.0)
    pyramid_r = _load_applied_l4_override("l4.pyramid_trigger_r", 1.5)
    giveback_cap_ratio = _load_applied_l4_override("l4.pyramid_cushion_giveback_cap", 0.65)
    pyramid_max_units = _load_applied_l4_override("l4.pyramid_max_units", 3.0)
    handover_r = _load_applied_l4_override("l4.main_wave_handover_r", 2.0)
    stop_atr_min = _load_applied_l4_override("l4.stop_atr30m_min_band", 0.5)

    stop_vs_atr30m: float | None = None
    if atr_30m is not None and not stop_precision_collapsed:
        stop_vs_atr30m = round(stop_distance_30m / atr_30m, 4)
        if stop_vs_atr30m < stop_atr_min:
            warnings.append(f"30min 止损距仅 {stop_vs_atr30m:.2f}x ATR(30m)，过窄易被盘中噪点扫损。")
        elif stop_vs_atr30m > 3.5:
            warnings.append(f"30min 止损距达 {stop_vs_atr30m:.2f}x ATR(30m)，偏宽，可等待回踩更优 30min 分型。")

    stop_vs_atr_daily: float | None = None
    if atr_d is not None and not stop_precision_collapsed:
        stop_vs_atr_daily = round(stop_distance_30m / atr_d, 4)

    tranche_steps = _split_steps_across_tranches(total_steps, min_steps, weights)
    tranches: list[dict[str, Any]] = []
    tranche_qty_dec_sum = Decimal(0)
    for idx, (w, t_steps) in enumerate(zip(weights, tranche_steps, strict=True), start=1):
        t_qty_dec = _lots_to_quantity_decimal(t_steps, lot_step)
        tranche_qty_dec_sum += t_qty_dec
        t_qty = _lots_to_quantity(t_steps, lot_step, fractional)
        rule = (
            "30min 缠论结构诞生精确买卖点首仓试探入场"
            if idx == 1
            else "仅允许浮盈确认后顺势加仓，严禁浮亏摊平"
        )
        tranches.append(
            {
                "tranche_index": idx,
                "weight": round(w, 4),
                "lots": t_steps,
                "quantity": t_qty,
                "quantity_str": _decimal_to_plain_str(t_qty_dec),
                "risk_amount": round(float(t_qty_dec) * risk_per_unit_account, 2),
                "notional_account": round(float(t_qty_dec) * entry_r * eff_mult * fx_rate, 2),
                "rule": rule,
            }
        )
    tranche_steps_sum = sum(tranche_steps)
    tranche_qty_sum_exact = (
        tranche_steps_sum == total_steps
        and tranche_qty_dec_sum == total_qty_dec
        and sum((Decimal(str(t["quantity"])) for t in tranches), Decimal(0)) == Decimal(str(total_quantity))
    )

    # 3-Stage Offensive Campaign Blueprint (1R Pilot -> +1.0R BE / +1.5R Zero-Principal-Risk Pyramid -> +2.0R Main-Wave Handover)
    offensive_campaign: dict[str, Any] | None = None
    if entry > 0 and abs(entry - stop_30m) > 0:
        unit_1r_dist = stop_distance_30m
        sign = 1.0 if norm_dir == "long" else -1.0
        if not stop_precision_collapsed and unit_1r_dist > 0:
            raw_be_price = entry_r + sign * be_lock_r * unit_1r_dist
            raw_pyr_price = entry_r + sign * pyramid_r * unit_1r_dist
            raw_mw_price = entry_r + sign * handover_r * unit_1r_dist

            breakeven_trigger_price = round(raw_be_price, 6) if raw_be_price > 0 else None
            pyramid_trigger_price = round(raw_pyr_price, 6) if raw_pyr_price > 0 else None
            main_wave_trigger_price = round(raw_mw_price, 6) if raw_mw_price > 0 else None
        else:
            breakeven_trigger_price = None
            pyramid_trigger_price = None
            main_wave_trigger_price = None

        split_pilot_qty: int | float = tranches[0]["quantity"] if tranches else (0.0 if fractional else 0)

        add_steps = 0
        prior_cushion = 0.0
        giveback_cap = 0.0
        added_leg_giveback_amount = 0.0

        if not stop_precision_collapsed and total_steps > 0 and pyramid_trigger_price is not None and pyramid_trigger_price > 0:
            pilot_qty = float(total_qty_dec)
            add_price = float(pyramid_trigger_price)
            prior_cushion = abs(add_price - entry_r) * pilot_qty * eff_mult * fx_rate
            giveback_cap = round(prior_cushion * giveback_cap_ratio, 2)

            if abs(add_price - entry_r) > 0:
                if prior_cushion > giveback_cap + 1e-12:
                    max_add_by_giveback = (pilot_qty * giveback_cap) / (prior_cushion - giveback_cap)
                else:
                    max_add_by_giveback = float("inf")

                add_unit_notional = add_price * eff_mult * fx_rate
                add_unit_margin = add_unit_notional * eff_margin
                max_add_margin_mark = (margin_budget_amount / add_unit_margin) - pilot_qty
                max_add_margin_cost = (
                    margin_budget_amount - pilot_qty * entry_r * eff_mult * fx_rate * eff_margin
                ) / add_unit_margin
                max_add_by_margin = max(0.0, min(max_add_margin_mark, max_add_margin_cost))

                add_cap_candidates = [max_add_by_giveback, max_add_by_margin]
                if leverage_budget_amount is not None:
                    max_add_lev_mark = (leverage_budget_amount / add_unit_notional) - pilot_qty
                    max_add_lev_cost = (
                        leverage_budget_amount - pilot_qty * entry_r * eff_mult * fx_rate
                    ) / add_unit_notional
                    add_cap_candidates.append(max(0.0, min(max_add_lev_mark, max_add_lev_cost)))

                raw_max_add = min(add_cap_candidates)
                if raw_max_add + 1e-12 < float(min_order_qty):
                    add_steps = 0
                else:
                    k_add = math.floor(((raw_max_add - float(min_order_qty)) / float(lot_step)) + 1e-12)
                    add_steps = (min_steps + k_add) if k_add >= 0 else 0

                def _add_steps_exceed_any_cap(steps_val: int) -> bool:
                    if steps_val <= 0:
                        return False
                    q_cand = float(_lots_to_quantity_decimal(steps_val, lot_step))
                    new_avg_cand = (entry_r * pilot_qty + add_price * q_cand) / (pilot_qty + q_cand)
                    giveback_cand = abs(add_price - new_avg_cand) * q_cand * eff_mult * fx_rate
                    if giveback_cand > giveback_cap + 1e-6:
                        return True
                    notional_mark = (pilot_qty + q_cand) * add_price * eff_mult * fx_rate
                    notional_cost = (pilot_qty * entry_r + q_cand * add_price) * eff_mult * fx_rate
                    binding_notional = max(notional_mark, notional_cost)
                    if binding_notional * eff_margin > margin_budget_amount * (1.0 + 1e-9):
                        return True
                    return bool(
                        leverage_budget_amount is not None and binding_notional > leverage_budget_amount * (1.0 + 1e-9)
                    )

                while add_steps > 0 and _add_steps_exceed_any_cap(add_steps):
                    add_steps -= 1
                    if add_steps < min_steps:
                        add_steps = 0

        max_zero_risk_add_qty = _lots_to_quantity(add_steps, lot_step, fractional)
        post_add_total_qty = _lots_to_quantity(total_steps + add_steps, lot_step, fractional)
        stage3_qty_f = float(_lots_to_quantity_decimal(total_steps + add_steps, lot_step))
        if add_steps > 0 and pyramid_trigger_price is not None:
            pilot_qty_f = float(total_qty_dec)
            q_add_f = float(_lots_to_quantity_decimal(add_steps, lot_step))
            exact_blended_cost = (entry_r * pilot_qty_f + float(pyramid_trigger_price) * q_add_f) / (pilot_qty_f + q_add_f)
            if norm_dir == "long":
                post_add_breakeven_stop = math.ceil((exact_blended_cost - 1e-12) * 1_000_000.0) / 1_000_000.0
            else:
                post_add_breakeven_stop = math.floor((exact_blended_cost + 1e-12) * 1_000_000.0) / 1_000_000.0
            added_leg_giveback_amount = round(
                abs(float(pyramid_trigger_price) - post_add_breakeven_stop) * q_add_f * eff_mult * fx_rate,
                2,
            )
        else:
            exact_blended_cost = entry_r
            post_add_breakeven_stop = entry_r
            added_leg_giveback_amount = 0.0

        stage3_breakeven_floor = post_add_breakeven_stop if add_steps > 0 else entry_r
        main_wave_actionable = False
        initial_main_wave_stop: float | None = None
        if not stop_precision_collapsed and main_wave_trigger_price is not None and main_wave_trigger_price > 0 and stage3_qty_f > 0:
            if stop_daily_out is not None and stop_daily_out > 0:
                cand_mw_stop = (
                    round(max(stop_daily_out, stage3_breakeven_floor), 6)
                    if norm_dir == "long"
                    else round(min(stop_daily_out, stage3_breakeven_floor), 6)
                )
            else:
                cand_mw_stop = round(stage3_breakeven_floor, 6)

            def _has_mw_room(stop_val: float) -> bool:
                return (
                    (norm_dir == "long" and stop_val < float(main_wave_trigger_price) - 1e-9)
                    or (norm_dir == "short" and stop_val > float(main_wave_trigger_price) + 1e-9)
                )

            if not _has_mw_room(cand_mw_stop):
                cand_mw_stop = round(stage3_breakeven_floor, 6)
            if _has_mw_room(cand_mw_stop) and cand_mw_stop > 0:
                initial_main_wave_stop = cand_mw_stop
                main_wave_actionable = True

        stage2_risk_dist = (
            max(0.0, exact_blended_cost - post_add_breakeven_stop)
            if norm_dir == "long"
            else max(0.0, post_add_breakeven_stop - exact_blended_cost)
        )
        stage2_principal_risk_amount = round(stage2_risk_dist * stage3_qty_f * eff_mult * fx_rate, 2)
        if stage2_principal_risk_amount == 0:
            stage2_principal_risk_amount = 0.0

        if main_wave_actionable and initial_main_wave_stop is not None:
            stage3_risk_dist = (
                max(0.0, exact_blended_cost - initial_main_wave_stop)
                if norm_dir == "long"
                else max(0.0, initial_main_wave_stop - exact_blended_cost)
            )
            stage3_principal_risk_amount = round(stage3_risk_dist * stage3_qty_f * eff_mult * fx_rate, 2)
            if stage3_principal_risk_amount == 0:
                stage3_principal_risk_amount = 0.0
            stage3_trigger_price: float | None = main_wave_trigger_price
            stage3_recommended_qty: int | float = post_add_total_qty
            stage3_rule_summary = (
                f"浮盈达 +{handover_r:.1f}R ({main_wave_trigger_price}) 脱离成本区且日线结构与 L3 领先指标稳固时，"
                f"切换 active_stop_regime='daily_structure'，以保本侧日线防线 {initial_main_wave_stop} 骑乘主升浪、过滤 30min 回踩噪音"
            )
        else:
            stage3_principal_risk_amount = 0.0
            stage3_trigger_price = None
            stage3_recommended_qty = 0
            stage3_rule_summary = (
                f"当前止损距/价格结构下 +{handover_r:.1f}R 主升移交触发位不可达或与保本防线之间无严格保护空间，暂不生成可执行主升移交阶段"
            )

        pilot_entry_r = entry_r
        pilot_stop_r = stop_30m_r
        pilot_has_room = not stop_precision_collapsed
        pilot_actionable = bool(total_steps > 0 and pilot_has_room)

        if not pilot_actionable:
            main_wave_actionable = False
            initial_main_wave_stop = None
            max_zero_risk_add_qty = 0
            post_add_total_qty = 0
            stage2_principal_risk_amount = 0.0
            stage3_principal_risk_amount = 0.0
            stage3_trigger_price = None
            stage3_recommended_qty = 0
            stage3_rule_summary = (
                "当前入场价与 30min 战术止损价在 6 位记账精度下无严格保护空间，不可执行主升移交阶段"
            )

        stage1_recommended_qty: int | float = total_quantity if pilot_actionable else 0
        stage1_risk_amount = round(actual_risk_amount, 2) if pilot_actionable else 0.0
        stage1_rule_summary = (
            (
                f"30min 缠论买卖点确认入场（满额 1R 首仓 {total_quantity}，保守分批首笔 {split_pilot_qty}），"
                f"刚性战术止损 {pilot_stop_r}，严禁浮亏摊平"
            )
            if pilot_actionable
            else f"当前入场价 ({pilot_entry_r}) 与 30min 止损价 ({pilot_stop_r}) 在 6 位记账精度下无有效保护空间或可下单数为 0，不可开仓"
        )
        stage2_actionable = bool(pilot_actionable and add_steps > 0 and pyramid_trigger_price is not None)

        stages = [
            {
                "stage": "pilot",
                "actionable": pilot_actionable,
                "title": "第1阶段 · 30min 精确首仓试探 (1R Pilot)",
                "trigger_r": 0.0,
                "trigger_price": pilot_entry_r,
                "recommended_qty": stage1_recommended_qty,
                "stop_price": pilot_stop_r,
                "principal_risk_amount": stage1_risk_amount,
                "rule_summary": stage1_rule_summary,
            },
            {
                "stage": "breakeven_pyramid",
                "actionable": stage2_actionable,
                "title": f"第2阶段 · 保本锁死与零本金风险推仓 (+{be_lock_r:.1f}R 保本 / +{pyramid_r:.1f}R 推仓)",
                "trigger_r": pyramid_r,
                "trigger_price": pyramid_trigger_price if stage2_actionable else None,
                "recommended_qty": max_zero_risk_add_qty if stage2_actionable else 0,
                "stop_price": post_add_breakeven_stop if stage2_actionable else None,
                "principal_risk_amount": stage2_principal_risk_amount,
                "rule_summary": (
                    f"浮盈达 +{be_lock_r:.1f}R ({breakeven_trigger_price}) 先移止损至成本 {pilot_entry_r} 锁死零本金风险；"
                    f"浮盈达 +{pyramid_r:.1f}R ({pyramid_trigger_price}) 且 30min 结构确认时，最多零本金风险顺势加仓 "
                    f"{max_zero_risk_add_qty} 并同步提止损至综合均价 {post_add_breakeven_stop}"
                    if stage2_actionable
                    else "当前仓位/止损精度条件下无可执行零本金风险推仓阶段"
                ),
            },
            {
                "stage": "main_wave_handover",
                "actionable": main_wave_actionable,
                "title": f"第3阶段 · 日线中枢主升防线移交 (+{handover_r:.1f}R 防洗盘持有)",
                "trigger_r": handover_r,
                "trigger_price": stage3_trigger_price,
                "recommended_qty": stage3_recommended_qty,
                "stop_price": initial_main_wave_stop,
                "principal_risk_amount": stage3_principal_risk_amount,
                "rule_summary": stage3_rule_summary,
            },
        ]

        # L1 -> L4 posture linkage: light pilot stop + heavy main-wave pyramiding ONLY on high-conviction main themes
        norm_l1_conv = str(l1_conviction or "").strip().lower()
        norm_l1_stage = str(l1_cycle_stage or "").strip().lower()
        norm_posture = str(macro_offense_posture or "").strip().lower()
        base_target_mult = max(1.0, min(3.5, float(pyramid_max_units)))

        if norm_l1_stage == "stage3_crowded" or norm_posture == "defensive_wait":
            target_max_mult = 1.0
            l1_tier_code = "defensive_cap"
            l1_tier_label = "猴市克制/共识末段（关闭加倍推仓）"
            recommended_pilot_risk_pct = "0.5%~0.8%"
            l1_posture_note = (
                "当前处于共识打满(阶段3)或宏观猴市克制(defensive_wait)，锁死 1.0x 底仓并压缩试错风险至 0.5%~0.8%，防止震荡反噬。"
            )
        elif norm_l1_conv == "high" and norm_l1_stage in ("stage1_inflection", "stage2_continuation", ""):
            target_max_mult = max(base_target_mult, 3.0) if norm_posture != "selective" else 2.0
            l1_tier_code = "high_conviction_offensive" if target_max_mult >= 3.0 else "selective_moderate"
            l1_tier_label = (
                "主线重仓推仓档（轻试错 + 3x 纯日线 ZD/ZG 推仓）"
                if target_max_mult >= 3.0
                else "精选局部主线档（轻试错 + 2x 适度推仓）"
            )
            recommended_pilot_risk_pct = "1.0%~1.5%"
            l1_posture_note = (
                "L1 高确信主线（阶段1/2）：底仓用 30min 紧止损将试错风险压在 1.0%~1.5%，走出主升后按纯日线 ZD/ZG 护航推仓至 "
                f"{target_max_mult:.1f}x，绝不早拉紧止损。"
            )
        elif norm_l1_conv == "medium" or norm_posture == "selective":
            target_max_mult = 2.0
            l1_tier_code = "selective_moderate"
            l1_tier_label = "中确信/精选局部档（适度推仓至 2x）"
            recommended_pilot_risk_pct = "0.8%~1.0%"
            l1_posture_note = (
                "L1 中确信或精选局部姿态：底仓试错风险 0.8%~1.0%，仅在主升确认后推仓 T2 一档（上限 2.0x）。"
            )
        else:
            target_max_mult = base_target_mult
            l1_tier_code = "default_override"
            l1_tier_label = f"默认主升推仓档（上限 {target_max_mult:.1f}x）"
            recommended_pilot_risk_pct = "1.0%"
            l1_posture_note = (
                f"未绑定 L1 阶段/进攻姿态标签，沿用当前生效推仓上限 {target_max_mult:.1f}x（纯日线 ZD/ZG 护航，严禁收紧止损）。"
            )

        # Cap-based pyramid headroom: single-position ceiling minus actual base position (never blindly multiply heavy base by 3x)
        actual_base_pos_pct = round((notional_value_account / equity) * 100.0, 2) if equity > 0 else 0.0
        implied_base_stop_loss_pct = round((actual_risk_amount / equity) * 100.0, 2) if equity > 0 else 0.0
        remaining_headroom_pct: float | None = None
        if eff_max_pos_pct is not None and actual_base_pos_pct > 0:
            remaining_headroom_pct = round(max(0.0, (eff_max_pos_pct * slot_share) - actual_base_pos_pct), 2)
            cap_based_max_mult = (actual_base_pos_pct + remaining_headroom_pct) / actual_base_pos_pct
            target_max_mult = min(target_max_mult, max(1.0, cap_based_max_mult))

        guard_stop_daily = stop_daily_out if (stop_daily_out is not None and stop_daily_out > 0) else stop_30m_r
        mw_tranches: list[dict[str, Any]] = []
        mw_cum_steps = total_steps if pilot_actionable else 0
        mw_cum_cost_notional = (
            float(_lots_to_quantity_decimal(mw_cum_steps, lot_step)) * entry_r * eff_mult * fx_rate
            if mw_cum_steps > 0
            else 0.0
        )
        mw_margin_capped = False

        if pilot_actionable:
            is_long_dir = direction == "long"
            add_signal_desc = (
                "底仓浮盈 + 30min/日线新出现同向缠论买点（一买/二买/三买或 2+3 买点）"
                if is_long_dir
                else "底仓浮盈 + 30min/日线新出现同向缠论卖点（一卖/二卖/三卖或 2+3 卖点）"
            )
            mw_tranches.append(
                {
                    "tranche_index": 1,
                    "label": "底仓 (1.0x)",
                    "trigger_mode": "chanlun_signal",
                    "trigger_condition": (
                        "日线多头确认 + 30min 缠论买点（一买/二买/三买）首仓试错"
                        if is_long_dir
                        else "日线空头确认 + 30min 缠论卖点（一卖/二卖/三卖）首仓试错"
                    ),
                    "reference_price": pilot_entry_r,
                    "trigger_price": pilot_entry_r,
                    "add_lots": total_steps,
                    "add_quantity": total_quantity,
                    "cumulative_lots": mw_cum_steps,
                    "cumulative_quantity": total_quantity,
                    "guard_stop": pilot_stop_r,
                    "stop_note": "首仓按 30min 精确结构止损；走出主升后交接日线中枢 ZD/ZG 护航",
                }
            )
            mw_schedule: list[tuple[str, str, float]] = []
            remaining_add_mult = max(0.0, target_max_mult - 1.0)
            if remaining_add_mult > 1e-9:
                if eff_max_pos_pct is not None and remaining_add_mult <= 1.05:
                    # Heavy logic-sized base near single-position ceiling: 1 clean Chanlun add fills the cap
                    mw_schedule.append(("缠论同向买卖点推满 (T2)", f"单次同向推满至上限 {eff_max_pos_pct:.0f}%：{add_signal_desc}", remaining_add_mult))
                else:
                    add1_mult = min(1.0, remaining_add_mult) if eff_max_pos_pct is None else (remaining_add_mult * 0.5)
                    mw_schedule.append(("缠论同向买卖点推仓 (T2)", f"首次同向续推：{add_signal_desc}", add1_mult))
                    add2_mult = max(0.0, remaining_add_mult - add1_mult)
                    if add2_mult > 1e-9:
                        mw_schedule.append(("缠论同向买卖点续推 (T3)", f"二次同向续推：{add_signal_desc}（新中枢上移/下移后）", add2_mult))

            for t_idx, (t_label, t_cond, t_add_mult) in enumerate(mw_schedule, start=2):
                # Budget/margin cap estimation uses entry reference price (actual execution awaits next Chanlun signal)
                t_price = pilot_entry_r
                desired_steps = round(total_steps * t_add_mult)
                if desired_steps < min_steps:
                    desired_steps = min_steps if total_steps > 0 else 0
                allowed_steps = 0
                if t_price is not None and t_price > 0 and desired_steps > 0:
                    unit_notional_t = t_price * eff_mult * fx_rate
                    unit_margin_t = unit_notional_t * eff_margin
                    cum_qty_f = float(_lots_to_quantity_decimal(mw_cum_steps, lot_step))
                    max_add_m_mark = (margin_budget_amount / unit_margin_t) - cum_qty_f if unit_margin_t > 0 else 0.0
                    max_add_m_cost = (
                        (margin_budget_amount - mw_cum_cost_notional * eff_margin) / unit_margin_t
                        if unit_margin_t > 0
                        else 0.0
                    )
                    cap_cands = [max(0.0, min(max_add_m_mark, max_add_m_cost))]
                    if leverage_budget_amount is not None and unit_notional_t > 0:
                        max_add_l_mark = (leverage_budget_amount / unit_notional_t) - cum_qty_f
                        max_add_l_cost = (leverage_budget_amount - mw_cum_cost_notional) / unit_notional_t
                        cap_cands.append(max(0.0, min(max_add_l_mark, max_add_l_cost)))
                    if max_position_notional_cap is not None and unit_notional_t > 0:
                        max_add_p_mark = (max_position_notional_cap / unit_notional_t) - cum_qty_f
                        max_add_p_cost = (max_position_notional_cap - mw_cum_cost_notional) / unit_notional_t
                        cap_cands.append(max(0.0, min(max_add_p_mark, max_add_p_cost)))
                    cap_qty = min(cap_cands)
                    if cap_qty + 1e-12 >= float(min_order_qty):
                        k_cap = math.floor(((cap_qty - float(min_order_qty)) / float(lot_step)) + 1e-12)
                        cap_steps = (min_steps + k_cap) if k_cap >= 0 else 0
                    else:
                        cap_steps = 0
                    allowed_steps = min(desired_steps, cap_steps)
                    if allowed_steps < min_steps:
                        allowed_steps = 0
                    if allowed_steps < desired_steps:
                        mw_margin_capped = True

                if allowed_steps > 0 and t_price is not None:
                    mw_cum_steps += allowed_steps
                    add_qty_t = _lots_to_quantity(allowed_steps, lot_step, fractional)
                    mw_cum_cost_notional += float(_lots_to_quantity_decimal(allowed_steps, lot_step)) * t_price * eff_mult * fx_rate
                    mw_tranches.append(
                        {
                            "tranche_index": t_idx,
                            "label": t_label,
                            "trigger_mode": "chanlun_signal",
                            "trigger_condition": t_cond,
                            "reference_price": t_price,
                            "trigger_price": None,
                            "add_lots": allowed_steps,
                            "add_quantity": add_qty_t,
                            "cumulative_lots": mw_cum_steps,
                            "cumulative_quantity": _lots_to_quantity(mw_cum_steps, lot_step, fractional),
                            "guard_stop": guard_stop_daily,
                            "stop_note": "仅在缠论同向买卖点且底仓浮盈时推仓，严禁固定倍数追高，推仓后严禁收紧止损，统一锚定日线中枢 ZD/ZG",
                        }
                    )

        mw_total_qty = _lots_to_quantity(mw_cum_steps, lot_step, fractional)
        mw_eff_mult = round(mw_cum_steps / total_steps, 2) if (pilot_actionable and total_steps > 0) else 0.0
        main_wave_pyramid_plan = {
            "mode": "chanlun_signal_daily_zd_guard",
            "base_sizing_mode": base_sizing_mode,
            "margin_of_safety": norm_mos or None,
            "base_position_pct_actual": actual_base_pos_pct,
            "max_position_pct_cap": round(eff_max_pos_pct * slot_share, 2) if eff_max_pos_pct is not None else None,
            "remaining_pyramid_headroom_pct": remaining_headroom_pct,
            "implied_base_stop_loss_pct": implied_base_stop_loss_pct,
            "trigger_discipline": "底仓轻重由逻辑安全边际与把握度决定；推仓严格锚定后续同向缠论买卖点（一买/二买/三买/2+3；做空对应卖点）且底仓必须浮盈，受单只封顶上限约束，严禁死乘固定倍数追高",
            "stop_discipline": "推仓全程严禁收紧利润垫止损，止损严格锚定日线缠论中枢 ZD/ZG，直到同级别反向缠论买卖点离场",
            "max_target_multiple": round(target_max_mult, 2),
            "effective_max_multiple": mw_eff_mult,
            "guard_stop_daily": guard_stop_daily,
            "has_daily_structural_stop": bool(stop_daily_out is not None and stop_daily_out > 0),
            "total_planned_lots": mw_cum_steps,
            "total_planned_qty": mw_total_qty,
            "margin_capped": mw_margin_capped,
            "l1_posture_sizing": {
                "tier_code": l1_tier_code,
                "tier_label": l1_tier_label,
                "l1_conviction": norm_l1_conv or None,
                "l1_cycle_stage": norm_l1_stage or None,
                "macro_offense_posture": norm_posture or None,
                "recommended_pilot_risk_pct": recommended_pilot_risk_pct,
                "note": l1_posture_note,
            },
            "tranches": mw_tranches,
        }

        offensive_campaign = {
            "campaign_1r_amount": round(risk_budget_amount, 2),
            "unit_1r_price_distance": round(unit_1r_dist, 6),
            "full_pilot_qty": total_quantity,
            "full_pilot_risk_amount": round(actual_risk_amount, 2),
            "split_pilot_qty": split_pilot_qty,
            "breakeven_trigger_price": breakeven_trigger_price,
            "pyramid_trigger_price": pyramid_trigger_price,
            "main_wave_trigger_price": main_wave_trigger_price,
            "prior_profit_cushion_at_pyramid": round(prior_cushion, 2),
            "added_giveback_cap_amount": round(giveback_cap, 2),
            "added_leg_giveback_amount": added_leg_giveback_amount,
            "new_open_risk": stage2_principal_risk_amount,
            "max_zero_risk_add_qty": max_zero_risk_add_qty,
            "post_add_total_qty": post_add_total_qty,
            "post_add_breakeven_stop": post_add_breakeven_stop,
            "initial_main_wave_stop": initial_main_wave_stop,
            "stages": stages,
            "main_wave_pyramid_plan": main_wave_pyramid_plan,
        }

    return {
        "symbol": spec["symbol"],
        "asset_class": spec["asset_class"],
        "direction": norm_dir,
        "account_currency": acct_ccy,
        "quote_currency": quote_ccy,
        "contract_spec": {
            **spec,
            "effective_multiplier": eff_mult,
            "effective_margin_rate": eff_margin,
        },
        "entry_price": entry_r,
        "tactical_stop_30m": stop_30m_r,
        "structural_stop_daily": stop_daily_out,
        "target_price": target_out,
        "stop_distance_30m": round(stop_distance_30m, 6),
        "stop_distance_30m_pct": round(stop_distance_30m_pct, 4),
        "account_equity": round(equity, 2),
        "risk_budget_pct": round(risk_pct, 4),
        "slot_risk_share": round(slot_share, 4),
        "max_margin_pct": round(eff_max_margin_pct, 4),
        "max_leverage": round(eff_max_leverage, 4) if eff_max_leverage is not None else None,
        "fx_to_account": round(fx_rate, 6),
        "risk_budget_amount": round(risk_budget_amount, 2),
        "risk_per_unit_account": round(risk_per_unit_account, 6),
        "single_lot_risk_amount": round(single_lot_risk_amount, 2),
        "min_order_qty": min_order_qty,
        "lot_step": lot_step,
        "lot_size": lot_step,
        "total_lots": total_steps,
        "total_quantity": total_quantity,
        "total_quantity_str": total_quantity_str,
        "tranche_steps_sum": tranche_steps_sum,
        "tranche_qty_sum_exact": tranche_qty_sum_exact,
        "max_qty_by_risk": round(max_qty_by_risk, 6),
        "max_qty_by_margin": round(max_qty_by_margin, 6),
        "max_qty_by_leverage": round(max_qty_by_leverage, 6) if max_qty_by_leverage is not None else None,
        "sizing_binding_constraint": sizing_binding_constraint,
        "within_capital_limits": within_capital_limits,
        "oversized_single_lot": oversized_single_lot,
        "actual_risk_amount": round(actual_risk_amount, 2),
        "actual_risk_pct": round(actual_risk_pct, 4),
        "notional_value_quote": round(notional_value_quote, 2),
        "notional_value_account": round(notional_value_account, 2),
        "estimated_margin_account": round(estimated_margin_account, 2),
        "margin_pct_of_equity": round(margin_pct_of_equity, 4),
        "rr_ratio": rr_ratio,
        "rr_ratio_raw": rr_ratio_raw,
        "carry_adjusted_rr_ratio": carry_adjusted_rr_ratio,
        "carry_adjusted_rr_ratio_raw": carry_adjusted_rr_ratio_raw,
        "expected_move_pct": expected_move_pct,
        "daily_structural_risk_amount": daily_structural_risk_amount,
        "daily_vs_30m_risk_ratio": daily_vs_30m_risk_ratio,
        "noise_risk_saved_amount": noise_risk_saved_amount,
        "stop_vs_atr30m": stop_vs_atr30m,
        "stop_vs_atr_daily": stop_vs_atr_daily,
        "tranches": tranches,
        "offensive_campaign": offensive_campaign,
        "effective_l4_params": {
            "l4.be_lock_trigger_r": be_lock_r,
            "l4.pyramid_trigger_r": pyramid_r,
            "l4.pyramid_cushion_giveback_cap": giveback_cap_ratio,
            "l4.pyramid_max_units": pyramid_max_units,
            "l4.main_wave_handover_r": handover_r,
            "l4.stop_atr30m_min_band": stop_atr_min,
        },
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 5. Live Data Bridge & CLI
# ---------------------------------------------------------------------------

def _fetch_live_context(symbol: str) -> dict[str, Any]:
    """Optional live market + research context loader with graceful degradation."""
    out: dict[str, Any] = {"snapshot": None, "research": None, "errors": []}
    try:
        from market_snapshot import get_snapshot

        sig = inspect.signature(get_snapshot)
        kwargs: dict[str, Any] = {"include_macro": False, "include_fundamentals": False}
        if "include_intraday" in sig.parameters:
            kwargs["include_intraday"] = True
        if "refresh" in sig.parameters:
            kwargs["refresh"] = True
        out["snapshot"] = get_snapshot(symbol, **kwargs)
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"market_snapshot_error: {exc}")

    try:
        from research_data import collect_research_data

        rd_sig = inspect.signature(collect_research_data)
        rd_kwargs: dict[str, Any] = {"include_macro": False}
        if "max_age_seconds" in rd_sig.parameters:
            rd_kwargs["max_age_seconds"] = 120.0
        out["research"] = collect_research_data(symbol, **rd_kwargs)
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"research_data_error: {exc}")
    return out


def _parse_bar_timestamp(val: Any) -> tuple[datetime | None, date | None, bool]:
    """Parse bar timestamp into ``(dt_utc, local_date, has_time)``."""
    if val is None or isinstance(val, bool):
        return None, None, False
    if isinstance(val, datetime):
        if val.tzinfo is not None:
            return val.astimezone(UTC), val.date(), True
        return val.replace(tzinfo=UTC), val.date(), True
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day, tzinfo=UTC), val, False

    s = str(val).strip()
    if not s or s.lower() in {"none", "null", "nan", "nat", "n/a", "na"}:
        return None, None, False

    m_date = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m_date:
        try:
            d = date(int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3)))
            return datetime(d.year, d.month, d.day, tzinfo=UTC), d, False
        except ValueError:
            return None, None, False

    m_date8 = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m_date8:
        try:
            d = date(int(m_date8.group(1)), int(m_date8.group(2)), int(m_date8.group(3)))
            return datetime(d.year, d.month, d.day, tzinfo=UTC), d, False
        except ValueError:
            return None, None, False

    s_norm = s
    if re.search(r"\s+(?:UTC|GMT)$", s_norm, flags=re.IGNORECASE):
        s_norm = re.sub(r"\s+(?:UTC|GMT)$", "+00:00", s_norm, flags=re.IGNORECASE)
    elif s_norm.endswith(("Z", "z")):
        s_norm = s_norm[:-1] + "+00:00"

    m_compact_tz = re.search(r"([+-])(\d{2})(\d{2})$", s_norm)
    if m_compact_tz:
        s_norm = (
            s_norm[: m_compact_tz.start()]
            + f"{m_compact_tz.group(1)}{m_compact_tz.group(2)}:{m_compact_tz.group(3)}"
        )

    try:
        dt = datetime.fromisoformat(s_norm)
        if dt.tzinfo is not None:
            return dt.astimezone(UTC), dt.date(), True
        return dt.replace(tzinfo=UTC), dt.date(), True
    except ValueError:
        return None, None, False


def _extract_source_status(entry: Any) -> tuple[str, str]:
    if isinstance(entry, dict):
        st = str(entry.get("status") or "").strip().lower()
        detail = str(entry.get("error") or entry.get("warning") or "").strip()
        return st, detail
    if isinstance(entry, str):
        return entry.strip().lower(), ""
    return "", ""


def _is_market_in_regular_session(eff_now_utc: datetime, asset_class: str | None) -> bool:
    """Return True if ``eff_now_utc`` falls inside active regular trading hours for ``asset_class``.

    - ``crypto``: 24/7 (always True).
    - ``us_stock_or_etf``: Mon-Fri 09:30-16:00 America/New_York.
    - ``a_share``: Mon-Fri 09:30-11:30 or 13:00-15:00 Asia/Shanghai.
    - ``cn_future``: Mon-Fri 09:00-11:30, 13:30-15:00, 21:00-24:00 or Tue-Sat 00:00-02:30 Asia/Shanghai.
    - ``commodity`` / ``fx``: Sun 18:00 through Fri 17:00 America/New_York (excluding daily 17:00-18:00 break).
    """
    norm_ac = str(asset_class or "").strip().lower()
    if norm_ac == "crypto":
        return True
    if norm_ac == "us_stock_or_etf":
        ny = eff_now_utc.astimezone(ZoneInfo("America/New_York"))
        if ny.weekday() >= 5:
            return False
        hm = (ny.hour, ny.minute)
        return (9, 30) <= hm < (16, 0)
    if norm_ac == "a_share":
        sh = eff_now_utc.astimezone(ZoneInfo("Asia/Shanghai"))
        if sh.weekday() >= 5:
            return False
        hm = (sh.hour, sh.minute)
        return ((9, 30) <= hm < (11, 30)) or ((13, 0) <= hm < (15, 0))
    if norm_ac == "cn_future":
        sh = eff_now_utc.astimezone(ZoneInfo("Asia/Shanghai"))
        wd = sh.weekday()  # Mon=0 .. Sun=6
        hm = (sh.hour, sh.minute)
        if wd <= 4 and (((9, 0) <= hm < (11, 30)) or ((13, 30) <= hm < (15, 0)) or (hm >= (21, 0))):
            return True
        return bool(1 <= wd <= 5 and hm < (2, 30))
    if norm_ac in {"commodity", "fx"}:
        ny = eff_now_utc.astimezone(ZoneInfo("America/New_York"))
        wd = ny.weekday()
        hm = (ny.hour, ny.minute)
        if wd == 5:  # Saturday closed
            return False
        if wd == 6:  # Sunday opens 18:00 ET
            return hm >= (18, 0)
        if wd == 4:  # Friday closes 17:00 ET
            return hm < (17, 0)
        # Mon-Thu: 23h trading excluding 17:00-18:00 daily maintenance
        return not ((17, 0) <= hm < (18, 0))
    return True


def _check_live_upstream_health(
    snap: dict[str, Any] | None,
    res: dict[str, Any] | None,
    asset_class: str | None,
    *,
    now_utc: datetime | None = None,
) -> tuple[list[str], bool, bool]:
    """Inspect live snapshot & research sources_status for unclosed bars, stale timestamps, or upstream errors."""
    errors: list[str] = []
    curve_bad = False
    rate_diff_bad = False

    if now_utc is None:
        eff_now = datetime.now(UTC)
    elif now_utc.tzinfo is not None:
        eff_now = now_utc.astimezone(UTC)
    else:
        eff_now = now_utc.replace(tzinfo=UTC)

    norm_ac = str(asset_class or "").strip().lower()
    max_stale_days = 1.0 if norm_ac == "crypto" else 4.0
    max_intraday_stale_hours = 2.0 if norm_ac == "crypto" else 4.0
    in_session = _is_market_in_regular_session(eff_now, norm_ac)
    future_tolerance = timedelta(minutes=5)

    def _is_missing_ts(val: Any) -> bool:
        return val is None or (isinstance(val, str) and not val.strip())

    snap_dict = snap if isinstance(snap, dict) else {}
    raw_tech = snap_dict.get("technicals")
    tech: dict[str, Any] = raw_tech if isinstance(raw_tech, dict) else {}
    raw_intra_30m = snap_dict.get("intraday_30m")
    intraday_30m: dict[str, Any] = raw_intra_30m if isinstance(raw_intra_30m, dict) else {}
    raw_intra_tech = snap_dict.get("intraday_technicals")
    if isinstance(raw_intra_tech, dict):
        intraday_tech: dict[str, Any] = raw_intra_tech
    else:
        raw_nested_tech = intraday_30m.get("technicals")
        intraday_tech = raw_nested_tech if isinstance(raw_nested_tech, dict) else {}

    # 1. Unclosed 30min bar check
    if intraday_tech.get("bar_is_closed") is False or intraday_30m.get("bar_is_closed") is False:
        errors.append("intraday_bar_unclosed")

    # 2. Daily bar timestamp presence, future-timestamp, and staleness check (fail-closed)
    stale_flagged = False
    raw_daily_bar = tech.get("as_of_bar")
    raw_daily_utc = tech.get("as_of_bar_utc")
    if _is_missing_ts(raw_daily_bar) and _is_missing_ts(raw_daily_utc):
        errors.append("missing_daily_timestamp")
    else:
        d_dt_utc, d_local_u, d_has_time_u = _parse_bar_timestamp(raw_daily_utc)
        d_dt_bar, d_local_b, d_has_time_b = _parse_bar_timestamp(raw_daily_bar)
        if d_dt_utc is not None:
            d_dt, d_local, d_has_time = d_dt_utc, d_local_b or d_local_u, d_has_time_u
        else:
            d_dt, d_local, d_has_time = d_dt_bar, d_local_b, d_has_time_b

        if d_dt is None and d_local is None:
            stale_flagged = True
        elif d_has_time and d_dt is not None:
            if d_dt > eff_now + future_tolerance:
                errors.append("daily_future_timestamp")
            else:
                d_age = (eff_now - d_dt).total_seconds() / 86400.0
                if d_age > max_stale_days:
                    stale_flagged = True
        else:
            ref_d = d_local or (d_dt.date() if d_dt is not None else None)
            if ref_d is None:
                stale_flagged = True
            elif ref_d > eff_now.date() + timedelta(days=1):
                errors.append("daily_future_timestamp")
            else:
                d_age = float((eff_now.date() - ref_d).days)
                if d_age > max_stale_days:
                    stale_flagged = True

    # 3. Intraday 30min timestamp presence, date-only guard, future-timestamp, and hour-level staleness check
    raw_intra_bar = intraday_tech.get("as_of_bar")
    raw_intra_utc = intraday_tech.get("as_of_bar_utc")
    if _is_missing_ts(raw_intra_bar) and _is_missing_ts(raw_intra_utc):
        errors.append("missing_intraday_timestamp")
    else:
        i_dt_bar, _i_local_b, i_has_time_b = _parse_bar_timestamp(raw_intra_bar)
        i_dt_utc, _i_local_u, i_has_time_u = _parse_bar_timestamp(raw_intra_utc)

        # Date-only intraday as_of_bar string is explicitly treated as stale/degraded intraday feed
        if not _is_missing_ts(raw_intra_bar) and (i_dt_bar is None or not i_has_time_b):
            stale_flagged = True
            errors.append("stale_intraday_30m_snapshot")
        else:
            if i_dt_utc is not None and i_has_time_u:
                i_dt, i_has_time = i_dt_utc, True
            else:
                i_dt, i_has_time = i_dt_bar, i_has_time_b
            if i_dt is None or not i_has_time:
                stale_flagged = True
                errors.append("stale_intraday_30m_snapshot")
            elif i_dt > eff_now + future_tolerance:
                errors.append("intraday_future_timestamp")
            else:
                i_age_hours = (eff_now - i_dt).total_seconds() / 3600.0
                if in_session:
                    if i_age_hours > max_intraday_stale_hours:
                        errors.append("stale_intraday_30m_snapshot")
                else:
                    # After-hours / overnight / weekend planning mode: allow the latest closed 30m bar
                    # from the most recent trading session within max_stale_days (4d non-crypto).
                    if (i_age_hours / 24.0) > max_stale_days:
                        errors.append("stale_intraday_30m_snapshot")

    if stale_flagged:
        errors.append("stale_market_snapshot")

    # 3b. OHLCV intrinsic data-quality gate (blocks flat settlement-only feeds like ALI=F from live execution)
    daily_dq = snap.get("data_quality") if isinstance(snap, dict) and isinstance(snap.get("data_quality"), dict) else None
    if daily_dq is None and isinstance(snap, dict) and isinstance(snap.get("chanlun"), dict):
        d_cl = snap["chanlun"].get("daily")
        if isinstance(d_cl, dict) and isinstance(d_cl.get("data_quality"), dict):
            daily_dq = d_cl["data_quality"]
    if isinstance(daily_dq, dict) and daily_dq.get("quality_grade") == "degraded":
        errors.append("daily_data_quality_degraded")

    intra_dq = (
        snap.get("intraday_data_quality")
        if isinstance(snap, dict) and isinstance(snap.get("intraday_data_quality"), dict)
        else None
    )
    if intra_dq is None and isinstance(intraday_30m, dict) and isinstance(intraday_30m.get("data_quality"), dict):
        intra_dq = intraday_30m["data_quality"]
    if isinstance(intra_dq, dict) and intra_dq.get("quality_grade") == "degraded":
        errors.append("intraday_data_quality_degraded")

    # 4. Research sources_status inspection
    res_dict = res if isinstance(res, dict) else {}
    sources_status = res_dict.get("sources_status")
    if isinstance(sources_status, dict):
        ms_st, ms_det = _extract_source_status(sources_status.get("market_snapshot"))
        if ms_st in {"error", "stale"}:
            errors.append(
                f"sources_status_market_snapshot_{ms_st}" + (f": {ms_det}" if ms_det else "")
            )

        rd_gen_st, rd_gen_det = _extract_source_status(sources_status.get("research_data"))
        if rd_gen_st in {"error", "stale"}:
            errors.append(
                f"sources_status_research_data_{rd_gen_st}" + (f": {rd_gen_det}" if rd_gen_det else "")
            )

        if norm_ac in {"commodity", "cn_future"}:
            for k in ("term_structure", "overseas_term_structure"):
                if k in sources_status:
                    st, det = _extract_source_status(sources_status.get(k))
                    if st in {"error", "stale"}:
                        curve_bad = True
                        errors.append(
                            f"sources_status_{k}_{st}" + (f": {det}" if det else "")
                        )

        if norm_ac == "fx":
            for k in ("rate_differential", "fx_rate_differential"):
                if k in sources_status:
                    st, det = _extract_source_status(sources_status.get(k))
                    if st in {"error", "stale"}:
                        rate_diff_bad = True
                        errors.append(
                            f"sources_status_{k}_{st}" + (f": {det}" if det else "")
                        )

    return errors, curve_bad, rate_diff_bad


def _parse_tranches_arg(raw: str) -> tuple[float, ...]:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise ValueError("--tranches must be a comma-separated list of positive numbers")
    return tuple(float(p) for p in parts)


def _load_archive_state(
    symbol: str,
    research_root: str | None = None,
) -> dict[str, Any] | None:
    """Load Layer-3 research archive state.json dict if present."""
    try:
        from research_archive import load_archive

        loaded = load_archive(symbol, research_root=research_root, evidence_limit=0)
    except (FileNotFoundError, ValueError, OSError):
        return None
    state = loaded.get("state") if isinstance(loaded, dict) else None
    return state if isinstance(state, dict) else None


def _load_archive_direction_bias(
    symbol: str,
    research_root: str | None = None,
) -> str | None:
    """Load direction_bias from the symbol's Layer-3 research archive state.json if present."""
    state = _load_archive_state(symbol, research_root=research_root)
    if not isinstance(state, dict):
        return None
    raw_dir = state.get("direction_bias")
    if not isinstance(raw_dir, str):
        return None
    cleaned = raw_dir.strip().lower()
    if not cleaned:
        return None
    return cleaned if cleaned in VALID_RESEARCH_DIRECTIONS else "neutral"


class PlanInputError(ValueError):
    """Missing/contradictory planner inputs (CLI maps this to argparse usage errors)."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Layer-4 trade expression, carry evaluation, four-quadrant gate, and position sizer"
    )
    parser.add_argument("--symbol", required=True, help="Ticker or CN future (e.g. CU0, CL=F, NVDA, 600519, USDJPY)")
    parser.add_argument("--direction", required=True, choices=["long", "short"], help="Trade direction")
    parser.add_argument("--entry", type=float, default=None, help="Planned entry price (auto-filled in --live mode)")
    parser.add_argument("--stop", "--tactical-stop-30m", dest="stop", type=float, default=None, help="30min tactical stop (manual scenario mode only; forbidden with --live)")
    parser.add_argument("--daily-stop", "--structural-stop-daily", dest="daily_stop", type=float, default=None, help="Daily structural invalidation stop (manual scenario mode only; forbidden with --live)")
    parser.add_argument("--target", type=float, default=None, help="Target price")
    parser.add_argument("--equity", type=float, default=1_000_000.0, help="Account equity in account currency")
    parser.add_argument("--account-currency", default="USD", help="Account base currency (default: USD)")
    parser.add_argument("--risk-pct", type=float, default=1.0, help="Risk budget %% of equity (default: 1.0)")
    parser.add_argument("--slot-risk-share", type=float, default=1.0, help="Share of sector risk slot (0, 1]")
    parser.add_argument("--max-margin-pct", type=float, default=100.0, help="Max margin/cash %% of equity (default: 100.0)")
    parser.add_argument("--max-leverage", type=float, default=None, help="Max notional leverage (default: 1.0 for cash equities)")
    parser.add_argument("--tranches", default="0.4,0.4,0.2", help="Comma-separated tranche weights summing to 1.0")
    parser.add_argument("--atr30m", type=float, default=None, help="30min ATR14")
    parser.add_argument("--atr-daily", type=float, default=None, help="Daily ATR14")
    parser.add_argument("--multiplier", type=float, default=None, help="Explicit contract multiplier override")
    parser.add_argument("--margin-rate", type=float, default=None, help="Explicit margin rate override (0, 1]")
    parser.add_argument(
        "--allow-equity-margin",
        action="store_true",
        default=False,
        help="Explicitly allow margin_rate < 1.0 or max_leverage > 1.0 on cash equities",
    )
    parser.add_argument("--fx-to-account", type=float, default=None, help="Quote currency to account currency FX rate (required for cross-currency trades)")
    parser.add_argument("--asset-class", default=None, help="Optional asset_class override")
    parser.add_argument("--l1-conviction", default=None, choices=["high", "medium"], help="Optional L1 conviction level (high/medium)")
    parser.add_argument(
        "--l1-cycle-stage",
        default=None,
        choices=["stage1_inflection", "stage2_continuation", "stage3_crowded"],
        help="Optional L1 3-stage cycle classification",
    )
    parser.add_argument(
        "--macro-offense-posture",
        default=None,
        choices=["offensive", "selective", "defensive_wait"],
        help="Optional L1 macro offense posture (offensive/selective/defensive_wait)",
    )
    parser.add_argument(
        "--base-position-pct",
        type=float,
        default=None,
        help="Optional logic-driven base position size as pct of equity (e.g. 20 for high-conviction base)",
    )
    parser.add_argument(
        "--max-position-pct",
        type=float,
        default=None,
        help="Optional single-position full cap pct of equity (remaining headroom added on Chanlun signals)",
    )
    parser.add_argument(
        "--margin-of-safety",
        default=None,
        choices=["high", "medium", "low"],
        help="Optional logic margin-of-safety tier (high=22%%, medium=14%%, low=8%% base)",
    )
    parser.add_argument("--horizon-days", type=int, default=90, help="Expected holding horizon in days (default: 90)")
    parser.add_argument("--curve-structure", default=None, help="Override curve structure: Backwardation/Contango/Flat")
    parser.add_argument("--roll-yield", type=float, default=None, help="Override annualized curve roll yield pct (+Back/-Contango)")
    parser.add_argument("--near-roll-yield", type=float, default=None, help="Override annualized near roll yield pct")
    parser.add_argument("--rate-diff-pct", type=float, default=None, help="Override FX base-minus-quote rate diff pct")
    parser.add_argument("--funding-ann-pct", type=float, default=None, help="Override crypto annualized funding rate pct")
    parser.add_argument(
        "--has-l1-l2",
        "--confirm-l1-l2",
        dest="has_l1_l2",
        action="store_true",
        default=False,
        help="Explicitly assert Layer-3 thesis has verified L1/L2 support (default: False, fail-closed)",
    )
    parser.add_argument("--no-l1-l2", dest="has_l1_l2", action="store_false", help="Layer-3 thesis lacks L1/L2 support")
    parser.add_argument("--pending-verifications", type=int, default=0, help="Count of unverified thesis items")
    parser.add_argument("--thesis-falsified", action="store_true", help="Mark thesis as L1-falsified")
    parser.add_argument("--hedge-only", action="store_true", help="Mark equity short as explicit hedge")
    parser.add_argument("--pair-trade", action="store_true", help="Mark trade as same-sector pair trade")
    parser.add_argument("--pair-leg-verified", action="store_true", default=False, help="Explicitly confirm opposing pair leg passed verification")
    parser.add_argument("--min-rr", type=float, default=2.5, help="Minimum R:R gate threshold (default: 2.5)")
    parser.add_argument(
        "--research-direction",
        choices=sorted(VALID_RESEARCH_DIRECTIONS),
        default=None,
        help="Explicit Layer-3 research direction override (defaults to archive state.json direction_bias when present)",
    )
    parser.add_argument(
        "--research-root",
        default=None,
        help="Optional research archive root directory override for loading direction_bias",
    )
    parser.add_argument("--alignment-status", default=None, help="Manual daily/30m alignment_status (offline mode only; forbidden with --live)")
    parser.add_argument("--live", action="store_true", help="Fetch live market snapshot & Layer-3 curve/rate/funding data")
    return parser


def build_trade_plan(args: argparse.Namespace) -> dict[str, Any]:
    """Compose live context, position sizing, carry expression and four-quadrant gate.

    Raises ``PlanInputError`` for missing entry/stop inputs and ``ValueError`` for domain validation errors.
    """

    if args.live and args.alignment_status is not None:
        raise PlanInputError("--alignment-status cannot override live dual alignment in --live mode")
    if args.live and (args.stop is not None or args.daily_stop is not None):
        raise PlanInputError(
            "--stop and --daily-stop cannot override live 30m/daily Chanlun stops in --live mode; "
            "live mode strictly enforces live 30m Chanlun stops — run manual stop scenarios with --live disabled (live=False)"
        )

    live_ctx: dict[str, Any] | None = None
    upstream_errors: list[str] = []
    term_structure: dict[str, Any] | None = None
    rate_diff: dict[str, Any] | None = None
    crypto_funding: dict[str, Any] | None = None
    daily_alignment: dict[str, Any] | None = None

    entry_price = args.entry
    stop_price = args.stop
    daily_stop = args.daily_stop
    atr30m = args.atr30m
    atr_daily = args.atr_daily

    if args.live:
        live_ctx = _fetch_live_context(args.symbol)
        upstream_errors.extend(live_ctx.get("errors") or [])
        snap = live_ctx.get("snapshot") or {}
        if isinstance(snap, dict):
            if snap.get("error"):
                upstream_errors.append(f"snapshot_error: {snap['error']}")
            if snap.get("intraday_error"):
                upstream_errors.append(f"snapshot_intraday_error: {snap['intraday_error']}")
            intraday_30m_blk = snap.get("intraday_30m")
            if isinstance(intraday_30m_blk, dict) and intraday_30m_blk.get("error"):
                upstream_errors.append(f"snapshot_intraday_error: {intraday_30m_blk['error']}")

        intra_warnings = set((snap.get("intraday_data_quality") or {}).get("warnings") or ()) if isinstance(snap, dict) else set()
        intraday_stale_cached = bool(
            isinstance(snap, dict)
            and (snap.get("intraday_stale_fallback") or ("STALE_MARKET_DATA" in intra_warnings))
        )
        intraday_untrusted = bool(
            intraday_stale_cached
            or (
                isinstance(snap, dict)
                and (
                    snap.get("intraday_error")
                    or (isinstance(snap.get("intraday_30m"), dict) and snap["intraday_30m"].get("error"))
                )
            )
        )
        if intraday_untrusted and not any("snapshot_intraday_error" in e for e in upstream_errors):
            upstream_errors.append("snapshot_intraday_error: intraday 30m data is stale or fallback-cached")

        tech = snap.get("technicals") or {}
        intraday_tech = snap.get("intraday_technicals")
        if not isinstance(intraday_tech, dict):
            intraday_30m = snap.get("intraday_30m") or {}
            intraday_tech = intraday_30m.get("technicals") if isinstance(intraday_30m, dict) else {}
        if not isinstance(intraday_tech, dict):
            intraday_tech = {}

        if entry_price is None:
            entry_price = (
                _opt_finite_float(tech.get("last_close"))
                if intraday_untrusted
                else (_opt_finite_float(intraday_tech.get("last_close")) or _opt_finite_float(tech.get("last_close")))
            )
        if atr_daily is None:
            atr_daily = _opt_finite_float(tech.get("atr14"))
        if atr30m is None and not intraday_untrusted:
            atr30m = _opt_finite_float(intraday_tech.get("atr14"))

        raw_chanlun_blk = snap.get("chanlun")
        chanlun_blk: dict[str, Any] = raw_chanlun_blk if isinstance(raw_chanlun_blk, dict) else {}
        daily_cl = chanlun_blk.get("daily")
        intraday_cl = chanlun_blk.get("intraday") or chanlun_blk.get("intraday_30m")
        if isinstance(daily_cl, dict) and daily_cl.get("error"):
            upstream_errors.append(f"daily_chanlun_error: {daily_cl['error']}")
        if isinstance(intraday_cl, dict) and intraday_cl.get("error"):
            upstream_errors.append(f"intraday_chanlun_error: {intraday_cl['error']}")
        if (
            not intraday_untrusted
            and isinstance(daily_cl, dict)
            and isinstance(intraday_cl, dict)
            and not daily_cl.get("error")
            and not intraday_cl.get("error")
        ):
            try:
                from chanlun import assess_dual_timeframe_alignment

                daily_alignment = assess_dual_timeframe_alignment(
                    daily_cl, intraday_cl, desired_direction=args.direction
                )
            except Exception as exc:  # noqa: BLE001
                err_msg = f"dual_alignment_error: {exc}"
                live_ctx["errors"].append(err_msg)
                upstream_errors.append(err_msg)
        if daily_alignment is None and not intraday_stale_cached:
            for key in ("dual_alignment", "daily_30m_alignment"):
                cand = chanlun_blk.get(key)
                if isinstance(cand, dict):
                    daily_alignment = cand
                    break

        if isinstance(daily_alignment, dict) and entry_price is not None:
            def _valid_stop(val: float | None) -> bool:
                if val is None or not math.isfinite(val) or val <= 0:
                    return False
                return (val < entry_price) if args.direction == "long" else (val > entry_price)

            if stop_price is None:
                cand_30m = _opt_finite_float(daily_alignment.get("intraday_tactical_stop"))
                if _valid_stop(cand_30m):
                    stop_price = cand_30m
            if daily_stop is None:
                for d_key in ("daily_structural_stop", "daily_tactical_stop"):
                    cand_daily = _opt_finite_float(daily_alignment.get(d_key))
                    if _valid_stop(cand_daily):
                        daily_stop = cand_daily
                        break

        if isinstance(snap.get("crypto_perp_funding"), dict):
            crypto_funding = snap["crypto_perp_funding"]

        res = live_ctx.get("research") or {}
        if isinstance(res, dict) and res.get("error"):
            upstream_errors.append(f"research_error: {res['error']}")

        live_ac = args.asset_class or (snap.get("asset_class") if isinstance(snap, dict) else None)
        if not live_ac:
            try:
                live_ac = get_contract_spec(args.symbol)["asset_class"]
            except ValueError:
                live_ac = None
        health_errs, curve_bad_from_status, rd_bad_from_status = _check_live_upstream_health(
            snap if isinstance(snap, dict) else None,
            res if isinstance(res, dict) else None,
            live_ac,
        )
        upstream_errors.extend(health_errs)

        fas = res.get("fundamentals_and_supply") or {}
        ts_raw = fas.get("term_structure")
        if isinstance(ts_raw, dict):
            ts_st = str(ts_raw.get("status") or "").strip().lower()
            if ts_st in ("error", "stale"):
                ts_warn = (
                    f"term_structure_{ts_st}: {ts_raw.get('error') or ts_raw.get('warning') or 'unavailable or stale curve data'}"
                )
                live_ctx["errors"].append(ts_warn)
                upstream_errors.append(ts_warn)
                term_structure = {"status": ts_st, "error": ts_raw.get("error"), "warning": ts_raw.get("warning")}
            elif curve_bad_from_status:
                term_structure = {"status": "stale", "warning": "sources_status reported term_structure stale/error"}
            else:
                term_structure = dict(ts_raw)
        elif curve_bad_from_status:
            term_structure = {"status": "stale", "warning": "sources_status reported term_structure stale/error"}

        for rd_key in ("rate_differential", "fx_rate_differential"):
            rd_raw = fas.get(rd_key)
            if isinstance(rd_raw, dict):
                rd_st = str(rd_raw.get("status") or "").strip().lower()
                if rd_st in ("error", "stale"):
                    rd_warn = f"{rd_key}_{rd_st}: {rd_raw.get('error') or rd_raw.get('warning') or 'unavailable or stale rate diff'}"
                    live_ctx["errors"].append(rd_warn)
                    upstream_errors.append(rd_warn)
                    rate_diff = {"status": rd_st, "error": rd_raw.get("error"), "warning": rd_raw.get("warning")}
                elif rd_bad_from_status:
                    rate_diff = {"status": "stale", "warning": "sources_status reported rate_differential stale/error"}
                else:
                    rate_diff = dict(rd_raw)
                break
        else:
            if rd_bad_from_status:
                rate_diff = {"status": "stale", "warning": "sources_status reported rate_differential stale/error"}

    if entry_price is None:
        raise PlanInputError("--entry is required (or use --live when snapshot last_close is available)")
    if stop_price is None:
        if args.live:
            raise PlanInputError(
                "Live mode strictly enforces live 30min Chanlun stops, but no valid intraday_tactical_stop is available "
                "(run manual stop scenarios with --live disabled / live=False)"
            )
        raise PlanInputError("--stop is required (or use --live when a valid 30min tactical stop is available)")

    if args.curve_structure is not None or args.roll_yield is not None or args.near_roll_yield is not None:
        term_structure = dict(term_structure or {})
        term_structure.pop("status", None)
        if args.curve_structure is not None:
            term_structure["structure"] = args.curve_structure
        if args.roll_yield is not None:
            term_structure["annualized_roll_yield_curve_pct"] = args.roll_yield
            term_structure["annualized_roll_yield_curve_pct_raw"] = args.roll_yield
            term_structure.pop("annualized_roll_yield_curve_pct_exact", None)
            term_structure["quote_dates_aligned"] = True
            if str(term_structure.get("structure") or "").strip().lower() == "unaligned_dates":
                term_structure.pop("structure", None)
        if args.near_roll_yield is not None:
            term_structure["annualized_roll_yield_near_pct"] = args.near_roll_yield
            term_structure["annualized_roll_yield_near_pct_raw"] = args.near_roll_yield
            term_structure.pop("annualized_roll_yield_near_pct_exact", None)

    if args.rate_diff_pct is not None:
        rate_diff = dict(rate_diff or {})
        rate_diff.pop("status", None)
        for override_k in (
            "policy_rate_diff_pct_raw",
            "policy_rate_diff_pct",
            "base_minus_quote_2y_pct_raw",
            "base_minus_quote_2y_pct",
            "us_minus_cn_2y_pct_raw",
            "us_minus_cn_2y_pct",
            "base_minus_quote_10y_pct_raw",
            "us_minus_cn_10y_pct_raw",
            "us_minus_cn_10y_pct",
            "rate_diff_pct_raw",
            "rate_diff_pct",
        ):
            rate_diff.pop(override_k, None)
        rate_diff["base_minus_quote_10y_pct"] = args.rate_diff_pct
        rate_diff["base_minus_quote_10y_pct_raw"] = args.rate_diff_pct

    if args.funding_ann_pct is not None:
        crypto_funding = {"funding_annualized_pct": args.funding_ann_pct}

    if args.alignment_status is not None:
        daily_alignment = {"alignment_status": args.alignment_status}
        if args.alignment_status == "aligned_trigger":
            daily_alignment["daily_bias"] = args.direction
            daily_alignment["intraday_action"] = f"entry_{args.direction}"

    tranche_weights = _parse_tranches_arg(args.tranches)
    plan = calculate_position_plan(
        symbol=args.symbol,
        direction=args.direction,
        entry_price=entry_price,
        tactical_stop_30m=stop_price,
        structural_stop_daily=daily_stop,
        target_price=args.target,
        account_equity=args.equity,
        account_currency=args.account_currency,
        risk_budget_pct=args.risk_pct,
        slot_risk_share=args.slot_risk_share,
        tranche_weights=tranche_weights,
        atr14_30m=atr30m,
        atr14_daily=atr_daily,
        multiplier=args.multiplier,
        margin_rate=args.margin_rate,
        fx_to_account=args.fx_to_account,
        asset_class=args.asset_class,
        max_margin_pct=args.max_margin_pct,
        max_leverage=args.max_leverage,
        allow_equity_margin=args.allow_equity_margin,
        l1_conviction=getattr(args, "l1_conviction", None),
        l1_cycle_stage=getattr(args, "l1_cycle_stage", None),
        macro_offense_posture=getattr(args, "macro_offense_posture", None),
        base_position_pct=getattr(args, "base_position_pct", None),
        max_position_pct=getattr(args, "max_position_pct", None),
        margin_of_safety=getattr(args, "margin_of_safety", None),
    )
    plan_entry = plan.get("entry_price")
    plan_stop_30m = plan.get("tactical_stop_30m")
    plan_target = plan.get("target_price")
    entry_frac = (
        Fraction(str(plan_entry))
        if (plan_entry is not None and float(plan_entry) > 0)
        else None
    )
    stop_dist_frac = (
        abs(entry_frac - Fraction(str(plan_stop_30m)))
        if (entry_frac is not None and plan_stop_30m is not None and float(plan_stop_30m) > 0)
        else None
    )
    reward_dist_frac = (
        abs(Fraction(str(plan_target)) - entry_frac)
        if (entry_frac is not None and plan_target is not None and float(plan_target) > 0)
        else None
    )
    eff_stop_dist_pct_frac = (
        (stop_dist_frac / entry_frac) * Fraction(100)
        if (entry_frac is not None and stop_dist_frac is not None and stop_dist_frac > 0)
        else None
    )
    eff_exp_move_pct_frac = (
        (reward_dist_frac / entry_frac) * Fraction(100)
        if (entry_frac is not None and reward_dist_frac is not None and reward_dist_frac > 0)
        else None
    )
    eff_nominal_rr_frac = (
        (reward_dist_frac / stop_dist_frac)
        if (
            reward_dist_frac is not None
            and reward_dist_frac > 0
            and stop_dist_frac is not None
            and stop_dist_frac > 0
        )
        else None
    )
    expression = evaluate_expression_and_carry(
        direction=args.direction,
        asset_class=plan["asset_class"],
        term_structure=term_structure,
        rate_diff=rate_diff,
        crypto_funding=crypto_funding,
        holding_horizon_days=args.horizon_days,
        expected_move_pct=eff_exp_move_pct_frac,
        stop_distance_pct=eff_stop_dist_pct_frac,
        nominal_rr_ratio=eff_nominal_rr_frac,
    )
    if expression.get("carry_adjusted_rr_ratio") is not None:
        plan["carry_adjusted_rr_ratio"] = expression["carry_adjusted_rr_ratio"]
    if expression.get("carry_adjusted_rr_ratio_raw") is not None:
        plan["carry_adjusted_rr_ratio_raw"] = expression["carry_adjusted_rr_ratio_raw"]
    explicit_research_dir = getattr(args, "research_direction", None)
    research_root = getattr(args, "research_root", None)
    archive_state = getattr(args, "archive_state", None)
    if not isinstance(archive_state, dict):
        archive_state = _load_archive_state(args.symbol, research_root=research_root)
    explicit_eg = getattr(args, "expectation_gap", None)
    eg_summary = _summarize_expectation_gap(
        expectation_gap=explicit_eg if isinstance(explicit_eg, dict) else None,
        archive_state=archive_state,
    )

    if explicit_research_dir is not None and str(explicit_research_dir).strip() != "":
        resolved_research_direction: str | None = str(explicit_research_dir).strip().lower()
    elif isinstance(archive_state, dict) and isinstance(archive_state.get("direction_bias"), str):
        cleaned_bias = archive_state["direction_bias"].strip().lower()
        resolved_research_direction = (
            (cleaned_bias if cleaned_bias in VALID_RESEARCH_DIRECTIONS else "neutral")
            if cleaned_bias
            else None
        )
    else:
        resolved_research_direction = None

    explicit_us_short_verified = getattr(args, "us_short_thesis_verified", None)
    if (
        explicit_us_short_verified is None
        and plan["asset_class"] == "us_stock_or_etf"
        and args.direction == "short"
    ):
        explicit_us_short_verified = bool(args.has_l1_l2 and resolved_research_direction == "short")

    gate = evaluate_four_quadrant_gate(
        direction=args.direction,
        asset_class=plan["asset_class"],
        has_l1_l2_evidence=args.has_l1_l2,
        pending_verifications_count=args.pending_verifications,
        thesis_falsified=args.thesis_falsified,
        daily_alignment=daily_alignment,
        rr_ratio=plan.get("rr_ratio_raw") if plan.get("rr_ratio_raw") is not None else plan.get("rr_ratio"),
        min_rr=args.min_rr,
        hedge_only=args.hedge_only,
        is_pair_trade=args.pair_trade,
        total_quantity=plan.get("total_quantity"),
        within_capital_limits=plan.get("within_capital_limits", True),
        upstream_errors=upstream_errors,
        pair_leg_verified=args.pair_leg_verified,
        carry_adjusted_rr_ratio=(
            expression.get("carry_adjusted_rr_ratio_raw")
            if expression.get("carry_adjusted_rr_ratio_raw") is not None
            else expression.get("carry_adjusted_rr_ratio")
        ),
        curve_stale_or_error=bool(expression.get("curve_data_warning")),
        us_short_thesis_verified=explicit_us_short_verified,
        research_direction=resolved_research_direction,
        pair_leg_asset_class=getattr(args, "pair_leg_asset_class", None),
        pair_leg_short_thesis_verified=getattr(args, "pair_leg_short_thesis_verified", None),
        archive_state=archive_state,
        expectation_gap=explicit_eg if isinstance(explicit_eg, dict) else None,
    )

    stop_source = "live_30m_chanlun" if args.live else "manual_scenario"
    stop_timeframe = "30m" if args.live else "manual"
    plan["stop_source"] = stop_source
    plan["stop_timeframe"] = stop_timeframe
    plan["expectation_gap_summary"] = eg_summary

    output: dict[str, Any] = {
        "four_quadrant_gate": gate,
        "expression_and_carry": expression,
        "position_plan": plan,
        "expectation_gap_summary": eg_summary,
        "stop_source": stop_source,
        "stop_timeframe": stop_timeframe,
    }
    try:
        import decision_loop as _dl

        _sector_theme = ""
        if isinstance(archive_state, dict):
            _l1 = archive_state.get("layer1_drivers")
            if isinstance(_l1, dict):
                _sector_theme = str(_l1.get("primary") or "")
        output["pre_decision_brief"] = _dl.build_pre_decision_brief(
            args.symbol,
            asset_class=plan.get("asset_class"),
            sector_theme=_sector_theme,
            direction=args.direction,
            record_recall=False,
        )
    except Exception as exc:  # noqa: BLE001
        upstream_errors.append(f"pre_decision_brief unavailable: {exc}")
    dedup_warnings = list(dict.fromkeys(upstream_errors))
    if dedup_warnings:
        output["live_warnings"] = dedup_warnings
    return output


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        output = build_trade_plan(args)
    except PlanInputError as exc:
        parser.error(str(exc))
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2

    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
