import { useCallback, useEffect, useId, useMemo, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  Database,
  Lock,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  ScanSearch,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api, errorMessage } from "../api/client";
import type {
  ActiveParameterOverride,
  BackfillErrorItem,
  BackfillRunRecord,
  BlindSpotCandidate,
  CreateEpisodeBody,
  CreateProposalBody,
  EpisodicMemoryCase,
  EvolutionLayer,
  EvolutionProposal,
  EvolutionScorecardResponse,
  L3PredictionRecord,
  ParameterBoundSpec,
  ShadowOpportunity,
  WalkforwardRunReport,
} from "../api/types";
import { ModalDialog } from "../components/ui/ModalDialog";
import { DecisionLedgerPanel } from "../components/evolution/DecisionLedgerPanel";
import {
  DirectionBadge,
  StatusBadge,
  signedToneClass,
  type Tone,
} from "../components/ui/StatusBadge";
import {
  fmtFixed,
  fmtNum,
  fmtPct,
  fmtPrice,
  shortTime,
} from "../lib/format";

type EvolutionTab = "decisions" | "scorecard" | "inner" | "middle" | "outer";

interface EvolutionViewProps {
  active: boolean;
  workspaceRev: number;
  onJumpWarRoom?: (symbol: string) => void;
  onJumpArchive?: (symbol: string, market?: string | null) => void;
}

const EVOLUTION_TABS: { id: EvolutionTab; label: string }[] = [
  { id: "decisions", label: "前瞻决策账本" },
  { id: "scorecard", label: "分层计分卡 (L0–L4)" },
  { id: "inner", label: "内环 · 归因与回填" },
  { id: "middle", label: "中环 · 情景记忆库" },
  { id: "outer", label: "外环 · 进化提案闸门" },
];

const LAYER_OPTIONS: EvolutionLayer[] = ["L1", "L2", "L3", "L4"];

function formatValue(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? "是" : "否";
  if (typeof v === "number") return Number.isFinite(v) ? String(v) : "—";
  if (typeof v === "string") return v;
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}

function fmtSignedR(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${fmtFixed(v, 2, true)}x`;
}

function sampleTierLabel(tier: "insufficient" | "emerging" | "reliable" | undefined): {
  label: string;
  tone: Tone;
} {
  if (tier === "reliable") return { label: "统计可靠", tone: "good" };
  if (tier === "emerging") return { label: "初步成型", tone: "info" };
  return { label: "样本不足", tone: "warning" };
}

function gateStatusMeta(status: "pass" | "caution" | "breach" | undefined): {
  label: string;
  tone: Tone;
} {
  if (status === "pass") return { label: "闸门通过", tone: "good" };
  if (status === "caution") return { label: "边界警戒", tone: "warning" };
  return { label: "触发否决", tone: "critical" };
}

function proposalStatusMeta(status: string): { label: string; tone: Tone } {
  const s = status.toLowerCase();
  if (s === "applied") return { label: "已生效", tone: "good" };
  if (s === "approved") return { label: "已批准", tone: "info" };
  if (s === "verified") return { label: "验证通过", tone: "info" };
  if (s === "gate_rejected") return { label: "闸门未过", tone: "warning" };
  if (s === "rejected") return { label: "已拒绝", tone: "critical" };
  if (s === "rolled_back") return { label: "已回滚", tone: "warning" };
  if (s === "draft") return { label: "草稿", tone: "neutral" };
  if (s === "pending") return { label: "待审", tone: "neutral" };
  return { label: status, tone: "neutral" };
}

function formatBackfillError(err: BackfillErrorItem): string {
  if (typeof err === "string") return err;
  if (err && typeof err === "object") {
    const head = [err.symbol, err.kind, err.id].filter(Boolean).join(" / ");
    const msg = err.error || "";
    if (head && msg) return `${head}: ${msg}`;
    if (msg) return msg;
    if (head) return head;
    try {
      return JSON.stringify(err);
    } catch {
      return "未知回填错误";
    }
  }
  return String(err ?? "");
}

function resolveOverrideDisplay(
  raw: unknown,
  defaultValue: unknown,
): { value: unknown; isApplied: boolean; proposalId: string | null } {
  if (raw && typeof raw === "object" && "source" in raw) {
    const ov = raw as ActiveParameterOverride;
    const isApplied = ov.source === "applied_proposal";
    return {
      value: ov.value !== undefined && ov.value !== null ? ov.value : defaultValue,
      isApplied,
      proposalId: ov.proposal_id ?? null,
    };
  }
  if (raw !== undefined && raw !== null) {
    return {
      value: raw,
      isApplied: raw !== defaultValue,
      proposalId: null,
    };
  }
  return { value: defaultValue, isApplied: false, proposalId: null };
}

function verificationStatusMeta(status: string | null | undefined): { label: string; tone: Tone } {
  const s = (status || "").toLowerCase();
  if (s === "passed" || s === "pass") return { label: "通过", tone: "good" };
  if (s === "failed" || s === "fail") return { label: "未通过", tone: "critical" };
  if (s === "warning") return { label: "有警告", tone: "warning" };
  return { label: "未验证", tone: "neutral" };
}

function severityMeta(severity: string | undefined): { label: string; tone: Tone } {
  const s = (severity || "").toLowerCase();
  if (s === "high" || s === "critical") return { label: "高优", tone: "critical" };
  if (s === "medium") return { label: "中优", tone: "warning" };
  return { label: "常规", tone: "neutral" };
}

function parseListInput(raw: string): string[] {
  return raw
    .split(/[\n,，;；]+/)
    .map((x) => x.trim())
    .filter(Boolean);
}

function parseProposedValue(raw: string, spec?: ParameterBoundSpec): unknown {
  const trimmed = raw.trim();
  if (trimmed === "") return "";
  if (trimmed === "true") return true;
  if (trimmed === "false") return false;
  const asNum = Number(trimmed);
  if (
    Number.isFinite(asNum) &&
    (typeof spec?.default_value === "number" ||
      spec?.min_value !== undefined ||
      spec?.max_value !== undefined ||
      /^-?\d+(\.\d+)?$/.test(trimmed))
  ) {
    return asNum;
  }
  return trimmed;
}

export function EvolutionView({
  active,
  workspaceRev,
  onJumpWarRoom,
  onJumpArchive,
}: EvolutionViewProps) {
  const tabIdPrefix = useId();
  const [tab, setTab] = useState<EvolutionTab>("scorecard");

  /* Core state */
  const [scorecard, setScorecard] = useState<EvolutionScorecardResponse | null>(null);
  const [backfillRuns, setBackfillRuns] = useState<BackfillRunRecord[]>([]);
  const [l3Predictions, setL3Predictions] = useState<L3PredictionRecord[]>([]);
  const [opportunities, setOpportunities] = useState<ShadowOpportunity[]>([]);
  const [episodes, setEpisodes] = useState<EpisodicMemoryCase[]>([]);
  const [proposals, setProposals] = useState<EvolutionProposal[]>([]);
  const [parameterBounds, setParameterBounds] = useState<Record<string, ParameterBoundSpec>>({});
  const [activeOverrides, setActiveOverrides] = useState<Record<string, unknown>>({});
  const [blindSpots, setBlindSpots] = useState<BlindSpotCandidate[]>([]);
  const [walkforwardLatest, setWalkforwardLatest] = useState<WalkforwardRunReport | null>(null);

  /* Loading & feedback */
  const [loading, setLoading] = useState(false);
  const [backfillRunning, setBackfillRunning] = useState(false);
  const [syncingCompass, setSyncingCompass] = useState(false);
  const [wfRunning, setWfRunning] = useState(false);
  const [seeding, setSeeding] = useState(false);
  const [detecting, setDetecting] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  /* Middle-ring filters & retrieval preview */
  const [episodeLayerFilter, setEpisodeLayerFilter] = useState<"ALL" | EvolutionLayer>("ALL");
  const [episodeActiveOnly, setEpisodeActiveOnly] = useState(false);
  const [retrieveMode, setRetrieveMode] = useState<"l1" | "l3">("l1");
  const [retrieveAssetClass, setRetrieveAssetClass] = useState("");
  const [retrieveSector, setRetrieveSector] = useState("");
  const [retrieveDirection, setRetrieveDirection] = useState("");
  const [retrieveRegime, setRetrieveRegime] = useState("");
  const [retrieving, setRetrieving] = useState(false);
  const [retrievedCases, setRetrievedCases] = useState<Array<Record<string, unknown>> | null>(null);

  /* Outer-ring reviewer note & modals */
  const [reviewerNote, setReviewerNote] = useState("");
  const [episodeModalOpen, setEpisodeModalOpen] = useState(false);
  const [proposalModalOpen, setProposalModalOpen] = useState(false);
  const [proposalPrefill, setProposalPrefill] = useState<Partial<CreateProposalBody> | null>(null);

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const [sc, bh, opps, eps, props, wf] = await Promise.all([
        api.evolutionScorecard(signal),
        api.evolutionBackfillHistory(signal),
        api.getPortfolioOpportunities({ limit: 100 }, signal).catch(() => ({ opportunities: [] })),
        api.evolutionListEpisodes(undefined, signal),
        api.evolutionListProposals(undefined, signal),
        api.evolutionWalkforwardLatest(signal).catch(() => ({ status: "ok", has_run: false, run: null })),
      ]);
      if (signal?.aborted) return;
      setScorecard(sc);
      setBackfillRuns(bh.runs ?? []);
      setL3Predictions(bh.l3_predictions ?? []);
      setOpportunities(opps.opportunities ?? []);
      setEpisodes(eps.episodes ?? []);
      setProposals(props.proposals ?? []);
      setParameterBounds(props.parameter_bounds ?? {});
      setActiveOverrides(props.active_overrides ?? {});
      setBlindSpots(props.blind_spots ?? []);
      setWalkforwardLatest(wf.run ?? null);
    } catch (err) {
      if (!signal?.aborted) {
        setError(errorMessage(err));
      }
    } finally {
      if (!signal?.aborted) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    const ctrl = new AbortController();
    void loadAll(ctrl.signal);
    return () => ctrl.abort();
  }, [active, workspaceRev, loadAll]);

  const handleRunBackfill = useCallback(async (dryRun = false) => {
    setBackfillRunning(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.evolutionRunBackfill({ dry_run: dryRun });
      if (res.scorecard) setScorecard(res.scorecard);
      const [bh, opps] = await Promise.all([
        api.evolutionBackfillHistory(),
        api.getPortfolioOpportunities({ limit: 100 }).catch(() => ({ opportunities: [] })),
      ]);
      setBackfillRuns(bh.runs ?? []);
      setL3Predictions(bh.l3_predictions ?? []);
      setOpportunities(opps.opportunities ?? []);
      setNotice(
        dryRun
          ? `回填试运行完成（扫描机会 ${res.run.opportunities_scanned ?? 0} 条，未写入库）`
          : `30/90/180d 回填完成（更新机会 ${res.run.opportunities_updated ?? 0} 条，更新 L3 预测 ${res.run.l3_predictions_updated ?? 0} 条）`,
      );
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBackfillRunning(false);
    }
  }, []);

  const handleSyncCompass = useCallback(async () => {
    setSyncingCompass(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.evolutionSyncCompass();
      if (res.scorecard) setScorecard(res.scorecard);
      const opps = await api.getPortfolioOpportunities({ limit: 100 }).catch(() => ({ opportunities: [] }));
      setOpportunities(opps.opportunities ?? []);
      setNotice(
        `历史 L1 罗盘同步完成（扫描 ${res.sync.runs_scanned} 次，新归档 ${res.sync.logged_count} 条，跳过 ${res.sync.skipped_count} 条）`,
      );
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSyncingCompass(false);
    }
  }, []);

  const handleRunWalkforward = useCallback(
    async (opts: { distill_episodes: boolean; propose_winners: boolean }) => {
      setWfRunning(true);
      setError(null);
      setNotice(null);
      try {
        const res = await api.evolutionRunWalkforward(opts);
        setWalkforwardLatest(res.run);
        if (res.scorecard) setScorecard(res.scorecard);
        if (opts.distill_episodes || opts.propose_winners) {
          const [eps, props] = await Promise.all([
            api.evolutionListEpisodes().catch(() => null),
            api.evolutionListProposals().catch(() => null),
          ]);
          if (eps) setEpisodes(eps.episodes ?? []);
          if (props) {
            setProposals(props.proposals ?? []);
            setParameterBounds(props.parameter_bounds ?? {});
            setActiveOverrides(props.active_overrides ?? {});
            setBlindSpots(props.blind_spots ?? []);
          }
        }
        setNotice(
          `跨资产回放完成（覆盖 ${res.run.symbols_count ?? 0} 标的 / ${res.run.signals_count ?? 0} 信号，样本外通过 ${res.run.winners?.length ?? 0} 项，过拟合拦截 ${res.run.overfit_or_rejected?.length ?? 0} 项` +
            (opts.distill_episodes ? `，蒸馏记忆 ${res.run.episodes_persisted ?? 0} 条` : "") +
            (opts.propose_winners ? `，生成提案 ${res.run.proposals_created ?? 0} 项` : "") +
            "）",
        );
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setWfRunning(false);
      }
    },
    [],
  );

  const handleSeedEpisodes = useCallback(async () => {
    setSeeding(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.evolutionSeedEpisodes();
      setEpisodes(res.episodes ?? []);
      const sc = await api.evolutionScorecard();
      setScorecard(sc);
      setNotice(`已注入 ${res.seeded_count} 条基准案例，当前启用情景记忆共 ${res.total_active} 条`);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSeeding(false);
    }
  }, []);

  const handleToggleEpisode = useCallback(async (ep: EpisodicMemoryCase) => {
    setBusyId(ep.episode_id);
    setError(null);
    try {
      const res = await api.evolutionUpdateEpisode(ep.episode_id, { active: !ep.active });
      setEpisodes((prev) => prev.map((x) => (x.episode_id === ep.episode_id ? res.episode : x)));
      const sc = await api.evolutionScorecard();
      setScorecard(sc);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  }, []);

  const handleCreateEpisode = useCallback(async (body: CreateEpisodeBody) => {
    setError(null);
    setNotice(null);
    const res = await api.evolutionCreateEpisode(body);
    setEpisodes((prev) => [res.episode, ...prev]);
    setEpisodeModalOpen(false);
    setNotice(`已新增 ${res.episode.layer} 情景记忆：${res.episode.title}`);
    const sc = await api.evolutionScorecard().catch(() => null);
    if (sc) setScorecard(sc);
  }, []);

  const handleRetrievePreview = useCallback(
    async (e: FormEvent) => {
      e.preventDefault();
      setRetrieving(true);
      setError(null);
      try {
        const res = await api.evolutionRetrieveEpisodes({
          mode: retrieveMode,
          ...(retrieveAssetClass.trim() ? { asset_class: retrieveAssetClass.trim() } : {}),
          ...(retrieveSector.trim() ? { sector_theme: retrieveSector.trim() } : {}),
          ...(retrieveDirection.trim() ? { direction_bias: retrieveDirection.trim() } : {}),
          ...(retrieveRegime.trim() ? { regime_preset: retrieveRegime.trim() } : {}),
        });
        setRetrievedCases(res.cases ?? []);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setRetrieving(false);
      }
    },
    [retrieveMode, retrieveAssetClass, retrieveSector, retrieveDirection, retrieveRegime],
  );

  const handleDetectBlindSpots = useCallback(async () => {
    setDetecting(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.evolutionDetectBlindSpots();
      setBlindSpots(res.blind_spots ?? []);
      setNotice(`系统性盲区扫描完成，共发现 ${(res.blind_spots ?? []).length} 项候选改进点`);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setDetecting(false);
    }
  }, []);

  const handleVerifyProposal = useCallback(async (proposalId: string) => {
    setBusyId(proposalId);
    setError(null);
    setNotice(null);
    try {
      const res = await api.evolutionVerifyProposal(proposalId);
      setProposals((prev) => prev.map((p) => (p.proposal_id === proposalId ? res.proposal : p)));
      setNotice(`提案 ${proposalId} 验证完成：${verificationStatusMeta(res.proposal.verification_status).label}`);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  }, []);

  const handleProposalDecision = useCallback(
    async (
      proposalId: string,
      action: "approve" | "reject" | "apply" | "rollback",
      options?: { forceOverride?: boolean },
    ) => {
      const forceOverride = Boolean(options?.forceOverride);
      let effectiveNote = reviewerNote.trim();
      if (action === "approve" && forceOverride && !effectiveNote) {
        const prompted = window.prompt("强制覆写批准必须填写审批备注（将记录至审计台账）：", "");
        if (prompted === null || !prompted.trim()) {
          setError("覆写批准需要填写非空审批备注，已取消本次操作。");
          return;
        }
        effectiveNote = prompted.trim();
        setReviewerNote(effectiveNote);
      }
      setBusyId(proposalId);
      setError(null);
      setNotice(null);
      try {
        const res = await api.evolutionDecideProposal(proposalId, {
          action,
          ...(action === "approve" ? { force_override: forceOverride } : {}),
          ...(effectiveNote ? { reviewer_note: effectiveNote } : {}),
        });
        setProposals((prev) => prev.map((p) => (p.proposal_id === proposalId ? res.proposal : p)));
        if (res.active_overrides) setActiveOverrides(res.active_overrides);
        const sc = await api.evolutionScorecard().catch(() => null);
        if (sc) setScorecard(sc);
        const labelMap: Record<typeof action, string> = {
          approve: forceOverride ? "已覆写批准" : "已批准",
          reject: "已拒绝",
          apply: "已应用生效",
          rollback: "已回滚",
        };
        setNotice(`提案 ${proposalId} ${labelMap[action]}`);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusyId(null);
      }
    },
    [reviewerNote],
  );

  const handleCreateProposal = useCallback(async (body: CreateProposalBody) => {
    setError(null);
    setNotice(null);
    const res = await api.evolutionCreateProposal(body);
    setProposals((prev) => [res.proposal, ...prev]);
    setProposalModalOpen(false);
    setProposalPrefill(null);
    setNotice(`已创建 ${res.proposal.target_layer} 进化提案：${res.proposal.title}`);
    const sc = await api.evolutionScorecard().catch(() => null);
    if (sc) setScorecard(sc);
  }, []);

  const filteredEpisodes = useMemo(() => {
    return episodes.filter((ep) => {
      if (episodeLayerFilter !== "ALL" && ep.layer.toUpperCase() !== episodeLayerFilter) {
        return false;
      }
      if (episodeActiveOnly && !ep.active) return false;
      return true;
    });
  }, [episodes, episodeLayerFilter, episodeActiveOnly]);

  const parameterBoundEntries = useMemo(() => {
    return Object.entries(parameterBounds).sort(([a], [b]) => a.localeCompare(b));
  }, [parameterBounds]);

  const gates = scorecard?.l0_survival_gates;
  const northStar = scorecard?.north_star;
  const ring = scorecard?.ring_status;
  const layers = scorecard?.layers;
  const gateMeta = gateStatusMeta(gates?.status);
  const tierMeta = sampleTierLabel(northStar?.sample_tier);

  const openProposalFromBlindSpot = (bs: BlindSpotCandidate) => {
    const layerCandidate = bs.target_layer?.toUpperCase();
    const targetLayer: EvolutionLayer =
      layerCandidate === "L1" || layerCandidate === "L2" || layerCandidate === "L3" || layerCandidate === "L4"
        ? layerCandidate
        : "L1";
    setProposalPrefill({
      target_layer: targetLayer,
      title: bs.title,
      rationale: bs.evidence_summary,
      parameter_key: bs.suggested_parameter || undefined,
      proposed_value: bs.suggested_value,
      expected_impact: bs.suggested_action || "",
    });
    setProposalModalOpen(true);
  };

  return (
    <div className="flex flex-col gap-4">
      {/* Hero Header + Single Operational L0 Gate & North Star Strip */}
      <section className="card p-4 md:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="heading-editorial m-0 text-xl text-ink md:text-2xl">三环自进化投研台</h1>
            <p className="m-0 mt-1 text-[13px] text-muted">
              L0 宪法红线刚性兜底，内环 30/90/180d 归因回填、中环情景记忆召回与外环受限参数提案闭环演进
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn btn-sm"
              disabled={loading}
              onClick={() => void loadAll()}
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
              <span>刷新数据</span>
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={syncingCompass}
              onClick={() => void handleSyncCompass()}
            >
              <Database className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{syncingCompass ? "同步罗盘中…" : "同步历史 L1 罗盘"}</span>
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={backfillRunning}
              onClick={() => void handleRunBackfill(false)}
            >
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{backfillRunning ? "回填执行中…" : "运行 30/90/180d 回填"}</span>
            </button>
          </div>
        </div>

        {/* Operational L0 Constitutional Gate & North Star Metric Strip */}
        <div className="metric-strip mt-4 grid-cols-2 md:grid-cols-3 lg:grid-cols-5">
          <div className="metric-cell">
            <span className="metric-label">L0 生存闸门</span>
            <div className="mt-0.5 flex items-center gap-2">
              <StatusBadge tone={gateMeta.tone} label={gateMeta.label} />
              {gates ? (
                <span className="font-mono text-[13px] text-muted">
                  陷阱爆仓 {gates.trap_blowup_count}
                </span>
              ) : null}
            </div>
          </div>

          <div className="metric-cell">
            <span className="metric-label">单笔均盈亏倍数</span>
            <div className="flex items-baseline gap-2">
              <span className={`metric-val ${signedToneClass(northStar?.expectancy_r)}`}>
                {fmtSignedR(northStar?.expectancy_r)}
              </span>
              <StatusBadge tone={tierMeta.tone} label={tierMeta.label} className="text-[12px]" />
            </div>
          </div>

          <div className="metric-cell">
            <span className="metric-label">
              右偏赔率比 (目标 ≥ {fmtFixed(northStar?.target_payoff_ratio_r ?? 2.5, 1)})
            </span>
            <div className="flex items-baseline gap-2">
              <span
                className={`metric-val ${
                  northStar?.payoff_ratio_r != null
                    ? northStar.payoff_ratio_r >= (northStar.target_payoff_ratio_r ?? 2.5)
                      ? "text-good"
                      : "text-warning"
                    : "text-ink"
                }`}
              >
                {northStar?.payoff_ratio_r != null ? `${fmtFixed(northStar.payoff_ratio_r, 2)}x` : "—"}
              </span>
              <span className="font-mono text-[13px] text-muted">
                胜率 {fmtPct(northStar?.win_rate_pct, 1)} / 大波段 {northStar?.multi_r_winners_count ?? 0}
              </span>
            </div>
          </div>

          <div className="metric-cell">
            <span className="metric-label">最大回撤 / 红线</span>
            <div className="flex items-baseline gap-2">
              <span
                className={`metric-val ${
                  gates && gates.max_drawdown_pct >= gates.max_drawdown_hard_limit_pct
                    ? "text-critical"
                    : gates && gates.max_drawdown_pct >= gates.max_drawdown_limit_pct
                      ? "text-warning"
                      : "text-ink"
                }`}
              >
                {gates ? fmtPct(gates.max_drawdown_pct, 2) : "—"}
              </span>
              <span className="font-mono text-[13px] text-muted">
                限 {gates ? fmtPct(gates.max_drawdown_limit_pct, 0) : "—"} / 硬{" "}
                {gates ? fmtPct(gates.max_drawdown_hard_limit_pct, 0) : "—"}
              </span>
            </div>
          </div>

          <div className="metric-cell">
            <span className="metric-label">三环运行态 (内 / 中 / 外)</span>
            <span className="metric-val">
              {ring
                ? `${ring.inner_total_runs} 回填 / ${ring.middle_active_episodes} 记忆 / ${ring.outer_pending_proposals} 待审`
                : "—"}
            </span>
          </div>
        </div>

        {/* Veto reasons alert if L0 gate breached/caution */}
        {gates && gates.veto_reasons.length > 0 ? (
          <div className="mt-3 flex items-start gap-2 rounded-md border border-[color:color-mix(in_srgb,var(--critical)_38%,transparent)] bg-[color:color-mix(in_srgb,var(--critical)_9%,transparent)] px-3 py-2 text-[13px] text-ink">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-critical" aria-hidden="true" />
            <div className="min-w-0">
              <div className="font-semibold text-critical">L0 宪法闸门提示</div>
              <ul className="m-0 mt-1 list-disc space-y-0.5 pl-4 text-ink-2">
                {gates.veto_reasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            </div>
          </div>
        ) : null}

        {error ? (
          <div
            role="alert"
            className="mt-3 flex items-center justify-between gap-2 rounded-md border border-[color:color-mix(in_srgb,var(--critical)_38%,transparent)] bg-[color:color-mix(in_srgb,var(--critical)_9%,transparent)] px-3 py-2 text-[13px] text-critical"
          >
            <span>{error}</span>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setError(null)}>
              关闭
            </button>
          </div>
        ) : null}

        {notice ? (
          <div
            role="status"
            className="mt-3 flex items-center justify-between gap-2 rounded-md border border-[color:color-mix(in_srgb,var(--good)_34%,transparent)] bg-[color:color-mix(in_srgb,var(--good)_9%,transparent)] px-3 py-2 text-[13px] text-ink"
          >
            <span className="flex items-center gap-1.5">
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-good" aria-hidden="true" />
              {notice}
            </span>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>
              关闭
            </button>
          </div>
        ) : null}

        {/* 4 Focused Sub-Tabs */}
        <div className="mwg-tablist mt-4" role="tablist" aria-label="自进化实验室子视图">
          {EVOLUTION_TABS.map((t) => {
            const selected = tab === t.id;
            return (
              <button
                key={t.id}
                id={`${tabIdPrefix}-tab-${t.id}`}
                type="button"
                role="tab"
                aria-selected={selected}
                aria-controls={`${tabIdPrefix}-panel-${t.id}`}
                onClick={() => setTab(t.id)}
                className="mwg-tab"
              >
                {t.label}
              </button>
            );
          })}
        </div>
      </section>

      {/* TAB 0: Forward Decision Ledger */}
      {tab === "decisions" ? (
        <div
          id={`${tabIdPrefix}-panel-decisions`}
          role="tabpanel"
          aria-labelledby={`${tabIdPrefix}-tab-decisions`}
        >
          <DecisionLedgerPanel
            active={active && tab === "decisions"}
            onEpisodeDistilled={() => void loadAll()}
          />
        </div>
      ) : null}

      {/* TAB 1: L0-L4 Scorecard */}
      {tab === "scorecard" ? (
        <section
          id={`${tabIdPrefix}-panel-scorecard`}
          role="tabpanel"
          aria-labelledby={`${tabIdPrefix}-tab-scorecard`}
          className="flex flex-col gap-4"
        >
          {/* Decoupled 4-Layer Scorecard Matrix */}
          <div className="card overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-4 py-3">
              <div>
                <h2 className="m-0 text-sm font-semibold text-ink">L1–L4 解耦分层计分卡</h2>
                <p className="m-0 mt-0.5 text-[13px] text-muted">
                  各层独立归因，避免用交易运气掩盖研究失误，或用宏观对错覆盖执行洗盘
                </p>
              </div>
              {scorecard?.generated_at_utc ? (
                <span className="font-mono text-[13px] text-muted">
                  统计时间 {shortTime(scorecard.generated_at_utc)} UTC
                </span>
              ) : null}
            </div>

            <div className="grid grid-cols-1 divide-y divide-hairline md:grid-cols-2 md:divide-x md:divide-y">
              {/* L1 */}
              <div className="p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="m-0 text-[13px] font-semibold text-ink">L1 宏观罗盘与方向筛选</h3>
                  <span className="font-mono text-[13px] text-muted">
                    调用 {layers?.l1.direction_calls_total ?? 0} / 90d已结 {layers?.l1.direction_calls_resolved_90d ?? 0}
                  </span>
                </div>
                <div className="metric-strip mt-3 grid-cols-2 sm:grid-cols-3">
                  <div className="metric-cell">
                    <span className="metric-label">30d / 90d 均收益</span>
                    <span className={`metric-val ${signedToneClass(layers?.l1.avg_return_90d_pct)}`}>
                      {fmtPct(layers?.l1.avg_return_30d_pct, 1, true)} / {fmtPct(layers?.l1.avg_return_90d_pct, 1, true)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">90d 盈亏倍数</span>
                    <span className={`metric-val ${signedToneClass(layers?.l1.avg_r_90d)}`}>
                      {fmtSignedR(layers?.l1.avg_r_90d)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">大行情捕获 / 陷阱率</span>
                    <span className="metric-val">
                      {fmtPct(layers?.l1.big_move_recall_pct, 1)} / {fmtPct(layers?.l1.trap_rate_pct, 1)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">L1 留白次数</span>
                    <span className="metric-val">{layers?.l1.abstentions_total ?? 0}</span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">留白规避均值</span>
                    <span className="metric-val">
                      {fmtPct(layers?.l1.abstention_loss_avoided_avg_pct, 1, true)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">留白验证率</span>
                    <span className="metric-val">
                      {fmtPct(layers?.l1.abstention_validation_rate_pct, 1)}
                    </span>
                  </div>
                </div>
              </div>

              {/* L2 */}
              <div className="p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="m-0 text-[13px] font-semibold text-ink">L2 缠论定方向与龙头独占</h3>
                  <span className="font-mono text-[13px] text-muted">
                    龙头样本 {layers?.l2.leader_samples_count ?? 0}
                  </span>
                </div>
                <div className="metric-strip mt-3 grid-cols-2 sm:grid-cols-3">
                  <div className="metric-cell">
                    <span className="metric-label">30d 龙头超额 Alpha</span>
                    <span className={`metric-val ${signedToneClass(layers?.l2.avg_leader_alpha_30d_pct)}`}>
                      {fmtPct(layers?.l2.avg_leader_alpha_30d_pct, 2, true)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">90d 龙头超额 Alpha</span>
                    <span className={`metric-val ${signedToneClass(layers?.l2.avg_leader_alpha_90d_pct)}`}>
                      {fmtPct(layers?.l2.avg_leader_alpha_90d_pct, 2, true)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">弱龙头拖累</span>
                    <span className={`metric-val ${signedToneClass(layers?.l2.weak_leader_drag_r)}`}>
                      {fmtSignedR(layers?.l2.weak_leader_drag_r)} ({layers?.l2.weak_leader_count ?? 0} 笔)
                    </span>
                  </div>
                </div>
              </div>

              {/* L3 */}
              <div className="p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="m-0 text-[13px] font-semibold text-ink">L3 深度研报与红蓝对抗</h3>
                  <span className="font-mono text-[13px] text-muted">
                    预测 {layers?.l3.predictions_total ?? 0} / 90d已结 {layers?.l3.predictions_resolved_90d ?? 0}
                  </span>
                </div>
                <div className="metric-strip mt-3 grid-cols-2 sm:grid-cols-3">
                  <div className="metric-cell">
                    <span className="metric-label">90d Brier 分数</span>
                    <span className="metric-val">{fmtFixed(layers?.l3.brier_score_90d, 3)}</span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">高置信失误率</span>
                    <span className="metric-val">{fmtPct(layers?.l3.high_conviction_miss_rate_pct, 1)}</span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">红队情景兑现率</span>
                    <span className="metric-val">{fmtPct(layers?.l3.red_team_realization_rate_pct, 1)}</span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">逻辑证伪拖累</span>
                    <span className={`metric-val ${signedToneClass(layers?.l3.thesis_falsified_drag_r)}`}>
                      {fmtSignedR(layers?.l3.thesis_falsified_drag_r)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">先行指标案例</span>
                    <span className="metric-val">{layers?.l3.leading_indicator_episodes_count ?? 0}</span>
                  </div>
                </div>
                {layers?.l3.calibration_buckets && layers.l3.calibration_buckets.length > 0 ? (
                  <div className="mt-3">
                    <div className="mb-1 text-[13px] font-medium text-muted">置信档位概率校准</div>
                    <div className="flex flex-wrap gap-2">
                      {layers.l3.calibration_buckets.map((b) => (
                        <div
                          key={b.tier}
                          className="rounded border border-hairline-soft bg-sunken px-2.5 py-1 font-mono text-[13px] text-ink-2"
                        >
                          <span className="font-semibold text-ink">{b.tier}</span> ({b.count}) 预测{" "}
                          {b.avg_pred_prob != null ? fmtPct(b.avg_pred_prob * 100, 0) : "—"} / 实测{" "}
                          {b.empirical_hit_rate != null ? fmtPct(b.empirical_hit_rate * 100, 0) : "—"}
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}
              </div>

              {/* L4 */}
              <div className="p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="m-0 text-[13px] font-semibold text-ink">L4 30m 执行、加仓与哨兵</h3>
                  <span className="font-mono text-[13px] text-muted">
                    已平仓 {northStar?.closed_trades_count ?? 0} 笔 / 累计 {fmtSignedR(northStar?.total_realized_r)}
                  </span>
                </div>
                <div className="metric-strip mt-3 grid-cols-2 sm:grid-cols-3">
                  <div className="metric-cell">
                    <span className="metric-label">主升捕获比</span>
                    <span className="metric-val">{fmtPct(layers?.l4.capture_ratio_pct, 1)}</span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">30m 噪点洗出率</span>
                    <span className="metric-val">{fmtPct(layers?.l4.noise_stop_out_rate_pct, 1)}</span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">浮盈加仓增益</span>
                    <span className={`metric-val ${signedToneClass(layers?.l4.pyramiding_lift_r)}`}>
                      {fmtSignedR(layers?.l4.pyramiding_lift_r)} ({layers?.l4.pyramided_trades_count ?? 0} 笔)
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">加仓 vs 单笔均盈亏</span>
                    <span className="metric-val">
                      {fmtSignedR(layers?.l4.pyramided_avg_r)} / {fmtSignedR(layers?.l4.single_tranche_avg_r)}
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">执行拖累 / 违规</span>
                    <span className={`metric-val ${signedToneClass(layers?.l4.execution_drag_r)}`}>
                      {fmtSignedR(layers?.l4.execution_drag_r)} / {layers?.l4.discipline_breach_count ?? 0} 次
                    </span>
                  </div>
                  <div className="metric-cell">
                    <span className="metric-label">哨兵保护离场</span>
                    <span className="metric-val">{layers?.l4.sentinel_protected_exits_count ?? 0} 笔</span>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Layer Attribution Table */}
          <div className="card p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="m-0 text-sm font-semibold text-ink">层级归因盈亏分布</h2>
              <span className="font-mono text-[13px] text-muted">
                前 20% 赢家贡献利润占比 {fmtPct(northStar?.top_20pct_profit_share_pct, 1)}
              </span>
            </div>
            {scorecard?.attribution_by_layer && scorecard.attribution_by_layer.length > 0 ? (
              <div className="table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>层级</th>
                      <th>归因说明</th>
                      <th className="num">交易笔数</th>
                      <th className="num">累计盈亏倍数</th>
                      <th className="num">单笔均盈亏</th>
                      <th className="num">总亏损占比</th>
                    </tr>
                  </thead>
                  <tbody>
                    {scorecard.attribution_by_layer.map((row) => (
                      <tr key={row.layer}>
                        <th>{row.layer}</th>
                        <td data-label="归因说明">{row.label}</td>
                        <td className="num" data-label="交易笔数">
                          {row.trade_count}
                        </td>
                        <td className={`num ${signedToneClass(row.total_r)}`} data-label="累计盈亏倍数">
                          {fmtSignedR(row.total_r)}
                        </td>
                        <td className={`num ${signedToneClass(row.avg_r)}`} data-label="单笔均盈亏">
                          {fmtSignedR(row.avg_r)}
                        </td>
                        <td className="num" data-label="总亏损占比">
                          {fmtPct(row.share_of_loss_pct, 1)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="m-0 text-[13px] text-muted">暂无已平仓归因样本，完成实盘/模拟平仓并标注归因标签后自动汇总。</p>
            )}

            {/* Collapsible 7 Immutable L0 Constitutional Invariants */}
            <details className="disclosure mt-4">
              <summary>
                <Lock className="h-3.5 w-3.5 text-muted" aria-hidden="true" />
                <span>L0 宪法不可变铁律 ({scorecard?.l0_invariants.length ?? 0} 条 · 永久锁定禁止自进化修改)</span>
              </summary>
              <div className="mt-3 table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>编号</th>
                      <th>铁律标题</th>
                      <th>硬约束规则</th>
                      <th>执行机制</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(scorecard?.l0_invariants ?? []).map((inv) => (
                      <tr key={inv.id}>
                        <th className="font-mono text-[13px]">{inv.id}</th>
                        <td data-label="铁律标题" className="font-medium text-ink">
                          {inv.title}
                        </td>
                        <td data-label="硬约束规则" className="text-ink-2">
                          {inv.rule}
                        </td>
                        <td data-label="执行机制" className="text-muted">
                          {inv.enforcement}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          </div>
        </section>
      ) : null}

      {/* TAB 2: Inner Ring — Attribution & Backfill */}
      {tab === "inner" ? (
        <section
          id={`${tabIdPrefix}-panel-inner`}
          role="tabpanel"
          aria-labelledby={`${tabIdPrefix}-tab-inner`}
          className="flex flex-col gap-4"
        >
          {/* Backfill Runs */}
          <div className="card p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="m-0 text-sm font-semibold text-ink">内环回填运行记录</h2>
                <p className="m-0 mt-0.5 text-[13px] text-muted">
                  自动拉取最新行情对 Track C 机会账本与 L3 深度研报预测补齐 30d / 90d / 180d 实盘检验结果
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={backfillRunning}
                  onClick={() => void handleRunBackfill(true)}
                >
                  仅试运行 (Dry Run)
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={backfillRunning}
                  onClick={() => void handleRunBackfill(false)}
                >
                  <Play className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{backfillRunning ? "回填中…" : "立即执行回填"}</span>
                </button>
              </div>
            </div>

            {backfillRuns.length > 0 ? (
              <div className="table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>运行 ID</th>
                      <th>执行时间</th>
                      <th>模式</th>
                      <th>状态</th>
                      <th className="num">机会扫描 / 更新</th>
                      <th className="num">L3 扫描 / 更新</th>
                      <th className="num">错误数</th>
                      <th>摘要</th>
                    </tr>
                  </thead>
                  <tbody>
                    {backfillRuns.map((run) => {
                      const st = (run.status || "completed").toLowerCase();
                      const tone: Tone =
                        st === "completed" || st === "ok"
                          ? "good"
                          : st === "failed" || st === "error"
                            ? "critical"
                            : "warning";
                      return (
                        <tr key={run.run_id}>
                          <th className="font-mono text-[13px]">{run.run_id}</th>
                          <td data-label="执行时间" className="font-mono text-[13px] text-muted">
                            {shortTime(run.finished_at_utc || run.started_at_utc || run.created_at_utc)}
                          </td>
                          <td data-label="模式">
                            <StatusBadge
                              tone={run.dry_run ? "neutral" : "info"}
                              label={run.dry_run ? "试运行" : "写入落库"}
                            />
                          </td>
                          <td data-label="状态">
                            <StatusBadge tone={tone} label={run.status || "完成"} />
                          </td>
                          <td className="num" data-label="机会扫描 / 更新">
                            {run.opportunities_scanned ?? 0} / {run.opportunities_updated ?? 0}
                          </td>
                          <td className="num" data-label="L3 扫描 / 更新">
                            {run.l3_predictions_scanned ?? 0} / {run.l3_predictions_updated ?? 0}
                          </td>
                          <td className="num" data-label="错误数">
                            {run.errors_count ?? run.errors?.length ?? 0}
                          </td>
                          <td data-label="摘要" className="text-ink-2">
                            <div>{run.summary || "—"}</div>
                            {run.errors && run.errors.length > 0 ? (
                              <ul className="mt-1 list-disc pl-4 text-[13px] text-critical">
                                {run.errors.slice(0, 3).map((errItem, idx) => (
                                  <li key={idx}>{formatBackfillError(errItem)}</li>
                                ))}
                                {run.errors.length > 3 ? (
                                  <li>其余 {run.errors.length - 3} 条错误已省略</li>
                                ) : null}
                              </ul>
                            ) : null}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="rounded-md border border-hairline-soft bg-sunken px-4 py-6 text-center text-[13px] text-muted">
                尚未运行过 30/90/180d 回填，点击右上角按钮即可启动首次检验。
              </div>
            )}
          </div>

          {/* Track C Opportunities 30/90/180d Outcomes */}
          <div className="card p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="m-0 text-sm font-semibold text-ink">
                Track C 机会追踪 30d / 90d / 180d 检验 ({opportunities.length})
              </h2>
              <span className="text-[13px] text-muted">含顺向收益率、盈亏倍数、最大浮盈/浮亏、先触止损与龙头超额</span>
            </div>
            {opportunities.length > 0 ? (
              <div className="table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>标的</th>
                      <th>方向</th>
                      <th>类型</th>
                      <th className="num">锚定价 / 止损</th>
                      <th className="num">30d 收益</th>
                      <th className="num">90d 收益</th>
                      <th className="num">180d 收益</th>
                      <th className="num">90d 盈亏比</th>
                      <th className="num">最大浮盈 / 浮亏</th>
                      <th>先触止损</th>
                      <th className="num">龙头 Alpha (90d)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {opportunities.map((opp) => (
                      <tr key={opp.opportunity_id}>
                        <th>
                          <button
                            type="button"
                            className="cursor-pointer border-0 bg-transparent p-0 font-mono text-[13px] font-semibold text-accent hover:underline"
                            onClick={() => onJumpWarRoom?.(opp.symbol)}
                          >
                            {opp.symbol}
                          </button>
                        </th>
                        <td data-label="方向">
                          <DirectionBadge direction={opp.direction} />
                        </td>
                        <td data-label="类型" className="text-[13px] text-ink-2">
                          {opp.kind}
                        </td>
                        <td className="num" data-label="锚定价 / 止损">
                          {fmtPrice(opp.anchor_price)} / {fmtPrice(opp.planned_stop_price)}
                        </td>
                        <td className={`num ${signedToneClass(opp.return_30d_pct)}`} data-label="30d 收益">
                          {fmtPct(opp.return_30d_pct, 2, true)}
                        </td>
                        <td className={`num ${signedToneClass(opp.return_90d_pct)}`} data-label="90d 收益">
                          {fmtPct(opp.return_90d_pct, 2, true)}
                        </td>
                        <td className={`num ${signedToneClass(opp.return_180d_pct)}`} data-label="180d 收益">
                          {fmtPct(opp.return_180d_pct, 2, true)}
                        </td>
                        <td className={`num ${signedToneClass(opp.r_90d ?? opp.missed_r_multiple)}`} data-label="90d R">
                          {fmtSignedR(opp.r_90d ?? opp.missed_r_multiple)}
                        </td>
                        <td className="num" data-label="MFE / MAE">
                          {fmtPct(opp.mfe_pct, 1, true)} / {fmtPct(opp.mae_pct, 1, true)}
                        </td>
                        <td data-label="先触止损">
                          {opp.stop_hit_first === true ? (
                            <StatusBadge tone="critical" label="先触止损" />
                          ) : opp.stop_hit_first === false ? (
                            <StatusBadge tone="good" label="未先触损" />
                          ) : (
                            <span className="text-[13px] text-muted">—</span>
                          )}
                        </td>
                        <td
                          className={`num ${signedToneClass(opp.leader_alpha_90d_pct ?? opp.leader_alpha_30d_pct)}`}
                          data-label="龙头 Alpha (90d)"
                        >
                          {fmtPct(opp.leader_alpha_90d_pct ?? opp.leader_alpha_30d_pct, 2, true)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="m-0 text-[13px] text-muted">暂无 Track C 机会记录。</p>
            )}
          </div>

          {/* L3 Prediction Calibration Table */}
          <div className="card p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="m-0 text-sm font-semibold text-ink">
                L3 深度研报预测校准台账 ({l3Predictions.length})
              </h2>
              <span className="text-[13px] text-muted">核验研报方向预测的 90d 命中率、Brier 分数与红队情景兑现</span>
            </div>
            {l3Predictions.length > 0 ? (
              <div className="table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>标的</th>
                      <th>方向</th>
                      <th>置信档</th>
                      <th className="num">预测概率</th>
                      <th className="num">30d 收益</th>
                      <th className="num">90d 收益</th>
                      <th className="num">180d 收益</th>
                      <th>90d 命中</th>
                      <th className="num">Brier</th>
                      <th>红队兑现</th>
                    </tr>
                  </thead>
                  <tbody>
                    {l3Predictions.map((pred) => (
                      <tr key={pred.prediction_id}>
                        <th>
                          <button
                            type="button"
                            className="cursor-pointer border-0 bg-transparent p-0 font-mono text-[13px] font-semibold text-accent hover:underline"
                            onClick={() => onJumpArchive?.(pred.symbol, pred.market)}
                          >
                            {pred.symbol}
                          </button>
                        </th>
                        <td data-label="方向">
                          <DirectionBadge direction={pred.direction_bias} />
                        </td>
                        <td data-label="置信档" className="text-[13px] text-ink-2">
                          {pred.confidence_tier || "—"}
                        </td>
                        <td className="num" data-label="预测概率">
                          {pred.predicted_prob != null ? fmtPct(pred.predicted_prob * 100, 0) : "—"}
                        </td>
                        <td className={`num ${signedToneClass(pred.return_30d_pct)}`} data-label="30d 收益">
                          {fmtPct(pred.return_30d_pct, 2, true)}
                        </td>
                        <td className={`num ${signedToneClass(pred.return_90d_pct)}`} data-label="90d 收益">
                          {fmtPct(pred.return_90d_pct, 2, true)}
                        </td>
                        <td className={`num ${signedToneClass(pred.return_180d_pct)}`} data-label="180d 收益">
                          {fmtPct(pred.return_180d_pct, 2, true)}
                        </td>
                        <td data-label="90d 命中">
                          {pred.outcome_hit_90d === true ? (
                            <StatusBadge tone="good" label="命中" />
                          ) : pred.outcome_hit_90d === false ? (
                            <StatusBadge tone="critical" label="失误" />
                          ) : (
                            <StatusBadge tone="neutral" label="待结" />
                          )}
                        </td>
                        <td className="num" data-label="Brier">
                          {fmtFixed(pred.brier_score_90d, 3)}
                        </td>
                        <td data-label="红队兑现">
                          {pred.red_team_realized === true ? (
                            <StatusBadge tone="warning" label="红队兑现" />
                          ) : pred.red_team_realized === false ? (
                            <span className="text-[13px] text-muted">未兑现</span>
                          ) : (
                            <span className="text-[13px] text-muted">—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="m-0 text-[13px] text-muted">暂无 L3 研报预测校准记录，运行深度研报并执行回填后自动记录。</p>
            )}
          </div>
        </section>
      ) : null}

      {/* TAB 3: Middle Ring — Episodic Memory Vault */}
      {tab === "middle" ? (
        <section
          id={`${tabIdPrefix}-panel-middle`}
          role="tabpanel"
          aria-labelledby={`${tabIdPrefix}-tab-middle`}
          className="flex flex-col gap-4"
        >
          <div className="card p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="按层级筛选情景记忆">
                <button
                  type="button"
                  className="chip"
                  aria-pressed={episodeLayerFilter === "ALL"}
                  onClick={() => setEpisodeLayerFilter("ALL")}
                >
                  全部 ({episodes.length})
                </button>
                {LAYER_OPTIONS.map((ly) => (
                  <button
                    key={ly}
                    type="button"
                    className="chip"
                    aria-pressed={episodeLayerFilter === ly}
                    onClick={() => setEpisodeLayerFilter(ly)}
                  >
                    {ly} ({episodes.filter((e) => e.layer.toUpperCase() === ly).length})
                  </button>
                ))}
                <button
                  type="button"
                  className="chip"
                  aria-pressed={episodeActiveOnly}
                  onClick={() => setEpisodeActiveOnly((v) => !v)}
                >
                  仅看启用
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={seeding}
                  onClick={() => void handleSeedEpisodes()}
                >
                  <Database className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{seeding ? "注入中…" : "注入基准案例"}</span>
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => setEpisodeModalOpen(true)}
                >
                  <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>新增情景记忆</span>
                </button>
              </div>
            </div>

            {filteredEpisodes.length > 0 ? (
              <div className="mt-4 table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>层级</th>
                      <th>案例标题与规则</th>
                      <th>类型 / 资产</th>
                      <th>先行指标</th>
                      <th className="num">召回</th>
                      <th>状态</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredEpisodes.map((ep) => (
                      <tr key={ep.episode_id}>
                        <th>
                          <StatusBadge tone="info" label={ep.layer} />
                        </th>
                        <td data-label="案例标题与规则" className="max-w-[420px]">
                          <div className="font-medium text-ink">{ep.title}</div>
                          <div className="mt-0.5 text-[13px] text-ink-2">{ep.lesson_rule}</div>
                          {ep.pattern_summary ? (
                            <div className="mt-0.5 text-[13px] text-muted">{ep.pattern_summary}</div>
                          ) : null}
                        </td>
                        <td data-label="类型 / 资产" className="text-[13px] text-ink-2">
                          <div>{ep.case_type}</div>
                          <div className="text-[13px] text-muted">
                            {[ep.asset_class, ep.sector_theme].filter(Boolean).join(" / ") || "通用"}
                          </div>
                        </td>
                        <td data-label="先行指标" className="max-w-[240px] text-[13px] text-ink-2">
                          {ep.leading_indicators && ep.leading_indicators.length > 0
                            ? ep.leading_indicators.join("；")
                            : "—"}
                        </td>
                        <td className="num" data-label="召回">
                          {ep.recall_count ?? 0}
                        </td>
                        <td data-label="状态">
                          <StatusBadge tone={ep.active ? "good" : "neutral"} label={ep.active ? "启用" : "已归档"} />
                        </td>
                        <td data-label="操作">
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={busyId === ep.episode_id}
                            onClick={() => void handleToggleEpisode(ep)}
                          >
                            <Archive className="h-3 w-3" aria-hidden="true" />
                            <span>{ep.active ? "归档" : "恢复启用"}</span>
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="mt-4 flex flex-col items-center justify-center gap-3 rounded-md border border-hairline-soft bg-sunken px-4 py-8 text-center">
                <p className="m-0 text-[13px] text-muted">
                  {episodes.length === 0
                    ? "暂无情景记忆 — 点击注入 6 条机构级基准案例"
                    : "当前筛选条件下无匹配的情景记忆案例"}
                </p>
                {episodes.length === 0 ? (
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    disabled={seeding}
                    onClick={() => void handleSeedEpisodes()}
                  >
                    <Database className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{seeding ? "注入中…" : "注入 6 条机构级基准案例"}</span>
                  </button>
                ) : null}
              </div>
            )}

            {/* Inline L1 / L3 Retrieval Preview */}
            <details className="disclosure mt-4">
              <summary>
                <Sparkles className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
                <span>L1 / L3 召回预览（检视脱敏防复发警告与先行指标注入）</span>
              </summary>
              <form onSubmit={handleRetrievePreview} className="mt-3 flex flex-col gap-3">
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
                  <label className="field">
                    <span>召回模式</span>
                    <select
                      className="input"
                      value={retrieveMode}
                      onChange={(e) => setRetrieveMode(e.target.value as "l1" | "l3")}
                    >
                      <option value="l1">L1 宏观罗盘（脱敏防复发）</option>
                      <option value="l3">L3 深度研报（先行指标）</option>
                    </select>
                  </label>
                  <label className="field">
                    <span>资产类别</span>
                    <input
                      className="input"
                      placeholder="如 commodity / us_equity / fx"
                      value={retrieveAssetClass}
                      onChange={(e) => setRetrieveAssetClass(e.target.value)}
                    />
                  </label>
                  <label className="field">
                    <span>板块主题</span>
                    <input
                      className="input"
                      placeholder="如 有色 / 半导体 / 原油"
                      value={retrieveSector}
                      onChange={(e) => setRetrieveSector(e.target.value)}
                    />
                  </label>
                  <label className="field">
                    <span>方向偏向</span>
                    <select
                      className="input"
                      value={retrieveDirection}
                      onChange={(e) => setRetrieveDirection(e.target.value)}
                    >
                      <option value="">不限</option>
                      <option value="long">做多 (long)</option>
                      <option value="short">做空 (short)</option>
                      <option value="pair">配对 (pair)</option>
                    </select>
                  </label>
                  <label className="field">
                    <span>宏观情景预设</span>
                    <input
                      className="input"
                      placeholder="如 stagflation / rate_cut"
                      value={retrieveRegime}
                      onChange={(e) => setRetrieveRegime(e.target.value)}
                    />
                  </label>
                </div>
                <div className="flex items-center gap-2">
                  <button type="submit" className="btn btn-primary btn-sm" disabled={retrieving}>
                    <ScanSearch className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{retrieving ? "召回检索中…" : "执行召回预览"}</span>
                  </button>
                  {retrievedCases !== null ? (
                    <span className="font-mono text-[13px] text-muted">命中 {retrievedCases.length} 条案例</span>
                  ) : null}
                </div>

                {retrievedCases !== null ? (
                  retrievedCases.length > 0 ? (
                    <div className="flex flex-col gap-2">
                      {retrievedCases.map((item, idx) => (
                        <div key={idx} className="card-subtle p-3 text-[13px]">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-semibold text-ink">
                              {String(item.title ?? item.case_type ?? `案例 #${idx + 1}`)}
                            </span>
                            {item.layer ? <StatusBadge tone="info" label={String(item.layer)} /> : null}
                          </div>
                          {item.lesson_rule ? (
                            <p className="m-0 mt-1 text-ink-2">{String(item.lesson_rule)}</p>
                          ) : null}
                          {item.warning_text ? (
                            <p className="m-0 mt-1 text-warning">{String(item.warning_text)}</p>
                          ) : null}
                          {Array.isArray(item.leading_indicators) && item.leading_indicators.length > 0 ? (
                            <div className="mt-1 text-[13px] text-muted">
                              先行指标：{(item.leading_indicators as unknown[]).map(String).join("；")}
                            </div>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="m-0 text-[13px] text-muted">当前查询条件下未命中启用的情景记忆。</p>
                  )
                ) : null}
              </form>
            </details>
          </div>
        </section>
      ) : null}

      {/* TAB 4: Outer Ring — Evolution Proposal Gate */}
      {tab === "outer" ? (
        <section
          id={`${tabIdPrefix}-panel-outer`}
          role="tabpanel"
          aria-labelledby={`${tabIdPrefix}-tab-outer`}
          className="flex flex-col gap-4"
        >
          {/* Walk-Forward Evolution Lab (IS 60% / OOS 40% No-Lookahead) */}
          <div className="card p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="m-0 text-sm font-semibold text-ink">
                  历史实战回放实验室（IS 60% / OOS 40% 无前视盲测）
                </h2>
                <p className="m-0 mt-0.5 text-[13px] text-muted">
                  基于本地历史日线跨资产实战信号做样本内/样本外严格切分与 Bootstrap 检验，拦截过拟合参数并自动蒸馏经验
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={wfRunning}
                  onClick={() => void handleRunWalkforward({ distill_episodes: false, propose_winners: false })}
                >
                  <Play className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{wfRunning ? "回放运行中…" : "运行跨资产回放验证"}</span>
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={wfRunning}
                  onClick={() => void handleRunWalkforward({ distill_episodes: true, propose_winners: false })}
                >
                  <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>回放并蒸馏中环记忆</span>
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={wfRunning}
                  onClick={() => void handleRunWalkforward({ distill_episodes: true, propose_winners: true })}
                >
                  <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>回放并生成达标提案</span>
                </button>
              </div>
            </div>

            {walkforwardLatest ? (
              <div className="mt-3 flex flex-col gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2 text-[13px] font-mono text-muted">
                  <span>
                    运行 ID: {walkforwardLatest.run_id} · 切分日: {walkforwardLatest.split_cutoff_date || "—"} · 覆盖{" "}
                    {walkforwardLatest.symbols_count ?? 0} 标的 / {walkforwardLatest.signals_count ?? 0} 信号
                  </span>
                  <span>
                    达标 {walkforwardLatest.winners?.length ?? 0} · 过拟合拦截{" "}
                    {walkforwardLatest.overfit_or_rejected?.length ?? 0}
                    {walkforwardLatest.runtime_seconds != null
                      ? ` · 耗时 ${fmtFixed(walkforwardLatest.runtime_seconds, 1)}s`
                      : ""}
                  </span>
                </div>

                {/* Baseline IS vs OOS Summary Strip */}
                {(() => {
                  const baseIs = walkforwardLatest.baseline?.is_metrics;
                  const baseOos = walkforwardLatest.baseline?.oos_metrics;
                  const oosPayoff = baseOos?.payoff_ratio_r;
                  const isPayoff = baseIs?.payoff_ratio_r;
                  const oosShaken = baseOos?.shaken_out_rate_pct;
                  const isShaken = baseIs?.shaken_out_rate_pct;
                  return (
                    <div className="metric-strip grid-cols-2 md:grid-cols-4 lg:grid-cols-7">
                      <div className="metric-cell">
                        <span className="metric-label">样本数 (IS / OOS)</span>
                        <span className="metric-val">
                          {baseIs?.trades_taken ?? 0} / {baseOos?.trades_taken ?? 0}
                        </span>
                      </div>
                      <div className="metric-cell">
                        <span className="metric-label">OOS 单笔均收益</span>
                        <div className="flex items-baseline gap-2">
                          <span
                            className={`metric-val ${signedToneClass(
                              baseOos?.avg_return_pct ?? baseOos?.expectancy_r,
                            )}`}
                          >
                            {baseOos?.avg_return_pct != null
                              ? fmtPct(baseOos.avg_return_pct, 2, true)
                              : fmtSignedR(baseOos?.expectancy_r)}
                          </span>
                          <span className="font-mono text-[13px] text-muted">
                            IS{" "}
                            {baseIs?.avg_return_pct != null
                              ? fmtPct(baseIs.avg_return_pct, 2, true)
                              : fmtSignedR(baseIs?.expectancy_r)}
                          </span>
                        </div>
                      </div>
                      <div className="metric-cell">
                        <span className="metric-label">OOS 组合年化</span>
                        <div className="flex items-baseline gap-2">
                          <span className={`metric-val ${signedToneClass(baseOos?.portfolio_cagr_pct)}`}>
                            {baseOos?.portfolio_cagr_pct != null
                              ? fmtPct(baseOos.portfolio_cagr_pct, 1, true)
                              : "—"}
                          </span>
                          <span className="font-mono text-[13px] text-muted">
                            IS{" "}
                            {baseIs?.portfolio_cagr_pct != null
                              ? fmtPct(baseIs.portfolio_cagr_pct, 1, true)
                              : "—"}
                          </span>
                        </div>
                      </div>
                      <div className="metric-cell">
                        <span className="metric-label">OOS 组合回撤</span>
                        <div className="flex items-baseline gap-2">
                          <span className="metric-val">
                            {baseOos?.portfolio_max_drawdown_pct != null
                              ? fmtPct(baseOos.portfolio_max_drawdown_pct, 1)
                              : baseOos?.max_drawdown_pct != null
                                ? fmtPct(baseOos.max_drawdown_pct, 1)
                                : "—"}
                          </span>
                          <span className="font-mono text-[13px] text-muted">
                            IS{" "}
                            {baseIs?.portfolio_max_drawdown_pct != null
                              ? fmtPct(baseIs.portfolio_max_drawdown_pct, 1)
                              : baseIs?.max_drawdown_pct != null
                                ? fmtPct(baseIs.max_drawdown_pct, 1)
                                : "—"}
                          </span>
                        </div>
                      </div>
                      <div className="metric-cell">
                        <span className="metric-label">OOS 盈亏比</span>
                        <div className="flex items-baseline gap-2">
                          <span className="metric-val">
                            {oosPayoff != null ? `${fmtFixed(oosPayoff, 2)}x` : "—"}
                          </span>
                          <span className="font-mono text-[13px] text-muted">
                            IS {isPayoff != null ? `${fmtFixed(isPayoff, 2)}x` : "—"}
                          </span>
                        </div>
                      </div>
                      <div className="metric-cell">
                        <span className="metric-label">均持仓 / 利用率</span>
                        <div className="flex items-baseline gap-2">
                          <span className="metric-val">
                            {baseOos?.avg_hold_days != null ? `${fmtFixed(baseOos.avg_hold_days, 0)}天` : "—"}
                          </span>
                          <span className="font-mono text-[13px] text-muted">
                            {baseOos?.capital_utilization_pct != null
                              ? `用${fmtFixed(baseOos.capital_utilization_pct, 0)}%`
                              : ""}
                          </span>
                        </div>
                      </div>
                      <div className="metric-cell">
                        <span className="metric-label">OOS 被洗飞率</span>
                        <div className="flex items-baseline gap-2">
                          <span className="metric-val">{fmtPct(oosShaken, 1)}</span>
                          <span className="font-mono text-[13px] text-muted">
                            IS {fmtPct(isShaken, 1)}
                          </span>
                        </div>
                      </div>
                    </div>
                  );
                })()}

                {/* L1 vs L2 Stratified Attribution Strip */}
                {walkforwardLatest.l1_attribution ? (() => {
                  const alOos = walkforwardLatest.l1_attribution.l1_aligned_oos;
                  const misOos = walkforwardLatest.l1_attribution.l1_misaligned_oos;
                  const alIs = walkforwardLatest.l1_attribution.l1_aligned_is;
                  const misIs = walkforwardLatest.l1_attribution.l1_misaligned_is;
                  return (
                    <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                      <div className="rounded-lg border border-border/70 bg-surface-2/40 px-3 py-2 text-[13px]">
                        <div className="flex items-center justify-between">
                          <span className="font-medium text-ink">L1+L2 同向共振 (OOS)</span>
                          <span className={`font-mono font-semibold ${signedToneClass(alOos?.avg_return_pct)}`}>
                            {alOos?.avg_return_pct != null ? fmtPct(alOos.avg_return_pct, 2, true) : "—"}
                          </span>
                        </div>
                        <div className="mt-1 flex flex-wrap gap-x-3 font-mono text-[13px] text-muted">
                          <span>样本 {alOos?.trades_taken ?? 0}笔 (IS {alIs?.trades_taken ?? 0})</span>
                          <span>胜率 {fmtPct(alOos?.win_rate_pct, 1)}</span>
                          <span>盈亏比 {alOos?.payoff_ratio_pct != null ? `${fmtFixed(alOos.payoff_ratio_pct, 2)}x` : "—"}</span>
                          <span>组合年化 {alOos?.portfolio_cagr_pct != null ? fmtPct(alOos.portfolio_cagr_pct, 1, true) : "—"}</span>
                        </div>
                      </div>
                      <div className="rounded-lg border border-border/70 bg-surface-2/40 px-3 py-2 text-[13px]">
                        <div className="flex items-center justify-between">
                          <span className="font-medium text-ink">逆 L1 纯技术信号 (OOS)</span>
                          <span className={`font-mono font-semibold ${signedToneClass(misOos?.avg_return_pct)}`}>
                            {misOos?.avg_return_pct != null ? fmtPct(misOos.avg_return_pct, 2, true) : "—"}
                          </span>
                        </div>
                        <div className="mt-1 flex flex-wrap gap-x-3 font-mono text-[13px] text-muted">
                          <span>样本 {misOos?.trades_taken ?? 0}笔 (IS {misIs?.trades_taken ?? 0})</span>
                          <span>胜率 {fmtPct(misOos?.win_rate_pct, 1)}</span>
                          <span>盈亏比 {misOos?.payoff_ratio_pct != null ? `${fmtFixed(misOos.payoff_ratio_pct, 2)}x` : "—"}</span>
                          <span>组合年化 {misOos?.portfolio_cagr_pct != null ? fmtPct(misOos.portfolio_cagr_pct, 1, true) : "—"}</span>
                        </div>
                      </div>
                    </div>
                  );
                })() : null}

                {/* Candidate Parameter Comparison Table */}
                {walkforwardLatest.candidates && walkforwardLatest.candidates.length > 0 ? (
                  <div className="table-wrapper">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>参数</th>
                          <th>候选 vs 默认</th>
                          <th className="num">IS 收益变化</th>
                          <th className="num">OOS 收益变化</th>
                          <th className="num">OOS 盈亏比变化</th>
                          <th className="num">OOS 回撤变化</th>
                          <th className="num">Bootstrap 胜率</th>
                          <th>闸门判定</th>
                        </tr>
                      </thead>
                      <tbody>
                        {walkforwardLatest.candidates.map((cand, idx) => {
                          const gateBadge = cand.gate_passed
                            ? { tone: "good" as Tone, label: "样本外通过" }
                            : cand.overfit_flag
                              ? { tone: "critical" as Tone, label: "过拟合拦截" }
                              : { tone: "warning" as Tone, label: "未达标" };
                          const bootPct =
                            cand.oos_bootstrap_win_prob != null
                              ? cand.oos_bootstrap_win_prob <= 1
                                ? cand.oos_bootstrap_win_prob * 100
                                : cand.oos_bootstrap_win_prob
                              : null;
                          const oosDeltaPayoff =
                            cand.oos_metrics?.payoff_ratio_r != null &&
                            cand.baseline_oos_metrics?.payoff_ratio_r != null
                              ? cand.oos_metrics.payoff_ratio_r - cand.baseline_oos_metrics.payoff_ratio_r
                              : null;
                          const failedReasons = (cand.gate_checks ?? [])
                            .filter((chk) => !chk.passed)
                            .map((chk) => chk.detail);
                          return (
                            <tr key={`${cand.parameter_key}-${String(cand.proposed_value)}-${idx}`}>
                              <th className="font-mono text-[13px]">
                                <div>{cand.parameter_key}</div>
                                {cand.label ? (
                                  <div className="font-sans text-[13px] font-normal text-muted">
                                    {cand.label}
                                  </div>
                                ) : null}
                              </th>
                              <td data-label="候选 vs 默认" className="font-mono text-[13px] text-ink-2">
                                <span className="font-semibold text-ink">
                                  {formatValue(cand.proposed_value)}
                                </span>{" "}
                                <span className="text-muted">
                                  (默认 {formatValue(cand.baseline_value)})
                                </span>
                              </td>
                              <td
                                className={`num ${signedToneClass(
                                  cand.is_delta_return_pct ?? cand.is_delta_expectancy_r,
                                )}`}
                                data-label="IS 收益变化"
                              >
                                {cand.is_delta_return_pct != null
                                  ? fmtPct(cand.is_delta_return_pct, 2, true)
                                  : fmtSignedR(cand.is_delta_expectancy_r)}
                              </td>
                              <td
                                className={`num ${signedToneClass(
                                  cand.oos_delta_return_pct ?? cand.oos_delta_expectancy_r,
                                )}`}
                                data-label="OOS 收益变化"
                              >
                                {cand.oos_delta_return_pct != null
                                  ? fmtPct(cand.oos_delta_return_pct, 2, true)
                                  : fmtSignedR(cand.oos_delta_expectancy_r)}
                              </td>
                              <td
                                className={`num ${signedToneClass(oosDeltaPayoff)}`}
                                data-label="OOS 盈亏比变化"
                              >
                                {oosDeltaPayoff != null
                                  ? `${fmtFixed(oosDeltaPayoff, 2, true)}x`
                                  : "—"}
                              </td>
                              <td
                                className={`num ${signedToneClass(
                                  cand.oos_delta_max_dd_pct != null
                                    ? -cand.oos_delta_max_dd_pct
                                    : cand.oos_delta_max_dd_r != null
                                      ? -cand.oos_delta_max_dd_r
                                      : null,
                                )}`}
                                data-label="OOS 回撤变化"
                              >
                                {cand.oos_delta_max_dd_pct != null
                                  ? fmtPct(cand.oos_delta_max_dd_pct, 1, true)
                                  : cand.oos_delta_max_dd_r != null
                                    ? `${fmtFixed(cand.oos_delta_max_dd_r, 2, true)}x`
                                    : "—"}
                              </td>
                              <td className="num" data-label="Bootstrap 胜率">
                                {fmtPct(bootPct, 1)}
                              </td>
                              <td data-label="闸门判定">
                                <div className="flex flex-col items-start gap-1">
                                  <StatusBadge tone={gateBadge.tone} label={gateBadge.label} />
                                  {failedReasons.length > 0 ? (
                                    <span className="text-[13px] text-muted">
                                      {failedReasons.slice(0, 2).join("；")}
                                    </span>
                                  ) : null}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="m-0 text-[13px] text-muted">本次回放未产出候选参数对比行。</p>
                )}
              </div>
            ) : (
              <div className="mt-3 rounded-md border border-hairline-soft bg-sunken px-4 py-6 text-center text-[13px] text-muted">
                尚未运行跨资产样本外回放验证，点击上方按钮即可启动 IS 60% / OOS 40% 无前视盲测。
              </div>
            )}
          </div>

          {/* Blind-Spot Detector */}
          <div className="card p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="m-0 text-sm font-semibold text-ink">系统性盲区检测</h2>
                <p className="m-0 mt-0.5 text-[13px] text-muted">
                  从归因账本、回填样本与情景记忆中扫描重复失误模式，生成受限参数调整候选
                </p>
              </div>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={detecting}
                onClick={() => void handleDetectBlindSpots()}
              >
                <ScanSearch className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{detecting ? "扫描中…" : "扫描系统性盲区"}</span>
              </button>
            </div>

            {blindSpots.length > 0 ? (
              <div className="mt-3 table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>层级</th>
                      <th>优先级</th>
                      <th>盲区描述与证据</th>
                      <th>建议参数 / 目标值</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {blindSpots.map((bs, idx) => {
                      const sev = severityMeta(bs.severity);
                      return (
                        <tr key={bs.id || bs.blind_spot_id || idx}>
                          <th>
                            <StatusBadge tone="info" label={bs.target_layer} />
                          </th>
                          <td data-label="优先级">
                            <StatusBadge tone={sev.tone} label={sev.label} />
                          </td>
                          <td data-label="盲区描述与证据">
                            <div className="font-medium text-ink">{bs.title}</div>
                            <div className="mt-0.5 text-[13px] text-ink-2">{bs.evidence_summary}</div>
                          </td>
                          <td data-label="建议参数 / 目标值" className="font-mono text-[13px] text-ink-2">
                            {bs.suggested_parameter
                              ? `${bs.suggested_parameter} = ${formatValue(bs.suggested_value)}`
                              : bs.suggested_action || "—"}
                          </td>
                          <td data-label="操作">
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => openProposalFromBlindSpot(bs)}
                            >
                              转为提案
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="m-0 mt-3 text-[13px] text-muted">
                当前未检出高置信度系统性盲区，点击“扫描系统性盲区”可基于最新归因样本重新运行检测。
              </p>
            )}
          </div>

          {/* Bounded Evolvable Parameters Table */}
          <div className="card p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="m-0 text-sm font-semibold text-ink">
                受限可进化参数边界表 ({parameterBoundEntries.length})
              </h2>
              <span className="flex items-center gap-1 text-[13px] text-muted">
                <Lock className="h-3 w-3" aria-hidden="true" />
                仅允许在安全区间内经人工审批生效，L0 宪法红线永不可改
              </span>
            </div>
            {parameterBoundEntries.length > 0 ? (
              <div className="table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>参数键</th>
                      <th>层级</th>
                      <th className="num">默认值</th>
                      <th className="num">当前生效值</th>
                      <th className="num">安全边界 [Min, Max]</th>
                      <th>说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {parameterBoundEntries.map(([key, spec]) => {
                      const resolved = resolveOverrideDisplay(activeOverrides[key], spec.default_value);
                      return (
                        <tr key={key}>
                          <th className="font-mono text-[13px]">
                            <div>{key}</div>
                            {spec.label ? <div className="font-sans text-[13px] font-normal text-muted">{spec.label}</div> : null}
                          </th>
                          <td data-label="层级">
                            <StatusBadge tone="neutral" label={spec.target_layer || spec.layer || "L1–L4"} />
                          </td>
                          <td className="num" data-label="默认值">
                            {formatValue(spec.default_value)}
                          </td>
                          <td className="num" data-label="当前生效值">
                            <div className="inline-flex items-center justify-end gap-1.5">
                              <span className={resolved.isApplied ? "font-semibold text-accent" : "text-ink-2"}>
                                {formatValue(resolved.value)}
                              </span>
                              <StatusBadge
                                tone={resolved.isApplied ? "info" : "neutral"}
                                label={resolved.isApplied ? "已应用覆写" : "默认参数"}
                              />
                            </div>
                          </td>
                          <td className="num" data-label="安全边界 [Min, Max]">
                            {spec.min_value !== undefined || spec.max_value !== undefined
                              ? `[${fmtNum(spec.min_value, 4)}, ${fmtNum(spec.max_value, 4)}]`
                              : "—"}
                          </td>
                          <td data-label="说明" className="text-[13px] text-ink-2">
                            {spec.description || "—"}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="m-0 text-[13px] text-muted">后端未返回可进化参数边界表。</p>
            )}
          </div>

          {/* Gated Proposal Ledger */}
          <div className="card p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="m-0 text-sm font-semibold text-ink">
                  进化提案人工审批台账 ({proposals.length})
                </h2>
                <p className="m-0 mt-0.5 text-[13px] text-muted">
                  严格执行“验证通过 → 人工批准 → 应用生效 → 随时回滚”四段式闸门
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  className="input w-56 text-[13px]"
                  placeholder="可选：审批/回滚备注（随操作提交）"
                  aria-label="审批或回滚备注"
                  value={reviewerNote}
                  onChange={(e) => setReviewerNote(e.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    setProposalPrefill(null);
                    setProposalModalOpen(true);
                  }}
                >
                  <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>新建 L1–L4 提案</span>
                </button>
              </div>
            </div>

            {proposals.length > 0 ? (
              <div className="table-wrapper">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>层级</th>
                      <th>提案标题与理由</th>
                      <th>参数变更</th>
                      <th>验证</th>
                      <th>状态</th>
                      <th>人类闸门操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {proposals.map((prop) => {
                      const stMeta = proposalStatusMeta(prop.status);
                      const vMeta = verificationStatusMeta(prop.verification_status);
                      const stLower = prop.status.toLowerCase();
                      const isBusy = busyId === prop.proposal_id;
                      return (
                        <tr key={prop.proposal_id}>
                          <th>
                            <StatusBadge tone="info" label={prop.target_layer} />
                          </th>
                          <td data-label="提案标题与理由" className="max-w-[360px]">
                            <div className="font-medium text-ink">{prop.title}</div>
                            <div className="mt-0.5 text-[13px] text-ink-2">{prop.rationale}</div>
                            {prop.reviewer_note ? (
                              <div className="mt-0.5 text-[13px] text-muted">审批备注：{prop.reviewer_note}</div>
                            ) : null}
                          </td>
                          <td data-label="参数变更" className="font-mono text-[13px] text-ink-2">
                            {prop.parameter_key ? (
                              <div>
                                <div>{prop.parameter_key}</div>
                                <div className="text-[13px] text-muted">
                                  {formatValue(prop.current_value)} {"->"} {formatValue(prop.proposed_value)}
                                </div>
                              </div>
                            ) : (
                              <span>{prop.proposal_type || "规则调整"}</span>
                            )}
                          </td>
                          <td data-label="验证">
                            <StatusBadge tone={vMeta.tone} label={vMeta.label} />
                          </td>
                          <td data-label="状态">
                            <StatusBadge tone={stMeta.tone} label={stMeta.label} />
                          </td>
                          <td data-label="人类闸门操作">
                            <div className="flex flex-wrap items-center gap-1.5">
                              {stLower === "draft" ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void handleVerifyProposal(prop.proposal_id)}
                                  >
                                    <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                                    <span>运行验证</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-danger btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void handleProposalDecision(prop.proposal_id, "reject")}
                                  >
                                    拒绝
                                  </button>
                                </>
                              ) : stLower === "verified" ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn btn-primary btn-sm"
                                    disabled={isBusy}
                                    onClick={() =>
                                      void handleProposalDecision(prop.proposal_id, "approve", { forceOverride: false })
                                    }
                                  >
                                    批准
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-danger btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void handleProposalDecision(prop.proposal_id, "reject")}
                                  >
                                    拒绝
                                  </button>
                                </>
                              ) : stLower === "gate_rejected" ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void handleVerifyProposal(prop.proposal_id)}
                                  >
                                    <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                                    <span>重新验证</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    disabled={isBusy}
                                    onClick={() =>
                                      void handleProposalDecision(prop.proposal_id, "approve", { forceOverride: true })
                                    }
                                  >
                                    覆写批准
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-danger btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void handleProposalDecision(prop.proposal_id, "reject")}
                                  >
                                    拒绝
                                  </button>
                                </>
                              ) : stLower === "approved" ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn btn-primary btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void handleProposalDecision(prop.proposal_id, "apply")}
                                  >
                                    应用生效
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-danger btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void handleProposalDecision(prop.proposal_id, "reject")}
                                  >
                                    拒绝
                                  </button>
                                </>
                              ) : stLower === "applied" ? (
                                <button
                                  type="button"
                                  className="btn btn-danger btn-sm"
                                  disabled={isBusy}
                                  onClick={() => void handleProposalDecision(prop.proposal_id, "rollback")}
                                >
                                  <RotateCcw className="h-3 w-3" aria-hidden="true" />
                                  <span>回滚</span>
                                </button>
                              ) : (
                                <StatusBadge tone="neutral" label="终态只读" />
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="rounded-md border border-hairline-soft bg-sunken px-4 py-6 text-center text-[13px] text-muted">
                暂无进化提案。可先点击上方“扫描系统性盲区”，或手动新建 L1–L4 受限提案。
              </div>
            )}
          </div>
        </section>
      ) : null}

      {/* Modal: Create Episodic Memory */}
      <CreateEpisodeDialog
        open={episodeModalOpen}
        onClose={() => setEpisodeModalOpen(false)}
        onSubmit={handleCreateEpisode}
      />

      {/* Modal: Create L1-L4 Evolution Proposal */}
      <CreateProposalDialog
        open={proposalModalOpen}
        prefill={proposalPrefill}
        parameterBounds={parameterBounds}
        onClose={() => {
          setProposalModalOpen(false);
          setProposalPrefill(null);
        }}
        onSubmit={handleCreateProposal}
      />
    </div>
  );
}

/* ---------------- Sub-Dialogs ---------------- */

function CreateEpisodeDialog({
  open,
  onClose,
  onSubmit,
}: {
  open: boolean;
  onClose: () => void;
  onSubmit: (body: CreateEpisodeBody) => Promise<void>;
}) {
  const [layer, setLayer] = useState<EvolutionLayer>("L1");
  const [caseType, setCaseType] = useState("trap_warning");
  const [title, setTitle] = useState("");
  const [assetClass, setAssetClass] = useState("");
  const [sectorTheme, setSectorTheme] = useState("");
  const [directionBias, setDirectionBias] = useState("");
  const [patternSummary, setPatternSummary] = useState("");
  const [lessonRule, setLessonRule] = useState("");
  const [leadingIndicators, setLeadingIndicators] = useState("");
  const [antiPattern, setAntiPattern] = useState("");
  const [sourceSymbol, setSourceSymbol] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formErr, setFormErr] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !patternSummary.trim() || !lessonRule.trim()) {
      setFormErr("请填写案例标题、模式摘要与教训规则");
      return;
    }
    setSubmitting(true);
    setFormErr(null);
    try {
      await onSubmit({
        layer,
        case_type: caseType.trim() || "trap_warning",
        title: title.trim(),
        pattern_summary: patternSummary.trim(),
        lesson_rule: lessonRule.trim(),
        ...(assetClass.trim() ? { asset_class: assetClass.trim() } : {}),
        ...(sectorTheme.trim() ? { sector_theme: sectorTheme.trim() } : {}),
        ...(directionBias ? { direction_bias: directionBias } : {}),
        ...(leadingIndicators.trim() ? { leading_indicators: parseListInput(leadingIndicators) } : {}),
        ...(antiPattern.trim() ? { anti_pattern: antiPattern.trim() } : {}),
        ...(sourceSymbol.trim() ? { source_symbol: sourceSymbol.trim().toUpperCase() } : {}),
        active: true,
      });
      setTitle("");
      setPatternSummary("");
      setLessonRule("");
      setLeadingIndicators("");
      setAntiPattern("");
      setSourceSymbol("");
    } catch (err) {
      setFormErr(errorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="新增情景记忆案例"
      subtitle="沉淀 L1–L4 高价值复盘规律，供后续宏观推演与深度研究自动召回"
    >
      <form onSubmit={handleSubmit} className="flex flex-col gap-3 overflow-y-auto px-5 py-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="field">
            <span>所属层级 *</span>
            <select
              className="input"
              value={layer}
              onChange={(e) => setLayer(e.target.value as EvolutionLayer)}
            >
              {LAYER_OPTIONS.map((ly) => (
                <option key={ly} value={ly}>
                  {ly}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>案例类型 *</span>
            <input
              className="input"
              value={caseType}
              onChange={(e) => setCaseType(e.target.value)}
              placeholder="trap_warning / leading_indicator / leader_switch"
            />
          </label>
        </div>

        <label className="field">
          <span>案例标题 *</span>
          <input
            className="input"
            required
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="例如：强现实大B结构下警惕远期产能投产证伪"
          />
        </label>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <label className="field">
            <span>资产类别</span>
            <input
              className="input"
              value={assetClass}
              onChange={(e) => setAssetClass(e.target.value)}
              placeholder="commodity / us_equity / fx"
            />
          </label>
          <label className="field">
            <span>板块主题</span>
            <input
              className="input"
              value={sectorTheme}
              onChange={(e) => setSectorTheme(e.target.value)}
              placeholder="有色 / 能源 / AI算力"
            />
          </label>
          <label className="field">
            <span>方向偏向</span>
            <select
              className="input"
              value={directionBias}
              onChange={(e) => setDirectionBias(e.target.value)}
            >
              <option value="">通用</option>
              <option value="long">做多 (long)</option>
              <option value="short">做空 (short)</option>
              <option value="pair">配对 (pair)</option>
            </select>
          </label>
        </div>

        <label className="field">
          <span>模式摘要 *</span>
          <textarea
            className="input"
            rows={2}
            required
            value={patternSummary}
            onChange={(e) => setPatternSummary(e.target.value)}
            placeholder="描述触发该模式的宏观/供需/结构特征"
          />
        </label>

        <label className="field">
          <span>可执行教训规则 *</span>
          <textarea
            className="input"
            rows={2}
            required
            value={lessonRule}
            onChange={(e) => setLessonRule(e.target.value)}
            placeholder="下次遇到同类情景时必须执行的防呆或加仓规则"
          />
        </label>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="field">
            <span>先行指标（逗号或换行分隔）</span>
            <input
              className="input"
              value={leadingIndicators}
              onChange={(e) => setLeadingIndicators(e.target.value)}
              placeholder="如：显性库存累库拐点, 远月贴水收窄"
            />
          </label>
          <label className="field">
            <span>来源标的（仅作溯源，L1 召回时自动脱敏）</span>
            <input
              className="input"
              value={sourceSymbol}
              onChange={(e) => setSourceSymbol(e.target.value)}
              placeholder="如 CU0 / NVDA"
            />
          </label>
        </div>

        <label className="field">
          <span>反面警示（Anti-Pattern）</span>
          <input
            className="input"
            value={antiPattern}
            onChange={(e) => setAntiPattern(e.target.value)}
            placeholder="严禁重复的错误决策模式"
          />
        </label>

        {formErr ? <div className="text-[13px] text-critical">{formErr}</div> : null}

        <div className="mt-2 flex items-center justify-end gap-2 border-t border-hairline pt-3">
          <button type="button" className="btn btn-sm" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="btn btn-primary btn-sm" disabled={submitting}>
            {submitting ? "保存中…" : "写入情景记忆库"}
          </button>
        </div>
      </form>
    </ModalDialog>
  );
}

const PROPOSAL_CATEGORY_LABELS: Record<string, string> = {
  l4_geometry: "l4_geometry（L4 几何参数）",
  l3_indicator: "l3_indicator（L3 指标/定性规则）",
  l2_filter: "l2_filter（L2 过滤参数）",
  l1_diagnostic: "l1_diagnostic（L1 诊断参数）",
  episodic_distillation: "episodic_distillation（情景记忆蒸馏）",
};

const QUALITATIVE_CATEGORIES = ["l3_indicator", "episodic_distillation"] as const;

function buildCustomParamKey(titleText: string, cat: string): string {
  const ascii = titleText
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 32);
  return `custom.${ascii || cat || "rule"}`;
}

function CreateProposalDialog({
  open,
  prefill,
  parameterBounds,
  onClose,
  onSubmit,
}: {
  open: boolean;
  prefill: Partial<CreateProposalBody> | null;
  parameterBounds: Record<string, ParameterBoundSpec>;
  onClose: () => void;
  onSubmit: (body: CreateProposalBody) => Promise<void>;
}) {
  const [targetLayer, setTargetLayer] = useState<EvolutionLayer>("L3");
  const [category, setCategory] = useState<string>("l3_indicator");
  const [parameterKey, setParameterKey] = useState("");
  const [proposedValue, setProposedValue] = useState("");
  const [title, setTitle] = useState("");
  const [rationale, setRationale] = useState("");
  const [expectedImpact, setExpectedImpact] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formErr, setFormErr] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const preParam = prefill?.parameter_key ?? "";
    const boundSpec = preParam ? parameterBounds[preParam] : undefined;
    if (boundSpec) {
      const boundLayer = String(boundSpec.target_layer || boundSpec.layer || prefill?.target_layer || "L4").toUpperCase();
      setTargetLayer(
        boundLayer === "L1" || boundLayer === "L2" || boundLayer === "L3" || boundLayer === "L4"
          ? boundLayer
          : "L4",
      );
      setCategory(String(boundSpec.category || "l4_geometry"));
    } else {
      setTargetLayer(prefill?.target_layer ?? "L3");
      const preCat = String(prefill?.category || "");
      setCategory(
        preCat === "l3_indicator" || preCat === "episodic_distillation" ? preCat : "l3_indicator",
      );
    }
    setParameterKey(preParam);
    setProposedValue(
      prefill?.proposed_value !== undefined && prefill?.proposed_value !== null
        ? String(prefill.proposed_value)
        : "",
    );
    setTitle(prefill?.title ?? "");
    setRationale(prefill?.rationale ?? "");
    setExpectedImpact(prefill?.expected_impact ?? "");
    setFormErr(null);
  }, [open, prefill, parameterBounds]);

  const selectedSpec = parameterKey ? parameterBounds[parameterKey] : undefined;

  const handleParameterKeyChange = (nextKey: string) => {
    setParameterKey(nextKey);
    const spec = nextKey ? parameterBounds[nextKey] : undefined;
    if (spec) {
      const ly = String(spec.target_layer || spec.layer || "").toUpperCase();
      if (ly === "L1" || ly === "L2" || ly === "L3" || ly === "L4") {
        setTargetLayer(ly);
      }
      if (typeof spec.category === "string" && spec.category in PROPOSAL_CATEGORY_LABELS) {
        setCategory(spec.category);
      }
    } else {
      if (category !== "l3_indicator" && category !== "episodic_distillation") {
        setCategory("l3_indicator");
      }
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !rationale.trim()) {
      setFormErr("请填写提案标题与证据理由");
      return;
    }
    const isBounded = Boolean(selectedSpec);
    const effCategory = isBounded
      ? String(selectedSpec?.category || category)
      : category === "l3_indicator" || category === "episodic_distillation"
        ? category
        : "l3_indicator";
    const effParamKey = isBounded
      ? parameterKey
      : buildCustomParamKey(title.trim(), effCategory);

    if (isBounded && proposedValue.trim() === "") {
      setFormErr("绑定受限数值参数时必须填写边界内的目标数值");
      return;
    }

    setSubmitting(true);
    setFormErr(null);
    try {
      await onSubmit({
        target_layer: targetLayer,
        category: effCategory,
        title: title.trim(),
        rationale: rationale.trim(),
        parameter_key: effParamKey,
        ...(isBounded
          ? { proposed_value: parseProposedValue(proposedValue, selectedSpec) }
          : { proposed_value: expectedImpact.trim() || title.trim() }),
        ...(expectedImpact.trim() ? { expected_impact: expectedImpact.trim() } : {}),
      });
    } catch (err) {
      setFormErr(errorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <ModalDialog
      open={open}
      onClose={onClose}
      title="新建 L1–L4 进化提案"
      subtitle="提案创建后需通过离线验证与人工批准方可应用生效，支持一键回滚"
    >
      <form onSubmit={handleSubmit} className="flex flex-col gap-3 overflow-y-auto px-5 py-4">
        <div className="flex items-start gap-2 rounded-md border border-[color:color-mix(in_srgb,var(--warning)_35%,transparent)] bg-[color:color-mix(in_srgb,var(--warning)_9%,transparent)] px-3 py-2 text-[13px] text-ink-2">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden="true" />
          <span>
            <strong className="text-ink">L0 宪法层已永久锁定：</strong>
            本闸门仅接受 L1–L4 受限数值参数或定性规则（l3_indicator / episodic_distillation）改进提案，严禁修改任何 L0 风险与生存红线。
          </span>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="field">
            <span>绑定受限参数（可选）</span>
            <select
              className="input"
              value={parameterKey}
              onChange={(e) => handleParameterKeyChange(e.target.value)}
            >
              <option value="">不绑定数值参数（定性规则：custom.*）</option>
              {Object.entries(parameterBounds).map(([k, spec]) => (
                <option key={k} value={k}>
                  {k}
                  {spec.label ? ` — ${spec.label}` : ""}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>目标层级 (仅限 L1–L4) *</span>
            <select
              className="input"
              value={targetLayer}
              disabled={Boolean(selectedSpec)}
              onChange={(e) => setTargetLayer(e.target.value as EvolutionLayer)}
            >
              {LAYER_OPTIONS.map((ly) => (
                <option key={ly} value={ly}>
                  {ly}
                </option>
              ))}
            </select>
          </label>
        </div>

        <label className="field">
          <span>提案类别 *</span>
          <select
            className="input"
            value={category}
            disabled={Boolean(selectedSpec)}
            onChange={(e) => setCategory(e.target.value)}
          >
            {selectedSpec ? (
              <option value={category}>{PROPOSAL_CATEGORY_LABELS[category] ?? category}</option>
            ) : (
              QUALITATIVE_CATEGORIES.map((cat) => (
                <option key={cat} value={cat}>
                  {PROPOSAL_CATEGORY_LABELS[cat]}
                </option>
              ))
            )}
          </select>
        </label>

        {parameterKey ? (
          <label className="field">
            <span>
              目标参数值
              {selectedSpec && (selectedSpec.min_value !== undefined || selectedSpec.max_value !== undefined)
                ? `（安全边界 [${fmtNum(selectedSpec.min_value, 4)}, ${fmtNum(selectedSpec.max_value, 4)}]，默认 ${formatValue(selectedSpec.default_value)}）`
                : ""}
            </span>
            <input
              className="input"
              value={proposedValue}
              onChange={(e) => setProposedValue(e.target.value)}
              placeholder="输入边界内的目标数值"
            />
          </label>
        ) : null}

        <label className="field">
          <span>提案标题 *</span>
          <input
            className="input"
            required
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="例如：提高 L4 30m 止损噪点缓冲系数以降低洗飞率"
          />
        </label>

        <label className="field">
          <span>数据证据与归因理由 *</span>
          <textarea
            className="input"
            rows={3}
            required
            value={rationale}
            onChange={(e) => setRationale(e.target.value)}
            placeholder="引用归因账本或回填指标，说明当前失误模式与调整依据"
          />
        </label>

        <label className="field">
          <span>预期改善与回滚条件</span>
          <textarea
            className="input"
            rows={2}
            value={expectedImpact}
            onChange={(e) => setExpectedImpact(e.target.value)}
            placeholder="例如：降低 30m 噪点洗出率，若后续 10 笔净期望下降则回滚"
          />
        </label>

        {formErr ? <div className="text-[13px] text-critical">{formErr}</div> : null}

        <div className="mt-2 flex items-center justify-end gap-2 border-t border-hairline pt-3">
          <button type="button" className="btn btn-sm" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="btn btn-primary btn-sm" disabled={submitting}>
            {submitting ? "提交中…" : "提交进化提案"}
          </button>
        </div>
      </form>
    </ModalDialog>
  );
}
