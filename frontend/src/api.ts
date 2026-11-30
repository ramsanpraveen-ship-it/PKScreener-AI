export type Candidate = {
  symbol: string;
  candidate_status: string;
  latest_price: string | number | null;
  trend_conditions_passed: string | number | null;
  relative_strength: string | number | null;
  breakout_status: string;
  rejection_reasons: string;
  entry_reference?: string | number | null; stop_loss?: string | number | null;
  target_price?: string | number | null; planned_quantity?: string | number | null;
  confidence_pct?: string | number | null; eligible_for_paper?: string | boolean;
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
  id: number; symbol: string; signal_date: string; signal_rank: number; confidence_pct: number;
  reference_close: number; stop_loss: number; target_price: number; status: string;
  quantity: number; entry_date: string | null; entry_price: number | null;
  exit_date: string | null; exit_price: number | null; exit_reason: string | null;
  fees: number; net_pnl: number | null; mark_price: number | null; unrealized_pnl: number | null; holding_sessions: number;
  risk_profile_version: string | null; risk_profile_status: string | null; risk_tier: string | null;
  risk_budget: number | null; planned_risk: number | null; actual_risk: number | null;
  setup_quality_score: number | null; sector: string | null; correlation_group: string | null;
  dividend_cash: number;
};
export type ForwardBook = {
  summary: { sessions_processed: number; queued_trades: number; open_trades: number;
    closed_trades: number; win_rate_percent: number | null; profit_factor: number | string | null; average_win_loss_ratio: number | null;
    max_drawdown_percent: number; net_realized_pnl: number; unrealized_pnl: number; costs_included: boolean; slippage_bps_per_side: number;
    brokerage_assumption: string; live_orders_placed: false; mode: string; risk_profile: string; risk_rejections: number;
    dividend_cash_credited: number; dividend_action_count: number; dividend_coverage_status: string; total_return_verified: false };
  trades: ForwardTrade[]; sessions: { session_date: string; queued: number; opened: number; closed: number }[];
  latest_session: string | null; eligible_setups: { id: number; symbol: string; signal_date: string;
    reference_close: number; stop_loss: number; target_price: number; planned_quantity: number;
    confidence_pct: number; relative_strength: number; status: string; risk_profile_version: string | null;
    risk_profile_status: string | null; risk_tier: string | null; risk_budget: number | null;
    actual_risk: number | null; setup_quality_score: number | null; sector: string | null;
    correlation_group: string | null; exit_reason: string | null }[];
};

export type HistoricalReplay = {
  available: boolean;
  metrics: Record<string, unknown> | null;
  assumptions: Record<string, string>;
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
  last_error: string | null; source: string; mode: string; live_orders_enabled: false;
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
  quote_state: string; read_only: true; thresholds_are_alerts_not_fills: true; live_orders_enabled: false;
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
  forwardPaper: () => request<ForwardBook>('/api/forward-paper'),
  historicalBacktest: () => request<HistoricalReplay>('/api/backtest'),
  strategyIntelligence: () => request<StrategyIntelligenceReport>('/api/strategy-intelligence'),
  liveMarket: (force = false) => request<LiveMarket>(`/api/live-market${force ? '?force=true' : ''}`),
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
  stopKiteStream: () => request<KiteStreamStatus>('/api/kite/stream/stop', { method: 'POST' }),
  setForwardPaperMode: (mode: string) => request<{mode: string}>('/api/forward-paper/mode', { method: 'PUT', body: JSON.stringify({mode}) }),
  setForwardPaperRiskProfile: (risk_profile: string) => request<{risk_profile: string; manual_approval_required: boolean}>('/api/forward-paper/risk-profile', { method: 'PUT', body: JSON.stringify({risk_profile}) }),
  approveForwardTrade: (id: number) => request(`/api/forward-paper/${id}/approve`, { method: 'POST', body: JSON.stringify({manual_confirmation: true}) }),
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
