export type Candidate = {
  rank?: string | number;
  symbol: string;
  pattern?: string;
  candidate_status: string;
  setup_quality_score?: string | number | null;
  latest_price: string | number | null;
  trend_conditions_passed: string | number | null;
  relative_strength: string | number | null;
  relative_strength_percentile?: string | number | null;
  market_regime?: string | null;
  breakout_status: string;
  rejection_reasons: string;
  qualification_reason?: string;
  entry_trigger_status?: string;
  entry_logic?: string; stop_logic?: string; target_logic?: string;
  invalidation_conditions?: string; cost_assumption?: string;
  entry_reference?: string | number | null; stop_loss?: string | number | null;
  entry_range_low?: string | number | null; entry_range_high?: string | number | null;
  target_price?: string | number | null; planned_quantity?: string | number | null;
  risk_budget?: string | number | null; risk_per_share_after_costs?: string | number | null;
  expected_net_reward_risk?: string | number | null; capital_allocation?: string | number | null;
  confidence_pct?: string | number | null; eligible_for_paper?: string | boolean;
  feature_snapshot_json?: string | null;
};

export type Position = {
  id: number;
  symbol: string;
  quantity: number;
  entry_price: number;
  stop_loss: number;
  target_price: number | null;
  opened_on: string;
  status: string;
  mark_price: number | null;
  unrealized_pnl: number | null;
  manual_record_only: boolean;
};

export type Dashboard = {
  swing_universe: { universe_id: string; label: string; constituent_count: number; verified: boolean; retrieved_at_utc: string | null; source_type?: string | null; membership_effective_date?: string | null };
  freshness: {
    status: string;
    expected_session: string;
    latest_data_date: string | null;
    message: string;
    candidates: Candidate[];
  };
  risk_config: {
    total_capital: number;
    max_deployment: number;
    max_risk_per_trade: number;
    max_open_positions: number;
    max_position_value: number;
    holding_sessions: number[];
  };
  watchlist: { symbol: string; added_at: string }[];
  portfolio: Position[];
  database_available: boolean;
  local_only: boolean;
  orders_enabled: boolean;
  telegram_configured: boolean;
};

export type PaperTrade = {
  id: number; symbol: string; quantity: number; entry_price: number;
  stop_loss: number; target_price: number | null; opened_on: string;
  status: 'OPEN' | 'CLOSED'; exit_price: number | null; closed_on: string | null;
  realized_pnl_before_costs: number | null;
};

export type ForwardTrade = {
  id: number | string; symbol: string; signal_date: string; signal_rank: number; confidence_pct: number;
  trading_mode?: 'swing' | 'intraday' | null;
  strategy_version?: string | null; market_regime?: string | null;
  reference_close: number; stop_loss: number; target_price: number | null; status: string;
  quantity: number; entry_date: string | null; entry_price: number | null;
  planned_quantity?: number; entry_fill_status?: string | null; unfilled_quantity?: number | null;
  exit_date: string | null; exit_price: number | null; exit_reason: string | null;
  fees: number | null; slippage: number | null; net_pnl: number | null; gross_pnl_before_costs?: number | null;
  accounting_basis?: string; record_source?: string; signal_date_is_entry_proxy?: boolean;
  possible_duplicate_across_legacy_stores?: boolean;
  possible_duplicate_ids?: string[]; duplicate_conflict_fields?: string[];
  mark_price: number | null; unrealized_pnl: number | null; holding_sessions: number | null;
  risk_profile_version: string | null; risk_profile_status: string | null; risk_tier: string | null;
  risk_budget: number | null; planned_risk: number | null; actual_risk: number | null;
  setup_quality_score: number | null; sector: string | null; correlation_group: string | null;
  dividend_cash: number | null;
};
export type ForwardBook = {
  summary: { sessions_processed: number; queued_trades: number; open_trades: number;
    closed_trades: number; win_rate_percent: number | null; profit_factor: number | string | null; average_win_loss_ratio: number | null;
    max_drawdown_percent: number; net_realized_pnl: number; unrealized_pnl: number; costs_included: boolean; slippage_bps_per_side: number;
    brokerage_assumption: string; live_orders_placed: false; mode: string; risk_profile: string; risk_rejections: number;
    risk_limits: { daily_loss_limit_pct: number; max_drawdown_limit_pct: number; max_entries_per_day: number; minimum_net_reward_risk: number; maximum_holding_sessions: number };
    circuit_breaker: string | null;
    dividend_cash_credited: number; dividend_action_count: number; dividend_coverage_status: string; total_return_verified: false };
  trades: ForwardTrade[]; sessions: { session_date: string; queued: number; opened: number; closed: number }[];
  entry_trigger_observations?: { trade_id: number; symbol: string; observed_at_utc: string; observed_price: number;
    entry_limit: number; trigger: string; fill_status: string; source: string;
    assumed_fill_price?: number | null; filled_quantity?: number | null }[];
  latest_session: string | null; eligible_setups: { id: number; symbol: string; signal_date: string;
    reference_close: number; stop_loss: number; target_price: number; planned_quantity: number;
    confidence_pct: number; relative_strength: number; status: string; risk_profile_version: string | null;
    risk_profile_status: string | null; risk_tier: string | null; risk_budget: number | null;
    actual_risk: number | null; setup_quality_score: number | null; sector: string | null;
    correlation_group: string | null; exit_reason: string | null }[];
};
export type PaperRiskConfig = {
  starting_capital: number; max_deployment: number; max_positions: number; max_position_value: number;
  reduced_risk_pct: number; standard_risk_pct: number; exceptional_risk_pct: number;
  max_risk_per_trade_pct: number; max_aggregate_open_risk_pct: number;
  daily_loss_limit_pct: number; max_drawdown_limit_pct: number; max_entries_per_day: number;
  minimum_net_reward_risk: number; maximum_holding_sessions: number;
  automatic_paper_trading_enabled: boolean;
  allow_live_orders: false; paper_trading_only: true; require_manual_approval: false;
};

export type HistoricalReplay = {
  available: boolean;
  metrics: Record<string, unknown> | null;
  assumptions: Record<string, string>;
  data_manifest?: { universe_scope?: string; coverage_start?: string; coverage_end?: string; performance_start?: string; performance_end?: string };
  trades: Record<string, string>[];
  equity_curve: Record<string, string>[];
  live_orders_placed?: false;
};

export type PaperTradeBook = {
  summary: {
    closed_trades: number; open_trades: number;
    realized_pnl_before_costs: number; win_rate_percent: number | null;
    profit_factor: number | string | null; costs_included: false;
    live_orders_placed: false;
  };
  trades: PaperTrade[];
};

export type StrategyIntelligenceReport = {
  available: boolean;
  baseline_id?: string;
  generated_at?: string;
  performance_window?: { start: string; end: string };
  trade_count?: number;
  baseline_metrics?: Record<string, unknown>;
  diagnostic_summary?: {
    exit_reason_counts: Record<string, number>;
    market_regime_groups: Record<string, { trade_count: number; wins: number; win_rate_pct: number; net_pnl: number }>;
    average_mfe_r: number | null;
    average_mae_r: number | null;
    threshold_touch_counts: Record<string, number>;
    censored_at_test_end: number;
  };
  loss_tag_counts?: Record<string, number>;
  feature_semantics?: Record<string, string | boolean>;
  experiment_status?: string;
  limitations?: string[];
  trades?: {
    symbol: string; signal_date: string; net_pnl: number; exit_reason: string;
    market_regime: string; rs_percentile: number | null; contraction_depths_pct: number[];
    higher_lows: boolean | null; contraction_volume_ratio: number | null;
    breakout_relative_volume: number | null; breakout_close_position: number | null;
    mfe_r: number | null; mae_r: number | null; first_threshold: string;
    loss_tags: string[]; censored_at_test_end: boolean;
  }[];
  live_orders_enabled?: false;
};

export type LiveMarket = {
  available: boolean;
  status: string;
  message?: string;
  provider?: string;
  fetched_at?: string;
  universe_label?: string;
  symbol_count?: number;
  requested_symbol_count?: number;
  live_orders_enabled: false;
  quotes: {
    symbol: string; ltp: number; previous_close?: number | null; change_pct?: number | null;
    volume?: number; average_price?: number | null; open?: number | null; high?: number | null; low?: number | null;
  }[];
};

export type LiveSwingScan = {
  status: string; market_open: boolean; expected_daily_session: string | null;
  universe_id?: string; universe_label?: string; universe_count?: number;
  historical_scan_status: string; historical_scan_message?: string;
  daily_scan_created_at?: string | null; last_historical_sync_at?: string | null;
  daily_scan_refresh?: { status: string; universe_id?: string; started_at?: string | null; completed_at?: string | null;
    expected_session?: string | null; error?: string | null; historical_scan_status?: string; queued_universe_id?: string;
    latest_data_date?: string | null; qualified_candidates?: number };
  subscription_error?: string | null;
  kite_auth?: { configured: boolean; authenticated: boolean };
  setup_count: number; live_orders_enabled: false;
  stream: KiteStreamStatus & { receiving_instruments: number; stale_instruments: number };
  setups: (Candidate & {
    live_price: number | null; previous_close: number | null; change_pct: number | null;
    live_volume: number | null; average_daily_volume_20d: number | null;
    live_volume_ratio_vs_20d_daily_avg: number | null; pivot_price: number | null;
    breakout_level: number | null;
    price_extension_pct: number | null; completed_1m_close_position: number | null;
    completed_1m_close?: number | null; completed_1m_age_seconds?: number | null;
    completed_1m_complete?: boolean; completed_1m_close_at_or_above_trigger?: boolean;
    completed_1m_close_strength_pass?: boolean;
    completed_1m_timestamp: string | null; quote_age_seconds: number | null;
    last_update: string | null; live_status: string; price_state: string;
  })[];
};

export type KiteConnectUrl = { login_url: string; redirect_url: string };

export type KiteHealth = {
  provider: string;
  configured: boolean;
  authenticated: boolean;
  orders_enabled: false;
  instrument_snapshot_count: number;
  latest_instrument_snapshot: string | null;
  historical_archive_available: boolean;
  stream?: KiteStreamStatus;
  sector_classification_status?: string;
  sector_classification_count?: number;
  sector_classification_as_of?: string | null;
  sector_classification_manifest?: string | null;
  sector_correlation_method?: string;
  live_orders_enabled: false;
};

export type KiteStreamStatus = {
  state: string; connected: boolean; subscribed_symbols: number; symbols: string[];
  last_tick_age_seconds: number | null; accepted_tick_count: number; reconnect_count: number;
  last_error: string | null; source: string; mode: string; live_orders_enabled: false; stream_started?: boolean;
};
export type KiteMinuteObservation = {
  symbol: string; instrument_token: number; minute_utc: string;
  open: number; high: number; low: number; close: number; tick_count: number; complete: boolean;
};
export type KiteStreamObservations = {
  current_minute_bars: KiteMinuteObservation[];
  latest_quotes: { symbol: string; last_price: number; age_seconds: number; fresh: boolean }[];
  canonical_strategy_input: false;
};
export type LivePaperMonitor = {
  positions: { symbol: string; quantity: number; entry_price: number; stop_loss: number;
    target_price: number; last_price: number | null; quote_age_seconds: number | null; state: string }[];
  quote_state: string; automatic_paper_exits: true; quote_crossings_are_simulated_fills: true; live_orders_enabled: false;
};

export type IntradayResearch = {
  status: string; accepted: string[]; maximum_accepted: number;
  coverage: { file_count: number; bar_count: number; aggregation_windows_closed: number; symbol_count: number; session_count: number;
    coverage_start: string | null; coverage_end: string | null; intervals_minutes: number[];
    coverage_labels: string[]; eligible_for_backtest: boolean; limitation: string };
  leaderboard: { strategy_id: string; strategy_name: string; status: string; validation_status: string;
    reason: string; total_trades: number | null; win_rate_pct: number | null; net_profit: number | null;
    profit_factor: number | null; average_win: number | null; average_loss: number | null;
    expectancy: number | null; maximum_drawdown: number | null; out_of_sample: unknown;
    stocks_tested: number | null }[];
};
export type IntradayScannerSnapshot = {
  status: string; message: string; universe: string; universe_count: number;
  stream_state: string; stream_connected: boolean; fresh_live_quote_count: number;
  subscribed_universe_quote_count: number; accepted_strategies: string[];
  market_filters?: { status: string; allow_entry: boolean; missing_inputs: string[];
    nifty50_change_pct: number | null; nifty50_intraday_range_pct: number | null;
    nifty100_advancing_pct: number | null; nifty100_compared_count: number;
    median_stock_change_pct: number | null; median_opening_gap_pct: number | null };
  market_benchmark_quote_available?: boolean;
  live_analysis?: { symbol: string; live_price: number; change_pct: number;
    relative_strength_pct: number | null; vwap_position: string; vwap_distance_pct: number | null;
    opening_gap_pct: number | null; day_range_position_pct: number | null; volume_so_far: number;
    traded_value_so_far: number | null; spread_pct: number | null; analysis: string;
    quote_time: string; coverage: string; paper_entry_eligible: false }[];
  paper_trial?: { enabled: boolean; automatic_entries_enabled: boolean;
    experimental_strategies_enabled: boolean; live_orders_enabled: false;
    summary: { open_trades: number; closed_trades: number; win_rate_percent: number | null;
      profit_factor: number | string | null; net_realized_pnl: number; unrealized_pnl: number };
    strategy_performance: { strategy_id: string; strategy_name: string; trade_count: number;
      closed_count: number; win_rate_pct: number | null; net_pnl: number;
      profit_factor: number | string | null; forward_only: true; historically_validated: false }[];
    strategy_readiness?: { strategy_id: string; strategy_name: string; ready_symbols: number;
      universe_symbols: number; readiness_note: string }[];
    trades: { id: number; symbol: string; signal_date: string; entry_date: string | null;
      entry_price: number | null; ltp: number | null; quantity: number; stop_loss: number | null; target_price: number | null;
      status: string; strategy_version: string | null;
      exit_price: number | null; net_pnl: number | null; exit_reason: string | null }[] };
  candidates: { symbol: string; live_price?: number; strategy_name?: string; entry_price?: number;
    stop_loss?: number; target_price?: number; reward_risk?: number; state?: string }[];
  qualified_count: number; maximum_results: number;
  last_updated: string; live_orders_enabled: false;
};
export type IntradayRiskConfig = {
  starting_capital: number; max_deployment: number; max_positions: number;
  max_position_value: number; minimum_average_daily_traded_value: number; maximum_spread_pct: number;
  reduced_risk_pct: number; standard_risk_pct: number;
  exceptional_risk_pct: number; max_risk_per_trade_pct: number; max_aggregate_risk_pct: number;
  daily_loss_limit_pct: number; max_entries_per_day: number; minimum_net_reward_risk: number;
  automatic_paper_trading_enabled: boolean; allow_unvalidated_experimental: boolean;
  paper_trading_only: true; live_orders_enabled: false; square_off_time: string;
};

export type KiteHistoryRequest = { symbol: string; interval: string; start_date: string; end_date: string };
export type KiteHistoryResult = {
  status: string;
  symbol: string;
  exchange: string;
  interval: string;
  start_date: string;
  end_date: string;
  candle_count: number;
  candles: { timestamp: string; open: number; high: number; low: number; close: number; volume: number }[];
  source: string;
  adjustment_status: string;
  session_coverage_verified: boolean;
  missing_sessions: string[] | null;
  unexpected_sessions?: string[] | null;
  coverage_method?: string;
  calendar_unavailable_reason?: string | null;
  duplicate_rows: number;
  zero_volume_rows: number;
  price_discontinuities_20pct?: { session: string; absolute_return_pct: number }[];
  volume_spikes_over_10x_prior_median?: { session: string; multiple_of_prior_median: number }[];
  corporate_actions_status?: string;
  normalized_archive: string;
  raw_archive: string;
  manifest?: string;
  backtest_eligible?: false;
  live_orders_enabled: false;
};

export type KiteQualityReport = {
  symbol: string;
  interval: string;
  row_count: number;
  duplicate_rows: number;
  missing_sessions: string[] | null;
  unexpected_sessions: string[] | null;
  zero_volume_rows: number;
  price_discontinuities_20pct: { session: string; absolute_return_pct: number }[];
  volume_spikes_over_10x_prior_median: { session: string; multiple_of_prior_median: number }[];
  session_coverage_verified: boolean;
  coverage_method: string;
  calendar_unavailable_reason: string | null;
  adjustment_status: string;
  corporate_actions_status: string;
  backtest_eligible: false;
  manifest: Record<string, unknown> | null;
};

const TOKEN_KEY = 'pkscreener.localApiToken';

export function setApiToken(token: string) {
  sessionStorage.setItem(TOKEN_KEY, token);
}

export function clearApiToken() {
  sessionStorage.removeItem(TOKEN_KEY);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = sessionStorage.getItem(TOKEN_KEY);
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}), ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || `Request failed (${response.status})`);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  dashboard: () => request<Dashboard>('/api/dashboard'),
  intradayResearch: () => request<IntradayResearch>('/api/intraday/research'),
  intradayScanner: () => request<IntradayScannerSnapshot>('/api/intraday/scanner'),
  intradayRiskConfig: () => request<IntradayRiskConfig>('/api/intraday/risk-config'),
  updateIntradayRiskConfig: (config: Partial<IntradayRiskConfig>) => request<IntradayRiskConfig>('/api/intraday/risk-config', {
    method: 'PUT', body: JSON.stringify(config),
  }),
  swingUniverse: () => request<{universe_id: string; label: string; constituent_count: number; verified: boolean;
    retrieved_at_utc: string | null; source_type?: string | null; membership_effective_date?: string | null; available_universes: {universe_id: string; label: string; constituent_count: number}[]}>('/api/swing-universe'),
  setSwingUniverse: (universe_id: string) => request<{universe_id: string; label: string; constituent_count: number;
    verified: boolean; retrieved_at_utc: string | null; source_type?: string | null; membership_effective_date?: string | null; changed: boolean; message: string; subscription_error?: string | null;
    daily_scan_refresh?: {status: string; error?: string | null; universe_id?: string; queued_universe_id?: string} | null}>('/api/swing-universe', {
      method: 'PUT', body: JSON.stringify({universe_id}),
    }),
  addWatchlist: (symbol: string) => request('/api/watchlist', {
    method: 'POST', body: JSON.stringify({ symbol }),
  }),
  removeWatchlist: (symbol: string) => request(`/api/watchlist/${encodeURIComponent(symbol)}`, {
    method: 'DELETE',
  }),
  addPosition: (data: object) => request('/api/portfolio', {
    method: 'POST', body: JSON.stringify(data),
  }),
  closePosition: (id: number, exitPrice: number) => request(`/api/portfolio/${id}/close`, {
    method: 'POST', body: JSON.stringify({
      exit_price: exitPrice, closed_on: localDate(), manual_confirmation: true,
    }),
  }),
  paperTrades: () => request<PaperTradeBook>('/api/paper-trades'),
  forwardPaper: (tradingMode: 'all' | 'swing' | 'intraday' = 'all') => request<ForwardBook>(`/api/forward-paper?trading_mode=${tradingMode}`),
  tradeLedger: () => request<{records: ForwardTrade[]; record_count: number; legacy_records_net_pnl_included: false;
    legacy_records_refreshed: boolean; live_orders_placed: false; forward_book: ForwardBook}>('/api/trade-ledger'),
  historicalBacktest: () => request<HistoricalReplay>('/api/backtest'),
  strategyIntelligence: () => request<StrategyIntelligenceReport>('/api/strategy-intelligence'),
  liveMarket: (force = false) => request<LiveMarket>(`/api/live-market${force ? '?force=true' : ''}`),
  liveSwing: () => request<LiveSwingScan>('/api/live-swing'),
  refreshLiveSwingDaily: () => request<NonNullable<LiveSwingScan['daily_scan_refresh']>>('/api/live-swing/refresh-daily', { method: 'POST' }),
  kiteConnect: () => request<KiteConnectUrl>('/api/kite/connect'),
  kiteHealth: () => request<KiteHealth>('/api/kite/health'),
  refreshKiteInstruments: () => request('/api/kite/instruments/refresh', { method: 'POST' }),
  refreshKiteClassifications: () => request<{
    status: string; snapshot: string; manifest: string; symbol_count: number; as_of_date: string;
    historical_backtest_eligible: false; correlation_method: string; live_orders_enabled: false;
  }>('/api/kite/classifications/refresh', { method: 'POST' }),
  kiteHistorical: (body: KiteHistoryRequest) => request<KiteHistoryResult>('/api/kite/historical', {
    method: 'POST', body: JSON.stringify(body),
  }),
  kiteQuality: (symbol: string, interval: string) => request<KiteQualityReport>(
    `/api/kite/quality?symbol=${encodeURIComponent(symbol)}&interval=${encodeURIComponent(interval)}`,
  ),
  kiteStreamStatus: () => request<KiteStreamStatus>('/api/kite/stream'),
  kiteStreamObservations: () => request<KiteStreamObservations>('/api/kite/stream/observations'),
  forwardPaperLiveMonitor: () => request<LivePaperMonitor>('/api/forward-paper/live-monitor'),
  startKiteStream: (symbols: string[]) => request<KiteStreamStatus>('/api/kite/stream/start', {
    method: 'POST', body: JSON.stringify({ symbols }),
  }),
  ensureKitePaperStream: () => request<KiteStreamStatus & { paper_position_symbols: string[]; paper_entry_symbols: string[]; automatic_monitoring: boolean }>(
    '/api/kite/stream/ensure-paper-positions', { method: 'POST' },
  ),
  stopKiteStream: () => request<KiteStreamStatus>('/api/kite/stream/stop', { method: 'POST' }),
  setForwardPaperMode: (mode: string) => request<{mode: string}>('/api/forward-paper/mode', { method: 'PUT', body: JSON.stringify({mode}) }),
  setForwardPaperRiskProfile: (risk_profile: string) => request<{risk_profile: string; manual_approval_required: boolean}>('/api/forward-paper/risk-profile', { method: 'PUT', body: JSON.stringify({risk_profile}) }),
  forwardPaperRiskConfig: () => request<PaperRiskConfig>('/api/forward-paper/risk-config'),
  updateForwardPaperRiskConfig: (config: Partial<PaperRiskConfig>) => request<PaperRiskConfig>('/api/forward-paper/risk-config', { method: 'PUT', body: JSON.stringify(config) }),
  forwardPaperRiskAudit: () => request<{changes: {changed_at: string; source: string; changes: Record<string, {from: unknown; to: unknown}>}[]}>('/api/forward-paper/risk-config/audit'),
  addPaperTrade: (data: object) => request('/api/paper-trades', {
    method: 'POST', body: JSON.stringify(data),
  }),
  closePaperTrade: (id: number, exitPrice: number) => request(`/api/paper-trades/${id}/close`, {
    method: 'POST', body: JSON.stringify({
      exit_price: exitPrice, closed_on: localDate(), simulation_confirmation: true,
    }),
  }),
  sendTelegramAlert: () => request('/api/alerts/telegram', {
    method: 'POST', body: JSON.stringify({ manual_confirmation: true }),
  }),
};

export function localDate() {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}
