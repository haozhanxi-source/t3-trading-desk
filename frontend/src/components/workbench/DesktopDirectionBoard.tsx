import { useRef, type KeyboardEvent, type ReactNode } from "react";
import {
  BookOpen,
  BookmarkCheck,
  BookmarkPlus,
  ChevronRight,
  Filter,
  History,
  Layers,
  Loader2,
  Sparkles,
  TableProperties,
} from "lucide-react";
import type {
  CompassAvoidSectorItem,
  CompassDirectionCard,
  CompassDomainCoverage,
  RegimeSignalLight,
} from "../../api/types";
import type { CompassRowAlignment } from "../../lib/scanAlignment";
import { StatusBadge, type Tone } from "../ui/StatusBadge";
import type { Layer1BriefDigest } from "./Layer1CompassPanel";

export interface BoardScanRow {
  symbol: string;
  name: string | null;
  status: CompassRowAlignment;
  signalLabel: string | null;
  signalTone: Tone;
}

/**
 * Daily-screening evidence that belongs to exactly one direction card of the current L1 run.
 * `current` is only ever filled by a scan whose compass_context matches BOTH the card id and the
 * current L1 run id; `prior` is a same-id scan from an older L1 run and is never counted as verified.
 */
export interface DirectionScanView {
  current: {
    taskId: string;
    state: "running" | "loading" | "ready" | "error";
    createdAt: string | null;
    barDate: string;
    total: number;
    aligned: number;
    rows: BoardScanRow[];
    /** Symbols finished / planned, only meaningful while running. */
    progress: { done: number; total: number | null } | null;
  } | null;
  prior: { taskId: string; runId: string; createdAt: string | null } | null;
}

export interface L2TableProvenance {
  /** What the L2 table below is currently showing, phrased for humans. */
  label: string;
  kind: "current_round" | "prior_round" | "manual" | "none";
  running: boolean;
}

interface DesktopDirectionBoardProps {
  l1: Layer1BriefDigest | null;
  scans: Record<string, DirectionScanView>;
  selectedId: string | null;
  /** Why the selected direction is open: picked by the user, or a default (matched scan / display order). */
  selectionReason: "user" | "matched_scan" | "display_order";
  activeL2CardId: string | null;
  loggedCardIds: string[];
  loggingCardId: string | null;
  l2Table: L2TableProvenance;
  meta?: ReactNode;
  onSelect: (card: CompassDirectionCard) => void;
  onOpenDetail: (card: CompassDirectionCard) => void;
  onOpenAvoid: (item: CompassAvoidSectorItem, index: number) => void;
  onOpenMacroPillars: () => void;
  onScreen: (card: CompassDirectionCard) => void;
  onLog: (card: CompassDirectionCard) => void;
  onOpenCurrentInTable: (card: CompassDirectionCard) => void;
  onOpenPriorInTable: (taskId: string) => void;
  onJumpWarRoom: (symbol: string) => void;
  onLaunchL1: () => void;
  onManualPick: () => void;
  onScrollToEvidence: () => void;
  onScrollToL2: () => void;
}

const LIGHT_DOT: Record<string, string> = { red: "bg-critical", amber: "bg-warning", green: "bg-good" };
const LIGHT_TEXT: Record<string, string> = { red: "text-critical", amber: "text-warning", green: "text-good" };

const ROW_STATUS: Record<CompassRowAlignment, { label: string; tone: Tone }> = {
  aligned: { label: "同向通过", tone: "good" },
  watch: { label: "待成熟观察", tone: "neutral" },
  counter: { label: "反向冲突", tone: "serious" },
  pool_unverified: { label: "池内未定归属", tone: "info" },
  degraded: { label: "数据不足", tone: "warning" },
};

const DOMAIN_SLOTS: Array<{ key: keyof CompassDomainCoverage; label: string }> = [
  { key: "us_equities", label: "美股与产业" },
  { key: "commodities", label: "大宗商品" },
  { key: "fx_crypto", label: "外汇与加密" },
  { key: "a_shares", label: "A 股与股指" },
];

function domainStatusMeta(status: string | undefined): { label: string; cls: string } {
  if (status === "selected") return { label: "放行", cls: "text-bull" };
  if (status === "watchlist" || status === "observed") return { label: "观察", cls: "text-warning" };
  return { label: "留白", cls: "text-muted" };
}

function isAvoidShortable(item: CompassAvoidSectorItem): boolean {
  return Boolean(item.short_proxy_possible || item.derived_strategy === "short_headwind");
}

function macroSentence(lights: RegimeSignalLight[]): string {
  if (lights.length === 0) return "宏观底座未就绪";
  const hot = [...lights.filter((l) => l.level === "red"), ...lights.filter((l) => l.level === "amber")];
  if (hot.length === 0) return "四柱平稳，无显著宏观逆风";
  return hot
    .slice(0, 2)
    .map((l) => `${l.label}：${l.tag}`)
    .join("，");
}

function shortStamp(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso);
  return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : iso.slice(0, 16);
}

function directionLabel(direction: CompassDirectionCard["direction"]): { label: string; cls: string } {
  if (direction === "short") return { label: "做空", cls: "bg-bear/14 text-bear" };
  if (direction === "pair") return { label: "配对", cls: "bg-warning/14 text-warning" };
  return { label: "做多", cls: "bg-bull/14 text-bull" };
}

/** One-word screening status used both in the list and as the detail heading. */
function scanStatus(view: DirectionScanView | undefined): { text: string; cls: string } {
  const cur = view?.current;
  if (cur) {
    if (cur.state === "running") {
      const p = cur.progress;
      return { text: p?.total ? `过筛中 · ${p.done}/${p.total}` : "过筛中", cls: "text-accent" };
    }
    if (cur.state === "loading") return { text: "本轮已过筛 · 读取中", cls: "text-muted" };
    if (cur.state === "error") return { text: "本轮已过筛 · 明细缺失", cls: "text-warning" };
    return cur.aligned > 0
      ? { text: `本轮 ${cur.aligned}/${cur.total} 通过`, cls: "text-good" }
      : { text: `本轮 0/${cur.total} 通过`, cls: "text-ink-2" };
  }
  if (view?.prior) return { text: "本轮未过筛 · 有旧轮次", cls: "text-muted" };
  return { text: "本轮未过筛", cls: "text-muted" };
}

export function DesktopDirectionBoard({
  l1,
  scans,
  selectedId,
  selectionReason,
  activeL2CardId,
  loggedCardIds,
  loggingCardId,
  l2Table,
  meta,
  onSelect,
  onOpenDetail,
  onOpenAvoid,
  onOpenMacroPillars,
  onScreen,
  onLog,
  onOpenCurrentInTable,
  onOpenPriorInTable,
  onJumpWarRoom,
  onLaunchL1,
  onManualPick,
  onScrollToEvidence,
  onScrollToL2,
}: DesktopDirectionBoardProps) {
  const lights = l1?.signalLights ?? [];
  const directions = l1?.directions ?? [];
  const avoidSectors = l1?.avoidSectors ?? [];
  const domainCoverage = l1?.domainCoverage;
  const hasDomainCoverage = Boolean(
    domainCoverage && DOMAIN_SLOTS.some((slot) => Boolean(domainCoverage[slot.key])),
  );
  const selected = directions.find((d) => d.id === selectedId) ?? null;
  const listRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  const onListKeyDown = (e: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    let next = -1;
    if (e.key === "ArrowDown") next = (idx + 1) % directions.length;
    else if (e.key === "ArrowUp") next = (idx - 1 + directions.length) % directions.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = directions.length - 1;
    if (next < 0) return;
    e.preventDefault();
    const card = directions[next];
    onSelect(card);
    listRefs.current[card.id]?.focus();
  };

  return (
    <section aria-label="机会扫描：宏观、方向与过筛" className="board">
      {/* Macro one-liner + evidence entry */}
      <div className="board-macro">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <p className="m-0 flex min-w-0 items-baseline gap-2">
            <span className="shrink-0 text-[12px] font-semibold text-ink-2">宏观</span>
            <span className="min-w-0 truncate text-[15px] font-semibold text-ink">
              {l1 ? macroSentence(lights) : "加载宏观底座…"}
            </span>
            {l1?.macroLoading ? <span className="shrink-0 text-[11px] text-muted">刷新中…</span> : null}
          </p>
          {l1?.regimeSummary ? (
            <p className="m-0 line-clamp-1 text-[12px] text-ink-2" title={l1.regimeSummary}>
              {l1.regimeSummary}
            </p>
          ) : null}
        </div>
        {lights.length > 0 ? (
          <ul className="m-0 flex shrink-0 list-none items-center gap-3 p-0" aria-label="宏观四柱">
            {lights.map((l) => (
              <li key={l.id} className="flex items-center gap-1.5 text-[12px]" title={`${l.label}：${l.tag} · ${l.metric}`}>
                <span className={`h-1.5 w-1.5 rounded-full ${LIGHT_DOT[l.level] ?? "bg-muted"}`} aria-hidden="true" />
                <span className="text-ink-2">{l.label}</span>
                <span className={`font-medium ${LIGHT_TEXT[l.level] ?? "text-muted"}`}>{l.tag}</span>
              </li>
            ))}
          </ul>
        ) : null}
        <button type="button" className="brief-link shrink-0" onClick={onScrollToEvidence}>
          <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
          宏观硬数据与证据
        </button>
      </div>

      <div className="board-split">
        {/* Direction list */}
        <div className="board-list">
          <div className="flex items-baseline justify-between gap-2 px-3 pb-1.5 pt-3">
            <h2 className="m-0 text-[12px] font-semibold text-ink-2">
              本轮方向
              {directions.length > 0 ? <span className="ml-1 font-mono font-normal text-muted">{directions.length}</span> : null}
            </h2>
            <span className="truncate text-[11px] text-muted" title={l1?.runId ? `L1 推演 ${l1.runId}` : undefined}>
              {l1?.runActive ? "推演进行中…" : l1?.runCreatedAt ? `L1 推演 ${shortStamp(l1.runCreatedAt)}` : ""}
            </span>
          </div>
          {directions.length > 0 ? (
            <ul className="m-0 flex list-none flex-col gap-px p-0 pb-2" aria-label="本轮 L1 方向（方向键切换）">
              {directions.map((d, idx) => {
                const tag = directionLabel(d.direction);
                const st = scanStatus(scans[d.id]);
                const isSel = d.id === selectedId;
                return (
                  <li key={d.id}>
                    <button
                      ref={(el) => {
                        listRefs.current[d.id] = el;
                      }}
                      type="button"
                      className="board-list-row"
                      aria-current={isSel ? "true" : undefined}
                      tabIndex={isSel || (!selected && idx === 0) ? 0 : -1}
                      onClick={() => onSelect(d)}
                      onKeyDown={(e) => onListKeyDown(e, idx)}
                    >
                      <span className="flex min-w-0 items-center gap-2">
                        <span className={`shrink-0 rounded px-1.5 py-px text-[11px] font-semibold ${tag.cls}`}>{tag.label}</span>
                        <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink" title={d.title}>
                          {d.title}
                        </span>
                      </span>
                      <span className="flex items-center gap-2 pl-0.5 text-[11px]">
                        <span className={`font-mono tabular-nums ${st.cls}`}>{st.text}</span>
                        {activeL2CardId === d.id ? <span className="text-accent">· L2 轨道</span> : null}
                        {loggedCardIds.includes(d.id) ? <span className="text-bull">· 已入影子</span> : null}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="m-0 px-3 pb-3 text-[12px] text-muted">
              {l1?.runActive
                ? "推演进行中，方向生成后出现在这里。"
                : l1?.abstained
                  ? `本轮战略留白：${l1.abstainReason || "没有清晰的不对称赔率。"}`
                  : "还没有第一层方向。"}
            </p>
          )}
          {hasDomainCoverage && domainCoverage ? (
            <div className="border-t border-hairline-soft px-3 py-2.5">
              <div className="mb-1.5 flex items-baseline justify-between gap-2">
                <span className="text-[11px] font-semibold text-ink-2">4 领域覆盖</span>
                <button
                  type="button"
                  className="text-[11px] text-muted transition hover:text-ink"
                  onClick={onOpenMacroPillars}
                >
                  四柱与红队
                </button>
              </div>
              <div className="grid grid-cols-2 gap-1.5">
                {DOMAIN_SLOTS.map((slot) => {
                  const item = domainCoverage[slot.key];
                  const metaInfo = domainStatusMeta(item?.status);
                  return (
                    <button
                      key={slot.key}
                      type="button"
                      onClick={onOpenMacroPillars}
                      title={item?.summary || `${slot.label}：${metaInfo.label}`}
                      className="flex items-center justify-between gap-1.5 rounded-md border border-hairline-soft bg-surface/80 px-2 py-1 text-left text-[11px] transition hover:border-hairline hover:bg-surface"
                    >
                      <span className="truncate text-ink-2">{slot.label}</span>
                      <span className={`shrink-0 font-medium ${metaInfo.cls}`}>{metaInfo.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : null}

          {avoidSectors.length > 0 ? (
            <div className="border-t border-hairline-soft px-3 py-2.5">
              <div className="mb-1.5 flex items-baseline justify-between gap-2">
                <span className="text-[11px] font-semibold text-ink-2">
                  逆风规避
                  <span className="ml-1 font-mono font-normal text-muted">{avoidSectors.length}</span>
                </span>
                <span className="text-[11px] text-muted">点看详情</span>
              </div>
              <div className="flex flex-wrap gap-1">
                {avoidSectors.slice(0, 5).map((item, idx) => {
                  const shortable = isAvoidShortable(item);
                  return (
                    <button
                      key={`${item.sector}-${idx}`}
                      type="button"
                      onClick={() => onOpenAvoid(item, idx)}
                      title={item.reason}
                      className="inline-flex max-w-full items-center gap-1 rounded border border-hairline-soft bg-surface/80 px-1.5 py-0.5 text-[11px] text-ink-2 transition hover:border-hairline hover:bg-surface hover:text-ink"
                    >
                      <span className="truncate">{item.sector}</span>
                      {shortable ? (
                        <span className="shrink-0 font-medium text-bear">可空</span>
                      ) : null}
                    </button>
                  );
                })}
              </div>
            </div>
          ) : null}

          <div className="mt-auto flex flex-wrap gap-x-4 gap-y-1 border-t border-hairline-soft px-3 py-2">
            <button type="button" className="brief-link" onClick={onLaunchL1} disabled={l1?.runActive}>
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
              AI 盲推演新方向
            </button>
            <button type="button" className="brief-link" onClick={onManualPick}>
              <Layers className="h-3.5 w-3.5" aria-hidden="true" />
              手动自由选池
            </button>
          </div>
        </div>

        {/* Selected direction detail */}
        <div className="board-detail" aria-live="polite">
          {selected ? (
            <DirectionDetail
              card={selected}
              view={scans[selected.id]}
              selectionReason={selectionReason}
              isActiveL2={activeL2CardId === selected.id}
              logged={loggedCardIds.includes(selected.id)}
              logging={loggingCardId === selected.id}
              runId={l1?.runId || ""}
              onOpenDetail={onOpenDetail}
              onScreen={onScreen}
              onLog={onLog}
              onOpenCurrentInTable={onOpenCurrentInTable}
              onOpenPriorInTable={onOpenPriorInTable}
              onJumpWarRoom={onJumpWarRoom}
            />
          ) : (
            <div className="flex h-full flex-col justify-center gap-2 p-5 text-[12px] text-muted">
              <p className="m-0 text-[14px] font-semibold text-ink">没有可查看的方向</p>
              <p className="m-0">先跑一次第一层推演，或用手动选池直接做日线过筛。</p>
            </div>
          )}
        </div>
      </div>

      {/* What the L2 table below is actually showing — never implies the open direction was screened */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-1">
        <button type="button" className="brief-link" onClick={onScrollToL2}>
          <TableProperties className="h-3.5 w-3.5" aria-hidden="true" />
          <span className="text-muted">下方过筛台：</span>
          <span className="max-w-[46ch] truncate">{l2Table.label}</span>
          {l2Table.running ? <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" /> : null}
          {l2Table.kind === "manual" ? <span className="text-muted">（手动池，非 L1 方向）</span> : null}
          {l2Table.kind === "prior_round" ? <span className="text-warning">（旧 L1 轮次）</span> : null}
        </button>
        {meta}
      </div>
    </section>
  );
}

function DirectionDetail({
  card,
  view,
  selectionReason,
  isActiveL2,
  logged,
  logging,
  runId,
  onOpenDetail,
  onScreen,
  onLog,
  onOpenCurrentInTable,
  onOpenPriorInTable,
  onJumpWarRoom,
}: {
  card: CompassDirectionCard;
  view: DirectionScanView | undefined;
  selectionReason: DesktopDirectionBoardProps["selectionReason"];
  isActiveL2: boolean;
  logged: boolean;
  logging: boolean;
  runId: string;
  onOpenDetail: (card: CompassDirectionCard) => void;
  onScreen: (card: CompassDirectionCard) => void;
  onLog: (card: CompassDirectionCard) => void;
  onOpenCurrentInTable: (card: CompassDirectionCard) => void;
  onOpenPriorInTable: (taskId: string) => void;
  onJumpWarRoom: (symbol: string) => void;
}) {
  const tag = directionLabel(card.direction);
  const gap = card.card_headline_gap || card.unpriced_gap || card.thesis || "";
  const redline = card.invalidation_short || card.invalidation || "";
  const flag = (card.constitutional_flags ?? [])[0]?.message || "";
  const cur = view?.current ?? null;
  const prior = view?.prior ?? null;
  const st = scanStatus(view);
  const canLog = Boolean(runId) && !card.id.startsWith("headwind_short_");
  const rows = cur ? [...cur.rows].sort((a, b) => (a.status === "aligned" ? 0 : 1) - (b.status === "aligned" ? 0 : 1)) : [];

  return (
    <div className="flex h-full min-w-0 flex-col">
      <div className="flex flex-col gap-2 border-b border-hairline-soft p-4 pb-3">
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className={`rounded px-1.5 py-px font-semibold ${tag.cls}`}>{tag.label}</span>
          <span className="rounded bg-subtle px-1.5 py-px text-ink-2">
            {card.conviction === "high" ? "高确信" : card.conviction === "medium" ? "中确信" : "观察"}
          </span>
          <span className="font-mono text-muted">{card.horizon || "1Q~1Y"}</span>
          <span className="ml-auto text-muted" title="只是当前在看的方向，不代表系统推荐或已验证">
            {selectionReason === "user"
              ? "当前查看"
              : selectionReason === "matched_scan"
                ? "当前查看 · 对应下方过筛台"
                : "当前查看 · 按列表顺序默认打开"}
          </span>
        </div>
        <h3 className="m-0 text-[17px] font-semibold leading-snug text-ink">{card.title}</h3>
        <p className="m-0 text-[12px] text-muted">
          {card.primary_driver?.dimension}
          {card.secondary_driver?.dimension ? ` × ${card.secondary_driver.dimension}` : ""}
          {card.value_chain_focus ? ` · ${card.value_chain_focus}` : ""}
        </p>
        {gap ? (
          <p className="m-0 line-clamp-2 text-[13px] leading-relaxed text-ink" title={gap}>
            <span className="mr-1.5 font-semibold text-bull">预期差</span>
            {gap}
          </p>
        ) : null}
        {redline ? (
          <p className="m-0 line-clamp-2 text-[13px] leading-relaxed text-ink-2" title={redline}>
            <span className="mr-1.5 font-semibold text-bear">证伪</span>
            {redline}
          </p>
        ) : null}
        {flag ? (
          <p className="m-0 line-clamp-1 text-[12px] text-warning" title={flag}>
            {flag}
          </p>
        ) : null}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button type="button" className="btn btn-sm" onClick={() => onOpenDetail(card)}>
            <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
            详情与证伪红线
          </button>
          {canLog ? (
            <button type="button" className="btn btn-sm btn-ghost" disabled={logging} onClick={() => onLog(card)}>
              {logged ? (
                <BookmarkCheck className="h-3.5 w-3.5 text-bull" aria-hidden="true" />
              ) : (
                <BookmarkPlus className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              {logged ? "已记入影子账本" : "记影子"}
            </button>
          ) : null}
        </div>
      </div>

      {/* Screening result strictly for this card in this L1 run */}
      <div className="flex min-h-0 flex-1 flex-col gap-2 p-4 pt-3">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h4 className="m-0 text-[12px] font-semibold text-ink-2">日线过筛</h4>
          <span className={`text-[13px] font-semibold ${st.cls}`}>{st.text}</span>
          {cur ? (
            <span className="text-[11px] text-muted">
              {cur.createdAt ? `跑于 ${shortStamp(cur.createdAt)}` : ""}
              {cur.barDate ? ` · K 线截至 ${cur.barDate}` : ""}
            </span>
          ) : null}
          {isActiveL2 ? <span className="text-[11px] text-accent">● 当前 L2 轨道</span> : null}
        </div>

        {!cur ? (
          <div className="flex flex-col gap-2 text-[12px] leading-relaxed text-ink-2">
            <p className="m-0">本轮还没有针对这个方向跑日线缠论过筛，不代表已验证。先锁定板块真龙头再过筛。</p>
            {prior ? (
              <p className="m-0 text-muted">
                同名方向在旧 L1 轮次（{prior.runId.slice(0, 8) || "未知"}，{shortStamp(prior.createdAt)}）过筛过，结论不沿用到本轮。
              </p>
            ) : null}
          </div>
        ) : cur.state === "running" ? (
          <p className="m-0 inline-flex items-center gap-1.5 text-[12px] text-ink-2">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" aria-hidden="true" />
            过筛进行中{cur.progress?.total ? `（${cur.progress.done}/${cur.progress.total}）` : ""}，完成前不判定通过与否。
          </p>
        ) : cur.state === "error" ? (
          <p className="m-0 text-[12px] text-warning">这次过筛的逐只明细读取失败，只能确认跑过；到过筛台查看完整表。</p>
        ) : cur.state === "loading" ? (
          <p className="m-0 text-[12px] text-muted">读取逐只明细…</p>
        ) : cur.aligned === 0 ? (
          <p className="m-0 text-[12px] text-ink-2">
            {cur.total} 只龙头没有与本方向同向确认的日线结构，留在待观察，不逆势建仓。
          </p>
        ) : (
          <p className="m-0 text-[12px] text-ink-2">点任一标的进入它的 30min 战情室；排序只按同向在前，不代表推荐优先级。</p>
        )}

        {rows.length > 0 ? (
          <ul className="m-0 flex list-none flex-col p-0" aria-label={`${card.title} 过筛标的`}>
            {rows.map((r) => {
              const s = ROW_STATUS[r.status];
              return (
                <li key={r.symbol}>
                  <button
                    type="button"
                    className="brief-row"
                    onClick={() => onJumpWarRoom(r.symbol)}
                    title={`打开 ${r.symbol} 30min 战情室`}
                  >
                    <span className="w-[72px] shrink-0 truncate font-mono text-[12px] font-semibold">{r.symbol}</span>
                    <span className="min-w-0 flex-1 truncate text-ink-2">{r.name || ""}</span>
                    {r.signalLabel ? <span className="hidden truncate text-[11px] text-muted xl:inline">{r.signalLabel}</span> : null}
                    <StatusBadge tone={s.tone} label={s.label} />
                    <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
                  </button>
                </li>
              );
            })}
          </ul>
        ) : null}

        <div className="mt-auto flex flex-wrap items-center gap-2 pt-2">
          <button
            type="button"
            className={`btn btn-sm ${cur ? "" : "btn-primary"}`}
            onClick={() => onScreen(card)}
          >
            <Filter className="h-3.5 w-3.5" aria-hidden="true" />
            {cur ? "重新选龙头过筛" : "选龙头过筛"}
          </button>
          {cur ? (
            <button type="button" className="brief-link" onClick={() => onOpenCurrentInTable(card)}>
              <TableProperties className="h-3.5 w-3.5" aria-hidden="true" />
              在过筛台看完整表
            </button>
          ) : null}
          {!cur && prior ? (
            <button type="button" className="brief-link" onClick={() => onOpenPriorInTable(prior.taskId)}>
              <History className="h-3.5 w-3.5" aria-hidden="true" />
              查看旧轮次结果（不代表本轮）
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
