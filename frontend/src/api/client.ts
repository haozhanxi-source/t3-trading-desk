import type {
  ArchiveDetail,
  ArchiveInitBody,
  ArchiveListItem,
  ArchiveState,
  BackfillRunRecord,
  BlindSpotCandidate,
  CloseBody,
  CompassLatestResponse,
  CompassLogOpportunityBody,
  CompassLogOpportunityResponse,
  CompassMacroOverview,
  CompassRunRecord,
  CompassRunSummary,
  CompassScanContext,
  CreateEpisodeBody,
  CreateProposalBody,
  DeepResearchRequest,
  EpisodicMemoryCase,
  EvidenceItem,
  EvolutionProposal,
  EvolutionScorecardResponse,
  FxReferenceResponse,
  HealthResponse,
  L3PredictionRecord,
  LogOpportunityBody,
  MacroCompassRequest,
  MarketDualResponse,
  OpenPositionBody,
  ParameterBoundSpec,
  PortfolioAttributionAnalytics,
  PortfolioInitBody,
  PortfolioSummaryResponse,
  PersistedScanRun,
  ProposalDecisionBody,
  ResearchDataResponse,
  ResearchEnginesResponse,
  RetrieveEpisodesBody,
  RotatePositionBody,
  ScaleInBody,
  ScaleInResponse,
  SentinelResponse,
  SetStopRegimeBody,
  ShadowOpportunity,
  SymbolSearchItem,
  SyncCompassResponse,
  TaskEventEnvelope,
  TaskRecord,
  TradePlanBody,
  TradePlanResponse,
  TrailStopBody,
  TrimBody,
  UniversePool,
  UpdateEpisodeBody,
  UpdateOpportunityBody,
  VoidBody,
  WalkforwardRunReport,
  WarehouseSummary,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  constructor(status: number, message: string, detail: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

type Query = Record<string, string | number | boolean | undefined | null>;

function buildUrl(path: string, query?: Query): string {
  const url = new URL(`/api${path}`, window.location.origin);
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v === undefined || v === null || v === "") continue;
      url.searchParams.set(k, String(v));
    }
  }
  return url.pathname + url.search;
}

function isHtmlText(s: string): boolean {
  return /^\s*<(?:!DOCTYPE|html|head|body|div|p|span|title)[\s>]/i.test(s) || /<html[\s>]/i.test(s.slice(0, 200));
}

function friendlyHttpMessage(status: number): string {
  return `服务暂时不可达（HTTP ${status}，接口未正常响应）`;
}

function extractMessage(status: number, body: unknown): string {
  if (body && typeof body === "object") {
    const b = body as Record<string, unknown>;
    const d = b.detail ?? b.error ?? b.message;
    if (typeof d === "string") return isHtmlText(d) ? friendlyHttpMessage(status) : d;
    if (Array.isArray(d)) {
      return d
        .map((x) => {
          if (x && typeof x === "object" && "msg" in x) {
            const loc = "loc" in x && Array.isArray((x as { loc: unknown }).loc) ? `${(x as { loc: unknown[] }).loc.join(".")}: ` : "";
            return `${loc}${String((x as { msg: unknown }).msg)}`;
          }
          return JSON.stringify(x);
        })
        .join("; ");
    }
    if (d && typeof d === "object") {
      const inner = d as Record<string, unknown>;
      if (typeof inner.error === "string") return inner.error;
      if (typeof inner.message === "string") return inner.message;
      return JSON.stringify(d);
    }
  }
  if (typeof body === "string" && body.trim()) {
    return isHtmlText(body) ? friendlyHttpMessage(status) : body.slice(0, 400);
  }
  return `HTTP ${status}`;
}

async function request<T>(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  opts: { query?: Query; body?: unknown; signal?: AbortSignal } = {},
): Promise<T> {
  const res = await fetch(buildUrl(path, opts.query), {
    method,
    headers:
      opts.body !== undefined
        ? { "Content-Type": "application/json", Accept: "application/json" }
        : { Accept: "application/json" },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    signal: opts.signal,
  });
  const text = await res.text();
  let parsed: unknown = text;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = text;
    }
  }
  if (!res.ok) throw new ApiError(res.status, extractMessage(res.status, parsed), parsed);
  if (method === "GET" && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("t3-data-updated", { detail: { time: new Date().toISOString() } }));
  }
  return parsed as T;
}

const get = <T,>(path: string, query?: Query, signal?: AbortSignal) => request<T>("GET", path, { query, signal });
const post = <T,>(path: string, body: unknown) => request<T>("POST", path, { body });

export function normalizeTask(raw: TaskRecord): TaskRecord {
  const id = raw.id || raw.task_id || "";
  return { ...raw, id, task_id: id };
}

export const api = {
  health: (signal?: AbortSignal) => get<HealthResponse>("/health", undefined, signal),
  macroSnapshot: (refresh = false, signal?: AbortSignal) =>
    get<{ macro_context: Record<string, unknown>; fetched_at_utc?: string }>("/macro/snapshot", { refresh }, signal),
  fxReference: (q: { quote: string; account: string; refresh?: boolean }, signal?: AbortSignal) =>
    get<FxReferenceResponse>(
      "/fx/reference",
      {
        quote: q.quote,
        account: q.account,
        refresh: q.refresh ?? false,
      },
      signal,
    ),
  searchSymbols: (q: string, limit = 30, signal?: AbortSignal) =>
    get<{ items: SymbolSearchItem[] }>("/symbols/search", { q, limit }, signal),

  /* Screen 1: Sentinel & Portfolio */
  portfolioSummary: (signal?: AbortSignal) => get<PortfolioSummaryResponse>("/portfolio/summary", undefined, signal),
  portfolioInit: (body: PortfolioInitBody) => post<unknown>("/portfolio/init", body),
  openPosition: (body: OpenPositionBody) => post<unknown>("/portfolio/positions/open", body),
  trailStop: (id: string, body: TrailStopBody) =>
    post<unknown>(`/portfolio/positions/${encodeURIComponent(id)}/trail-stop`, body),
  setStopRegime: (positionId: string, body: SetStopRegimeBody) =>
    post<unknown>(`/portfolio/positions/${encodeURIComponent(positionId)}/stop-regime`, body),
  trimPosition: (id: string, body: TrimBody) =>
    post<unknown>(`/portfolio/positions/${encodeURIComponent(id)}/trim`, body),
  scaleInPosition: (id: string, body: ScaleInBody) =>
    post<ScaleInResponse>(`/portfolio/positions/${encodeURIComponent(id)}/scale-in`, body),
  closePosition: (id: string, body: CloseBody) =>
    post<unknown>(`/portfolio/positions/${encodeURIComponent(id)}/close`, body),
  voidPosition: (id: string, body: VoidBody = {}) =>
    post<unknown>(`/portfolio/positions/${encodeURIComponent(id)}/void`, body),
  rotatePosition: (id: string, body: RotatePositionBody) =>
    post<unknown>(`/portfolio/positions/${encodeURIComponent(id)}/rotate`, body),
  getPortfolioAttribution: (signal?: AbortSignal) =>
    get<PortfolioAttributionAnalytics>("/portfolio/attribution", undefined, signal),
  getPortfolioOpportunities: (
    params?: { status?: string; kind?: string; limit?: number },
    signal?: AbortSignal,
  ) =>
    get<{ opportunities: ShadowOpportunity[] }>("/portfolio/opportunities", params, signal),
  logOpportunity: (body: LogOpportunityBody) =>
    post<ShadowOpportunity & { opportunity?: ShadowOpportunity }>("/portfolio/opportunities", body),
  updateOpportunity: (opportunityId: string, body: UpdateOpportunityBody) =>
    request<ShadowOpportunity & { opportunity?: ShadowOpportunity }>(
      "PATCH",
      `/portfolio/opportunities/${encodeURIComponent(opportunityId)}`,
      { body },
    ),
  sentinel: (
    q: { include_watchlist: boolean; skip_research?: boolean; event_window_days?: number; refresh?: boolean },
    signal?: AbortSignal,
  ) =>
    get<SentinelResponse>(
      "/sentinel/run",
      {
        include_watchlist: q.include_watchlist,
        skip_research: q.skip_research ?? false,
        event_window_days: q.event_window_days ?? 14,
        refresh: q.refresh ?? false,
      },
      signal,
    ),

  /* Screen 2: Chanlun War Room & Trade Planner */
  marketDual: (
    q: { symbol: string; period?: string; intraday_interval?: string; include_macro?: boolean; refresh?: boolean },
    signal?: AbortSignal,
  ) =>
    get<MarketDualResponse>(
      "/market/dual",
      {
        symbol: q.symbol,
        period: q.period ?? "3y",
        intraday_interval: q.intraday_interval ?? "30m",
        include_macro: q.include_macro ?? true,
        refresh: q.refresh ?? false,
      },
      signal,
    ),
  tradePlan: (body: TradePlanBody, signal?: AbortSignal) =>
    request<TradePlanResponse>("POST", "/trade/plan", { body, signal }),

  /* Screen 3: Research Archive & Hard Data */
  archives: (signal?: AbortSignal) => get<{ archives: ArchiveListItem[] }>("/research/archives", undefined, signal),
  archive: (symbol: string, market?: string | null, signal?: AbortSignal) =>
    get<ArchiveDetail>("/research/archive", { symbol, market: market || undefined }, signal),
  archiveInit: (body: ArchiveInitBody) => post<unknown>("/research/archive/init", body),
  archiveEvidence: (symbol: string, items: EvidenceItem[], market?: string | null) =>
    post<unknown>("/research/archive/evidence", { symbol, items, ...(market ? { market } : {}) }),
  archiveState: (symbol: string, patch: Partial<ArchiveState>, expected_revision: number, market?: string | null) =>
    request<unknown>("PATCH", "/research/archive/state", {
      body: { symbol, patch, expected_revision, ...(market ? { market } : {}) },
    }),
  archiveLog: (symbol: string, entry: string, market?: string | null) =>
    post<unknown>("/research/archive/log", { symbol, entry, ...(market ? { market } : {}) }),
  archiveUpdateThesis: (
    symbol: string,
    body_md: string,
    expected_revision: number,
    note?: string,
    market?: string | null,
  ) =>
    request<{ revision: number; thesis_md: string }>("PUT", "/research/archive/thesis", {
      body: {
        symbol,
        body_md,
        expected_revision,
        ...(note ? { note } : {}),
        ...(market ? { market } : {}),
      },
    }),
  researchEngines: (signal?: AbortSignal) => get<ResearchEnginesResponse>("/research/engines", undefined, signal),
  researchData: (q: { symbol: string; include_macro?: boolean; refresh?: boolean }, signal?: AbortSignal) =>
    get<ResearchDataResponse>(
      "/research/data",
      { symbol: q.symbol, include_macro: q.include_macro ?? true, refresh: q.refresh ?? false },
      signal,
    ),

  /* Screen 4: Layer 1 Compass, Universes & SSE Tasks */
  compassMacroOverview: (refresh = false, signal?: AbortSignal) =>
    get<CompassMacroOverview>("/compass/macro-overview", { refresh }, signal),
  compassLatest: (signal?: AbortSignal) => get<CompassLatestResponse>("/compass/latest", undefined, signal),
  compassHistory: (limit = 20, signal?: AbortSignal) =>
    get<{ runs: CompassRunSummary[] }>("/compass/history", { limit }, signal),
  compassHistoryDetail: (runId: string, signal?: AbortSignal) =>
    get<CompassRunRecord>(`/compass/history/${encodeURIComponent(runId)}`, undefined, signal),
  logCompassOpportunity: (runId: string, body: CompassLogOpportunityBody) =>
    post<CompassLogOpportunityResponse>(
      `/compass/history/${encodeURIComponent(runId)}/log-opportunity`,
      body,
    ),
  startMacroCompass: async (body: MacroCompassRequest = {}) => {
    const raw = await post<TaskRecord & { already_running?: boolean }>("/tasks/macro-compass", {
      engine: body.engine ?? "",
      effort: body.effort ?? "medium",
      focus_scopes: body.focus_scopes ?? [],
      focus_prompt: body.focus_prompt ?? "",
      refresh_macro: body.refresh_macro ?? true,
    });
    return { ...normalizeTask(raw), already_running: Boolean(raw.already_running) };
  },
  universes: (signal?: AbortSignal) => get<{ universes: Record<string, UniversePool> }>("/universes", undefined, signal),
  saveUniverse: (body: { name: string; description: string; symbols: string[]; overwrite?: boolean }) =>
    post<unknown>("/universes", body),
  startScan: async (body: {
    universes?: string[];
    symbols?: string[];
    sort?: "tier" | "none";
    period?: string;
    refresh?: boolean;
    compass_context?: CompassScanContext | null;
  }) =>
    normalizeTask(
      await post<TaskRecord>("/tasks/scan", {
        universes: body.universes ?? [],
        symbols: body.symbols ?? [],
        sort: body.sort ?? "tier",
        period: body.period ?? "3y",
        refresh: body.refresh ?? false,
        ...(body.compass_context ? { compass_context: body.compass_context } : {}),
      }),
    ),
  startResearchRefresh: async (body: { symbol: string; include_macro: boolean; market?: string | null }) =>
    normalizeTask(
      await post<TaskRecord>("/tasks/research-refresh", {
        symbol: body.symbol,
        include_macro: body.include_macro,
        ...(body.market ? { market: body.market } : {}),
      }),
    ),
  startDeepResearch: async (body: DeepResearchRequest) => {
    const raw = await post<TaskRecord & { already_running?: boolean }>("/tasks/deep-research", {
      symbol: body.symbol,
      mode: body.mode ?? "standard",
      engine: body.engine ?? "claude",
      focus_prompt: body.focus_prompt ?? "",
      include_macro: body.include_macro ?? true,
      ...(body.market ? { market: body.market } : {}),
    });
    return { ...normalizeTask(raw), already_running: Boolean(raw.already_running) };
  },
  startSentinelTask: async (body: { include_watchlist: boolean; skip_research: boolean; event_window_days: number }) =>
    normalizeTask(await post<TaskRecord>("/tasks/sentinel", body)),
  startTriggerVerify: async (body: {
    symbol?: string;
    market?: string | null;
    trigger_ids?: string[];
    engine?: "claude" | "codex" | "";
    force?: boolean;
    ttl_days?: number;
  }) =>
    normalizeTask(
      await post<TaskRecord>("/tasks/verify-triggers", {
        symbol: body.symbol ?? "",
        ...(body.market ? { market: body.market } : {}),
        trigger_ids: body.trigger_ids ?? [],
        engine: body.engine ?? "",
        force: body.force ?? false,
        ttl_days: body.ttl_days ?? 7,
      }),
    ),
  verifyTriggerManual: (body: {
    symbol: string;
    market?: string | null;
    trigger_id: string;
    status: "clear" | "fired" | "uncertain";
    observed?: number | string | boolean | null;
    observed_text?: string;
    summary?: string;
    source_title?: string;
    source_url?: string;
    evidence_tier?: "L1" | "L2" | "L3" | "L4";
    ttl_days?: number;
  }) =>
    post<{ state: ArchiveDetail["state"]; updated_ids: string[] }>("/research/archive/trigger-verify-manual", {
      symbol: body.symbol,
      ...(body.market ? { market: body.market } : {}),
      trigger_id: body.trigger_id,
      status: body.status,
      observed: body.observed ?? null,
      observed_text: body.observed_text ?? "",
      summary: body.summary ?? "",
      source_title: body.source_title ?? "",
      source_url: body.source_url ?? "",
      evidence_tier: body.evidence_tier ?? "L2",
      ttl_days: body.ttl_days ?? 7,
    }),
  tasks: async (signal?: AbortSignal) => {
    const r = await get<{ tasks: TaskRecord[] }>("/tasks", undefined, signal);
    return { tasks: (r.tasks ?? []).map(normalizeTask) };
  },
  task: async (id: string, signal?: AbortSignal) =>
    normalizeTask(await get<TaskRecord>(`/tasks/${encodeURIComponent(id)}`, undefined, signal)),
  cancelTask: async (id: string) =>
    normalizeTask(await post<TaskRecord>(`/tasks/${encodeURIComponent(id)}/cancel`, {})),
  taskEventsUrl: (id: string) => buildUrl(`/tasks/${encodeURIComponent(id)}/events`),

  /* Local SQLite Data Warehouse & Persisted History */
  warehouse: (signal?: AbortSignal) => get<WarehouseSummary>("/data/warehouse", undefined, signal),
  scanHistory: (limit = 30, signal?: AbortSignal) =>
    get<{ runs: PersistedScanRun[] }>("/history/scans", { limit }, signal),
  scanHistoryDetail: (runId: string, signal?: AbortSignal) =>
    get<PersistedScanRun>(`/history/scans/${encodeURIComponent(runId)}`, undefined, signal),

  /* Screen 5: Three-Ring Self-Evolving Investment System */
  evolutionScorecard: (signal?: AbortSignal) =>
    get<EvolutionScorecardResponse>("/evolution/scorecard", undefined, signal),
  evolutionRunBackfill: (body: { dry_run?: boolean; max_items?: number } = {}) =>
    post<{ run: BackfillRunRecord; scorecard: EvolutionScorecardResponse }>("/evolution/backfill", body),
  evolutionBackfillHistory: (signal?: AbortSignal) =>
    get<{ runs: BackfillRunRecord[]; l3_predictions: L3PredictionRecord[] }>(
      "/evolution/backfill-history",
      undefined,
      signal,
    ),
  evolutionListEpisodes: (
    params?: { layer?: string; case_type?: string; asset_class?: string; active_only?: boolean },
    signal?: AbortSignal,
  ) => get<{ episodes: EpisodicMemoryCase[] }>("/evolution/episodes", params, signal),
  evolutionCreateEpisode: (body: CreateEpisodeBody) =>
    post<{ episode: EpisodicMemoryCase }>("/evolution/episodes", body),
  evolutionUpdateEpisode: (episodeId: string, body: UpdateEpisodeBody) =>
    request<{ episode: EpisodicMemoryCase }>("PATCH", `/evolution/episodes/${encodeURIComponent(episodeId)}`, {
      body,
    }),
  evolutionSeedEpisodes: () =>
    post<{ seeded_count: number; total_active: number; episodes: EpisodicMemoryCase[] }>(
      "/evolution/episodes/seed",
      {},
    ),
  evolutionRetrieveEpisodes: (body: RetrieveEpisodesBody) =>
    post<{ mode: string; cases: Array<Record<string, unknown>> }>("/evolution/episodes/retrieve", body),
  evolutionListProposals: (
    params?: { status?: string; target_layer?: string },
    signal?: AbortSignal,
  ) =>
    get<{
      proposals: EvolutionProposal[];
      parameter_bounds: Record<string, ParameterBoundSpec>;
      active_overrides: Record<string, unknown>;
      blind_spots: BlindSpotCandidate[];
    }>("/evolution/proposals", params, signal),
  evolutionCreateProposal: (body: CreateProposalBody) =>
    post<{ proposal: EvolutionProposal }>("/evolution/proposals", body),
  evolutionDetectBlindSpots: () =>
    post<{ blind_spots: BlindSpotCandidate[] }>("/evolution/proposals/detect", {}),
  evolutionVerifyProposal: (proposalId: string) =>
    post<{ proposal: EvolutionProposal }>(`/evolution/proposals/${encodeURIComponent(proposalId)}/verify`, {}),
  evolutionDecideProposal: (proposalId: string, body: ProposalDecisionBody) =>
    post<{ proposal: EvolutionProposal; active_overrides: Record<string, unknown> }>(
      `/evolution/proposals/${encodeURIComponent(proposalId)}/decision`,
      body,
    ),
  evolutionSyncCompass: () =>
    post<SyncCompassResponse>("/evolution/sync-compass", {}),
  evolutionWalkforwardLatest: (signal?: AbortSignal) =>
    get<{ status: string; has_run: boolean; run: WalkforwardRunReport | null }>(
      "/evolution/walkforward/latest",
      undefined,
      signal,
    ),
  evolutionRunWalkforward: (body: { distill_episodes?: boolean; propose_winners?: boolean } = {}) =>
    post<{
      status: string;
      has_run: boolean;
      run: WalkforwardRunReport;
      scorecard: EvolutionScorecardResponse;
    }>(
      "/evolution/walkforward/run",
      body,
    ),

  // ----------------------------------------------------------------- Forward Decision Closed Loop
  listDecisions: (
    params?: {
      decision_type?: string;
      status?: string;
      symbol?: string;
      needs_review?: boolean;
      oos_only?: boolean;
      limit?: number;
    },
    signal?: AbortSignal,
  ) => get<{ count: number; decisions: import("./types").ForwardDecision[] }>("/decisions", params, signal),

  getDecisionScorecard: (oos_only = true, signal?: AbortSignal) =>
    get<import("./types").DecisionScorecardResponse>("/decisions/scorecard", { oos_only }, signal),

  getDecisionBrief: (body: {
    symbol: string;
    sector_theme?: string;
    direction?: string;
    top_k?: number;
    record_recall?: boolean;
  }) => post<import("./types").DecisionBriefResponse>("/decisions/brief", body),

  recordDecision: (body: import("./types").RecordDecisionBody) =>
    post<{
      decision: import("./types").ForwardDecision;
      scorecard: import("./types").DecisionScorecardResponse;
    }>("/decisions", body),

  verifyDecisions: (body: { decision_id?: string; as_of_date?: string; dry_run?: boolean } = {}) =>
    post<{
      verification: {
        checked_count: number;
        updated_count: number;
        pending_review_count: number;
        auto_generated_proposals?: Array<Record<string, unknown>>;
        errors: Array<{ symbol: string; error: string }>;
      };
      scorecard: import("./types").DecisionScorecardResponse;
    }>("/decisions/verify", body),

  reviewDecision: (decisionId: string, body: import("./types").ReviewDecisionBody) =>
    post<{
      decision: import("./types").ForwardDecision;
      distilled_episode: Record<string, unknown> | null;
      auto_generated_proposals?: Array<Record<string, unknown>>;
      scorecard: import("./types").DecisionScorecardResponse;
    }>(`/decisions/${encodeURIComponent(decisionId)}/review`, body),
};

export function parseTaskEvent(raw: string, fallbackType?: string): TaskEventEnvelope | null {
  try {
    const v: unknown = JSON.parse(raw);
    if (v && typeof v === "object") {
      const ev = v as TaskEventEnvelope;
      return { ...ev, type: ev.type ?? fallbackType };
    }
    return { type: fallbackType, message: String(v) };
  } catch {
    return raw ? { type: fallbackType, message: raw } : null;
  }
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return isHtmlText(err.message) ? friendlyHttpMessage(err.status) : `${err.status} · ${err.message}`;
  }
  if (err instanceof DOMException && err.name === "AbortError") return "请求已取消";
  if (err instanceof Error) return isHtmlText(err.message) ? "服务暂时不可达（接口未正常响应）" : err.message;
  const s = String(err);
  return isHtmlText(s) ? "服务暂时不可达（接口未正常响应）" : s;
}
