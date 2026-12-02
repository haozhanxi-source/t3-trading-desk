#!/usr/bin/env python3
"""SQLite store for the Three-Ring Self-Evolving Investment System (``evolution/evolution.db``).

Physically isolated from both the live portfolio ledger (``portfolio/portfolio.db``) and the
market-data warehouse (``data/desk.db``).

Guarantees:
1. WAL journal mode + ``BEGIN IMMEDIATE`` write transactions + cross-process ``fcntl`` lock
   combined with per-path in-process ``threading.RLock``.
2. Automatic pytest isolation: when ``PYTEST_CURRENT_TEST`` is set and neither an explicit
   ``db_path`` nor ``EVOLUTION_DB_PATH`` is provided, routes to a process-scoped temporary SQLite
   file so unit tests never touch production ``evolution/evolution.db``.
3. Immutable L0 Constitutional Invariants exported as ``L0_CONSTITUTIONAL_INVARIANTS``.
"""
# ruff: noqa: EXE001, UP017
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_EVOLUTION_DIR = os.path.join(ROOT_DIR, "evolution")
DEFAULT_EVOLUTION_DB_PATH = os.path.join(DEFAULT_EVOLUTION_DIR, "evolution.db")

L0_CONSTITUTIONAL_INVARIANTS: tuple[dict[str, str], ...] = (
    {
        "id": "l0_max_dd_veto",
        "title": "最大回撤硬否决红线",
        "rule": "账户回撤达到 15% 触发警戒降仓，达到 20% 触发硬否决熔断，严禁无视回撤继续加码进攻。",
        "enforcement": "hard_veto",
    },
    {
        "id": "l0_a_share_long_only",
        "title": "A 股严格仅做多",
        "rule": "受限于融券制度与市场结构，A 股严格禁止直接做空及作为配对空头腿；卖点仅用于止盈避险或转译跨资产空头代理。",
        "enforcement": "hard_veto",
    },
    {
        "id": "l0_no_averaging_down",
        "title": "严禁浮亏摊平",
        "rule": "严禁在亏损头寸上补仓摊平成本；任何加仓必须建立在浮盈安全垫与止损上移锁定的前提之上。",
        "enforcement": "hard_veto",
    },
    {
        "id": "l0_single_sector_leader",
        "title": "单一板块龙头独占制",
        "rule": "同一板块/主驱动逻辑下只持有真正龙头，其余二三线跟风标的严禁叠加；双寡头例外最多并行 2 只且共享单份板块风险额度。",
        "enforcement": "hard_veto",
    },
    {
        "id": "l0_no_mean_reversion",
        "title": "摒弃均值回归逆势抄底",
        "rule": "禁止使用 RSI 超买超卖、布林带或均线回踩作为买卖依据；未背驰离开段严禁逆势摸顶抄底。",
        "enforcement": "hard_veto",
    },
    {
        "id": "l0_dual_timeframe_separation",
        "title": "日线定方向 + 30min 诞生交易",
        "rule": "日线级别缠论结构定主方向、大框架与空间；精确入场、加减仓与紧凑战术止损必须在 30min 缠论结构中诞生。",
        "enforcement": "hard_veto",
    },
    {
        "id": "l0_human_gate_for_rules",
        "title": "L0 不可自改与外环人工审批闸门",
        "rule": "系统严禁自主修改 L0 宪法铁律；外环对 L1-L4 参数或规则的任何变更必须先通过样本外验证并获得显式人工批准。",
        "enforcement": "hard_veto",
    },
)

FORBIDDEN_L0_KEYWORDS: tuple[str, ...] = (
    "l0_",
    "a_share_short",
    "disable_stop_loss",
    "average_down_on_loss",
    "remove_max_dd_veto",
    "bypass_leader_exclusivity",
    "enable_rsi_mean_reversion",
    "max_dd_veto",
    "a_share_long_only",
)

L0_MUTATION_ERROR_MSG = (
    "L0 constitutional invariants are immutable and cannot be modified by evolution proposals"
)


def _normalize_l0_guard_text(text: Any) -> str:
    return re.sub(r"[\s\-]+", "_", str(text or "").strip().lower())


def _assert_not_l0_mutation(
    target_layer: str,
    parameter_key: str,
    title: str = "",
    rationale: str = "",
) -> None:
    """Reject any storage-level write attempting to mutate L0 constitutional invariants."""
    if str(target_layer or "").strip().upper() == "L0":
        raise ValueError(L0_MUTATION_ERROR_MSG)

    forbidden: set[str] = {_normalize_l0_guard_text(k) for k in FORBIDDEN_L0_KEYWORDS}
    for inv in L0_CONSTITUTIONAL_INVARIANTS:
        inv_id = _normalize_l0_guard_text(inv.get("id", ""))
        if inv_id:
            forbidden.add(inv_id)

    combined = " ".join(
        [
            _normalize_l0_guard_text(parameter_key),
            _normalize_l0_guard_text(title),
            _normalize_l0_guard_text(rationale),
        ]
    )
    for kw in forbidden:
        if kw and kw in combined:
            raise ValueError(L0_MUTATION_ERROR_MSG)

_STORE_CACHE_LOCK = threading.Lock()
_STORE_CACHE: dict[str, EvolutionStore] = {}

_INPROC_LOCKS_GUARD = threading.Lock()
_INPROC_LOCKS: dict[str, threading.RLock] = {}


def utc_now_iso() -> str:
    """Return second-precision UTC ISO-8601 timestamp."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_evolution_db_path(db_path: str | None = None) -> str:
    """Resolve evolution SQLite DB path with automatic pytest isolation."""
    if db_path:
        return os.path.abspath(str(db_path))
    env_path = os.environ.get("EVOLUTION_DB_PATH", "").strip()
    if env_path:
        return os.path.abspath(env_path)
    if "PYTEST_CURRENT_TEST" in os.environ:
        return os.path.join(tempfile.gettempdir(), f"trading_desk_evolution_pytest_{os.getpid()}.db")
    return DEFAULT_EVOLUTION_DB_PATH


def _get_inproc_lock(lock_path: str) -> threading.RLock:
    with _INPROC_LOCKS_GUARD:
        lock = _INPROC_LOCKS.get(lock_path)
        if lock is None:
            lock = threading.RLock()
            _INPROC_LOCKS[lock_path] = lock
        return lock


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _json_loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if not isinstance(raw, str):
        return raw
    s = raw.strip()
    if not s:
        return default
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return default


def _coerce_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    f = float(value)
    if not math.isfinite(f):
        return None
    return f


def _coerce_json_field(record: dict[str, Any], key: str, json_key: str, default: Any) -> str:
    if key in record and record[key] is not None:
        val = record[key]
        if isinstance(val, str):
            parsed = _json_loads(val, None)
            return _json_dumps(parsed if parsed is not None else val)
        return _json_dumps(val)
    if json_key in record and record[json_key] is not None:
        val = record[json_key]
        if isinstance(val, str):
            parsed = _json_loads(val, default)
            return _json_dumps(parsed)
        return _json_dumps(val)
    return _json_dumps(default)


class EvolutionStore:
    """Thread- and process-safe SQLite store for episodic memory, proposals, backfill runs, and L3 predictions."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = resolve_evolution_db_path(db_path)
        self._lock_path = os.path.join(os.path.dirname(self.db_path), ".evolution.lock")
        self.ensure_schema()

    @contextlib.contextmanager
    def _file_lock(self):
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tlock = _get_inproc_lock(self._lock_path)
        with tlock, open(self._lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    def _connect(self) -> sqlite3.Connection:
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextlib.contextmanager
    def _write_tx(self):
        with self._file_lock():
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    @contextlib.contextmanager
    def _read_conn(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        """Create all evolution tables and indexes if they do not exist."""
        with self._write_tx() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS episodic_memory (
                    episode_id TEXT PRIMARY KEY,
                    layer TEXT NOT NULL,
                    case_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    regime_signature_json TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    sector_theme TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    structure_pattern TEXT NOT NULL,
                    trigger_pattern TEXT NOT NULL,
                    failure_mode TEXT NOT NULL,
                    lesson_summary TEXT NOT NULL,
                    leading_indicators_json TEXT NOT NULL,
                    evidence_refs_json TEXT NOT NULL,
                    r_multiple REAL,
                    active INTEGER NOT NULL DEFAULT 1,
                    times_recalled INTEGER NOT NULL DEFAULT 0,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodic_layer_active ON episodic_memory(layer, active, updated_at_utc)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodic_asset_case ON episodic_memory(asset_class, case_type, active)"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS evolution_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    target_layer TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    parameter_key TEXT NOT NULL,
                    current_value_json TEXT NOT NULL,
                    proposed_value_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    evidence_sample_count INTEGER NOT NULL DEFAULT 0,
                    evidence_refs_json TEXT NOT NULL,
                    verification_report_json TEXT NOT NULL,
                    gate_passed INTEGER NOT NULL DEFAULT 0,
                    reviewer_note TEXT NOT NULL DEFAULT '',
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    approved_at_utc TEXT,
                    applied_at_utc TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_proposals_status_layer ON evolution_proposals(status, target_layer, updated_at_utc)"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS backfill_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at_utc TEXT NOT NULL,
                    completed_at_utc TEXT NOT NULL,
                    opportunities_checked INTEGER NOT NULL,
                    opportunities_updated INTEGER NOT NULL,
                    predictions_checked INTEGER NOT NULL,
                    predictions_updated INTEGER NOT NULL,
                    errors_count INTEGER NOT NULL,
                    summary_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_backfill_completed ON backfill_runs(completed_at_utc)"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS l3_prediction_ledger (
                    prediction_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    archive_revision INTEGER NOT NULL,
                    recorded_at_utc TEXT NOT NULL,
                    direction_bias TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    predicted_prob REAL NOT NULL,
                    anchor_price REAL,
                    benchmark_symbol TEXT NOT NULL DEFAULT '',
                    leading_kpis_json TEXT NOT NULL,
                    red_team_risks_json TEXT NOT NULL,
                    horizon_outcomes_json TEXT NOT NULL,
                    brier_score_90d REAL,
                    red_team_realized INTEGER,
                    updated_at_utc TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_l3_pred_symbol_rev ON l3_prediction_ledger(symbol, archive_revision)"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS walkforward_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at_utc TEXT NOT NULL,
                    completed_at_utc TEXT NOT NULL,
                    desk_db_path TEXT NOT NULL DEFAULT '',
                    symbols_count INTEGER NOT NULL DEFAULT 0,
                    signals_count INTEGER NOT NULL DEFAULT 0,
                    is_trades_count INTEGER NOT NULL DEFAULT 0,
                    oos_trades_count INTEGER NOT NULL DEFAULT 0,
                    split_cutoff_date TEXT NOT NULL DEFAULT '',
                    baseline_is_expectancy_r REAL,
                    baseline_oos_expectancy_r REAL,
                    baseline_oos_max_dd_r REAL,
                    candidates_tested INTEGER NOT NULL DEFAULT 0,
                    winners_count INTEGER NOT NULL DEFAULT 0,
                    episodes_distilled INTEGER NOT NULL DEFAULT 0,
                    proposals_created INTEGER NOT NULL DEFAULT 0,
                    runtime_seconds REAL,
                    report_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_walkforward_completed ON walkforward_runs(completed_at_utc)"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS decision_ledger (
                    decision_id TEXT PRIMARY KEY,
                    decided_at_utc TEXT NOT NULL,
                    sample_regime TEXT NOT NULL DEFAULT 'oos_forward',
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    sector_theme TEXT NOT NULL DEFAULT '',
                    direction TEXT NOT NULL,
                    decision_type TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'tracking',
                    confidence TEXT NOT NULL DEFAULT 'medium',
                    reason_tag TEXT NOT NULL DEFAULT '',
                    reason_summary TEXT NOT NULL DEFAULT '',
                    frozen_snapshot_json TEXT NOT NULL,
                    recalled_episode_ids_json TEXT NOT NULL DEFAULT '[]',
                    pre_decision_stats_json TEXT NOT NULL DEFAULT '{}',
                    linked_position_id TEXT,
                    linked_archive_rev INTEGER,
                    parent_decision_id TEXT,
                    counterfactual_verdict TEXT NOT NULL DEFAULT 'pending',
                    needs_review INTEGER NOT NULL DEFAULT 0,
                    needs_review_reason TEXT NOT NULL DEFAULT '',
                    thesis_verdict TEXT,
                    timing_execution_verdict TEXT,
                    review_note TEXT NOT NULL DEFAULT '',
                    realized_r REAL,
                    capture_ratio REAL,
                    rule_generation TEXT NOT NULL DEFAULT 'gen-0',
                    distilled_episode_id TEXT,
                    reviewed_at_utc TEXT,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                )
                """
            )
            # Idempotent column migration for existing decision_ledger tables
            existing_dl_cols = {
                str(r[1])
                for r in conn.execute("PRAGMA table_info(decision_ledger)").fetchall()
            }
            if "realized_r" not in existing_dl_cols:
                conn.execute("ALTER TABLE decision_ledger ADD COLUMN realized_r REAL")
            if "capture_ratio" not in existing_dl_cols:
                conn.execute("ALTER TABLE decision_ledger ADD COLUMN capture_ratio REAL")
            if "rule_generation" not in existing_dl_cols:
                conn.execute(
                    "ALTER TABLE decision_ledger ADD COLUMN rule_generation TEXT NOT NULL DEFAULT 'gen-0'"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_decision_type_status ON decision_ledger(decision_type, status, decided_at_utc)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_decision_symbol_date ON decision_ledger(symbol, decided_at_utc)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_decision_needs_review ON decision_ledger(needs_review, decided_at_utc)"
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_decision_ledger_freeze_snapshot
                BEFORE UPDATE ON decision_ledger
                WHEN NEW.frozen_snapshot_json != OLD.frozen_snapshot_json
                BEGIN
                    SELECT RAISE(ABORT, 'frozen_snapshot_json is immutable');
                END
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS decision_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    decision_id TEXT NOT NULL,
                    horizon_key TEXT NOT NULL,
                    target_date TEXT NOT NULL,
                    checked_at_utc TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    price_at_check REAL,
                    return_pct REAL,
                    mfe_pct REAL,
                    mae_pct REAL,
                    mfe_r REAL,
                    mae_r REAL,
                    hit_entry INTEGER NOT NULL DEFAULT 0,
                    hit_stop INTEGER NOT NULL DEFAULT 0,
                    hit_target INTEGER NOT NULL DEFAULT 0,
                    hit_invalidation INTEGER NOT NULL DEFAULT 0,
                    trigger_status_json TEXT NOT NULL DEFAULT '{}',
                    counterfactual_label TEXT NOT NULL DEFAULT 'pending',
                    notes TEXT NOT NULL DEFAULT '',
                    UNIQUE(decision_id, horizon_key)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_decision_ckpt_decision ON decision_checkpoints(decision_id, horizon_key)"
            )

    # ------------------------------------------------------------------
    # Table 1: episodic_memory
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_episode(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "episode_id": str(row["episode_id"]),
            "layer": str(row["layer"]),
            "case_type": str(row["case_type"]),
            "title": str(row["title"]),
            "regime_signature": _json_loads(row["regime_signature_json"], {}),
            "asset_class": str(row["asset_class"]),
            "sector_theme": str(row["sector_theme"]),
            "direction": str(row["direction"]),
            "structure_pattern": str(row["structure_pattern"]),
            "trigger_pattern": str(row["trigger_pattern"]),
            "failure_mode": str(row["failure_mode"]),
            "lesson_summary": str(row["lesson_summary"]),
            "leading_indicators": _json_loads(row["leading_indicators_json"], []),
            "evidence_refs": _json_loads(row["evidence_refs_json"], []),
            "r_multiple": float(row["r_multiple"]) if row["r_multiple"] is not None else None,
            "active": bool(row["active"]),
            "times_recalled": int(row["times_recalled"]),
            "created_at_utc": str(row["created_at_utc"]),
            "updated_at_utc": str(row["updated_at_utc"]),
        }

    def upsert_episode(self, record: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise TypeError("episode record must be a dict")
        now = utc_now_iso()
        episode_id = str(record.get("episode_id") or f"ep_{uuid.uuid4().hex[:12]}").strip()
        if not episode_id:
            raise ValueError("episode_id must be non-empty")

        layer = str(record.get("layer") or "L4").strip().upper()
        case_type = str(record.get("case_type") or "anti_pattern").strip().lower()
        title = str(record.get("title") or "").strip()
        if not title:
            raise ValueError("episode title must be non-empty")

        regime_sig_json = _coerce_json_field(record, "regime_signature", "regime_signature_json", {})
        asset_class = str(record.get("asset_class") or "all").strip().lower()
        sector_theme = str(record.get("sector_theme") or "").strip().lower()
        direction = str(record.get("direction") or "both").strip().lower()
        structure_pattern = str(record.get("structure_pattern") or "").strip()
        trigger_pattern = str(record.get("trigger_pattern") or "").strip()
        failure_mode = str(record.get("failure_mode") or "").strip()
        lesson_summary = str(record.get("lesson_summary") or "").strip()
        leading_ind_json = _coerce_json_field(record, "leading_indicators", "leading_indicators_json", [])
        evidence_refs_json = _coerce_json_field(record, "evidence_refs", "evidence_refs_json", [])
        r_multiple = _coerce_optional_float(record.get("r_multiple"))
        active = 1 if bool(record.get("active", True)) else 0
        times_recalled = max(0, int(record.get("times_recalled", 0)))
        created_at = str(record.get("created_at_utc") or now)
        updated_at = str(record.get("updated_at_utc") or now)

        with self._write_tx() as conn:
            existing = conn.execute(
                "SELECT created_at_utc, times_recalled FROM episodic_memory WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            if existing is not None:
                created_at = str(existing["created_at_utc"])
                if "times_recalled" not in record:
                    times_recalled = int(existing["times_recalled"])
            conn.execute(
                """
                INSERT INTO episodic_memory (
                    episode_id, layer, case_type, title, regime_signature_json,
                    asset_class, sector_theme, direction, structure_pattern, trigger_pattern,
                    failure_mode, lesson_summary, leading_indicators_json, evidence_refs_json,
                    r_multiple, active, times_recalled, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    layer = excluded.layer,
                    case_type = excluded.case_type,
                    title = excluded.title,
                    regime_signature_json = excluded.regime_signature_json,
                    asset_class = excluded.asset_class,
                    sector_theme = excluded.sector_theme,
                    direction = excluded.direction,
                    structure_pattern = excluded.structure_pattern,
                    trigger_pattern = excluded.trigger_pattern,
                    failure_mode = excluded.failure_mode,
                    lesson_summary = excluded.lesson_summary,
                    leading_indicators_json = excluded.leading_indicators_json,
                    evidence_refs_json = excluded.evidence_refs_json,
                    r_multiple = excluded.r_multiple,
                    active = excluded.active,
                    times_recalled = excluded.times_recalled,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    episode_id,
                    layer,
                    case_type,
                    title,
                    regime_sig_json,
                    asset_class,
                    sector_theme,
                    direction,
                    structure_pattern,
                    trigger_pattern,
                    failure_mode,
                    lesson_summary,
                    leading_ind_json,
                    evidence_refs_json,
                    r_multiple,
                    active,
                    times_recalled,
                    created_at,
                    updated_at,
                ),
            )
            row = conn.execute(
                "SELECT * FROM episodic_memory WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            assert row is not None
            return self._decode_episode(row)

    def get_episode(self, episode_id: str) -> dict[str, Any] | None:
        ep_id = (episode_id or "").strip()
        if not ep_id:
            return None
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM episodic_memory WHERE episode_id = ?",
                (ep_id,),
            ).fetchone()
            return self._decode_episode(row) if row is not None else None

    def list_episodes(
        self,
        *,
        layer: str | None = None,
        case_type: str | None = None,
        asset_class: str | None = None,
        active_only: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if layer is not None:
            clauses.append("layer = ?")
            params.append(str(layer).strip().upper())
        if case_type is not None:
            clauses.append("case_type = ?")
            params.append(str(case_type).strip().lower())
        if asset_class is not None:
            clauses.append("asset_class = ?")
            params.append(str(asset_class).strip().lower())
        if active_only:
            clauses.append("active = 1")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        eff_limit = max(1, int(limit))
        params.append(eff_limit)
        with self._read_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM episodic_memory {where_sql} ORDER BY updated_at_utc DESC, episode_id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [self._decode_episode(r) for r in rows]

    def update_episode(self, episode_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        ep_id = (episode_id or "").strip()
        if not ep_id:
            raise ValueError("episode_id must be non-empty")
        if not isinstance(patch, dict):
            raise TypeError("patch must be a dict")
        existing = self.get_episode(ep_id)
        if existing is None:
            raise KeyError(f"Episode not found: {ep_id}")
        merged = dict(existing)
        merged.update(patch)
        merged["episode_id"] = ep_id
        merged["updated_at_utc"] = utc_now_iso()
        return self.upsert_episode(merged)

    def increment_episode_recall(self, episode_ids: list[str]) -> None:
        clean_ids = [str(eid).strip() for eid in (episode_ids or []) if str(eid).strip()]
        if not clean_ids:
            return
        now = utc_now_iso()
        with self._write_tx() as conn:
            conn.executemany(
                "UPDATE episodic_memory SET times_recalled = times_recalled + 1, updated_at_utc = ? WHERE episode_id = ?",
                [(now, eid) for eid in clean_ids],
            )

    # ------------------------------------------------------------------
    # Table 2: evolution_proposals
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_proposal(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "proposal_id": str(row["proposal_id"]),
            "target_layer": str(row["target_layer"]),
            "category": str(row["category"]),
            "title": str(row["title"]),
            "rationale": str(row["rationale"]),
            "parameter_key": str(row["parameter_key"]),
            "current_value": _json_loads(row["current_value_json"], None),
            "proposed_value": _json_loads(row["proposed_value_json"], None),
            "status": str(row["status"]),
            "evidence_sample_count": int(row["evidence_sample_count"]),
            "evidence_refs": _json_loads(row["evidence_refs_json"], []),
            "verification_report": _json_loads(row["verification_report_json"], {}),
            "gate_passed": bool(row["gate_passed"]),
            "reviewer_note": str(row["reviewer_note"] or ""),
            "created_at_utc": str(row["created_at_utc"]),
            "updated_at_utc": str(row["updated_at_utc"]),
            "approved_at_utc": str(row["approved_at_utc"]) if row["approved_at_utc"] is not None else None,
            "applied_at_utc": str(row["applied_at_utc"]) if row["applied_at_utc"] is not None else None,
        }

    def upsert_proposal(self, record: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise TypeError("proposal record must be a dict")
        now = utc_now_iso()
        proposal_id = str(record.get("proposal_id") or f"prop_{uuid.uuid4().hex[:12]}").strip()
        if not proposal_id:
            raise ValueError("proposal_id must be non-empty")

        target_layer = str(record.get("target_layer") or "L4").strip().upper()
        category = str(record.get("category") or "threshold_tuning").strip().lower()
        title = str(record.get("title") or "").strip()
        if not title:
            raise ValueError("proposal title must be non-empty")
        rationale = str(record.get("rationale") or "").strip()
        parameter_key = str(record.get("parameter_key") or "").strip()
        _assert_not_l0_mutation(target_layer, parameter_key, title=title, rationale=rationale)

        current_value_json = _coerce_json_field(record, "current_value", "current_value_json", None)
        proposed_value_json = _coerce_json_field(record, "proposed_value", "proposed_value_json", None)
        status = str(record.get("status") or "draft").strip().lower()
        evidence_sample_count = max(0, int(record.get("evidence_sample_count", 0)))
        evidence_refs_json = _coerce_json_field(record, "evidence_refs", "evidence_refs_json", [])
        verification_report_json = _coerce_json_field(
            record, "verification_report", "verification_report_json", {}
        )
        gate_passed = 1 if bool(record.get("gate_passed", False)) else 0
        reviewer_note = str(record.get("reviewer_note") or "")
        created_at = str(record.get("created_at_utc") or now)
        updated_at = str(record.get("updated_at_utc") or now)
        approved_at = record.get("approved_at_utc")
        applied_at = record.get("applied_at_utc")

        with self._write_tx() as conn:
            existing = conn.execute(
                "SELECT created_at_utc, status, approved_at_utc, applied_at_utc "
                "FROM evolution_proposals WHERE proposal_id = ?",
                (proposal_id,),
            ).fetchone()
            if existing is None:
                if status != "draft":
                    raise ValueError(
                        f"New proposal must start in 'draft' status, got {status!r}"
                    )
                approved_at = None
                applied_at = None
            else:
                created_at = str(existing["created_at_utc"])
                cur_status = str(existing["status"])
                if status != cur_status and status in {"approved", "applied"}:
                    raise ValueError(
                        f"Cannot transition proposal {proposal_id!r} to {status!r} via upsert_proposal; "
                        "use transition_proposal()"
                    )
                if cur_status != "approved" and approved_at != existing["approved_at_utc"] and approved_at is not None:
                    raise ValueError(
                        f"Cannot set approved_at_utc via upsert_proposal for proposal {proposal_id!r}; "
                        "use transition_proposal()"
                    )
                if cur_status != "applied" and applied_at != existing["applied_at_utc"] and applied_at is not None:
                    raise ValueError(
                        f"Cannot set applied_at_utc via upsert_proposal for proposal {proposal_id!r}; "
                        "use transition_proposal()"
                    )
            conn.execute(
                """
                INSERT INTO evolution_proposals (
                    proposal_id, target_layer, category, title, rationale, parameter_key,
                    current_value_json, proposed_value_json, status, evidence_sample_count,
                    evidence_refs_json, verification_report_json, gate_passed, reviewer_note,
                    created_at_utc, updated_at_utc, approved_at_utc, applied_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(proposal_id) DO UPDATE SET
                    target_layer = excluded.target_layer,
                    category = excluded.category,
                    title = excluded.title,
                    rationale = excluded.rationale,
                    parameter_key = excluded.parameter_key,
                    current_value_json = excluded.current_value_json,
                    proposed_value_json = excluded.proposed_value_json,
                    status = excluded.status,
                    evidence_sample_count = excluded.evidence_sample_count,
                    evidence_refs_json = excluded.evidence_refs_json,
                    verification_report_json = excluded.verification_report_json,
                    gate_passed = excluded.gate_passed,
                    reviewer_note = excluded.reviewer_note,
                    updated_at_utc = excluded.updated_at_utc,
                    approved_at_utc = excluded.approved_at_utc,
                    applied_at_utc = excluded.applied_at_utc
                """,
                (
                    proposal_id,
                    target_layer,
                    category,
                    title,
                    rationale,
                    parameter_key,
                    current_value_json,
                    proposed_value_json,
                    status,
                    evidence_sample_count,
                    evidence_refs_json,
                    verification_report_json,
                    gate_passed,
                    reviewer_note,
                    created_at,
                    updated_at,
                    str(approved_at) if approved_at is not None else None,
                    str(applied_at) if applied_at is not None else None,
                ),
            )
            row = conn.execute(
                "SELECT * FROM evolution_proposals WHERE proposal_id = ?",
                (proposal_id,),
            ).fetchone()
            assert row is not None
            return self._decode_proposal(row)

    def save_proposal_dedup(self, proposal: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Atomically insert a new draft proposal unless an open proposal with the same parameter_key & value exists."""
        if not isinstance(proposal, dict):
            raise TypeError("proposal record must be a dict")
        now = utc_now_iso()
        proposal_id = str(proposal.get("proposal_id") or f"prop_{uuid.uuid4().hex[:12]}").strip()
        if not proposal_id:
            raise ValueError("proposal_id must be non-empty")

        target_layer = str(proposal.get("target_layer") or "L4").strip().upper()
        category = str(proposal.get("category") or "threshold_tuning").strip().lower()
        title = str(proposal.get("title") or "").strip()
        if not title:
            raise ValueError("proposal title must be non-empty")
        rationale = str(proposal.get("rationale") or "").strip()
        parameter_key = str(proposal.get("parameter_key") or "").strip()
        _assert_not_l0_mutation(target_layer, parameter_key, title=title, rationale=rationale)

        current_value_json = _coerce_json_field(proposal, "current_value", "current_value_json", None)
        proposed_value_json = _coerce_json_field(proposal, "proposed_value", "proposed_value_json", None)
        status = str(proposal.get("status") or "draft").strip().lower()
        if status != "draft":
            raise ValueError(f"New proposal must start in 'draft' status, got {status!r}")
        evidence_sample_count = max(0, int(proposal.get("evidence_sample_count", 0)))
        evidence_refs_json = _coerce_json_field(proposal, "evidence_refs", "evidence_refs_json", [])
        verification_report_json = _coerce_json_field(
            proposal, "verification_report", "verification_report_json", {}
        )
        gate_passed = 1 if bool(proposal.get("gate_passed", False)) else 0
        reviewer_note = str(proposal.get("reviewer_note") or "")
        created_at = str(proposal.get("created_at_utc") or now)
        updated_at = str(proposal.get("updated_at_utc") or now)

        parsed_proposed = _json_loads(proposed_value_json, None)
        is_numeric_prop = (
            isinstance(parsed_proposed, (int, float))
            and not isinstance(parsed_proposed, bool)
            and math.isfinite(float(parsed_proposed))
        )

        with self._write_tx() as conn:
            open_rows = conn.execute(
                """
                SELECT * FROM evolution_proposals
                WHERE status IN ('draft', 'verified', 'approved', 'applied')
                  AND parameter_key = ?
                ORDER BY updated_at_utc DESC, proposal_id DESC
                """,
                (parameter_key,),
            ).fetchall()
            for row in open_rows:
                existing_val = _json_loads(row["proposed_value_json"], None)
                if is_numeric_prop:
                    if (
                        isinstance(existing_val, (int, float))
                        and not isinstance(existing_val, bool)
                        and math.isfinite(float(existing_val))
                        and abs(float(existing_val) - float(parsed_proposed)) < 1e-6
                    ):
                        return self._decode_proposal(row), False
                elif existing_val == parsed_proposed:
                    return self._decode_proposal(row), False

            conn.execute(
                """
                INSERT INTO evolution_proposals (
                    proposal_id, target_layer, category, title, rationale, parameter_key,
                    current_value_json, proposed_value_json, status, evidence_sample_count,
                    evidence_refs_json, verification_report_json, gate_passed, reviewer_note,
                    created_at_utc, updated_at_utc, approved_at_utc, applied_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal_id,
                    target_layer,
                    category,
                    title,
                    rationale,
                    parameter_key,
                    current_value_json,
                    proposed_value_json,
                    "draft",
                    evidence_sample_count,
                    evidence_refs_json,
                    verification_report_json,
                    gate_passed,
                    reviewer_note,
                    created_at,
                    updated_at,
                    None,
                    None,
                ),
            )
            inserted = conn.execute(
                "SELECT * FROM evolution_proposals WHERE proposal_id = ?",
                (proposal_id,),
            ).fetchone()
            assert inserted is not None
            return self._decode_proposal(inserted), True

    def transition_proposal(
        self,
        proposal_id: str,
        *,
        expected_statuses: tuple[str, ...],
        new_status: str,
        patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically transition a proposal's status using compare-and-swap inside BEGIN IMMEDIATE."""
        pid = (proposal_id or "").strip()
        if not pid:
            raise ValueError("proposal_id must be non-empty")
        if patch is not None and not isinstance(patch, dict):
            raise TypeError("patch must be a dict or None")
        norm_expected = tuple(str(s).strip().lower() for s in expected_statuses)
        norm_new = str(new_status or "").strip().lower()
        if not norm_new:
            raise ValueError("new_status must be non-empty")

        now = utc_now_iso()
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT * FROM evolution_proposals WHERE proposal_id = ?",
                (pid,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Proposal not found: {pid}")
            cur_status = str(row["status"]).strip().lower()
            if cur_status not in norm_expected:
                raise ValueError(
                    f"Invalid proposal transition: current status '{cur_status}' not in {expected_statuses}"
                )

            existing = self._decode_proposal(row)
            merged = dict(existing)
            if patch:
                merged.update(patch)
            merged["proposal_id"] = pid
            merged["status"] = norm_new
            merged["updated_at_utc"] = str((patch or {}).get("updated_at_utc") or now)

            target_layer = str(merged.get("target_layer") or "L4").strip().upper()
            category = str(merged.get("category") or "threshold_tuning").strip().lower()
            title = str(merged.get("title") or "").strip()
            if not title:
                raise ValueError("proposal title must be non-empty")
            rationale = str(merged.get("rationale") or "").strip()
            parameter_key = str(merged.get("parameter_key") or "").strip()
            _assert_not_l0_mutation(target_layer, parameter_key, title=title, rationale=rationale)

            if norm_new == "applied" and not str(merged.get("approved_at_utc") or "").strip():
                raise ValueError(
                    f"Cannot transition proposal {pid!r} to 'applied' without approved_at_utc"
                )

            current_value_json = _coerce_json_field(merged, "current_value", "current_value_json", None)
            proposed_value_json = _coerce_json_field(merged, "proposed_value", "proposed_value_json", None)
            evidence_sample_count = max(0, int(merged.get("evidence_sample_count", 0)))
            evidence_refs_json = _coerce_json_field(merged, "evidence_refs", "evidence_refs_json", [])
            verification_report_json = _coerce_json_field(
                merged, "verification_report", "verification_report_json", {}
            )
            gate_passed = 1 if bool(merged.get("gate_passed", False)) else 0
            reviewer_note = str(merged.get("reviewer_note") or "")
            approved_at = merged.get("approved_at_utc")
            applied_at = merged.get("applied_at_utc")

            cursor = conn.execute(
                """
                UPDATE evolution_proposals
                SET target_layer = ?,
                    category = ?,
                    title = ?,
                    rationale = ?,
                    parameter_key = ?,
                    current_value_json = ?,
                    proposed_value_json = ?,
                    status = ?,
                    evidence_sample_count = ?,
                    evidence_refs_json = ?,
                    verification_report_json = ?,
                    gate_passed = ?,
                    reviewer_note = ?,
                    updated_at_utc = ?,
                    approved_at_utc = ?,
                    applied_at_utc = ?
                WHERE proposal_id = ? AND status = ?
                """,
                (
                    target_layer,
                    category,
                    title,
                    rationale,
                    parameter_key,
                    current_value_json,
                    proposed_value_json,
                    norm_new,
                    evidence_sample_count,
                    evidence_refs_json,
                    verification_report_json,
                    gate_passed,
                    reviewer_note,
                    merged["updated_at_utc"],
                    str(approved_at) if approved_at is not None else None,
                    str(applied_at) if applied_at is not None else None,
                    pid,
                    str(row["status"]),
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError(
                    f"Concurrent modification detected while transitioning proposal {pid!r}"
                )
            updated = conn.execute(
                "SELECT * FROM evolution_proposals WHERE proposal_id = ?",
                (pid,),
            ).fetchone()
            assert updated is not None
            return self._decode_proposal(updated)

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        pid = (proposal_id or "").strip()
        if not pid:
            return None
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM evolution_proposals WHERE proposal_id = ?",
                (pid,),
            ).fetchone()
            return self._decode_proposal(row) if row is not None else None

    def list_proposals(
        self,
        *,
        status: str | None = None,
        target_layer: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(str(status).strip().lower())
        if target_layer is not None:
            clauses.append("target_layer = ?")
            params.append(str(target_layer).strip().upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        eff_limit = max(1, int(limit))
        params.append(eff_limit)
        with self._read_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM evolution_proposals {where_sql} ORDER BY updated_at_utc DESC, proposal_id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [self._decode_proposal(r) for r in rows]

    def update_proposal(self, proposal_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        pid = (proposal_id or "").strip()
        if not pid:
            raise ValueError("proposal_id must be non-empty")
        if not isinstance(patch, dict):
            raise TypeError("patch must be a dict")
        existing = self.get_proposal(pid)
        if existing is None:
            raise KeyError(f"Proposal not found: {pid}")
        merged = dict(existing)
        merged.update(patch)
        _assert_not_l0_mutation(
            str(merged.get("target_layer") or ""),
            str(merged.get("parameter_key") or ""),
            title=str(merged.get("title") or ""),
            rationale=str(merged.get("rationale") or ""),
        )
        merged["proposal_id"] = pid
        merged["updated_at_utc"] = utc_now_iso()
        return self.upsert_proposal(merged)

    # ------------------------------------------------------------------
    # Table 3: backfill_runs
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_backfill_run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": str(row["run_id"]),
            "started_at_utc": str(row["started_at_utc"]),
            "completed_at_utc": str(row["completed_at_utc"]),
            "opportunities_checked": int(row["opportunities_checked"]),
            "opportunities_updated": int(row["opportunities_updated"]),
            "predictions_checked": int(row["predictions_checked"]),
            "predictions_updated": int(row["predictions_updated"]),
            "errors_count": int(row["errors_count"]),
            "summary": _json_loads(row["summary_json"], {}),
        }

    def record_backfill_run(self, record: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise TypeError("backfill run record must be a dict")
        now = utc_now_iso()
        run_id = str(record.get("run_id") or f"bf_{uuid.uuid4().hex[:12]}").strip()
        started_at = str(record.get("started_at_utc") or now)
        completed_at = str(record.get("completed_at_utc") or now)
        opp_checked = max(0, int(record.get("opportunities_checked", 0)))
        opp_updated = max(0, int(record.get("opportunities_updated", 0)))
        pred_checked = max(0, int(record.get("predictions_checked", 0)))
        pred_updated = max(0, int(record.get("predictions_updated", 0)))
        errors_count = max(0, int(record.get("errors_count", 0)))
        summary_json = _coerce_json_field(record, "summary", "summary_json", {})

        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO backfill_runs (
                    run_id, started_at_utc, completed_at_utc,
                    opportunities_checked, opportunities_updated,
                    predictions_checked, predictions_updated,
                    errors_count, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    started_at_utc = excluded.started_at_utc,
                    completed_at_utc = excluded.completed_at_utc,
                    opportunities_checked = excluded.opportunities_checked,
                    opportunities_updated = excluded.opportunities_updated,
                    predictions_checked = excluded.predictions_checked,
                    predictions_updated = excluded.predictions_updated,
                    errors_count = excluded.errors_count,
                    summary_json = excluded.summary_json
                """,
                (
                    run_id,
                    started_at,
                    completed_at,
                    opp_checked,
                    opp_updated,
                    pred_checked,
                    pred_updated,
                    errors_count,
                    summary_json,
                ),
            )
            row = conn.execute(
                "SELECT * FROM backfill_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            assert row is not None
            return self._decode_backfill_run(row)

    def list_backfill_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        eff_limit = max(1, int(limit))
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM backfill_runs ORDER BY completed_at_utc DESC, run_id DESC LIMIT ?",
                (eff_limit,),
            ).fetchall()
            return [self._decode_backfill_run(r) for r in rows]

    # ------------------------------------------------------------------
    # Table 4: l3_prediction_ledger
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_l3_prediction(row: sqlite3.Row) -> dict[str, Any]:
        raw_rt = row["red_team_realized"]
        return {
            "prediction_id": str(row["prediction_id"]),
            "symbol": str(row["symbol"]),
            "market": str(row["market"]),
            "archive_revision": int(row["archive_revision"]),
            "recorded_at_utc": str(row["recorded_at_utc"]),
            "direction_bias": str(row["direction_bias"]),
            "confidence": str(row["confidence"]),
            "predicted_prob": float(row["predicted_prob"]),
            "anchor_price": float(row["anchor_price"]) if row["anchor_price"] is not None else None,
            "benchmark_symbol": str(row["benchmark_symbol"] or ""),
            "leading_kpis": _json_loads(row["leading_kpis_json"], []),
            "red_team_risks": _json_loads(row["red_team_risks_json"], []),
            "horizon_outcomes": _json_loads(row["horizon_outcomes_json"], {}),
            "brier_score_90d": float(row["brier_score_90d"]) if row["brier_score_90d"] is not None else None,
            "red_team_realized": None if raw_rt is None else bool(raw_rt),
            "updated_at_utc": str(row["updated_at_utc"]),
        }

    def record_l3_prediction(self, record: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise TypeError("l3 prediction record must be a dict")
        now = utc_now_iso()
        symbol = str(record.get("symbol") or "").strip().upper()
        if not symbol:
            raise ValueError("symbol must be non-empty")
        market = str(record.get("market") or "").strip().upper()
        archive_revision = int(record.get("archive_revision", 1))
        prediction_id = str(
            record.get("prediction_id") or f"l3_{symbol}_{archive_revision}_{uuid.uuid4().hex[:8]}"
        ).strip()
        recorded_at = str(record.get("recorded_at_utc") or now)
        direction_bias = str(record.get("direction_bias") or "neutral").strip().lower()
        confidence = str(record.get("confidence") or "medium").strip().lower()
        predicted_prob = float(record.get("predicted_prob", 0.5))
        if not math.isfinite(predicted_prob):
            predicted_prob = 0.5
        predicted_prob = max(0.0, min(1.0, predicted_prob))
        anchor_price = _coerce_optional_float(record.get("anchor_price"))
        benchmark_symbol = str(record.get("benchmark_symbol") or "").strip().upper()
        leading_kpis_json = _coerce_json_field(record, "leading_kpis", "leading_kpis_json", [])
        red_team_risks_json = _coerce_json_field(record, "red_team_risks", "red_team_risks_json", [])
        horizon_outcomes_json = _coerce_json_field(record, "horizon_outcomes", "horizon_outcomes_json", {})
        brier_score_90d = _coerce_optional_float(record.get("brier_score_90d"))
        raw_rt = record.get("red_team_realized")
        red_team_realized = None if raw_rt is None else (1 if bool(raw_rt) else 0)
        updated_at = str(record.get("updated_at_utc") or now)

        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO l3_prediction_ledger (
                    prediction_id, symbol, market, archive_revision, recorded_at_utc,
                    direction_bias, confidence, predicted_prob, anchor_price, benchmark_symbol,
                    leading_kpis_json, red_team_risks_json, horizon_outcomes_json,
                    brier_score_90d, red_team_realized, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(prediction_id) DO UPDATE SET
                    symbol = excluded.symbol,
                    market = excluded.market,
                    archive_revision = excluded.archive_revision,
                    direction_bias = excluded.direction_bias,
                    confidence = excluded.confidence,
                    predicted_prob = excluded.predicted_prob,
                    anchor_price = excluded.anchor_price,
                    benchmark_symbol = excluded.benchmark_symbol,
                    leading_kpis_json = excluded.leading_kpis_json,
                    red_team_risks_json = excluded.red_team_risks_json,
                    horizon_outcomes_json = excluded.horizon_outcomes_json,
                    brier_score_90d = excluded.brier_score_90d,
                    red_team_realized = excluded.red_team_realized,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    prediction_id,
                    symbol,
                    market,
                    archive_revision,
                    recorded_at,
                    direction_bias,
                    confidence,
                    predicted_prob,
                    anchor_price,
                    benchmark_symbol,
                    leading_kpis_json,
                    red_team_risks_json,
                    horizon_outcomes_json,
                    brier_score_90d,
                    red_team_realized,
                    updated_at,
                ),
            )
            row = conn.execute(
                "SELECT * FROM l3_prediction_ledger WHERE prediction_id = ?",
                (prediction_id,),
            ).fetchone()
            assert row is not None
            return self._decode_l3_prediction(row)

    def list_l3_predictions(
        self,
        *,
        symbol: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(str(symbol).strip().upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        eff_limit = max(1, int(limit))
        params.append(eff_limit)
        with self._read_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM l3_prediction_ledger {where_sql} ORDER BY recorded_at_utc DESC, prediction_id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [self._decode_l3_prediction(r) for r in rows]

    def update_l3_prediction_outcomes(
        self,
        prediction_id: str,
        horizon_outcomes: dict[str, Any],
        brier_score_90d: float | None = None,
        red_team_realized: bool | None = None,
    ) -> dict[str, Any]:
        pid = (prediction_id or "").strip()
        if not pid:
            raise ValueError("prediction_id must be non-empty")
        if not isinstance(horizon_outcomes, dict):
            raise TypeError("horizon_outcomes must be a dict")
        now = utc_now_iso()
        brier_val = _coerce_optional_float(brier_score_90d)
        rt_val = None if red_team_realized is None else (1 if bool(red_team_realized) else 0)

        with self._write_tx() as conn:
            existing = conn.execute(
                "SELECT prediction_id, horizon_outcomes_json, brier_score_90d, red_team_realized "
                "FROM l3_prediction_ledger WHERE prediction_id = ?",
                (pid,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"L3 prediction not found: {pid}")

            existing_ho = _json_loads(existing["horizon_outcomes_json"], {})
            merged_ho = dict(horizon_outcomes)

            existing_horizons = existing_ho.get("horizons") if isinstance(existing_ho, dict) else None
            incoming_horizons = merged_ho.get("horizons") if isinstance(merged_ho.get("horizons"), dict) else None
            if isinstance(existing_horizons, dict) or isinstance(incoming_horizons, dict):
                merged_horizons: dict[str, Any] = (
                    dict(incoming_horizons) if isinstance(incoming_horizons, dict) else {}
                )
                if isinstance(existing_horizons, dict):
                    for h_key, old_h in existing_horizons.items():
                        if isinstance(old_h, dict) and str(old_h.get("status") or "").lower() == "resolved":
                            merged_horizons[h_key] = dict(old_h)
                merged_ho["horizons"] = merged_horizons
                merged_ho["all_resolved"] = bool(merged_horizons) and all(
                    isinstance(v, dict) and str(v.get("status") or "").lower() == "resolved"
                    for v in merged_horizons.values()
                )
            elif isinstance(existing_ho, dict):
                for h_key in ("30d", "90d", "180d"):
                    old_h = existing_ho.get(h_key)
                    if isinstance(old_h, dict) and str(old_h.get("status") or "").lower() == "resolved":
                        merged_ho[h_key] = dict(old_h)

            if isinstance(merged_ho.get("horizons"), dict):
                h90 = merged_ho["horizons"].get("90d")
            else:
                h90 = merged_ho.get("90d")
            is_90d_resolved = isinstance(h90, dict) and str(h90.get("status") or "").lower() == "resolved"

            if is_90d_resolved:
                if existing["brier_score_90d"] is not None:
                    eff_brier = existing["brier_score_90d"]
                else:
                    eff_brier = brier_val
            else:
                eff_brier = None

            eff_rt = rt_val if red_team_realized is not None else existing["red_team_realized"]
            outcomes_json = _json_dumps(merged_ho)
            conn.execute(
                """
                UPDATE l3_prediction_ledger
                SET horizon_outcomes_json = ?,
                    brier_score_90d = ?,
                    red_team_realized = ?,
                    updated_at_utc = ?
                WHERE prediction_id = ?
                """,
                (outcomes_json, eff_brier, eff_rt, now, pid),
            )
            row = conn.execute(
                "SELECT * FROM l3_prediction_ledger WHERE prediction_id = ?",
                (pid,),
            ).fetchone()
            assert row is not None
            return self._decode_l3_prediction(row)

    # ------------------------------------------------------------------
    # Table 5: walkforward_runs
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_walkforward_run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": str(row["run_id"]),
            "started_at_utc": str(row["started_at_utc"]),
            "completed_at_utc": str(row["completed_at_utc"]),
            "desk_db_path": str(row["desk_db_path"] or ""),
            "symbols_count": int(row["symbols_count"]),
            "signals_count": int(row["signals_count"]),
            "is_trades_count": int(row["is_trades_count"]),
            "oos_trades_count": int(row["oos_trades_count"]),
            "split_cutoff_date": str(row["split_cutoff_date"] or ""),
            "baseline_is_expectancy_r": (
                float(row["baseline_is_expectancy_r"])
                if row["baseline_is_expectancy_r"] is not None
                else None
            ),
            "baseline_oos_expectancy_r": (
                float(row["baseline_oos_expectancy_r"])
                if row["baseline_oos_expectancy_r"] is not None
                else None
            ),
            "baseline_oos_max_dd_r": (
                float(row["baseline_oos_max_dd_r"])
                if row["baseline_oos_max_dd_r"] is not None
                else None
            ),
            "candidates_tested": int(row["candidates_tested"]),
            "winners_count": int(row["winners_count"]),
            "episodes_distilled": int(row["episodes_distilled"]),
            "proposals_created": int(row["proposals_created"]),
            "runtime_seconds": (
                float(row["runtime_seconds"]) if row["runtime_seconds"] is not None else None
            ),
            "report": _json_loads(row["report_json"], {}),
        }

    def record_walkforward_run(self, record: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise TypeError("walkforward run record must be a dict")
        now = utc_now_iso()
        run_id = str(record.get("run_id") or f"wf_{uuid.uuid4().hex[:12]}").strip()
        if not run_id:
            raise ValueError("run_id must be non-empty")
        started_at = str(record.get("started_at_utc") or now)
        completed_at = str(record.get("completed_at_utc") or now)
        desk_db_path = str(record.get("desk_db_path") or "")
        symbols_count = max(0, int(record.get("symbols_count", 0)))
        signals_count = max(0, int(record.get("signals_count", 0)))
        is_trades_count = max(0, int(record.get("is_trades_count", 0)))
        oos_trades_count = max(0, int(record.get("oos_trades_count", 0)))
        split_cutoff_date = str(record.get("split_cutoff_date") or "")
        baseline_is_exp = _coerce_optional_float(record.get("baseline_is_expectancy_r"))
        baseline_oos_exp = _coerce_optional_float(record.get("baseline_oos_expectancy_r"))
        baseline_oos_dd = _coerce_optional_float(record.get("baseline_oos_max_dd_r"))
        candidates_tested = max(0, int(record.get("candidates_tested", 0)))
        winners_count = max(0, int(record.get("winners_count", 0)))
        episodes_distilled = max(0, int(record.get("episodes_distilled", 0)))
        proposals_created = max(0, int(record.get("proposals_created", 0)))
        runtime_seconds = _coerce_optional_float(record.get("runtime_seconds"))
        report_json = _coerce_json_field(record, "report", "report_json", {})

        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO walkforward_runs (
                    run_id, started_at_utc, completed_at_utc, desk_db_path,
                    symbols_count, signals_count, is_trades_count, oos_trades_count,
                    split_cutoff_date, baseline_is_expectancy_r, baseline_oos_expectancy_r,
                    baseline_oos_max_dd_r, candidates_tested, winners_count,
                    episodes_distilled, proposals_created, runtime_seconds, report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    started_at_utc = excluded.started_at_utc,
                    completed_at_utc = excluded.completed_at_utc,
                    desk_db_path = excluded.desk_db_path,
                    symbols_count = excluded.symbols_count,
                    signals_count = excluded.signals_count,
                    is_trades_count = excluded.is_trades_count,
                    oos_trades_count = excluded.oos_trades_count,
                    split_cutoff_date = excluded.split_cutoff_date,
                    baseline_is_expectancy_r = excluded.baseline_is_expectancy_r,
                    baseline_oos_expectancy_r = excluded.baseline_oos_expectancy_r,
                    baseline_oos_max_dd_r = excluded.baseline_oos_max_dd_r,
                    candidates_tested = excluded.candidates_tested,
                    winners_count = excluded.winners_count,
                    episodes_distilled = excluded.episodes_distilled,
                    proposals_created = excluded.proposals_created,
                    runtime_seconds = excluded.runtime_seconds,
                    report_json = excluded.report_json
                """,
                (
                    run_id,
                    started_at,
                    completed_at,
                    desk_db_path,
                    symbols_count,
                    signals_count,
                    is_trades_count,
                    oos_trades_count,
                    split_cutoff_date,
                    baseline_is_exp,
                    baseline_oos_exp,
                    baseline_oos_dd,
                    candidates_tested,
                    winners_count,
                    episodes_distilled,
                    proposals_created,
                    runtime_seconds,
                    report_json,
                ),
            )
            row = conn.execute(
                "SELECT * FROM walkforward_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            assert row is not None
            return self._decode_walkforward_run(row)

    def get_latest_walkforward_run(self) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM walkforward_runs ORDER BY completed_at_utc DESC, run_id DESC LIMIT 1"
            ).fetchone()
            return self._decode_walkforward_run(row) if row is not None else None

    def list_walkforward_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        eff_limit = max(1, int(limit))
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM walkforward_runs ORDER BY completed_at_utc DESC, run_id DESC LIMIT ?",
                (eff_limit,),
            ).fetchall()
            return [self._decode_walkforward_run(r) for r in rows]

    # ------------------------------------------------------------------
    # Table 6 & 7: decision_ledger + decision_checkpoints
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_decision_checkpoint(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "checkpoint_id": str(row["checkpoint_id"]),
            "decision_id": str(row["decision_id"]),
            "horizon_key": str(row["horizon_key"]),
            "target_date": str(row["target_date"]),
            "checked_at_utc": str(row["checked_at_utc"]),
            "status": str(row["status"]),
            "price_at_check": float(row["price_at_check"]) if row["price_at_check"] is not None else None,
            "return_pct": float(row["return_pct"]) if row["return_pct"] is not None else None,
            "mfe_pct": float(row["mfe_pct"]) if row["mfe_pct"] is not None else None,
            "mae_pct": float(row["mae_pct"]) if row["mae_pct"] is not None else None,
            "mfe_r": float(row["mfe_r"]) if row["mfe_r"] is not None else None,
            "mae_r": float(row["mae_r"]) if row["mae_r"] is not None else None,
            "hit_entry": bool(row["hit_entry"]),
            "hit_stop": bool(row["hit_stop"]),
            "hit_target": bool(row["hit_target"]),
            "hit_invalidation": bool(row["hit_invalidation"]),
            "trigger_status": _json_loads(row["trigger_status_json"], {}),
            "counterfactual_label": str(row["counterfactual_label"]),
            "notes": str(row["notes"]),
        }

    @staticmethod
    def _decode_decision(
        row: sqlite3.Row,
        checkpoints: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return {
            "decision_id": str(row["decision_id"]),
            "decided_at_utc": str(row["decided_at_utc"]),
            "sample_regime": str(row["sample_regime"]),
            "symbol": str(row["symbol"]),
            "market": str(row["market"]),
            "asset_class": str(row["asset_class"]),
            "sector_theme": str(row["sector_theme"]),
            "direction": str(row["direction"]),
            "decision_type": str(row["decision_type"]),
            "status": str(row["status"]),
            "confidence": str(row["confidence"]),
            "reason_tag": str(row["reason_tag"]),
            "reason_summary": str(row["reason_summary"]),
            "frozen_snapshot": _json_loads(row["frozen_snapshot_json"], {}),
            "recalled_episode_ids": _json_loads(row["recalled_episode_ids_json"], []),
            "pre_decision_stats": _json_loads(row["pre_decision_stats_json"], {}),
            "linked_position_id": str(row["linked_position_id"]) if row["linked_position_id"] is not None else None,
            "linked_archive_rev": int(row["linked_archive_rev"]) if row["linked_archive_rev"] is not None else None,
            "parent_decision_id": str(row["parent_decision_id"]) if row["parent_decision_id"] is not None else None,
            "counterfactual_verdict": str(row["counterfactual_verdict"]),
            "needs_review": bool(row["needs_review"]),
            "needs_review_reason": str(row["needs_review_reason"]),
            "thesis_verdict": str(row["thesis_verdict"]) if row["thesis_verdict"] is not None else None,
            "timing_execution_verdict": (
                str(row["timing_execution_verdict"]) if row["timing_execution_verdict"] is not None else None
            ),
            "review_note": str(row["review_note"]),
            "realized_r": float(row["realized_r"]) if row["realized_r"] is not None else None,
            "capture_ratio": float(row["capture_ratio"]) if row["capture_ratio"] is not None else None,
            "rule_generation": str(row["rule_generation"] or "gen-0"),
            "distilled_episode_id": (
                str(row["distilled_episode_id"]) if row["distilled_episode_id"] is not None else None
            ),
            "reviewed_at_utc": str(row["reviewed_at_utc"]) if row["reviewed_at_utc"] is not None else None,
            "created_at_utc": str(row["created_at_utc"]),
            "updated_at_utc": str(row["updated_at_utc"]),
            "checkpoints": checkpoints if checkpoints is not None else [],
        }

    def insert_decision(self, record: dict[str, Any]) -> dict[str, Any]:
        """Insert a new forward decision with an immutable frozen_snapshot."""
        now = utc_now_iso()
        decision_id = str(record.get("decision_id") or "").strip()
        if not decision_id:
            decision_id = f"dec-{uuid.uuid4().hex[:12]}"
        decided_at = str(record.get("decided_at_utc") or now).strip()
        sample_regime = str(record.get("sample_regime") or "oos_forward").strip()
        symbol = str(record.get("symbol") or "").strip().upper()
        if not symbol:
            raise ValueError("symbol is required")
        market = str(record.get("market") or "").strip().upper() or "UNKNOWN"
        asset_class = str(record.get("asset_class") or "multi_asset").strip().lower()
        sector_theme = str(record.get("sector_theme") or "").strip()
        direction = str(record.get("direction") or "neutral").strip().lower()
        decision_type = str(record.get("decision_type") or "").strip().upper()
        if decision_type not in {"TRADE", "NO_TRADE", "WATCH"}:
            raise ValueError(f"Invalid decision_type: {decision_type}")
        status = str(record.get("status") or "tracking").strip().lower()
        confidence = str(record.get("confidence") or "medium").strip().lower()
        reason_tag = str(record.get("reason_tag") or "").strip()
        reason_summary = str(record.get("reason_summary") or "").strip()
        frozen_snapshot_json = _json_dumps(record.get("frozen_snapshot") or {})
        recalled_ids_json = _json_dumps(record.get("recalled_episode_ids") or [])
        pre_stats_json = _json_dumps(record.get("pre_decision_stats") or {})
        linked_position_id = record.get("linked_position_id")
        linked_archive_rev = record.get("linked_archive_rev")
        parent_decision_id = record.get("parent_decision_id")
        counterfactual_verdict = str(record.get("counterfactual_verdict") or "pending").strip().lower()
        needs_review = 1 if record.get("needs_review") else 0
        needs_review_reason = str(record.get("needs_review_reason") or "").strip()
        realized_r = _coerce_optional_float(record.get("realized_r"))
        capture_ratio = _coerce_optional_float(record.get("capture_ratio"))
        rule_generation = str(record.get("rule_generation") or "gen-0").strip() or "gen-0"

        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO decision_ledger (
                    decision_id, decided_at_utc, sample_regime, symbol, market,
                    asset_class, sector_theme, direction, decision_type, status,
                    confidence, reason_tag, reason_summary, frozen_snapshot_json,
                    recalled_episode_ids_json, pre_decision_stats_json,
                    linked_position_id, linked_archive_rev, parent_decision_id,
                    counterfactual_verdict, needs_review, needs_review_reason,
                    thesis_verdict, timing_execution_verdict, review_note,
                    realized_r, capture_ratio, rule_generation,
                    distilled_episode_id, reviewed_at_utc, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, '', ?, ?, ?, NULL, NULL, ?, ?)
                """,
                (
                    decision_id,
                    decided_at,
                    sample_regime,
                    symbol,
                    market,
                    asset_class,
                    sector_theme,
                    direction,
                    decision_type,
                    status,
                    confidence,
                    reason_tag,
                    reason_summary,
                    frozen_snapshot_json,
                    recalled_ids_json,
                    pre_stats_json,
                    str(linked_position_id).strip() if linked_position_id else None,
                    int(linked_archive_rev) if linked_archive_rev is not None else None,
                    str(parent_decision_id).strip() if parent_decision_id else None,
                    counterfactual_verdict,
                    needs_review,
                    needs_review_reason,
                    realized_r,
                    capture_ratio,
                    rule_generation,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM decision_ledger WHERE decision_id = ?",
                (decision_id,),
            ).fetchone()
            assert row is not None
            return self._decode_decision(row, [])

    def get_decision(self, decision_id: str) -> dict[str, Any] | None:
        did = str(decision_id or "").strip()
        if not did:
            return None
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM decision_ledger WHERE decision_id = ?",
                (did,),
            ).fetchone()
            if row is None:
                return None
            ckpt_rows = conn.execute(
                "SELECT * FROM decision_checkpoints WHERE decision_id = ? ORDER BY target_date ASC, horizon_key ASC",
                (did,),
            ).fetchall()
            ckpts = [self._decode_decision_checkpoint(r) for r in ckpt_rows]
            return self._decode_decision(row, ckpts)

    def list_decisions(
        self,
        *,
        decision_type: str | None = None,
        status: str | None = None,
        symbol: str | None = None,
        sector_theme: str | None = None,
        needs_review: bool | None = None,
        oos_only: bool = False,
        include_checkpoints: bool = True,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if decision_type:
            clauses.append("decision_type = ?")
            params.append(str(decision_type).strip().upper())
        if status:
            clauses.append("status = ?")
            params.append(str(status).strip().lower())
        if symbol:
            clauses.append("symbol = ?")
            params.append(str(symbol).strip().upper())
        if sector_theme:
            clauses.append("sector_theme = ?")
            params.append(str(sector_theme).strip())
        if needs_review is not None:
            clauses.append("needs_review = ?")
            params.append(1 if needs_review else 0)
        if oos_only:
            clauses.append("sample_regime = 'oos_forward'")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        eff_limit = max(1, int(limit))
        params.append(eff_limit)
        with self._read_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM decision_ledger {where_sql} ORDER BY decided_at_utc DESC, decision_id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            if not rows:
                return []
            ckpt_map: dict[str, list[dict[str, Any]]] = {}
            if include_checkpoints:
                ids = [str(r["decision_id"]) for r in rows]
                placeholders = ",".join("?" for _ in ids)
                ckpt_rows = conn.execute(
                    f"SELECT * FROM decision_checkpoints WHERE decision_id IN ({placeholders}) ORDER BY target_date ASC, horizon_key ASC",
                    tuple(ids),
                ).fetchall()
                for cr in ckpt_rows:
                    d_id = str(cr["decision_id"])
                    ckpt_map.setdefault(d_id, []).append(self._decode_decision_checkpoint(cr))
            return [self._decode_decision(r, ckpt_map.get(str(r["decision_id"]), [])) for r in rows]

    def update_decision(self, decision_id: str, **updates: Any) -> dict[str, Any] | None:
        """Update mutable decision tracking/review fields. Strictly forbids modifying frozen_snapshot."""
        if "frozen_snapshot" in updates or "frozen_snapshot_json" in updates:
            raise ValueError("frozen_snapshot is immutable after decision creation")

        allowed = {
            "status",
            "linked_position_id",
            "counterfactual_verdict",
            "needs_review",
            "needs_review_reason",
            "thesis_verdict",
            "timing_execution_verdict",
            "review_note",
            "realized_r",
            "capture_ratio",
            "distilled_episode_id",
            "reviewed_at_utc",
        }
        unknown = set(updates.keys()) - allowed
        if unknown:
            raise ValueError(f"Unsupported or immutable decision fields: {sorted(unknown)}")

        did = str(decision_id or "").strip()
        if not did or not updates:
            return self.get_decision(did)

        set_parts: list[str] = []
        params: list[Any] = []
        for k, v in updates.items():
            if k == "needs_review":
                set_parts.append("needs_review = ?")
                params.append(1 if v else 0)
            else:
                set_parts.append(f"{k} = ?")
                params.append(v)
        set_parts.append("updated_at_utc = ?")
        params.append(utc_now_iso())
        params.append(did)

        with self._write_tx() as conn:
            cur = conn.execute(
                f"UPDATE decision_ledger SET {', '.join(set_parts)} WHERE decision_id = ?",
                tuple(params),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM decision_ledger WHERE decision_id = ?",
                (did,),
            ).fetchone()
            assert row is not None
            ckpt_rows = conn.execute(
                "SELECT * FROM decision_checkpoints WHERE decision_id = ? ORDER BY target_date ASC, horizon_key ASC",
                (did,),
            ).fetchall()
            return self._decode_decision(row, [self._decode_decision_checkpoint(r) for r in ckpt_rows])

    def upsert_decision_checkpoint(self, checkpoint: dict[str, Any]) -> dict[str, Any]:
        """Insert or update a verification checkpoint for a decision."""
        now = utc_now_iso()
        decision_id = str(checkpoint.get("decision_id") or "").strip()
        horizon_key = str(checkpoint.get("horizon_key") or "").strip()
        if not decision_id or not horizon_key:
            raise ValueError("decision_id and horizon_key are required")
        checkpoint_id = str(checkpoint.get("checkpoint_id") or f"{decision_id}:{horizon_key}").strip()
        target_date = str(checkpoint.get("target_date") or now[:10]).strip()
        checked_at = str(checkpoint.get("checked_at_utc") or now).strip()
        status = str(checkpoint.get("status") or "pending").strip().lower()
        trigger_status_json = _json_dumps(checkpoint.get("trigger_status") or {})
        counterfactual_label = str(checkpoint.get("counterfactual_label") or "pending").strip().lower()
        notes = str(checkpoint.get("notes") or "").strip()

        def _opt_float(val: Any) -> float | None:
            if val is None:
                return None
            f = float(val)
            return f if math.isfinite(f) else None

        with self._write_tx() as conn:
            conn.execute(
                """
                INSERT INTO decision_checkpoints (
                    checkpoint_id, decision_id, horizon_key, target_date, checked_at_utc,
                    status, price_at_check, return_pct, mfe_pct, mae_pct, mfe_r, mae_r,
                    hit_entry, hit_stop, hit_target, hit_invalidation,
                    trigger_status_json, counterfactual_label, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(decision_id, horizon_key) DO UPDATE SET
                    target_date = excluded.target_date,
                    checked_at_utc = excluded.checked_at_utc,
                    status = excluded.status,
                    price_at_check = excluded.price_at_check,
                    return_pct = excluded.return_pct,
                    mfe_pct = excluded.mfe_pct,
                    mae_pct = excluded.mae_pct,
                    mfe_r = excluded.mfe_r,
                    mae_r = excluded.mae_r,
                    hit_entry = excluded.hit_entry,
                    hit_stop = excluded.hit_stop,
                    hit_target = excluded.hit_target,
                    hit_invalidation = excluded.hit_invalidation,
                    trigger_status_json = excluded.trigger_status_json,
                    counterfactual_label = excluded.counterfactual_label,
                    notes = excluded.notes
                """,
                (
                    checkpoint_id,
                    decision_id,
                    horizon_key,
                    target_date,
                    checked_at,
                    status,
                    _opt_float(checkpoint.get("price_at_check")),
                    _opt_float(checkpoint.get("return_pct")),
                    _opt_float(checkpoint.get("mfe_pct")),
                    _opt_float(checkpoint.get("mae_pct")),
                    _opt_float(checkpoint.get("mfe_r")),
                    _opt_float(checkpoint.get("mae_r")),
                    1 if checkpoint.get("hit_entry") else 0,
                    1 if checkpoint.get("hit_stop") else 0,
                    1 if checkpoint.get("hit_target") else 0,
                    1 if checkpoint.get("hit_invalidation") else 0,
                    trigger_status_json,
                    counterfactual_label,
                    notes,
                ),
            )
            row = conn.execute(
                "SELECT * FROM decision_checkpoints WHERE decision_id = ? AND horizon_key = ?",
                (decision_id, horizon_key),
            ).fetchone()
            assert row is not None
            return self._decode_decision_checkpoint(row)

    def list_decision_checkpoints(self, decision_id: str) -> list[dict[str, Any]]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM decision_checkpoints WHERE decision_id = ? ORDER BY target_date ASC, horizon_key ASC",
                (str(decision_id or "").strip(),),
            ).fetchall()
            return [self._decode_decision_checkpoint(r) for r in rows]


def get_evolution_store(db_path: str | None = None) -> EvolutionStore:
    """Return a cached EvolutionStore singleton keyed by resolved DB path."""
    resolved = resolve_evolution_db_path(db_path)
    with _STORE_CACHE_LOCK:
        store = _STORE_CACHE.get(resolved)
        if store is None:
            store = EvolutionStore(db_path=resolved)
            _STORE_CACHE[resolved] = store
        else:
            # Ensure schema still exists if a test recreated or removed the file
            if not os.path.exists(resolved):
                store.ensure_schema()
        return store
