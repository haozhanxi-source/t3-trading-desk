import type { ReactNode } from "react";
import { ChevronRight, Crosshair, Filter, Layers, Loader2, Sparkles } from "lucide-react";
import type { CompassDirectionCard, RegimeSignalLight } from "../../api/types";
import { StatusBadge, type Tone } from "../ui/StatusBadge";
import type { L2CardScanSummary, Layer1BriefDigest } from "./Layer1CompassPanel";

export interface BriefPassedRow {
  symbol: string;
  name: string | null;
  direction: "long" | "short" | null;
  signalLabel: string | null;
  signalTone: Tone;
}

export interface BriefScanDigest {
  /** Human label of what the active daily scan covered (L1 track title or pool scope). */
  scopeLabel: string;
  /** Whether the scan is bound to a Layer 1 direction (rows judged as 同向通过) or a free pool scan (日线多空候选). */
  boundToL1: boolean;
  running: boolean;
  barDate: string;
  total: number;
  passed: BriefPassedRow[];
}

interface DecisionBriefProps {
  l1: Layer1BriefDigest | null;
  l2Summaries: Record<string, L2CardScanSummary>;
  activeL2CardId: string | null;
  scan: BriefScanDigest | null;
  /** Whether the active scan belongs to this L1 round, an older round, or a manual pool. */
  scanProvenance?: "current_round" | "prior_round" | "manual" | "none";
  meta?: ReactNode;
  onOpenDirection: (card: CompassDirectionCard) => void;
  onScreenDirection: (card: CompassDirectionCard) => void;
  onShowPassed: () => void;
  onJumpWarRoom: (symbol: string) => void;
  onLaunchL1: () => void;
  onManualPick: () => void;
  onScrollToLayer1: () => void;
}

const LIGHT_TEXT: Record<string, string> = {
  red: "text-critical",
  amber: "text-warning",
  green: "text-good",
};
const LIGHT_DOT: Record<string, string> = {
  red: "bg-critical",
  amber: "bg-warning",
  green: "bg-good",
};

function lightHeadline(lights: RegimeSignalLight[]): string {
  /* Red pillars outrank amber ones so the headline always names the most severe headwinds first. */
  const hot = [...lights.filter((l) => l.level === "red"), ...lights.filter((l) => l.level === "amber")];
  if (lights.length === 0) return "宏观底座未就绪";
  if (hot.length === 0) return "四柱平稳 · 无显著宏观逆风";
  return hot
    .slice(0, 2)
    .map((l) => l.tag)
    .join(" · ");
}

function DirectionTag({ direction }: { direction: CompassDirectionCard["direction"] }) {
  const cfg =
    direction === "short"
      ? { label: "做空", cls: "bg-bear/14 text-bear" }
      : direction === "pair"
        ? { label: "配对", cls: "bg-warning/14 text-warning" }
        : { label: "做多", cls: "bg-bull/14 text-bull" };
  return (
    <span className={`shrink-0 rounded px-1.5 py-px text-[13px] font-semibold ${cfg.cls}`}>{cfg.label}</span>
  );
}

function BriefHead({ index, label, aside }: { index: string; label: string; aside?: ReactNode }) {
  return (
    <div className="brief-col-head">
      <span className="step-index" aria-hidden="true">
        {index}
      </span>
      <h2 className="m-0 text-[13px] font-semibold text-ink-2">{label}</h2>
      {aside ? <span className="ml-auto min-w-0 truncate text-[13px] font-normal text-muted">{aside}</span> : null}
    </div>
  );
}

export function DecisionBrief({
  l1,
  l2Summaries,
  activeL2CardId,
  scan,
  scanProvenance = "none",
  meta,
  onOpenDirection,
  onScreenDirection,
  onShowPassed,
  onJumpWarRoom,
  onLaunchL1,
  onManualPick,
  onScrollToLayer1,
}: DecisionBriefProps) {
  const lights = l1?.signalLights ?? [];
  const directions = l1?.directions ?? [];
  const dirCounts = directions.reduce(
    (acc, d) => {
      acc[d.direction] = (acc[d.direction] ?? 0) + 1;
      return acc;
    },
    {} as Record<string, number>,
  );
  const dirSplit = [
    dirCounts.long ? `多 ${dirCounts.long}` : "",
    dirCounts.short ? `空 ${dirCounts.short}` : "",
    dirCounts.pair ? `配对 ${dirCounts.pair}` : "",
  ]
    .filter(Boolean)
    .join(" / ");

  const unscreened = directions.find((d) => !l2Summaries[d.id] && d.id !== activeL2CardId) ?? null;
  const passed = scan?.passed ?? [];
  const passedNoun = scan?.boundToL1 ? "同向通过" : "日线多空候选";
  const provenanceNote =
    scanProvenance === "manual" ? "手动池 · 非 L1 方向" : scanProvenance === "prior_round" ? "旧 L1 轮次" : "";

  /* Next-step resolution follows the top-down order: L1 synthesis → L2 leader screening → 30min war room. */
  let next: {
    title: string;
    hint: string;
    action?: { label: string; Icon: typeof Crosshair; run: () => void };
    secondary?: { label: string; run: () => void };
  };
  if (l1?.runActive) {
    next = {
      title: "L1 推演运行中",
      hint: "等待新的宏观方向卡片生成，进度见下方第一层面板。",
      secondary: { label: "查看推演进度", run: onScrollToLayer1 },
    };
  } else if (scan && !scan.running && passed.length > 0) {
    /* Never auto-promote passed[0]: the user picks which symbol to take into the 30min war room. */
    next = {
      title: provenanceNote ? `${provenanceNote}：${passed.length} 只${passedNoun}` : `挑一只进入 30min 战情室`,
      hint: provenanceNote
        ? "这批结果不属于本轮 L1 方向的验证；可点上方任一标的看 30min，或为本轮方向重新过筛。"
        : "点上方任一标的进入它的 30min 战情室，找精确入场与战术止损。",
      action: { label: `查看全部 ${passed.length} 只${passedNoun}`, Icon: Crosshair, run: onShowPassed },
      secondary: unscreened ? { label: `为「${unscreened.title}」选龙头过筛`, run: () => onScreenDirection(unscreened) } : undefined,
    };
  } else if (unscreened) {
    next = {
      title: `为「${unscreened.title}」选龙头过筛`,
      hint: "该方向尚未做日线缠论验证，先锁定板块真龙头再过筛。",
      action: { label: "选龙头过筛", Icon: Filter, run: () => onScreenDirection(unscreened) },
      secondary: { label: "改用手动自由选池", run: onManualPick },
    };
  } else if (directions.length > 0) {
    next = {
      title: "已过筛方向暂无同向标的",
      hint: "日线结构尚未成熟，放入待观察；或重新推演寻找新方向。",
      action: { label: "AI 盲推演新方向", Icon: Sparkles, run: onLaunchL1 },
      secondary: { label: "手动自由选池", run: onManualPick },
    };
  } else {
    next = {
      title: l1?.abstained ? "本轮战略留白" : "先跑一次第一层推演",
      hint: l1?.abstained
        ? "没有清晰的不对称赔率，保持耐心；可换焦点重新推演。"
        : "先从宏观与 7 维驱动锁定方向，再进入日线过筛。",
      action: { label: "AI 盲推演新方向", Icon: Sparkles, run: onLaunchL1 },
      secondary: { label: "手动自由选池", run: onManualPick },
    };
  }

  return (
    <section aria-label="机会扫描决策简报" className="flex flex-col gap-2">
      <div className="decision-brief">
        {/* 1. Macro regime */}
        <div className="brief-col" data-variant="macro">
          <BriefHead index="1" label="宏观环境" aside={l1?.macroLoading ? "刷新中…" : undefined} />
          <p className="brief-headline">{l1 ? lightHeadline(lights) : "加载宏观底座…"}</p>
          {lights.length > 0 ? (
            <ul className="brief-lights m-0 list-none p-0">
              {lights.map((l) => (
                <li key={l.id} className="flex min-w-0 items-center gap-2 text-[13px]" title={`${l.label}：${l.tag} · ${l.metric}`}>
                  <span
                    className={`h-1.5 w-1.5 shrink-0 rounded-full ${LIGHT_DOT[l.level] ?? "bg-muted"}`}
                    aria-hidden="true"
                  />
                  <span className="min-w-0 flex-1 truncate text-ink-2">{l.label}</span>
                  <span className={`brief-light-tag shrink-0 font-medium ${LIGHT_TEXT[l.level] ?? "text-muted"}`}>{l.tag}</span>
                </li>
              ))}
            </ul>
          ) : null}
          {l1?.regimeSummary ? (
            <button
              type="button"
              className="brief-regime-summary mt-auto cursor-pointer border-0 bg-transparent p-0 text-left text-[13px] leading-relaxed text-muted hover:text-ink-2"
              onClick={onScrollToLayer1}
              title={l1.regimeSummary}
            >
              <span className="line-clamp-2">{l1.regimeSummary}</span>
            </button>
          ) : null}
        </div>

        {/* 2. Directions worth watching */}
        <div className="brief-col">
          <BriefHead index="2" label="值得看的方向" aside={dirSplit || undefined} />
          <p className="brief-headline">
            {l1?.runActive
              ? "推演进行中…"
              : directions.length > 0
                ? `${directions.length} 个共振方向`
                : l1?.abstained
                  ? "本轮战略留白"
                  : "暂无方向卡片"}
          </p>
          {directions.length > 0 ? (
            <ul className="m-0 flex list-none flex-col p-0">
              {directions.slice(0, 4).map((d) => {
                const s = l2Summaries[d.id];
                return (
                  <li key={d.id}>
                    <button
                      type="button"
                      className="brief-row"
                      onClick={() => onOpenDirection(d)}
                      title={`${d.title} · 点击查看预期差与证伪红线`}
                    >
                      <DirectionTag direction={d.direction} />
                      <span className="min-w-0 flex-1 truncate">{d.title}</span>
                      <span
                        className={`shrink-0 font-mono text-[13px] tabular-nums ${
                          s ? (s.aligned > 0 ? "text-good" : "text-muted") : "text-muted"
                        }`}
                      >
                        {s ? `过筛 ${s.aligned}/${s.total}` : "未过筛"}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="m-0 text-[13px] text-muted">{l1?.abstainReason || "运行第一层推演以生成 1Q~1Y 方向。"}</p>
          )}
        </div>

        {/* 3. Daily Chanlun passed */}
        <div className="brief-col">
          <BriefHead
            index="3"
            label="日线已通过"
            aside={
              scan
                ? `${provenanceNote ? `${provenanceNote} · ` : ""}${scan.scopeLabel}${scan.barDate ? ` · ${scan.barDate}` : ""}`
                : undefined
            }
          />
          <p className="brief-headline">
            {!scan
              ? "尚未运行日线过筛"
              : scan.running
                ? `过筛中 · 已出 ${scan.total} 只`
                : passed.length > 0
                  ? `${passed.length} 只${passedNoun}`
                  : `0 只${passedNoun}`}
            {scan && !scan.running ? (
              <span className="ml-1.5 font-mono text-[13px] font-normal tabular-nums text-muted">/ {scan.total}</span>
            ) : null}
          </p>
          {passed.length > 0 ? (
            <ul className="m-0 flex list-none flex-col p-0">
              {passed.slice(0, 4).map((r) => (
                <li key={r.symbol}>
                  <button
                    type="button"
                    className="brief-row"
                    onClick={() => onJumpWarRoom(r.symbol)}
                    title={`打开 ${r.symbol} 30min 战情室`}
                  >
                    <span className="shrink-0 font-mono text-[13px] font-semibold">{r.symbol}</span>
                    <span className="min-w-0 flex-1 truncate text-ink-2">{r.name || ""}</span>
                    {r.signalLabel ? <StatusBadge tone={r.signalTone} label={r.signalLabel} /> : null}
                    <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="m-0 text-[13px] text-muted">
              {scan?.running
                ? "过筛进行中，完成前不判定通过与否。"
                : scan
                ? "当前扫描没有与第一层同向确认的标的，留在待观察，不逆势建仓。"
                : "在方向卡片上点「选龙头过筛」，或用手动选池启动扫描。"}
            </p>
          )}
          {/* The next-step column already offers "查看全部" once passed rows exist; keep a single entry. */}
          {passed.length > 4 && next.action?.run !== onShowPassed && next.secondary?.run !== onShowPassed ? (
            <button
              type="button"
              className="brief-link mt-auto self-start"
              onClick={onShowPassed}
            >
              查看全部 {passed.length} 只
            </button>
          ) : null}
        </div>

        {/* 4. Next step */}
        <div className="brief-col" data-variant="next">
          <BriefHead index="4" label="下一步" />
          <p className="brief-headline">{next.title}</p>
          <p className="m-0 text-[13px] leading-relaxed text-pretty text-ink-2">{next.hint}</p>
          <div className="brief-next-actions">
            {next.action ? (
              <button type="button" className="btn btn-primary brief-next-primary" onClick={next.action.run}>
                <next.action.Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span className="min-w-0 truncate">{next.action.label}</span>
              </button>
            ) : l1?.runActive ? (
              <span className="inline-flex items-center gap-1.5 text-[13px] text-ink-2">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" aria-hidden="true" />
                推演中
              </span>
            ) : null}
            {next.secondary ? (
              <button
                type="button"
                className="brief-link"
                onClick={next.secondary.run}
              >
                <Layers className="h-3.5 w-3.5" aria-hidden="true" />
                {next.secondary.label}
              </button>
            ) : null}
          </div>
        </div>
      </div>
      {meta ? <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1 px-1">{meta}</div> : null}
    </section>
  );
}
