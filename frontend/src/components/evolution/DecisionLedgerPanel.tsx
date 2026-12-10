import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Plus,
  RefreshCw,
  ScanSearch,
  ShieldAlert,
} from "lucide-react";
import { api, errorMessage } from "../../api/client";
import type {
  DecisionBriefResponse,
  DecisionScorecardResponse,
  ForwardDecision,
  ForwardDecisionType,
  ThesisVerdict,
  TimingExecutionVerdict,
} from "../../api/types";
import { ModalDialog } from "../ui/ModalDialog";
import { DirectionBadge, StatusBadge, type Tone } from "../ui/StatusBadge";
import { fmtFixed, fmtPct, fmtPrice, shortTime } from "../../lib/format";

interface DecisionLedgerPanelProps {
  active: boolean;
  onEpisodeDistilled?: () => void;
}

const DECISION_TYPE_META: Record<ForwardDecisionType, { label: string; tone: Tone }> = {
  TRADE: { label: "TRADE · 交易", tone: "good" },
  NO_TRADE: { label: "NO_TRADE · 放弃", tone: "warning" },
  WATCH: { label: "WATCH · 观察", tone: "info" },
};

const CF_META: Record<string, { label: string; tone: Tone }> = {
  pending: { label: "跟踪中", tone: "neutral" },
  correct_restraint: { label: "正确克制", tone: "good" },
  missed_big_move: { label: "错失大行情", tone: "critical" },
  inconclusive: { label: "窄幅无结论", tone: "neutral" },
  trade_win: { label: "顺势兑现", tone: "good" },
  trade_loss: { label: "止损亏损", tone: "critical" },
  trade_breakeven: { label: "保本平出", tone: "neutral" },
  triggered_not_taken: { label: "触发未执行", tone: "warning" },
  watch_promoted: { label: "已升级交易", tone: "info" },
  watch_expired: { label: "观察失效", tone: "neutral" },
};

const REASON_TAGS = [
  { value: "l2_no_30m_trigger", label: "30m结构未确认" },
  { value: "l2_daily_structure_unconfirmed", label: "日线结构未确认" },
  { value: "thesis_aligned_entry", label: "逻辑+结构共振入场" },
  { value: "waiting_trigger", label: "等待关键触发位" },
  { value: "l3_thesis_weak", label: "基本面预期差不足" },
  { value: "rr_below_2_5", label: "盈亏比低于2.5" },
  { value: "crowded_or_extended", label: "位置偏高/交易拥挤" },
  { value: "sector_leader_slot_full", label: "板块龙头额度已占" },
  { value: "macro_headwind", label: "宏观逆风压制" },
  { value: "other", label: "其他" },
];

export function DecisionLedgerPanel({ active, onEpisodeDistilled }: DecisionLedgerPanelProps) {
  const [decisions, setDecisions] = useState<ForwardDecision[]>([]);
  const [scorecard, setScorecard] = useState<DecisionScorecardResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [typeFilter, setTypeFilter] = useState<string>("ALL");
  const [onlyPendingReview, setOnlyPendingReview] = useState(false);

  // Record modal state
  const [recordOpen, setRecordOpen] = useState(false);
  const [recSymbol, setRecSymbol] = useState("");
  const [recType, setRecType] = useState<ForwardDecisionType>("WATCH");
  const [recDirection, setRecDirection] = useState<"long" | "short" | "neutral">("short");
  const [recSector, setRecSector] = useState("");
  const [recReasonTag, setRecReasonTag] = useState("l2_no_30m_trigger");
  const [recReason, setRecReason] = useState("");
  const [recThesis, setRecThesis] = useState("");
  const [recAnchor, setRecAnchor] = useState("");
  const [recEntry, setRecEntry] = useState("");
  const [recStop, setRecStop] = useState("");
  const [recTarget, setRecTarget] = useState("");
  const [recEvoResponse, setRecEvoResponse] = useState("");
  const [recFetchLive, setRecFetchLive] = useState(true);
  const [briefLoading, setBriefLoading] = useState(false);
  const [briefData, setBriefData] = useState<DecisionBriefResponse | null>(null);
  const [submittingRecord, setSubmittingRecord] = useState(false);

  // Review modal state
  const [reviewTarget, setReviewTarget] = useState<ForwardDecision | null>(null);
  const [revThesis, setRevThesis] = useState<ThesisVerdict>("right");
  const [revTiming, setRevTiming] = useState<TimingExecutionVerdict>("disciplined_pass");
  const [revRealizedR, setRevRealizedR] = useState("");
  const [revNote, setRevNote] = useState("");
  const [revDistill, setRevDistill] = useState(true);
  const [submittingReview, setSubmittingReview] = useState(false);

  const loadData = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const [listRes, scRes] = await Promise.all([
        api.listDecisions(
          {
            decision_type: typeFilter === "ALL" ? undefined : typeFilter,
            needs_review: onlyPendingReview ? true : undefined,
            limit: 120,
          },
          signal,
        ),
        api.getDecisionScorecard(true, signal),
      ]);
      if (signal?.aborted) return;
      setDecisions(listRes.decisions ?? []);
      setScorecard(scRes);
    } catch (err) {
      if (!signal?.aborted) setError(errorMessage(err));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [typeFilter, onlyPendingReview]);

  useEffect(() => {
    if (!active) return;
    const ctrl = new AbortController();
    void loadData(ctrl.signal);
    return () => ctrl.abort();
  }, [active, loadData]);

  const handleVerifyAll = useCallback(async () => {
    setVerifying(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.verifyDecisions({});
      setScorecard(res.scorecard);
      await loadData();
      const autoCount = res.verification.auto_generated_proposals?.length ?? 0;
      setNotice(
        `核验完成：扫描 ${res.verification.checked_count} 笔，更新 ${res.verification.updated_count} 笔，当前待复盘 ${res.verification.pending_review_count} 笔` +
          (autoCount > 0 ? `，压力引擎自动生成 ${autoCount} 条待审批进化提案。` : "。"),
      );
      if (autoCount > 0 && onEpisodeDistilled) {
        onEpisodeDistilled();
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setVerifying(false);
    }
  }, [loadData, onEpisodeDistilled]);

  const handleLoadBrief = useCallback(async () => {
    const sym = recSymbol.trim().toUpperCase();
    if (!sym) {
      setError("请先输入标的代码再检索历史经验。");
      return;
    }
    setBriefLoading(true);
    setError(null);
    try {
      const res = await api.getDecisionBrief({
        symbol: sym,
        sector_theme: recSector.trim(),
        direction: recDirection,
        record_recall: false,
      });
      setBriefData(res);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBriefLoading(false);
    }
  }, [recSymbol, recSector, recDirection]);

  const handleSubmitRecord = useCallback(async (e: FormEvent) => {
    e.preventDefault();
    const sym = recSymbol.trim().toUpperCase();
    if (!sym) return;
    setSubmittingRecord(true);
    setError(null);
    try {
      const toNum = (s: string) => {
        const n = Number(s.trim());
        return s.trim() !== "" && Number.isFinite(n) ? n : null;
      };
      const res = await api.recordDecision({
        symbol: sym,
        decision_type: recType,
        direction: recDirection,
        sector_theme: recSector.trim(),
        reason_tag: recReasonTag,
        reason_summary: recReason.trim(),
        thesis_summary: recThesis.trim(),
        anchor_price: toNum(recAnchor),
        planned_entry: toNum(recEntry),
        planned_stop: toNum(recStop),
        planned_target: toNum(recTarget),
        evolution_response: recEvoResponse.trim(),
        fetch_live: recFetchLive,
      });
      setScorecard(res.scorecard);
      setRecordOpen(false);
      setBriefData(null);
      setRecSymbol("");
      setRecSector("");
      setRecReason("");
      setRecThesis("");
      setRecAnchor("");
      setRecEntry("");
      setRecStop("");
      setRecTarget("");
      setRecEvoResponse("");
      setNotice(`已冻结前瞻决策 ${res.decision.decision_id}（${res.decision.symbol} · ${res.decision.decision_type}），自动召回 ${res.decision.recalled_episode_ids.length} 条历史经验。`);
      await loadData();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSubmittingRecord(false);
    }
  }, [
    recSymbol, recType, recDirection, recSector, recReasonTag,
    recReason, recThesis, recAnchor, recEntry, recStop, recTarget, recEvoResponse, recFetchLive, loadData,
  ]);

  const openReviewModal = useCallback((d: ForwardDecision) => {
    setReviewTarget(d);
    setRevThesis(d.thesis_verdict ?? "right");
    setRevTiming(
      d.timing_execution_verdict ??
        (d.decision_type === "NO_TRADE" ? "disciplined_pass" : "right"),
    );
    setRevRealizedR(d.realized_r != null ? String(d.realized_r) : "");
    setRevNote(d.review_note || "");
    setRevDistill(true);
  }, []);

  const handleSubmitReview = useCallback(async (e: FormEvent) => {
    e.preventDefault();
    if (!reviewTarget) return;
    const rawR = revRealizedR.trim();
    let parsedR: number | null = null;
    if (rawR !== "") {
      const numR = Number(rawR);
      if (!Number.isFinite(numR)) {
        setError("实际实现 R 倍数必须是纯数字（例如 1.2 或 -1.0），请勿包含单位字符。");
        return;
      }
      parsedR = numR;
    }
    setSubmittingReview(true);
    setError(null);
    try {
      const res = await api.reviewDecision(reviewTarget.decision_id, {
        thesis_verdict: revThesis,
        timing_execution_verdict: revTiming,
        review_note: revNote.trim(),
        realized_r: parsedR,
        distill_episode: revDistill,
      });
      setScorecard(res.scorecard);
      setReviewTarget(null);
      const autoPropCount = res.auto_generated_proposals?.length ?? 0;
      setNotice(
        `已完成复盘 ${res.decision.decision_id}` +
          (res.distilled_episode ? `，沉淀经验 ${String(res.distilled_episode.episode_id ?? "")}` : "") +
          (autoPropCount > 0 ? `，并触发 ${autoPropCount} 条待审批进化提案` : ""),
      );
      if ((res.distilled_episode || autoPropCount > 0) && onEpisodeDistilled) {
        onEpisodeDistilled();
      }
      await loadData();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSubmittingReview(false);
    }
  }, [reviewTarget, revThesis, revTiming, revRealizedR, revNote, revDistill, onEpisodeDistilled, loadData]);

  const pendingQueue = scorecard?.pending_review_queue ?? [];

  return (
    <section className="flex flex-col gap-4">
      {error ? (
        <div className="flex items-center justify-between gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-[13px] text-danger">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="underline">
            关闭
          </button>
        </div>
      ) : null}
      {notice ? (
        <div className="flex items-center justify-between gap-2 rounded-md border border-good/30 bg-good/10 px-3 py-2 text-[13px] text-good">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="underline">
            关闭
          </button>
        </div>
      ) : null}

      {/* Top KPI Strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="card p-3.5">
          <div className="text-[13px] text-muted">样本外前瞻决策 (≥{scorecard?.oos_start_date ?? "2026-12-02"})</div>
          <div className="mt-1 font-mono text-xl font-semibold text-ink">
            {scorecard?.total_decisions ?? 0}
          </div>
          <div className="mt-1 font-mono text-[13px] text-muted">
            T {scorecard?.by_type.TRADE ?? 0} / NT {scorecard?.by_type.NO_TRADE ?? 0} / W {scorecard?.by_type.WATCH ?? 0}
          </div>
        </div>

        <div className="card p-3.5">
          <div className="text-[13px] text-muted">TRADE 胜率 / 均值 R</div>
          <div className="mt-1 font-mono text-xl font-semibold text-ink">
            {scorecard?.trade_metrics.win_rate_pct != null
              ? `${scorecard.trade_metrics.win_rate_pct}%`
              : "—"}
          </div>
          <div className="mt-1 font-mono text-[13px] text-muted">
            已结 {scorecard?.trade_metrics.resolved ?? 0} 笔 · 均值{" "}
            {scorecard?.trade_metrics.avg_r != null ? `${fmtFixed(scorecard.trade_metrics.avg_r, 2, true)}R` : "—"}
          </div>
        </div>

        <div className="card p-3.5">
          <div className="text-[13px] text-muted">NO_TRADE 克制准确率 vs 错失</div>
          <div className="mt-1 font-mono text-xl font-semibold text-ink">
            {scorecard?.no_trade_metrics.restraint_accuracy_pct != null
              ? `${scorecard.no_trade_metrics.restraint_accuracy_pct}%`
              : "—"}
          </div>
          <div className="mt-1 font-mono text-[13px] text-muted">
            避坑 {scorecard?.no_trade_metrics.correct_restraint ?? 0} / 错失 {scorecard?.no_trade_metrics.missed_big_move ?? 0}
          </div>
        </div>

        <div className="card p-3.5">
          <div className="text-[13px] text-muted">待复盘队列 / 沉淀经验</div>
          <div className="mt-1 flex items-baseline gap-2 font-mono text-xl font-semibold text-ink">
            <span className={pendingQueue.length > 0 ? "text-warning" : "text-ink"}>
              {pendingQueue.length}
            </span>
            <span className="text-[13px] font-normal text-muted">
              / 已沉淀 {scorecard?.feedback_loop_metrics.distilled_episodes_count ?? 0} 条
            </span>
          </div>
          <div className="mt-1 font-mono text-[13px] text-muted">
            决策前召回覆盖 {scorecard?.feedback_loop_metrics.pre_recall_coverage_pct ?? 0}%
          </div>
        </div>
      </div>

      {/* 3D Accountability + Regime Drift + Generation A/B Strip */}
      {scorecard?.accountability_3d ? (() => {
        const acc = scorecard.accountability_3d;
        const drift = scorecard.regime_drift_warning;
        const genCmp = scorecard.generation_comparison;
        const dimTone = (st: string): Tone =>
          st === "fail" ? "critical" : st === "warn" ? "warning" : "good";
        const dimLabel = (st: string) =>
          st === "fail" ? "红灯问责" : st === "warn" ? "黄灯警戒" : "绿灯通过";
        return (
          <div className="flex flex-col gap-3">
            <div className="card p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-[13px] font-semibold text-ink">三维战绩硬问责（驱动规则进化 · 不机械停手）</span>
                  <StatusBadge
                    label={`评级 ${acc.overall_grade}`}
                    tone={dimTone(acc.overall_status)}
                  />
                  <span className="rounded bg-surface-2 px-2 py-0.5 font-mono text-[13px] text-muted">
                    当前规则代际: {scorecard.current_rule_generation ?? "gen-0"}
                  </span>
                </div>
                {(scorecard.open_evolution_proposals_count ?? 0) > 0 ? (
                  <span className="font-mono text-[13px] text-warning">
                    待审批进化提案: {scorecard.open_evolution_proposals_count} 条（请前往「提案审批」标签页核验）
                  </span>
                ) : null}
              </div>

              <div className="mt-3 grid grid-cols-1 gap-2.5 md:grid-cols-3">
                <div className="rounded border border-hairline bg-surface-2/40 p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[13px] font-medium text-ink">1. 亏钱 / 重复犯错</span>
                    <StatusBadge label={dimLabel(acc.dimensions.loss.status)} tone={dimTone(acc.dimensions.loss.status)} />
                  </div>
                  <div className="mt-1 font-mono text-[13px] text-ink">
                    累计 {fmtFixed(acc.dimensions.loss.cumulative_r, 2, true)}R · 重复犯错 {acc.dimensions.loss.repeated_same_mistake_count} 次
                  </div>
                  <div className="mt-1 text-[13px] text-muted">{acc.dimensions.loss.diagnosis}</div>
                </div>

                <div className="rounded border border-hairline bg-surface-2/40 p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[13px] font-medium text-ink">2. 踏空 / 不作为机会成本</span>
                    <StatusBadge label={dimLabel(acc.dimensions.idle_opportunity.status)} tone={dimTone(acc.dimensions.idle_opportunity.status)} />
                  </div>
                  <div className="mt-1 font-mono text-[13px] text-ink">
                    机会成本 {fmtFixed(acc.dimensions.idle_opportunity.opportunity_cost_r, 2)}R · 错失 {acc.dimensions.idle_opportunity.missed_big_move_count + acc.dimensions.idle_opportunity.triggered_not_taken_count} 次
                  </div>
                  <div className="mt-1 text-[13px] text-muted">{acc.dimensions.idle_opportunity.diagnosis}</div>
                </div>

                <div className="rounded border border-hairline bg-surface-2/40 p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[13px] font-medium text-ink">3. 赚少了 / 主升捕获率</span>
                    <StatusBadge label={dimLabel(acc.dimensions.under_capture.status)} tone={dimTone(acc.dimensions.under_capture.status)} />
                  </div>
                  <div className="mt-1 font-mono text-[13px] text-ink">
                    平均捕获 {acc.dimensions.under_capture.avg_capture_pct != null ? `${acc.dimensions.under_capture.avg_capture_pct}%` : "—"} · 低于45%共 {acc.dimensions.under_capture.under_capture_count} 笔
                  </div>
                  <div className="mt-1 text-[13px] text-muted">{acc.dimensions.under_capture.diagnosis}</div>
                </div>
              </div>

              {drift?.active ? (
                <div className="mt-2.5 flex items-start gap-2 rounded border border-danger/40 bg-danger/10 px-3 py-2 text-[13px] text-danger">
                  <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
                  <div>
                    <span className="font-semibold">市场环境漂移预警（近 {drift.window_size} 笔 vs 历史基线）：</span>
                    {drift.summary}
                  </div>
                </div>
              ) : null}

              {genCmp && genCmp.generations.length > 0 ? (
                <div className="mt-2.5 flex flex-wrap items-center gap-2 border-t border-hairline pt-2.5 text-[13px] text-muted">
                  <span className="font-medium text-ink">规则代际 A/B 对比：</span>
                  {genCmp.generations.map((g) => (
                    <span key={g.generation} className="rounded border border-hairline bg-surface px-2 py-0.5 font-mono">
                      {g.generation}: {g.total_decisions}笔 · 均值R {g.avg_r != null ? fmtFixed(g.avg_r, 2, true) : "—"} · 捕获 {g.avg_capture_pct != null ? `${g.avg_capture_pct}%` : "—"} · 踏空 {g.opportunity_cost_r}R
                    </span>
                  ))}
                  {genCmp.delta_vs_prev ? (
                    <span className="font-mono text-ink">
                      ({genCmp.delta_vs_prev.from_generation} → {genCmp.delta_vs_prev.to_generation}:{" "}
                      {genCmp.delta_vs_prev.delta_avg_r != null ? `ΔR ${fmtFixed(genCmp.delta_vs_prev.delta_avg_r, 2, true)}` : "ΔR —"})
                    </span>
                  ) : null}
                </div>
              ) : null}
            </div>
          </div>
        );
      })() : null}

      {/* Pending Review Queue */}
      {pendingQueue.length > 0 ? (
        <div className="card border-warning/40 bg-warning/5 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-[13px] font-semibold text-warning">
              <AlertTriangle className="h-4 w-4" />
              <span>待复盘队列（{pendingQueue.length} 笔已到窗口或触发关键位）</span>
            </div>
          </div>
          <div className="mt-2.5 flex flex-col gap-1.5">
            {pendingQueue.slice(0, 6).map((item) => {
              const matched = decisions.find((d) => d.decision_id === item.decision_id);
              return (
                <div
                  key={item.decision_id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded border border-hairline bg-surface px-3 py-2 text-[13px]"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono font-semibold text-ink">{item.symbol}</span>
                    <StatusBadge
                      label={DECISION_TYPE_META[item.decision_type]?.label ?? item.decision_type}
                      tone={DECISION_TYPE_META[item.decision_type]?.tone ?? "neutral"}
                    />
                    <DirectionBadge direction={item.direction} />
                    <span className="text-muted">{item.needs_review_reason}</span>
                  </div>
                  <div className="flex items-center gap-2">
                    {item.live_return_pct != null ? (
                      <span className="font-mono text-[13px] text-muted">
                        {fmtPct(item.live_return_pct)}
                      </span>
                    ) : null}
                    <button
                      type="button"
                      onClick={() => {
                        if (matched) {
                          openReviewModal(matched);
                        } else {
                          openReviewModal({
                            decision_id: item.decision_id,
                            decided_at_utc: item.decided_at_utc,
                            sample_regime: "oos",
                            symbol: item.symbol,
                            market: item.market,
                            asset_class: "",
                            sector_theme: item.sector_theme,
                            direction: item.direction,
                            decision_type: item.decision_type,
                            status: "verified",
                            confidence: "medium",
                            reason_tag: "",
                            reason_summary: item.needs_review_reason,
                            frozen_snapshot: {},
                            recalled_episode_ids: [],
                            pre_decision_stats: {},
                            linked_position_id: null,
                            linked_archive_rev: null,
                            parent_decision_id: null,
                            counterfactual_verdict: item.counterfactual_verdict,
                            needs_review: true,
                            needs_review_reason: item.needs_review_reason,
                            thesis_verdict: null,
                            timing_execution_verdict: null,
                            review_note: "",
                            distilled_episode_id: null,
                            reviewed_at_utc: null,
                            realized_r: null,
                            capture_ratio: null,
                            rule_generation: "gen-0",
                            created_at_utc: item.decided_at_utc,
                            updated_at_utc: item.decided_at_utc,
                            checkpoints: [],
                          });
                        }
                      }}
                      className="btn-secondary px-2 py-1 text-[13px]"
                    >
                      <ClipboardCheck className="mr-1 inline h-3.5 w-3.5" />
                      立即复盘
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      {/* Main Decision Ledger Table */}
      <div className="card overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="m-0 text-sm font-semibold text-ink">前瞻决策账本 (只读冻结快照)</h2>
            <div className="flex items-center gap-1">
              {(["ALL", "TRADE", "NO_TRADE", "WATCH"] as const).map((t) => (
                <button
                  key={t}
                  type="button"
                  onClick={() => setTypeFilter(t)}
                  className={`rounded px-2 py-0.5 text-[13px] font-medium ${
                    typeFilter === t
                      ? "bg-accent text-white"
                      : "bg-surface-2 text-muted hover:text-ink"
                  }`}
                >
                  {t}
                </button>
              ))}
            </div>
            <label className="ml-1 flex cursor-pointer items-center gap-1 text-[13px] text-muted">
              <input
                type="checkbox"
                checked={onlyPendingReview}
                onChange={(e) => setOnlyPendingReview(e.target.checked)}
              />
              仅看待复盘
            </label>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleVerifyAll()}
              disabled={verifying}
              className="btn-secondary flex items-center gap-1.5 px-2.5 py-1.5 text-[13px]"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${verifying ? "animate-spin" : ""}`} />
              {verifying ? "核验中..." : "立即核验行情"}
            </button>
            <button
              type="button"
              onClick={() => setRecordOpen(true)}
              className="btn-primary flex items-center gap-1.5 px-2.5 py-1.5 text-[13px]"
            >
              <Plus className="h-3.5 w-3.5" />
              记录前瞻决策
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-[13px]">
            <thead>
              <tr className="border-b border-hairline bg-surface-2/60 text-[13px] text-muted">
                <th className="px-3 py-2 font-medium">时间 / 标的</th>
                <th className="px-3 py-2 font-medium">类型 / 方向</th>
                <th className="px-3 py-2 font-medium">冻结价 / 止损目标</th>
                <th className="px-3 py-2 font-medium">核心理由</th>
                <th className="px-3 py-2 font-medium">实时核验 / 反事实</th>
                <th className="px-3 py-2 font-medium">二维归因 / 经验</th>
                <th className="px-3 py-2 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-hairline">
              {loading && decisions.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-muted">
                    加载前瞻决策账本...
                  </td>
                </tr>
              ) : decisions.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-muted">
                    暂无记录。点击右上角「记录前瞻决策」冻结第一笔 TRADE / NO_TRADE / WATCH 判断。
                  </td>
                </tr>
              ) : (
                decisions.map((d) => {
                  const snap = d.frozen_snapshot || {};
                  const liveCkpt = (d.checkpoints || []).find((c) => c.horizon_key === "live");
                  const cfMeta = CF_META[d.counterfactual_verdict] ?? {
                    label: d.counterfactual_verdict,
                    tone: "neutral" as Tone,
                  };
                  return (
                    <tr key={d.decision_id} className="hover:bg-surface-2/40">
                      <td className="px-3 py-2.5 align-top">
                        <div className="font-mono font-semibold text-ink">{d.symbol}</div>
                        <div className="font-mono text-[12px] text-muted">
                          {shortTime(d.decided_at_utc)}
                        </div>
                        {d.sector_theme ? (
                          <div className="text-[12px] text-muted">{d.sector_theme}</div>
                        ) : null}
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <div className="flex flex-col items-start gap-1">
                          <StatusBadge
                            label={DECISION_TYPE_META[d.decision_type]?.label ?? d.decision_type}
                            tone={DECISION_TYPE_META[d.decision_type]?.tone ?? "neutral"}
                          />
                          <DirectionBadge direction={d.direction} />
                        </div>
                      </td>
                      <td className="px-3 py-2.5 align-top font-mono text-[13px]">
                        <div>锚价: {fmtPrice(snap.anchor_price as number | null)}</div>
                        <div className="text-muted">
                          止损: {fmtPrice(snap.planned_stop as number | null)} · 目标:{" "}
                          {fmtPrice(snap.planned_target as number | null)}
                        </div>
                      </td>
                      <td className="max-w-[260px] px-3 py-2.5 align-top">
                        <div className="font-mono text-[12px] text-muted">{d.reason_tag || "—"}</div>
                        <div className="mt-0.5 line-clamp-2 text-ink">{d.reason_summary || "—"}</div>
                        <div className="mt-1 font-mono text-[12px] text-muted">
                          召回经验: {d.recalled_episode_ids.length} 条
                        </div>
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <div className="flex flex-col items-start gap-1">
                          <StatusBadge label={cfMeta.label} tone={cfMeta.tone} />
                          {liveCkpt && liveCkpt.return_pct != null ? (
                            <span className="font-mono text-[13px] text-muted">
                              {fmtPct(liveCkpt.return_pct)}
                              {liveCkpt.mfe_r != null
                                ? ` (MFE ${liveCkpt.mfe_r}R / MAE ${liveCkpt.mae_r ?? 0}R)`
                                : ""}
                            </span>
                          ) : null}
                          {d.needs_review ? (
                            <span className="text-[12px] text-warning">{d.needs_review_reason}</span>
                          ) : null}
                        </div>
                      </td>
                      <td className="px-3 py-2.5 align-top text-[13px]">
                        {d.thesis_verdict ? (
                          <div className="flex flex-col gap-0.5">
                            <span className="font-mono text-ink">
                              逻辑:{d.thesis_verdict} · 节奏:{d.timing_execution_verdict}
                            </span>
                            {d.distilled_episode_id ? (
                              <span className="font-mono text-[12px] text-good">
                                <CheckCircle2 className="mr-0.5 inline h-3 w-3" />
                                {d.distilled_episode_id}
                              </span>
                            ) : null}
                          </div>
                        ) : (
                          <span className="text-muted">待复盘</span>
                        )}
                      </td>
                      <td className="px-3 py-2.5 text-right align-top">
                        <button
                          type="button"
                          onClick={() => openReviewModal(d)}
                          className="btn-secondary px-2 py-1 text-[13px]"
                        >
                          {d.status === "reviewed" ? "查看/修订" : "复盘"}
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Record Forward Decision Modal */}
      <ModalDialog
        open={recordOpen}
        title="记录前瞻决策 (自动冻结快照 & 经验召回)"
        onClose={() => {
          setRecordOpen(false);
          setBriefData(null);
        }}
      >
        <form onSubmit={handleSubmitRecord} className="flex flex-col gap-3 text-[13px]">
          <div className="grid grid-cols-2 gap-2.5">
            <label className="flex flex-col gap-1">
              <span className="text-muted">标的代码 *</span>
              <input
                className="field font-mono"
                value={recSymbol}
                onChange={(e) => {
                  setRecSymbol(e.target.value);
                  setBriefData(null);
                }}
                placeholder="BZ=F / NVDA / I0"
                required
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-muted">决策类型 *</span>
              <select
                className="field"
                value={recType}
                onChange={(e) => setRecType(e.target.value as ForwardDecisionType)}
              >
                <option value="WATCH">WATCH · 等待触发</option>
                <option value="NO_TRADE">NO_TRADE · 明确放弃</option>
                <option value="TRADE">TRADE · 执行交易</option>
              </select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-muted">方向</span>
              <select
                className="field"
                value={recDirection}
                onChange={(e) => {
                  setRecDirection(e.target.value as "long" | "short" | "neutral");
                  setBriefData(null);
                }}
              >
                <option value="long">long (做多)</option>
                <option value="short">short (做空)</option>
                <option value="neutral">neutral (中性)</option>
              </select>
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-muted">板块/主题</span>
              <input
                className="field"
                value={recSector}
                onChange={(e) => {
                  setRecSector(e.target.value);
                  setBriefData(null);
                }}
                placeholder="energy_crude / us_power_grid"
              />
            </label>
          </div>

          {!briefData && scorecard?.accountability_3d && scorecard.accountability_3d.overall_status === "fail" ? (
            <div className="rounded border border-danger/35 bg-danger/5 p-2.5 text-[13px] text-danger">
              <div className="font-semibold">
                当前系统存在未消除的三维问责红灯（综合评级 {scorecard.accountability_3d.overall_grade}），建议先点击“预览历史经验”并在下方正面回应：
              </div>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {scorecard.accountability_3d.diagnoses.map((diag, idx) => (
                  <li key={idx}>{diag}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="flex items-center justify-between rounded border border-hairline bg-surface-2/60 px-3 py-2">
            <span className="text-[13px] text-muted">
              落决策前建议先看历史错题与克制率（提交时也会自动内联召回）
            </span>
            <button
              type="button"
              onClick={() => void handleLoadBrief()}
              disabled={briefLoading}
              className="btn-secondary flex items-center gap-1 px-2 py-1 text-[13px]"
            >
              <ScanSearch className="h-3.5 w-3.5" />
              {briefLoading ? "检索中..." : "预览历史经验"}
            </button>
          </div>

          {briefData ? (
            <div className="rounded border border-hairline bg-surface-2/40 p-2.5 text-[13px]">
              <div className="font-semibold text-ink">
                命中 {briefData.episodes.length} 条经验 · 同范围历史决策{" "}
                {briefData.historical_stats.scope_total_decisions} 笔
              </div>
              {briefData.warnings.map((w, idx) => (
                <div key={idx} className="mt-1 flex items-start gap-1 text-warning">
                  <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>{w}</span>
                </div>
              ))}
              {briefData.evolution_challenges && briefData.evolution_challenges.length > 0 ? (
                <div className="mt-2 space-y-1.5 border-t border-hairline pt-2">
                  <div className="font-semibold text-danger">未消除红灯质询（请正面回应，将冻结入快照）：</div>
                  {briefData.evolution_challenges.map((ch) => (
                    <div key={ch.id} className="rounded border border-danger/30 bg-danger/5 p-2 text-danger">
                      <div className="font-semibold">{ch.title}</div>
                      <div className="mt-0.5 text-[13px]">{ch.prompt}</div>
                    </div>
                  ))}
                </div>
              ) : null}
              <ul className="mt-1.5 list-disc space-y-1 pl-4 text-muted">
                {briefData.episodes.slice(0, 3).map((ep) => (
                  <li key={ep.episode_id}>
                    <span className="font-medium text-ink">{ep.title}</span>：{ep.lesson_summary}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <label className="flex flex-col gap-1">
            <span className="text-muted">对历史红灯/进化质询的正面回应（可选，冻结不可篡改）</span>
            <textarea
              className="field min-h-[48px]"
              value={recEvoResponse}
              onChange={(e) => setRecEvoResponse(e.target.value)}
              placeholder="例如：本次已在 1.6R 预设日线结构防守交接，不再用 30m 提前锁保本..."
            />
          </label>

          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            <label className="flex flex-col gap-1">
              <span className="text-muted">锚定价(留空拉实时)</span>
              <input className="field font-mono" value={recAnchor} onChange={(e) => setRecAnchor(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-muted">计划入场/触发价</span>
              <input className="field font-mono" value={recEntry} onChange={(e) => setRecEntry(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-muted">参考止损(定1R)</span>
              <input className="field font-mono" value={recStop} onChange={(e) => setRecStop(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-muted">参考目标价</span>
              <input className="field font-mono" value={recTarget} onChange={(e) => setRecTarget(e.target.value)} />
            </label>
          </div>

          <label className="flex flex-col gap-1">
            <span className="text-muted">原因标签</span>
            <select
              className="field"
              value={recReasonTag}
              onChange={(e) => setRecReasonTag(e.target.value)}
            >
              {REASON_TAGS.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label} ({t.value})
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-muted">决策/放弃理由摘要 *</span>
            <textarea
              className="field min-h-[60px]"
              value={recReason}
              onChange={(e) => setRecReason(e.target.value)}
              placeholder="例如：有条件偏空但当前继续观察，等待30min确认卖点再放行"
              required
            />
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-muted">核心逻辑与证伪点</span>
            <textarea
              className="field min-h-[54px]"
              value={recThesis}
              onChange={(e) => setRecThesis(e.target.value)}
              placeholder="1Q-1Y 核心供需/预期差逻辑与证伪线"
            />
          </label>

          <label className="flex items-center gap-2 text-[13px] text-muted">
            <input
              type="checkbox"
              checked={recFetchLive}
              onChange={(e) => setRecFetchLive(e.target.checked)}
            />
            自动抓取当下实时行情与日线/30m 缠论快照冻结
          </label>

          <div className="mt-1 flex justify-end gap-2">
            <button type="button" onClick={() => setRecordOpen(false)} className="btn-secondary px-3 py-1.5">
              取消
            </button>
            <button type="submit" disabled={submittingRecord} className="btn-primary px-3 py-1.5">
              {submittingRecord ? "冻结中..." : "冻结并保存"}
            </button>
          </div>
        </form>
      </ModalDialog>

      {/* 2D Review Modal */}
      <ModalDialog
        open={reviewTarget !== null}
        title={reviewTarget ? `二维归因复盘 · ${reviewTarget.symbol} (${reviewTarget.decision_type})` : "复盘"}
        onClose={() => setReviewTarget(null)}
      >
        {reviewTarget ? (
          <form onSubmit={handleSubmitReview} className="flex flex-col gap-3 text-[13px]">
            <div className="rounded border border-hairline bg-surface-2/60 p-2.5 text-[13px]">
              <div className="font-mono text-muted">
                {reviewTarget.decision_id} · {shortTime(reviewTarget.decided_at_utc)}
              </div>
              <div className="mt-1 text-ink">{reviewTarget.reason_summary || "—"}</div>
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              <label className="flex flex-col gap-1">
                <span className="text-muted">1. 逻辑对错 (Thesis)</span>
                <select
                  className="field"
                  value={revThesis}
                  onChange={(e) => setRevThesis(e.target.value as ThesisVerdict)}
                >
                  <option value="right">right · 逻辑正确</option>
                  <option value="wrong">wrong · 逻辑证伪</option>
                  <option value="partial">partial · 部分正确</option>
                  <option value="unclear">unclear · 尚不明确</option>
                </select>
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-muted">2. 节奏/执行对错 (Timing)</span>
                <select
                  className="field"
                  value={revTiming}
                  onChange={(e) => setRevTiming(e.target.value as TimingExecutionVerdict)}
                >
                  <option value="right">right · 节奏执行到位</option>
                  <option value="disciplined_pass">disciplined_pass · 正确克制未踩坑</option>
                  <option value="over_conservative">over_conservative · 过度保守错失</option>
                  <option value="too_early">too_early · 过早入场</option>
                  <option value="too_late">too_late · 追高/追空偏晚</option>
                  <option value="shaken_out">shaken_out · 被30m噪点洗出</option>
                </select>
              </label>
            </div>

            <label className="flex flex-col gap-1">
              <span className="text-muted">
                实际实现 R 倍数（TRADE 复盘选填，用于核算主升捕获率 realized_r / mfe_r）
              </span>
              <input
                className="field font-mono"
                value={revRealizedR}
                onChange={(e) => setRevRealizedR(e.target.value)}
                placeholder="例如：1.2 或 -1.0（留空则沿用核验估算值）"
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-muted">复盘沉淀教训（将写入情景记忆库）</span>
              <textarea
                className="field min-h-[72px]"
                value={revNote}
                onChange={(e) => setRevNote(e.target.value)}
                placeholder="总结本次判断对错的核心原因，供后续决策前强制召回..."
                required
              />
            </label>

            <label className="flex items-center gap-2 text-[13px] text-muted">
              <input
                type="checkbox"
                checked={revDistill}
                onChange={(e) => setRevDistill(e.target.checked)}
              />
              自动沉淀为 `episodic_memory` 情景记忆（下次同类决策前强制召回）
            </label>

            <div className="mt-1 flex justify-end gap-2">
              <button type="button" onClick={() => setReviewTarget(null)} className="btn-secondary px-3 py-1.5">
                取消
              </button>
              <button type="submit" disabled={submittingReview} className="btn-primary px-3 py-1.5">
                {submittingReview ? "提交中..." : "完成复盘并沉淀"}
              </button>
            </div>
          </form>
        ) : null}
      </ModalDialog>
    </section>
  );
}
