/* Typed contract for the T3 Trading Desk FastAPI backend (127.0.0.1:8055).
 * Strictly aligned with backend/app.py (ConfigDict(extra="forbid")) and backend/tasks.py. */

export type Direction = "long" | "short";
export type ScreenId = "sentinel" | "warroom" | "archive" | "workbench" | "evolution";
export type Dict = Record<string, unknown>;

/* ---------------- Health & search ---------------- */
export interface HealthResponse {
  status: string;
  version: string;
  portfolio_initialized: boolean;
  archive_count: number;
  universe_count: number;
  now_utc: string;
}

export interface FxReferenceResponse {
  quote_currency: string;
  account_currency: string;
  available: boolean;
  fx_to_account: number | null;
  account_to_quote: number | null;
  usd_cny: number | null;
  cny_usd: number | null;
  as_of_date: string | null;
  source?: string | null;
  error?: string | null;
  fetched_at_utc?: string;
}

export interface SymbolSearchItem {
  symbol: string;
  label: string;
  asset_class: string;
  sources: string[];
  pool?: string | null;
  status?: string | null;
}

/* ---------------- Portfolio ---------------- */
export interface SectorSlot {
  count: number;
  max_slots: number;
  symbols: string[];
  position_ids: string[];
  open_risk_amount: number;
  sector_risk_cap: number;
  remaining_sector_risk_budget?: number;
}

export interface MacroFactorSlot {
  count: number;
  symbols: string[];
  open_risk_amount: number;
  open_risk_pct: number;
  cap: number;
  overexposed: boolean;
}

export type PositionLifecycleStage = "pilot" | "breakeven_locked" | "pyramided" | "main_wave";
export type StopRegime = "tactical_30m" | "daily_structure";
export type AttributionTag =
  | "full_main_wave_ride"
  | "clean_pyramid_win"
  | "disciplined_trailing_exit"
  | "thesis_target_reached"
  | "leader_rotation_upgrade"
  | "normal_pilot_cost"
  | "l1_regime_headwind"
  | "l2_weak_leader"
  | "l3_thesis_falsified"
  | "l4_chased_extended"
  | "shaken_out_30m_noise"
  | "premature_profit_taking"
  | "discipline_rule_breach"
  | string;
export type ShadowOpportunityKind =
  | "missed_entry"
  | "shaken_out"
  | "premature_exit"
  | "l1_direction_call"
  | "l1_abstention";
export type ShadowOpportunityStatus = "tracking" | "reviewed";

export interface Position {
  position_id: string;
  symbol: string;
  name?: string;
  market?: string;
  asset_class?: string;
  direction: Direction;
  sector_theme: string;
  leader_role?: "sole_leader" | "co_leader" | string;
  co_leader_reason?: string | null;
  entry_price?: number;
  avg_entry_price?: number;
  initial_entry_price?: number | null;
  initial_stop_30m?: number | null;
  multiplier?: number | null;
  quantity: number;
  initial_quantity?: number;
  fx_to_account?: number;
  partial_realized_pnl?: number;
  tranches?: unknown[];
  tactical_stop_30m?: number | null;
  structural_stop_daily?: number | null;
  target_price?: number | null;
  macro_factors?: string[];
  exit_red_lines?: unknown[];
  current_open_risk_amount?: number;
  remaining_open_risk_amount?: number;
  campaign_open_risk_amount?: number;
  campaign_net_pnl_at_stop?: number;
  initial_risk_amount?: number;
  campaign_1r_amount?: number;
  lifecycle_stage?: PositionLifecycleStage;
  active_stop_regime?: StopRegime;
  tactical_stop_active_since_utc?: string | null;
  r_multiple?: number | null;
  campaign_r_multiple?: number | null;
  attribution_tag?: AttributionTag | null;
  lesson_note?: string;
  stop_updated_at_utc?: string | null;
  structural_stop_updated_at_utc?: string | null;
  status?: string;
  opened_at_utc?: string;
  notes?: string | null;
  [k: string]: unknown;
}

export interface PortfolioSummary {
  base_currency: string;
  equity: number;
  insolvent?: boolean;
  peak_equity: number;
  drawdown_pct: number;
  risk_scale: number;
  single_sector_risk_cap: number;
  max_total_open_risk_cap: number;
  max_macro_factor_risk_cap: number;
  open_positions_count: number;
  closed_positions_count: number;
  total_open_risk_amount: number;
  total_open_risk_pct: number;
  total_estimated_margin_account?: number;
  margin_utilization_pct?: number;
  remaining_portfolio_risk_budget?: number;
  total_locked_profit_amount?: number;
  sector_slots: Record<string, SectorSlot>;
  macro_factor_concentration: Record<string, MacroFactorSlot>;
  open_positions?: Position[];
  revision?: number;
  updated_at_utc?: string | null;
}

export interface JournalEntry {
  ts_utc?: string;
  at_utc?: string;
  timestamp_utc?: string;
  action?: string;
  event?: string;
  symbol?: string;
  position_id?: string;
  detail?: unknown;
  r_multiple?: number | null;
  campaign_r_multiple?: number | null;
  attribution_tag?: AttributionTag | null;
  lesson_note?: string;
  [k: string]: unknown;
}

export interface PortfolioSummaryResponse {
  initialized: boolean;
  summary: PortfolioSummary | null;
  positions: Position[];
  journal: JournalEntry[];
}

export interface PortfolioInitBody {
  equity: number;
  base_currency: string;
  default_risk_per_trade_pct: number;
  max_total_open_risk_pct: number;
  max_macro_factor_risk_pct: number;
  overwrite?: boolean;
}

export interface OpenPositionBody {
  symbol: string;
  direction: Direction;
  sector_theme: string;
  entry_price: number;
  tactical_stop_30m: number;
  quantity: number;
  structural_stop_daily?: number;
  target_price?: number;
  fx_to_account?: number;
  leader_role?: string;
  co_leader_reason?: string;
  macro_factors?: string[];
  exit_red_lines?: string[];
  notes?: string;
  allow_equity_margin?: boolean;
  campaign_1r_amount?: number;
}

export interface TrailStopBody {
  new_stop_30m: number;
  new_structural_stop_daily?: number;
  current_price?: number;
  reason?: string;
}

export interface SetStopRegimeBody {
  regime: StopRegime;
  new_daily_stop?: number;
  new_stop_30m?: number;
  current_price?: number;
  reason?: string;
  idempotency_key?: string;
}

export interface TrimBody {
  trim_price: number;
  trim_quantity: number;
  reason?: string;
  attribution_tag?: string | null;
  lesson_note?: string;
}

export interface ScaleInBody {
  add_quantity: number;
  add_price: number;
  new_stop_loss?: number;
  fx_rate_to_base?: number;
  note?: string;
  enforce_macro_cap?: boolean;
  idempotency_key?: string;
  require_breakeven_lock?: boolean;
  max_profit_cushion_ratio?: number;
  new_daily_stop?: number;
  max_leverage?: number;
}

export interface ScaleInResponse {
  status: string;
  revision?: number;
  position: Position;
  old_quantity: number;
  add_quantity: number;
  new_quantity: number;
  old_entry_price: number;
  add_price: number;
  new_entry_price: number;
  old_stop_loss: number;
  new_stop_loss: number;
  old_risk_amount: number;
  new_risk_amount: number;
  old_risk_pct: number;
  new_risk_pct: number;
  risk_delta: number;
  added_tranche_risk_amount?: number;
  tranche_count?: number;
  note?: string;
  summary?: PortfolioSummary;
}

export interface CloseBody {
  exit_price: number;
  exit_reason: string;
  exit_category?: string;
  attribution_tag?: string | null;
  lesson_note?: string;
}

export interface VoidBody {
  reason?: string;
}

export interface RotateNewPositionBody {
  symbol: string;
  direction: Direction;
  sector_theme: string;
  entry_price: number;
  tactical_stop_30m: number;
  quantity: number;
  structural_stop_daily?: number;
  target_price?: number;
  leader_role?: string;
  co_leader_reason?: string;
  macro_factors?: string[];
  exit_red_lines?: string[];
  fx_to_account?: number;
  notes?: string;
  reason?: string;
  allow_equity_margin?: boolean;
  campaign_1r_amount?: number;
}

export interface RotatePositionBody {
  exit_price: number;
  exit_reason: string;
  new_position: RotateNewPositionBody;
  exit_category?: string;
  enforce_macro_cap?: boolean;
  attribution_tag?: string | null;
  lesson_note?: string;
}

export interface ShadowOpportunity {
  opportunity_id: string;
  symbol: string;
  market: string;
  sector_theme: string;
  direction: Direction;
  kind: ShadowOpportunityKind | string;
  status: ShadowOpportunityStatus | string;
  anchor_price: number;
  planned_stop_price: number;
  unit_1r_distance?: number | null;
  subsequent_extreme_price?: number | null;
  missed_move_pct?: number | null;
  missed_r_multiple?: number | null;
  root_cause_tag?: string | null;
  lesson_note?: string;
  linked_position_id?: string | null;
  /* Track C 30/90/180d backfill fields (optional) */
  return_30d_pct?: number | null;
  return_90d_pct?: number | null;
  return_180d_pct?: number | null;
  r_30d?: number | null;
  r_90d?: number | null;
  r_180d?: number | null;
  mfe_pct?: number | null;
  mae_pct?: number | null;
  stop_hit_first?: boolean | null;
  leader_alpha_30d_pct?: number | null;
  leader_alpha_90d_pct?: number | null;
  backfill_status?: string | null;
  resolved_at_utc?: string | null;
  created_at_utc?: string;
  updated_at_utc?: string;
}

export interface LogOpportunityBody {
  symbol: string;
  market?: string;
  sector_theme?: string;
  direction: Direction;
  kind: ShadowOpportunityKind;
  anchor_price: number;
  planned_stop_price: number;
  subsequent_extreme_price?: number | null;
  root_cause_tag?: string | null;
  lesson_note?: string;
  linked_position_id?: string | null;
  status?: ShadowOpportunityStatus;
  idempotency_key?: string;
}

export interface UpdateOpportunityBody {
  subsequent_extreme_price?: number | null;
  status?: ShadowOpportunityStatus;
  root_cause_tag?: string | null;
  lesson_note?: string | null;
  idempotency_key?: string;
}

export interface AttributionTagMetric {
  tag: string;
  label: string;
  category: "positive" | "pilot_friction" | "mistake" | string;
  count: number;
  total_pnl: number;
  total_r: number;
  avg_r: number;
}

export interface AttributionTaxonomyItem {
  tag: string;
  label: string;
  category: "positive" | "pilot_friction" | "mistake" | string;
}

export interface PortfolioAttributionAnalytics {
  initialized: boolean;
  closed_count: number;
  win_count: number;
  loss_count: number;
  flat_count: number;
  win_rate_pct: number;
  total_realized_pnl: number;
  gross_profit: number;
  gross_loss: number;
  profit_factor: number | null;
  total_realized_r: number;
  avg_win_r: number;
  avg_loss_r: number;
  avg_loss_r_abs: number;
  payoff_ratio_r: number | null;
  expectancy_r: number;
  max_win_r: number;
  max_loss_r: number;
  skewness: {
    top_20pct_winner_count: number;
    top_20pct_profit_share_pct: number;
    multi_r_winners_count: number;
    pilot_friction_loss_r: number;
    preventable_mistake_loss_r: number;
    untagged_closed_count: number;
  };
  by_tag: AttributionTagMetric[];
  shadow_summary: {
    total_count: number;
    tracking_count: number;
    missed_entry_count: number;
    shaken_out_count: number;
    premature_exit_count: number;
    l1_direction_call_count?: number;
    l1_abstention_count?: number;
    total_missed_r: number;
    max_missed_r: number;
    top_missed: ShadowOpportunity[];
  };
  taxonomy?: AttributionTaxonomyItem[];
}

/* ---------------- Sentinel ---------------- */
export type SentinelStatus = "RED_EXIT" | "YELLOW_LOOSENING" | "GREEN_HOLD";

export interface SentinelAlert {
  layer?: string;
  code?: string;
  message?: string;
  detail?: string;
  [k: string]: unknown;
}

export interface SuggestedTrailStop {
  stop_field?: "tactical_stop_30m" | "structural_stop_daily";
  current_stop: number | null;
  suggested_stop: number | null;
  improvement_pct?: number | null;
  buffer_to_price_pct?: number | null;
  anchor?: string;
  rationale?: string;
}

export interface UpcomingEvent {
  date: string;
  days_until: number;
  title: string;
  source?: string;
  imminent?: boolean;
  symbol?: string;
}

export interface SentinelCampaignStatus {
  lifecycle_stage?: PositionLifecycleStage;
  active_stop_regime?: StopRegime;
  configured_stop_regime?: string;
  effective_stop_price?: number | null;
  unit_1r_price_dist?: number | null;
  unrealized_r?: number | null;
  is_breakeven_locked?: boolean;
  tactical_30m_reference_crossed?: boolean;
  main_wave_pullback_watch?: { active: boolean; message: string } | null;
  suggested_breakeven_stop?: { recommended_stop: number; stop_field: string; reason: string } | null;
  suggested_regime_handover?: {
    target_regime: "daily_structure";
    recommended_daily_stop: number;
    unrealized_r: number;
    reason: string;
  } | null;
}

export interface SentinelHolding {
  symbol: string;
  name?: string;
  market?: string;
  asset_class?: string;
  direction: string;
  sector_theme?: string | null;
  leader_role?: string | null;
  contract_or_expression?: string | null;
  position_id?: string | null;
  status: SentinelStatus;
  status_zh: string;
  action_headline?: string;
  last_price?: number | null;
  price_source?: string | null;
  entry_price?: number | null;
  tactical_stop_30m?: number | null;
  structural_stop_daily?: number | null;
  target_price?: number | null;
  unrealized_pnl_pct?: number | null;
  red_alerts: SentinelAlert[];
  yellow_alerts: SentinelAlert[];
  info_notes: string[];
  suggested_trail_stop?: SuggestedTrailStop | null;
  campaign_status?: SentinelCampaignStatus | null;
  trigger_results?: Dict[];
  verifiable_trigger_ids?: string[];
  upcoming_events?: UpcomingEvent[];
  data_warnings?: unknown[];
  checked_at_utc?: string;
  [k: string]: unknown;
}

export interface SentinelWatchItem {
  symbol: string;
  name?: string;
  market?: string;
  status?: string;
  direction_bias?: string;
  fired_triggers?: Dict[];
  upcoming_events?: UpcomingEvent[];
  [k: string]: unknown;
}

export interface SentinelResponse {
  checked_at_utc: string;
  ref_date: string;
  summary: {
    holdings_total: number;
    red_count: number;
    yellow_count: number;
    green_count: number;
    watchlist_total: number;
    watchlist_fired_count: number;
    discovery_errors_count: number;
    state_sync_warnings_count: number;
  };
  discovery_errors: string[];
  state_sync_warnings: unknown[];
  holdings: SentinelHolding[];
  watchlist: SentinelWatchItem[];
}

/* ---------------- Market / Chanlun ---------------- */
export interface OhlcvDailyBar {
  time: string;
  label: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number | null;
  dif?: number | null;
  dea?: number | null;
  hist?: number | null;
}

export interface OhlcvIntradayBar extends Omit<OhlcvDailyBar, "time"> {
  time: number;
}

export interface ChanlunStroke {
  direction: "up" | "down";
  start_date: string;
  end_date: string;
  start_price: number;
  end_price: number;
  high: number;
  low: number;
  start_raw_idx?: number;
  end_raw_idx?: number;
  raw_bars?: number;
  pct_change?: number;
  macd_area?: number;
  is_confirmed: boolean;
  strength_class?: number;
  strength_tier?: string;
}

export interface ChanlunSegment {
  seg_id: number;
  direction: "up" | "down";
  start_date: string;
  end_date: string;
  start_price: number;
  end_price: number;
  high: number;
  low: number;
  stroke_count: number;
  is_confirmed: boolean;
}

export type ZhongshuRelation =
  | "initial"
  | "new_up"
  | "new_down"
  | "expansion_up"
  | "expansion_down"
  | "overlap";

export type ZhongshuExtensionStage = "core" | "extended" | "upgraded_9";

export interface Zhongshu {
  zs_id: number;
  direction: "up" | "down" | "neutral" | string;
  zd: number;
  zg: number;
  dd?: number;
  gg?: number;
  start_date: string;
  end_date: string;
  stroke_count?: number;
  is_extended?: boolean;
  status?: string;
  oscillation_strokes?: number;
  oscillation_end_date?: string | null;
  oscillation_dd?: number | null;
  oscillation_gg?: number | null;
  is_nine_upgrade?: boolean;
  trend_zs_index?: number;
  relation_to_prev?: ZhongshuRelation | string | null;
  extension_stage?: ZhongshuExtensionStage | string | null;
  nine_upgrade_date?: string | null;
}

export interface SignalMeta {
  signal_type?: string;
  direction?: string | null;
  confirmed?: boolean;
  momentum_confirmed?: boolean;
  is_exhaustion?: boolean;
  signal_timestamp?: string | null;
}

export interface SignalSummary {
  tier?: string;
  summary?: string;
  action_bias?: string;
  signal_meta?: SignalMeta;
}

export interface MomentumAssessment {
  active_direction?: string;
  verdict?: string;
  curr_strength_tier?: string;
  area_ratio_vs_prev?: number | null;
  peak_ratio_vs_prev?: number | null;
  is_capital_consensus?: boolean;
  is_divergence_candidate?: boolean;
  is_non_divergence_power?: boolean;
  momentum_reliable?: boolean;
  momentum_reliability_note?: string | null;
  [k: string]: unknown;
}

export interface ChanlunTimeframe {
  timeframe?: string;
  last_close?: number;
  macro_structure?: string;
  zhongshu_level?: string;
  zhongshu_level_label?: string;
  zhongshu_count?: number;
  price_vs_zhongshu?: string;
  latest_fractal?: {
    kind: "top" | "bottom";
    date: string;
    price: number;
    confirmed_date?: string;
    just_confirmed?: boolean;
    strength?: string;
  } | null;
  latest_zhongshu?: Zhongshu | null;
  recent_zhongshus?: Zhongshu[];
  stroke_zhongshus?: Zhongshu[];
  segment_zhongshus?: Zhongshu[];
  all_strokes?: ChanlunStroke[];
  all_segments?: ChanlunSegment[];
  all_stroke_zhongshus?: Zhongshu[];
  all_segment_zhongshus?: Zhongshu[];
  stroke_end_trigger?: {
    direction?: string;
    trigger_kind?: string;
    level?: number | null;
    ref_date?: string;
    triggered?: boolean;
    description?: string;
  } | null;
  momentum_assessment?: MomentumAssessment | null;
  signals?: string[];
  error?: string;
}

export interface DualAlignment {
  desired_direction?: string | null;
  daily_bias?: string | null;
  daily_tier?: string;
  daily_summary?: string;
  daily_zd?: number | null;
  daily_zg?: number | null;
  daily_tactical_stop?: number | null;
  daily_structural_stop?: number | null;
  daily_reverse_k_watch?: number | null;
  intraday_timeframe?: string;
  intraday_bias?: string | null;
  intraday_action?: string | null;
  intraday_tier?: string;
  intraday_summary?: string;
  intraday_zd?: number | null;
  intraday_zg?: number | null;
  intraday_tactical_stop?: number | null;
  intraday_reverse_k_watch?: number | null;
  aligned?: boolean;
  alignment_status?: string;
  noise_reduction_pct?: number | null;
  notes?: string[];
}

export interface MacroQuote {
  last: number | null;
  chg_1d_pct?: number | null;
}

export interface ContractSpec {
  symbol?: string;
  asset_class?: string;
  multiplier?: number | null;
  min_order_qty?: number;
  lot_step?: number;
  lot_size?: number;
  currency?: string | null;
  quote_currency?: string | null;
  margin_rate?: number | null;
  fractional?: boolean;
  known_spec?: boolean;
  unit_note?: string;
  warning?: string;
}

export interface DataQualityReport {
  quality_grade?: "good" | "caution" | "degraded" | string;
  actionable_allowed?: boolean;
  bars_total?: number;
  raw_flat_bars_60?: number;
  raw_flat_ratio_60?: number;
  repaired_ohlc_bars_total?: number;
  repaired_ohlc_bars_60?: number;
  dropped_corrupt_bars?: number;
  as_of_bar?: string | null;
  latest_bar_closed?: boolean | null;
  warnings?: string[];
  notes?: string[];
}

export interface SyncMeta {
  cache_status?: "hit" | "miss" | "bypass" | string;
  sync_mode?: string;
  generation?: number;
  last_synced_at_utc?: string;
}

export interface MarketDualResponse {
  symbol: string;
  asset_class: string;
  contract_spec?: ContractSpec | null;
  data_source?: string;
  intraday_data_source?: string;
  intraday_interval?: string;
  fetched_at_utc?: string;
  data_quality?: DataQualityReport | null;
  intraday_data_quality?: DataQualityReport | null;
  sync_meta?: SyncMeta | null;
  intraday_sync_meta?: SyncMeta | null;
  technicals?: Dict;
  intraday_technicals?: Dict;
  macro_context?: Record<string, MacroQuote | unknown>;
  fundamentals?: Dict;
  crypto_perp_funding?: unknown;
  intraday_error?: string | null;
  intraday_stale_fallback?: boolean;
  ohlcv_daily: OhlcvDailyBar[];
  ohlcv_intraday: OhlcvIntradayBar[];
  chanlun: {
    signal_summary?: SignalSummary;
    daily?: ChanlunTimeframe;
    intraday?: ChanlunTimeframe;
    intraday_signal_summary?: SignalSummary;
    dual_alignment?: DualAlignment;
  };
}

/* ---------------- Trade planner (matches backend/app.py TradePlanReq) ---------------- */
export interface TradePlanBody {
  symbol: string;
  direction: Direction;
  live: boolean;
  entry_price?: number;
  tactical_stop_30m?: number;
  structural_stop_daily?: number;
  target_price?: number;
  account_equity?: number;
  account_currency?: string;
  fx_to_account?: number;
  risk_budget_pct?: number;
  slot_risk_share?: number;
  max_margin_pct?: number;
  max_leverage?: number;
  horizon_days?: number;
  has_l1_l2?: boolean;
  pending_verifications?: number;
  thesis_falsified?: boolean;
  pair_trade?: boolean;
  pair_leg_verified?: boolean;
  pair_leg_symbol?: string;
  hedge_only?: boolean;
  min_rr?: number;
  alignment_status?: string;
  research_direction_bias?: string;
  archive_market?: string;
}

export type CrowdingAssessment = "underpriced" | "fair" | "crowded" | "unknown";

export interface LeadingKpiItem {
  name: string;
  current_baseline: string;
  expected_trajectory: string;
  falsification_threshold: string;
  cadence: string;
}

export interface ExpectationGap {
  priced_in_consensus: string;
  our_variant_view: string;
  active_false_assumption?: string;
  crowding_assessment: CrowdingAssessment;
  leading_kpis: LeadingKpiItem[];
}

export interface ExpectationGapSummary {
  crowding_assessment?: CrowdingAssessment | string;
  priced_in_consensus?: string;
  our_variant_view?: string;
  active_false_assumption?: string;
  leading_kpis_count?: number;
  has_expectation_gap?: boolean;
  [k: string]: unknown;
}

export interface OffensiveCampaignStage {
  stage: "pilot" | "breakeven_pyramid" | "main_wave_handover" | string;
  actionable?: boolean;
  title: string;
  trigger_r: number;
  trigger_price: number | null;
  recommended_qty: number;
  stop_price: number | null;
  principal_risk_amount: number;
  rule_summary: string;
}

export interface OffensiveCampaign {
  campaign_1r_amount: number;
  unit_1r_price_distance: number;
  full_pilot_qty: number;
  full_pilot_risk_amount: number;
  split_pilot_qty: number;
  breakeven_trigger_price: number | null;
  pyramid_trigger_price: number | null;
  main_wave_trigger_price: number | null;
  prior_profit_cushion_at_pyramid: number;
  added_giveback_cap_amount: number;
  added_leg_giveback_amount: number;
  new_open_risk: number;
  max_zero_risk_add_qty: number;
  post_add_total_qty: number;
  post_add_breakeven_stop: number | null;
  initial_main_wave_stop: number | null;
  stages: OffensiveCampaignStage[];
}

export interface FourQuadrantGate {
  decision: string;
  actionable: boolean;
  direction?: string;
  asset_class?: string;
  research_direction?: string | null;
  direction_aligned?: boolean | null;
  reason?: string;
  reasons?: string[];
  warnings?: string[];
  expectation_gap_summary?: ExpectationGapSummary | null;
  checks?: Record<string, unknown>;
}

export interface ExpressionAndCarry {
  asset_class?: string;
  direction?: string;
  vetoed?: boolean;
  curve_data_status?: string;
  curve_data_warning?: string | null;
  curve_structure?: string | null;
  divergence_regime?: string | null;
  annualized_carry_pct?: number | null;
  near_annualized_carry_pct?: number | null;
  curve_annualized_carry_pct?: number | null;
  holding_horizon_days?: number;
  horizon_carry_pct?: number | null;
  near_horizon_carry_pct?: number | null;
  curve_horizon_carry_pct?: number | null;
  carry_adjusted_rr_ratio?: number | null;
  carry_adjusted_rr_ratio_raw?: number | null;
  curve_carry_adjusted_rr_ratio?: number | null;
  curve_carry_adjusted_rr_ratio_raw?: number | null;
  near_carry_stress_rr_ratio?: number | null;
  near_carry_stress_rr_ratio_raw?: number | null;
  expression_recommendation?: string | null;
  contract_guidance?: string | null;
  monitoring_points?: string[];
  warnings?: string[];
  front_contract?: string | null;
  far_contract?: string | null;
}

export interface Tranche {
  tranche_index: number;
  weight: number;
  lots?: number;
  quantity: number;
  quantity_str?: string;
  risk_amount: number;
  notional_account?: number;
  rule: string;
}

export interface PositionPlan {
  symbol: string;
  asset_class?: string;
  direction?: string;
  account_currency?: string;
  quote_currency?: string;
  fx_to_account?: number | null;
  stop_source?: string | null;
  stop_timeframe?: string | null;
  equity_source?: string | null;
  contract_spec?: Dict;
  entry_price?: number | null;
  tactical_stop_30m?: number | null;
  structural_stop_daily?: number | null;
  target_price?: number | null;
  stop_distance_30m_pct?: number | null;
  account_equity?: number;
  risk_budget_pct?: number;
  risk_budget_amount?: number;
  total_lots?: number;
  total_quantity?: number;
  total_quantity_str?: string;
  sizing_binding_constraint?: string;
  within_capital_limits?: boolean;
  oversized_single_lot?: boolean;
  actual_risk_amount?: number;
  actual_risk_pct?: number;
  notional_value_account?: number;
  estimated_margin_account?: number;
  margin_pct_of_equity?: number;
  max_margin_pct?: number;
  max_leverage?: number | null;
  rr_ratio?: number | null;
  rr_ratio_raw?: number | null;
  carry_adjusted_rr_ratio?: number | null;
  carry_adjusted_rr_ratio_raw?: number | null;
  expected_move_pct?: number | null;
  daily_structural_risk_amount?: number | null;
  daily_vs_30m_risk_ratio?: number | null;
  noise_risk_saved_amount?: number | null;
  tranches?: Tranche[];
  offensive_campaign?: OffensiveCampaign | null;
  warnings?: string[];
}

export interface TradePlanResponse {
  four_quadrant_gate: FourQuadrantGate;
  expression_and_carry: ExpressionAndCarry;
  position_plan: PositionPlan;
  equity_source?: string | null;
  stop_source?: string | null;
  stop_timeframe?: string | null;
  live_warnings?: string[];
  research_direction_bias?: string | null;
  expectation_gap_summary?: ExpectationGapSummary | null;
  archive_context?: {
    exists?: boolean;
    market?: string | null;
    status?: string | null;
    direction_bias?: string | null;
    layer1_drivers?: { primary?: string; secondary?: string } | null;
    has_l1_l2?: boolean;
  } | null;
}

/* ---------------- Research archive ---------------- */
export type ArchiveStatus = "holding" | "watchlist" | "closed" | "archived" | string;

export interface ArchiveListItem {
  market: string;
  symbol: string;
  name?: string;
  status: ArchiveStatus;
  direction_bias?: string | null;
  revision: number;
  updated_at_utc?: string | null;
  archive_dir?: string;
}

export interface TriggerVerification {
  method: "ai_web" | "manual" | string;
  status: "clear" | "fired" | "uncertain" | string;
  observed?: number | string | boolean | null;
  observed_text?: string;
  summary?: string;
  evidence_tier?: "L1" | "L2" | "L3" | "L4" | string;
  source_title?: string;
  source_url?: string;
  verified_at_utc?: string;
  ttl_days?: number;
}

export interface ArchiveTrigger {
  id?: string;
  category?: string;
  kind?: string;
  evaluation_mode?: "auto" | "ai_web" | "manual" | string;
  verification_ttl_days?: number;
  verification?: TriggerVerification | null;
  last_checked_at?: string | null;
  last_value?: unknown;
  metric?: string;
  operator?: string;
  threshold?: number | string | null;
  action?: string;
  status?: string;
  description?: string;
  [k: string]: unknown;
}

export interface ArchiveState {
  schema_version?: number;
  revision: number;
  instrument?: {
    market?: string;
    symbol?: string;
    name?: string;
    asset_class?: string;
    subtype?: string;
  };
  status: ArchiveStatus;
  direction_bias?: string | null;
  confidence?: "low" | "medium" | "high" | number | null;
  layer1_drivers?: { primary?: string; secondary?: string };
  thesis_summary?: string;
  expectation_gap?: ExpectationGap | null;
  chanlun_anchors?: Dict;
  valuation_or_balance?: Dict;
  triggers?: ArchiveTrigger[];
  pending_verifications?: unknown[];
  events?: { date: string; title: string; [k: string]: unknown }[];
  updated_at_utc?: string;
  [k: string]: unknown;
}

export interface EvidenceItem {
  id?: string;
  metric?: string;
  value?: unknown;
  unit?: string;
  period?: string;
  basis?: string;
  kind?: string;
  level?: "L1" | "L2" | "L3" | "L4" | string;
  published_at?: string;
  fetched_at?: string;
  source_url?: string;
  source_locator?: string;
  note?: string;
  summary?: string;
  [k: string]: unknown;
}

export interface TriggerServerEvaluation {
  is_auto?: boolean;
  evaluated?: boolean;
  fired?: boolean;
  verification_stale?: boolean;
  verification_status?: string | null;
  error?: string | null;
}

export interface ArchiveDetail {
  market: string;
  symbol: string;
  asset_class?: string;
  state: ArchiveState;
  evidence_count: number;
  recent_evidence: EvidenceItem[];
  thesis_md: string;
  trigger_evaluations?: Record<string, TriggerServerEvaluation>;
}

export interface ArchiveInitBody {
  symbol: string;
  market?: string;
  name?: string;
  subtype?: string;
  thesis_summary?: string;
  primary_driver?: string;
  secondary_driver?: string;
  direction_bias?: "long" | "short" | "neutral" | "pair" | string;
  layer1_primary?: string;
  layer1_secondary?: string;
  confidence?: "low" | "medium" | "high" | number;
}

export interface ResearchDataResponse {
  symbol: string;
  asset_class: string;
  fetched_at_utc?: string;
  fundamentals_and_supply?: Dict;
  macro_dual_core?: Dict;
  sources_status?: Record<string, unknown>;
  [k: string]: unknown;
}

/* ---------------- Universes & tasks (matches backend/tasks.py) ---------------- */
export interface UniversePool {
  description?: string;
  symbols: string[];
}

export interface ScanRow {
  market: string;
  symbol: string;
  asset_class?: string | null;
  as_of_bar?: string | null;
  bar_is_closed?: boolean | null;
  close?: number | null;
  "ret_5d_%"?: number | null;
  "ret_20d_%"?: number | null;
  "ret_60d_%"?: number | null;
  "atr_%"?: number | null;
  signal_tier?: string | null;
  signal_direction?: string | null;
  signal_type?: string | null;
  signal_confirmed?: boolean | null;
  daily_structure?: string | null;
  daily_zs_level?: string | null;
  daily_zs_level_label?: string | null;
  daily_zs_count?: number | null;
  daily_zs?: [number, number] | null;
  pos_vs_zs?: string | null;
  daily_fractal?: string | null;
  daily_momentum?: string | null;
  momentum_reliable?: boolean | null;
  quality_grade?: "good" | "caution" | "degraded" | string | null;
  quality_warnings?: string[];
  quality_notes?: string[];
  cache_status?: string | null;
  action_bias?: string | null;
  signals?: string[];
  error?: string;
}

export type TaskKind =
  | "scan"
  | "research_refresh"
  | "research-refresh"
  | "deep_research"
  | "sentinel"
  | "trigger_verify"
  | "macro_compass"
  | string;
export type TaskStatus = "queued" | "running" | "completed" | "failed" | "cancelled" | string;

export type DeepResearchMode = "standard" | "adversarial";
export type DeepResearchEngine = "claude" | "codex";

export interface ResearchEngineInfo {
  id: DeepResearchEngine;
  label: string;
  description: string;
  available: boolean;
  binary?: string | null;
}

export interface ResearchEnginesResponse {
  engines: ResearchEngineInfo[];
  default_engine: DeepResearchEngine | null;
  any_available: boolean;
  adversarial_cross_model: boolean;
}

export interface DeepResearchRequest {
  symbol: string;
  market?: string | null;
  mode?: DeepResearchMode;
  engine?: DeepResearchEngine;
  focus_prompt?: string;
  include_macro?: boolean;
}

export interface TaskProgress {
  done: number;
  total: number | null;
  symbol?: string;
}

export interface TaskEventEnvelope {
  seq?: number;
  type?: string;
  ts?: string;
  data?: {
    message?: string;
    stage?: string;
    done?: number;
    total?: number | null;
    symbol?: string;
    market?: string;
    index?: number;
    row?: ScanRow;
    result?: unknown;
    [k: string]: unknown;
  };
  /* Flat fallbacks */
  message?: string;
  progress?: number | TaskProgress;
  row?: ScanRow;
  result?: unknown;
  status?: TaskStatus;
}

export interface TaskRecord {
  id: string;
  task_id?: string;
  kind: TaskKind;
  status: TaskStatus;
  params?: Dict;
  created_at?: string;
  started_at?: string | null;
  finished_at?: string | null;
  progress?: TaskProgress | number | null;
  event_count?: number;
  error?: string | null;
  result?: unknown;
  events?: TaskEventEnvelope[];
}

export interface WarehouseSummary {
  db_path: string;
  db_size_bytes: number;
  series_count: number;
  total_ohlcv_bars: number;
  scan_runs_count: number;
  sentinel_runs_count: number;
  research_snapshots_count: number;
  quality_counts: Record<string, number>;
  flagged_series: {
    series_id: string;
    symbol: string;
    asset_class: string;
    interval: string;
    quality_grade: string;
    as_of_bar?: string | null;
    last_synced_at_utc?: string;
    warnings?: string[];
    notes?: string[];
  }[];
}

export interface CompassScanContext {
  run_id?: string;
  direction_id?: string;
  direction_title?: string;
  direction: "long" | "short" | "pair";
  value_chain_focus?: string;
  expected_directions: Record<string, "long" | "short">;
}

export interface PersistedScanRun {
  run_id: string;
  task_id?: string | null;
  created_at_utc: string;
  finished_at_utc: string;
  status: string;
  universes: string[];
  symbols: string[];
  period: string;
  total_count: number;
  error_count: number;
  degraded_count: number;
  actionable_count: number;
  compass_context?: CompassScanContext | null;
  rows?: ScanRow[];
}

/* ---------------- Layer 1 Top-Down Strategic Compass ---------------- */
export interface MacroHeadlineMetric {
  key: string;
  label: string;
  value: number | null;
  unit: string;
  delta?: number | null;
  delta_unit?: string;
  as_of?: string | null;
  source?: string;
}

export interface MacroRegimeTag {
  label: string;
  tone: "good" | "warning" | "critical" | "neutral" | string;
}

export interface CrossAssetAnchorChanlunHint {
  direction: "long" | "short" | "neutral" | "unknown" | string;
  confirmed: boolean;
  zd: number | null;
  zg: number | null;
  shield_state:
    | "bullish_shield_intact"
    | "high_sell_above_zd_watch"
    | "below_zd_breakdown"
    | "unknown_structure"
    | string;
}

export interface CrossAssetAnchorItem {
  symbol: string;
  name: string;
  group: string;
  group_label: string;
  tier?: "macro_core" | "sector_leader" | string;
  status: "ok" | "unavailable" | string;
  last: number | null;
  ret_5d_pct: number | null;
  ret_20d_pct: number | null;
  ret_60d_pct: number | null;
  range_pos_6m_pct?: number | null;
  chanlun_hint?: CrossAssetAnchorChanlunHint | null;
  as_of?: string | null;
  stale_fallback?: boolean;
}

export interface CompassTapeMoverItem {
  symbol: string;
  name: string;
  group?: string;
  last: number | null;
  ret_5d_pct: number | null;
  ret_20d_pct: number | null;
  ret_60d_pct: number | null;
  driver_window?: "20D" | "60D" | string;
  driver_ret_pct?: number | null;
  as_of?: string | null;
}

export interface CompassTapeMovers {
  top_losers: CompassTapeMoverItem[];
  top_gainers: CompassTapeMoverItem[];
  regime_breadth: {
    total_available: number;
    declining_20d_count: number;
    advancing_20d_count: number;
    severe_drawdown_count: number;
    strong_rally_count: number;
    breadth_label: string;
    scope?: "macro_core" | "all" | string;
  };
}

export interface PolymarketOutcomeItem {
  label: string;
  question?: string;
  prob_pct: number;
  chg_1d_pp?: number | null;
  chg_7d_pp?: number | null;
  volume_usd?: number | null;
  volume_24h_usd?: number | null;
  liquidity_usd?: number | null;
  end_date?: string | null;
  accepting_orders?: boolean;
}

export interface PolymarketEventItem {
  id: string;
  category: "macro_rates" | "trade_tariffs" | "geopolitics" | string;
  category_label: string;
  title: string;
  slug?: string;
  url?: string;
  end_date?: string | null;
  leading_end_date?: string | null;
  end_date_passed?: boolean;
  accepting_orders?: boolean;
  market_type: "binary" | "multi" | "date_ladder" | string;
  volume_24h_usd?: number | null;
  volume_total_usd?: number | null;
  liquidity_usd?: number | null;
  leading_option: string;
  leading_prob_pct: number;
  leading_chg_1d_pp?: number | null;
  leading_chg_7d_pp?: number | null;
  consensus_band?: "consensus" | "contested" | "tail_risk" | "ladder" | string;
  priced_in_band?: "consensus" | "contested" | "tail_risk" | "ladder" | string;
  stale_fallback?: boolean;
  top_outcomes: PolymarketOutcomeItem[];
}

export interface PolymarketMacroOdds {
  status: "ok" | "partial" | "stale" | "error" | string;
  source?: string;
  fetched_at_utc?: string | null;
  last_good_at_utc?: string | null;
  total_events?: number;
  categories_ok?: number;
  categories_total?: number;
  stale_categories?: string[];
  stale_fallback?: boolean;
  headline_events?: PolymarketEventItem[];
  events?: PolymarketEventItem[];
  error?: string;
}

export interface CftcCrowdingBenchmarkItem {
  symbol: string;
  label: string;
  report_type?: string;
  cohort?: string;
  latest_date?: string | null;
  age_days?: number | null;
  is_stale?: boolean;
  weeks_observed?: number;
  net_contracts?: number | null;
  net_pct_oi?: number | null;
  percentile_52w?: number | null;
  crowding_state?:
    | "crowded_long"
    | "crowded_short"
    | "short_covering_extreme"
    | "long_washout_extreme"
    | "neutral"
    | "insufficient_history"
    | string;
  pair_inverted?: boolean;
}

export interface CftcCrowdingOverview {
  status: string;
  source?: string;
  latest_report_date?: string | null;
  window_weeks?: number;
  benchmarks_ok?: number;
  benchmarks_total?: number;
  stale_fallback?: boolean;
  crowded_long?: CftcCrowdingBenchmarkItem[];
  crowded_short?: CftcCrowdingBenchmarkItem[];
  stale_symbols?: string[];
  items?: CftcCrowdingBenchmarkItem[];
  error?: string;
}

export interface UsBreadthMetrics {
  status: "ok" | "error" | string;
  sample_size?: number;
  above_sma20_pct?: number | null;
  above_sma50_pct?: number | null;
  above_sma200_pct?: number | null;
  state?: "overheated" | "washout" | "healthy_uptrend" | "weak_downtrend" | "neutral_mixed" | string;
  threshold_notes?: string;
  error?: string;
}

export interface AaiiSentimentMetrics {
  status: "ok" | "error" | string;
  reported_date?: string | null;
  bullish_pct?: number | null;
  neutral_pct?: number | null;
  bearish_pct?: number | null;
  bull_bear_spread_pp?: number | null;
  prev_week_spread_pp?: number | null;
  state?: string;
  error?: string;
}

export interface CnnFearGreedMetrics {
  status: "ok" | "error" | string;
  score?: number | null;
  rating?: string | null;
  previous_close?: number | null;
  previous_1_week?: number | null;
  previous_1_month?: number | null;
  one_week_ago?: number | null;
  one_month_ago?: number | null;
  one_year_ago?: number | null;
  as_of?: string | null;
  timestamp?: string | null;
  error?: string;
}

export interface UsValuationEtfItem {
  symbol: string;
  name: string;
  status: "ok" | "error" | string;
  price?: number | null;
  trailing_pe?: number | null;
  earnings_yield_pct?: number | null;
  dividend_yield_pct?: number | null;
  sma200?: number | null;
  vs_sma200_pct?: number | null;
  pct_from_52w_high?: number | null;
  error?: string;
}

export interface UsEquityValuation {
  status: "ok" | "partial" | "error" | string;
  source?: string;
  etfs?: UsValuationEtfItem[];
  spy_pe?: number | null;
  qqq_pe?: number | null;
  rsp_pe?: number | null;
  iwm_pe?: number | null;
  spy_earnings_yield_pct?: number | null;
  nominal_10y_pct?: number | null;
  real_yield_10y_pct?: number | null;
  nominal_erp_pp?: number | null;
  real_yield_gap_pp?: number | null;
  spy_rsp_pe_spread?: number | null;
  top500_median_ttm_pe?: number | null;
  allocation_zone?: "deep_value_accumulate" | "neutral_dca" | "expensive_slowdown" | "unavailable" | string;
  allocation_zone_label?: string;
  allocation_note?: string;
}

export interface UsSentimentBreadth {
  status: "ok" | "partial" | "stale" | "error" | string;
  fetched_at_utc?: string | null;
  last_good_at_utc?: string | null;
  stale_fallback?: boolean;
  composite_state?:
    | "extreme_greed_overheated"
    | "extreme_fear_washout"
    | "fear_cautious"
    | "optimistic"
    | "neutral"
    | "unavailable"
    | string;
  guidance?: string;
  breadth?: UsBreadthMetrics;
  aaii?: AaiiSentimentMetrics;
  cnn_fear_greed?: CnnFearGreedMetrics;
  valuation?: UsEquityValuation;
  error?: string;
}

export interface RegimeSignalLight {
  id: "us_rates_credit" | "volatility_breadth" | "derivatives_crowding" | "china_cycle" | string;
  label: string;
  level: "green" | "amber" | "red" | "neutral" | string;
  tag: string;
  metric: string;
}

export interface CompassMacroOverview {
  fetched_at_utc: string;
  cache_hit?: boolean;
  sources_status: Record<string, string>;
  stale_sources?: Record<string, { last_good_at_utc?: string | null; error?: string }>;
  regime_tags: MacroRegimeTag[];
  regime_signal_lights?: RegimeSignalLight[];
  headline_metrics: MacroHeadlineMetric[];
  anchors?: {
    status: string;
    ok_count?: number;
    total?: number;
    items: CrossAssetAnchorItem[];
  };
  tape_movers?: CompassTapeMovers;
  polymarket_odds?: PolymarketMacroOdds;
  cftc_crowding?: CftcCrowdingOverview;
  us_sentiment_breadth?: UsSentimentBreadth;
}

export interface CompassDriverItem {
  dimension: string;
  summary: string;
}

export interface CompassLeaderItem {
  symbol: string;
  asset_class?: string;
  name: string;
  leg: "long" | "short";
  role: "sole_leader" | "co_leader" | string;
  reason: string;
}

export interface CompassEvidenceItem {
  fact: string;
  level: "L1" | "L2" | "L3" | "L4" | string;
  date?: string;
  source?: string;
  url?: string;
  verification_status?: string;
}

export interface CompassConstitutionalFlag {
  code: string;
  article: string;
  severity: "warning" | "reject" | string;
  action?: string;
  message: string;
}

export interface CompassConstitutionalAudit {
  enforced: boolean;
  diagnostics_attached: boolean;
  rejected_count: number;
  rejected_reasons?: string[];
  flagged_cards_count: number;
  conviction_caps_applied: number;
}

export interface CompassFactorConcentrationItem {
  factor_id: string;
  label: string;
  direction: string;
  count: number;
  share_pct?: number;
  card_ids: string[];
  card_titles: string[];
}

export interface CompassFactorConcentration {
  concentrated: boolean;
  directional_cards_count: number;
  hedged_pair_count?: number;
  dominant_factors: CompassFactorConcentrationItem[];
  warnings: string[];
}

export interface CompassDirectionCard {
  id: string;
  rank: number;
  title: string;
  direction: "long" | "short" | "pair";
  cycle_stage?: "stage1_inflection" | "stage2_continuation" | "stage3_crowded" | string;
  horizon: string;
  conviction: "high" | "medium" | string;
  asset_scope: string;
  primary_driver: CompassDriverItem;
  secondary_driver: CompassDriverItem;
  thesis: string;
  card_headline_gap?: string;
  priced_in_already?: string;
  unpriced_gap?: string;
  execution_posture?: string;
  value_chain_focus?: string;
  long_leg_sector?: string;
  short_leg_sector?: string;
  sector_keywords?: string[];
  reference_anchors?: string[];
  key_catalyst: string;
  invalidation: string;
  invalidation_short?: string;
  recommended_universes: string[];
  is_new_theme: boolean;
  suggested_pool_name: string;
  suggested_pool_description: string;
  portfolio_overlap?: string[];
  leaders: CompassLeaderItem[];
  evidence: CompassEvidenceItem[];
  constitutional_flags?: CompassConstitutionalFlag[];
}

export interface CompassAvoidSectorItem {
  sector: string;
  reason: string;
  derived_strategy?: string;
  short_proxy_possible?: boolean;
  short_proxy_hint?: string;
}

export interface CompassDomainCoverageItem {
  status: "selected" | "watchlist" | "abstained" | string;
  summary: string;
}

export interface CompassDomainCoverage {
  us_equities?: CompassDomainCoverageItem;
  commodities?: CompassDomainCoverageItem;
  fx_crypto?: CompassDomainCoverageItem;
  a_shares?: CompassDomainCoverageItem;
}

export interface CompassResultPayload {
  regime_title: string;
  regime_summary: string;
  macro_signals?: {
    us_macro?: string;
    china_macro?: string;
    geopolitics_supply?: string;
    tech_industry?: string;
  };
  avoid_sectors?: CompassAvoidSectorItem[];
  directions: CompassDirectionCard[];
  abstained?: boolean;
  abstain_reason?: string;
  domain_coverage?: CompassDomainCoverage;
  red_team_rejected_summary?: string[];
  pipeline_mode?: string;
  self_verification?: {
    pipeline_mode?: string;
    all_gates_passed?: boolean;
  };
  risk_warnings?: string[];
  factor_concentration?: CompassFactorConcentration;
  constitutional_audit?: CompassConstitutionalAudit;
  generated_at_utc?: string;
  engine?: string;
  effort?: string;
  focus_prompt?: string;
}

export interface CompassLogOpportunityBody {
  kind: "l1_direction_call" | "l1_abstention";
  card_id?: string | null;
  symbol?: string | null;
  direction?: "long" | "short" | null;
  anchor_price?: number | null;
  planned_stop_price?: number | null;
  note?: string;
}

export interface CompassLogOpportunityResponse {
  opportunity: ShadowOpportunity;
  idempotent_replay?: boolean;
  run_id: string;
  card_id?: string | null;
  stop_is_proxy?: boolean;
}

export interface CompassRunSummary {
  run_id: string;
  task_id?: string | null;
  created_at_utc: string;
  finished_at_utc: string;
  status: string;
  engine: string;
  effort?: string;
  focus_prompt?: string;
  regime_title: string;
  directions_count: number;
}

export interface CompassLoggedOpportunities {
  abstention_id?: string | null;
  cards: Record<string, string>;
}

export interface CompassRunRecord extends CompassRunSummary {
  result: CompassResultPayload;
  logged_opportunities?: CompassLoggedOpportunities;
}

export interface CompassLatestResponse {
  latest: CompassRunRecord | null;
  history: CompassRunSummary[];
  active_task: TaskRecord | null;
}

export interface MacroCompassRequest {
  engine?: DeepResearchEngine | "";
  effort?: "low" | "medium" | "high";
  focus_scopes?: string[];
  focus_prompt?: string;
  refresh_macro?: boolean;
}

/* ---------------- Three-Ring Self-Evolving Investment System ---------------- */
export type EvolutionLayer = "L1" | "L2" | "L3" | "L4";

export interface L0Invariant {
  id: string;
  title: string;
  rule: string;
  enforcement: string;
}

export interface L0SurvivalGates {
  overall_passed: boolean;
  status: "pass" | "caution" | "breach";
  max_drawdown_pct: number;
  max_drawdown_limit_pct: number;
  max_drawdown_hard_limit_pct: number;
  trap_blowup_count: number;
  trap_blowup_rate_pct: number;
  discipline_breach_count: number;
  concentration_ok: boolean;
  veto_reasons: string[];
}

export interface EvolutionNorthStar {
  closed_trades_count: number;
  expectancy_r: number | null;
  payoff_ratio_r: number | null;
  target_payoff_ratio_r: number;
  win_rate_pct: number | null;
  total_realized_r: number;
  avg_win_r: number | null;
  avg_loss_r_abs: number | null;
  multi_r_winners_count: number;
  top_20pct_profit_share_pct: number | null;
  sample_tier: "insufficient" | "emerging" | "reliable";
}

export interface EvolutionLayerMetrics {
  l1: {
    direction_calls_total: number;
    direction_calls_resolved_90d: number;
    avg_return_30d_pct: number | null;
    avg_return_90d_pct: number | null;
    avg_r_90d: number | null;
    big_move_recall_pct: number | null;
    trap_rate_pct: number | null;
    abstentions_total: number;
    abstention_loss_avoided_avg_pct: number | null;
    abstention_validation_rate_pct: number | null;
  };
  l2: {
    leader_samples_count: number;
    avg_leader_alpha_30d_pct: number | null;
    avg_leader_alpha_90d_pct: number | null;
    weak_leader_drag_r: number;
    weak_leader_count: number;
  };
  l3: {
    predictions_total: number;
    predictions_resolved_90d: number;
    brier_score_90d: number | null;
    high_conviction_miss_rate_pct: number | null;
    red_team_realization_rate_pct: number | null;
    calibration_buckets: Array<{
      tier: string;
      count: number;
      avg_pred_prob: number | null;
      empirical_hit_rate: number | null;
    }>;
    thesis_falsified_drag_r: number;
    leading_indicator_episodes_count: number;
  };
  l4: {
    capture_ratio_pct: number | null;
    noise_stop_out_rate_pct: number | null;
    pyramided_trades_count: number;
    pyramided_avg_r: number | null;
    single_tranche_avg_r: number | null;
    pyramiding_lift_r: number | null;
    execution_drag_r: number;
    discipline_breach_count: number;
    sentinel_protected_exits_count: number;
  };
}

export interface LayerAttributionRow {
  layer: string;
  label: string;
  trade_count: number;
  total_r: number;
  avg_r: number | null;
  share_of_loss_pct: number | null;
}

export interface EvolutionRingStatus {
  inner_last_backfill_at_utc: string | null;
  inner_total_runs: number;
  middle_active_episodes: number;
  middle_total_recalls: number;
  outer_pending_proposals: number;
  outer_applied_overrides: number;
}

export interface ActiveParameterOverride {
  value: unknown;
  source: "applied_proposal" | "default" | string;
  label?: string;
  layer?: string;
  proposal_id?: string | null;
  min_value?: number;
  max_value?: number;
  default_value?: unknown;
}

export type BackfillErrorItem =
  | string
  | {
      symbol?: string;
      kind?: string;
      id?: string;
      error?: string;
    };

export interface EvolutionScorecardResponse {
  generated_at_utc: string;
  l0_invariants: L0Invariant[];
  l0_survival_gates: L0SurvivalGates;
  north_star: EvolutionNorthStar;
  layers: EvolutionLayerMetrics;
  attribution_by_layer: LayerAttributionRow[];
  ring_status: EvolutionRingStatus;
  active_parameter_overrides?: Record<string, ActiveParameterOverride>;
}

export interface BackfillRunRecord {
  run_id: string;
  started_at_utc?: string;
  finished_at_utc?: string;
  created_at_utc?: string;
  dry_run?: boolean;
  status?: string;
  opportunities_scanned?: number;
  opportunities_updated?: number;
  l3_predictions_scanned?: number;
  l3_predictions_updated?: number;
  errors_count?: number;
  errors?: BackfillErrorItem[];
  summary?: string;
  [k: string]: unknown;
}

export interface L3PredictionRecord {
  prediction_id: string;
  symbol: string;
  market?: string;
  direction_bias?: string;
  confidence_tier?: string;
  predicted_prob?: number | null;
  anchor_price?: number | null;
  target_horizon_days?: number | null;
  return_30d_pct?: number | null;
  return_90d_pct?: number | null;
  return_180d_pct?: number | null;
  outcome_hit_90d?: boolean | null;
  brier_score_90d?: number | null;
  red_team_realized?: boolean | null;
  thesis_summary?: string;
  created_at_utc?: string;
  resolved_at_utc?: string | null;
  [k: string]: unknown;
}

export interface EpisodicMemoryCase {
  episode_id: string;
  layer: EvolutionLayer | string;
  case_type: string;
  asset_class?: string;
  sector_theme?: string;
  direction_bias?: string;
  regime_tags?: string[];
  title: string;
  pattern_summary: string;
  lesson_rule: string;
  leading_indicators?: string[];
  anti_pattern?: string;
  source_symbol?: string | null;
  source_ref?: string | null;
  recall_count?: number;
  active: boolean;
  created_at_utc?: string;
  updated_at_utc?: string;
  [k: string]: unknown;
}

export interface CreateEpisodeBody {
  layer: EvolutionLayer;
  case_type: string;
  asset_class?: string;
  sector_theme?: string;
  direction_bias?: string;
  regime_tags?: string[];
  title: string;
  pattern_summary: string;
  lesson_rule: string;
  leading_indicators?: string[];
  anti_pattern?: string;
  source_symbol?: string;
  source_ref?: string;
  active?: boolean;
}

export interface UpdateEpisodeBody {
  active?: boolean;
  title?: string;
  pattern_summary?: string;
  lesson_rule?: string;
  leading_indicators?: string[];
  anti_pattern?: string;
  regime_tags?: string[];
}

export interface RetrieveEpisodesBody {
  mode: "l1" | "l3";
  asset_class?: string;
  sector_theme?: string;
  direction_bias?: string;
  regime_preset?: string;
}

export interface ParameterBoundSpec {
  key?: string;
  label?: string;
  target_layer?: string;
  layer?: string;
  default_value: unknown;
  min_value?: number | null;
  max_value?: number | null;
  unit?: string;
  description?: string;
  [k: string]: unknown;
}

export interface BlindSpotCandidate {
  id?: string;
  blind_spot_id?: string;
  target_layer: string;
  severity?: "high" | "medium" | "low" | string;
  title: string;
  evidence_summary: string;
  suggested_parameter?: string | null;
  suggested_value?: unknown;
  suggested_action?: string;
  metric_snapshot?: Dict;
  [k: string]: unknown;
}

export interface EvolutionProposal {
  proposal_id: string;
  target_layer: EvolutionLayer | string;
  proposal_type?: string;
  title: string;
  rationale: string;
  parameter_key?: string | null;
  current_value?: unknown;
  proposed_value?: unknown;
  expected_impact?: string;
  status: "draft" | "pending" | "verified" | "approved" | "applied" | "rejected" | "rolled_back" | string;
  verification_status?: "pending" | "passed" | "failed" | "warning" | string | null;
  verification_report?: Dict | null;
  reviewer_note?: string | null;
  created_at_utc?: string;
  updated_at_utc?: string;
  applied_at_utc?: string | null;
  [k: string]: unknown;
}

export interface CreateProposalBody {
  target_layer: EvolutionLayer;
  category?: "l4_geometry" | "l3_indicator" | "l2_filter" | "l1_diagnostic" | "episodic_distillation" | string;
  proposal_type?: string;
  title: string;
  rationale: string;
  parameter_key?: string;
  proposed_value?: unknown;
  expected_impact?: string;
}

export interface ProposalDecisionBody {
  action: "approve" | "reject" | "apply" | "rollback";
  reviewer_note?: string;
  force_override?: boolean;
}

export interface WalkforwardMetricsSummary {
  trades_taken?: number;
  trades_filtered?: number;
  expectancy_r?: number | null;
  total_r?: number | null;
  payoff_ratio_r?: number | null;
  avg_return_pct?: number | null;
  total_return_pct?: number | null;
  avg_win_pct?: number | null;
  avg_loss_pct_abs?: number | null;
  payoff_ratio_pct?: number | null;
  max_drawdown_pct?: number | null;
  avg_hold_days?: number | null;
  capital_utilization_pct?: number | null;
  portfolio_cagr_pct?: number | null;
  portfolio_max_drawdown_pct?: number | null;
  win_rate_pct?: number | null;
  avg_win_r?: number | null;
  avg_loss_r_abs?: number | null;
  multi_r_winners_count?: number;
  top_20pct_profit_share_pct?: number | null;
  max_drawdown_r?: number | null;
  capture_ratio_pct?: number | null;
  shaken_out_rate_pct?: number | null;
  pyramided_avg_r?: number | null;
  single_tranche_avg_r?: number | null;
  [k: string]: unknown;
}

export interface WalkforwardGateCheck {
  name: string;
  passed: boolean;
  detail: string;
}

export interface WalkforwardCandidateRow {
  parameter_key: string;
  label?: string;
  baseline_value: unknown;
  proposed_value: unknown;
  split_cutoff_date?: string;
  total_signals?: number;
  baseline_is_metrics?: WalkforwardMetricsSummary;
  baseline_oos_metrics?: WalkforwardMetricsSummary;
  is_metrics?: WalkforwardMetricsSummary;
  oos_metrics?: WalkforwardMetricsSummary;
  is_delta_expectancy_r?: number | null;
  oos_delta_expectancy_r?: number | null;
  oos_delta_max_dd_r?: number | null;
  is_delta_return_pct?: number | null;
  oos_delta_return_pct?: number | null;
  oos_delta_max_dd_pct?: number | null;
  oos_bootstrap_win_prob?: number | null;
  overfit_flag?: boolean;
  gate_passed?: boolean;
  gate_checks?: WalkforwardGateCheck[];
  [k: string]: unknown;
}

export interface WalkforwardRunReport {
  run_id: string;
  started_at_utc?: string;
  completed_at_utc?: string;
  runtime_seconds?: number | null;
  desk_db_path?: string;
  symbols_count?: number;
  asset_class_counts?: Record<string, number>;
  signals_count?: number;
  split_cutoff_date?: string | null;
  baseline?: {
    params?: Record<string, unknown>;
    is_metrics?: WalkforwardMetricsSummary;
    oos_metrics?: WalkforwardMetricsSummary;
  };
  l1_attribution?: {
    l1_aligned_is?: WalkforwardMetricsSummary;
    l1_aligned_oos?: WalkforwardMetricsSummary;
    l1_misaligned_is?: WalkforwardMetricsSummary;
    l1_misaligned_oos?: WalkforwardMetricsSummary;
  };
  candidates_tested?: number;
  winners: WalkforwardCandidateRow[];
  overfit_or_rejected: WalkforwardCandidateRow[];
  candidates: WalkforwardCandidateRow[];
  distilled_episodes_count?: number;
  episodes_persisted?: number;
  proposals_created?: number;
  created_proposal_ids?: string[];
  [k: string]: unknown;
}

export interface SyncCompassResponse {
  sync: {
    runs_scanned: number;
    logged_count: number;
    skipped_count: number;
    errors: Array<Record<string, unknown>>;
  };
  scorecard: EvolutionScorecardResponse;
}

export type ForwardDecisionType = "TRADE" | "NO_TRADE" | "WATCH";
export type ThesisVerdict = "right" | "wrong" | "partial" | "unclear";
export type TimingExecutionVerdict =
  | "right"
  | "too_early"
  | "too_late"
  | "shaken_out"
  | "over_conservative"
  | "disciplined_pass";

export interface DecisionCheckpoint {
  checkpoint_id: string;
  decision_id: string;
  horizon_key: string;
  target_date: string;
  checked_at_utc: string;
  status: string;
  price_at_check: number | null;
  return_pct: number | null;
  mfe_pct: number | null;
  mae_pct: number | null;
  mfe_r: number | null;
  mae_r: number | null;
  hit_entry: boolean;
  hit_stop: boolean;
  hit_target: boolean;
  hit_invalidation: boolean;
  trigger_status: Record<string, unknown>;
  counterfactual_label: string;
  notes: string;
}

export interface ForwardDecision {
  decision_id: string;
  decided_at_utc: string;
  sample_regime: string;
  symbol: string;
  market: string;
  asset_class: string;
  sector_theme: string;
  direction: string;
  decision_type: ForwardDecisionType;
  status: string;
  confidence: string;
  reason_tag: string;
  reason_summary: string;
  frozen_snapshot: Record<string, unknown>;
  recalled_episode_ids: string[];
  pre_decision_stats: Record<string, unknown>;
  linked_position_id: string | null;
  linked_archive_rev: number | null;
  parent_decision_id: string | null;
  counterfactual_verdict: string;
  needs_review: boolean;
  needs_review_reason: string;
  thesis_verdict: ThesisVerdict | null;
  timing_execution_verdict: TimingExecutionVerdict | null;
  review_note: string;
  distilled_episode_id: string | null;
  reviewed_at_utc: string | null;
  realized_r: number | null;
  capture_ratio: number | null;
  rule_generation: string;
  created_at_utc: string;
  updated_at_utc: string;
  checkpoints: DecisionCheckpoint[];
}

export interface EvolutionChallengeItem {
  id: string;
  dimension: "loss" | "idle_opportunity" | "under_capture" | string;
  severity: "fail" | "warn" | string;
  title: string;
  prompt: string;
  linked_proposal_id: string | null;
}

export interface Accountability3D {
  overall_grade: "A" | "B" | "C" | "D" | "F" | string;
  overall_status: "pass" | "warn" | "fail" | string;
  dimensions: {
    loss: {
      status: "pass" | "warn" | "fail" | string;
      cumulative_r: number;
      expectancy_r: number | null;
      resolved_trades: number;
      repeated_same_mistake_count: number;
      diagnosis: string;
    };
    idle_opportunity: {
      status: "pass" | "warn" | "fail" | string;
      opportunity_cost_r: number;
      missed_big_move_count: number;
      triggered_not_taken_count: number;
      active_trades_count: number;
      zero_output_warning: boolean;
      diagnosis: string;
    };
    under_capture: {
      status: "pass" | "warn" | "fail" | string;
      avg_capture_ratio: number | null;
      avg_capture_pct: number | null;
      under_capture_threshold: number;
      under_capture_count: number;
      winning_trades_evaluated: number;
      diagnosis: string;
    };
  };
  diagnoses: string[];
  defect_counts: Record<string, number>;
}

export interface RegimeDriftWarning {
  active: boolean;
  severity: "none" | "warn" | "alert" | string;
  window_size: number;
  resolved_count: number;
  signals: string[];
  summary: string;
}

export interface GenerationComparison {
  current_generation: string;
  generations: Array<{
    generation: string;
    total_decisions: number;
    trade_count: number;
    trade_win_rate_pct: number | null;
    avg_r: number | null;
    avg_capture_pct: number | null;
    missed_count: number;
    opportunity_cost_r: number;
  }>;
  delta_vs_prev: {
    from_generation: string;
    to_generation: string;
    delta_avg_r: number | null;
    delta_win_rate_pct: number | null;
    delta_capture_pct: number | null;
    delta_opportunity_cost_r: number;
  } | null;
}

export interface PendingReviewItem {
  decision_id: string;
  decided_at_utc: string;
  symbol: string;
  market: string;
  sector_theme: string;
  decision_type: ForwardDecisionType;
  direction: string;
  counterfactual_verdict: string;
  needs_review_reason: string;
  urgent: boolean;
  live_return_pct: number | null;
  live_mfe_r: number | null;
  live_mae_r: number | null;
}

export interface DecisionBriefResponse {
  generated_at_utc: string;
  current_rule_generation?: string;
  target: {
    symbol: string;
    market: string;
    asset_class: string;
    sector_theme: string;
    direction: string;
  };
  recalled_episode_ids: string[];
  episodes: Array<{
    episode_id: string;
    layer: string;
    case_type: string;
    title: string;
    sector_theme: string;
    direction: string;
    failure_mode: string;
    lesson_summary: string;
    leading_indicators: string[];
    r_multiple: number | null;
    times_recalled: number;
  }>;
  historical_stats: {
    scope_total_decisions: number;
    symbol_exact_count: number;
    trade_count: number;
    trade_resolved_count: number;
    trade_win_rate_pct: number | null;
    no_trade_count: number;
    correct_restraint_count: number;
    missed_big_move_count: number;
    restraint_accuracy_pct: number | null;
    watch_count: number;
    watch_triggered_not_taken_count: number;
    failure_modes: Record<string, number>;
  };
  recent_decisions: Array<Record<string, unknown>>;
  warnings: string[];
  evolution_challenges?: EvolutionChallengeItem[];
}

export interface DecisionScorecardResponse {
  generated_at_utc: string;
  oos_start_date: string;
  oos_only: boolean;
  current_rule_generation?: string;
  open_evolution_proposals_count?: number;
  total_decisions: number;
  by_type: Record<ForwardDecisionType, number>;
  by_status: Record<string, number>;
  counterfactual_counts: Record<string, number>;
  trade_metrics: {
    total: number;
    wins: number;
    losses: number;
    resolved: number;
    win_rate_pct: number | null;
    avg_r: number | null;
  };
  no_trade_metrics: {
    total: number;
    correct_restraint: number;
    missed_big_move: number;
    inconclusive: number;
    resolved: number;
    restraint_accuracy_pct: number | null;
    missed_rate_pct: number | null;
  };
  watch_metrics: {
    total: number;
    promoted: number;
    triggered_not_taken: number;
    expired: number;
  };
  accountability_3d?: Accountability3D;
  regime_drift_warning?: RegimeDriftWarning;
  generation_comparison?: GenerationComparison;
  attribution_matrix_2d: Record<string, Record<string, number>>;
  feedback_loop_metrics: {
    decisions_with_pre_recall: number;
    pre_recall_coverage_pct: number;
    distilled_episodes_count: number;
    reviewed_count: number;
  };
  pending_review_count: number;
  pending_review_queue: PendingReviewItem[];
}

export interface RecordDecisionBody {
  symbol: string;
  decision_type: ForwardDecisionType;
  direction?: string;
  sector_theme?: string;
  confidence?: string;
  reason_tag?: string;
  reason_summary?: string;
  thesis_summary?: string;
  anchor_price?: number | null;
  planned_entry?: number | null;
  planned_stop?: number | null;
  planned_target?: number | null;
  trigger_conditions?: string[];
  invalidation_conditions?: string[];
  fetch_live?: boolean;
  recalled_episode_ids?: string[] | null;
  pre_decision_stats?: Record<string, unknown> | null;
  evolution_response?: string;
}

export interface ReviewDecisionBody {
  thesis_verdict: ThesisVerdict;
  timing_execution_verdict: TimingExecutionVerdict;
  review_note?: string;
  realized_r?: number | null;
  counterfactual_override?: string | null;
  distill_episode?: boolean;
}



