import { useEffect, useMemo, useState, type ReactNode } from 'react';
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Card, CardContent, Chip, Dialog, DialogContent, DialogTitle, FormControlLabel, MenuItem, Select, Stack, Switch,
  Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { api, type Dashboard, type ForwardBook, type ForwardTrade, type HistoricalReplay, type IntradayRiskConfig, type KiteHistoryResult, type PaperRiskConfig } from './api';
import LiveMarket from './LiveMarket';

const money = (value: number | null | undefined) => value == null || !Number.isFinite(value)
  ? '—' : `₹${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;
const calendarDate = (value: Date) => `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`;
const exchangeDate = (value: Date) => {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(value).map(part => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
};
const strategyOf = (trade: ForwardTrade) => trade.strategy_version ?? 'baseline_v1';
const tradingModeOf = (trade: ForwardTrade) => trade.trading_mode ??
  (String(trade.strategy_version ?? '').startsWith('intraday:') ? 'intraday' : 'swing');
const tradeDate = (value: string | null | undefined) => value ? String(value).slice(0, 10) : '';
const hasVerifiedNetPnl = (trade: ForwardTrade) => trade.net_pnl != null && trade.accounting_basis === 'NET_AFTER_COSTS';

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <Card><CardContent><Typography variant="h5" fontWeight={750} gutterBottom>{title}</Typography>{children}</CardContent></Card>;
}

function usePaperBook() {
  const [book, setBook] = useState<ForwardBook | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    void api.tradeLedger().then(snapshot => {
      if (!active) return;
      setBook({ ...snapshot.forward_book, trades: snapshot.records });
      if (!snapshot.legacy_records_refreshed) setError('Legacy Postgres history could not refresh; showing retained ledger snapshots and current automated paper trades.');
    }).catch(async reason => {
      try {
        const value = await api.forwardPaper();
        if (active) {
          setBook(value);
          setError('Unified trade history is unavailable; showing the automated paper journal only.');
        }
      } catch {
        if (active) setError(reason instanceof Error ? reason.message : 'Paper journal unavailable.');
      }
    });
    return () => { active = false; };
  }, []);
  return { book, error };
}

export function PnlCalendar() {
  const { book, error } = usePaperBook();
  const [tradingMode, setTradingMode] = useState('ALL');
  const [month, setMonth] = useState(() => new Date(new Date().getFullYear(), new Date().getMonth(), 1));
  const [selected, setSelected] = useState('');
  const days = useMemo(() => {
    const first = new Date(month.getFullYear(), month.getMonth(), 1);
    const offset = (first.getDay() + 6) % 7;
    const start = new Date(first); start.setDate(1 - offset);
    return Array.from({ length: 42 }, (_, index) => {
      const day = new Date(start); day.setDate(start.getDate() + index); return day;
    });
  }, [month]);
  const modeTrades = (book?.trades ?? []).filter(trade =>
    tradingMode === 'ALL' || tradingModeOf(trade) === tradingMode.toLowerCase());
  const daily = useMemo(() => {
    const result = new Map<string, ForwardTrade[]>();
    for (const trade of modeTrades) {
      if (trade.status !== 'CLOSED' || !trade.exit_date || !hasVerifiedNetPnl(trade)
          ) continue;
      const day = tradeDate(trade.exit_date);
      result.set(day, [...(result.get(day) ?? []), trade]);
    }
    return result;
  }, [modeTrades]);
  const dailyRecords = useMemo(() => {
    const result = new Map<string, ForwardTrade[]>();
    for (const trade of modeTrades) if (trade.status === 'CLOSED' && trade.exit_date) {
      const day = tradeDate(trade.exit_date);
      result.set(day, [...(result.get(day) ?? []), trade]);
    }
    return result;
  }, [modeTrades]);
  const prefix = `${month.getFullYear()}-${String(month.getMonth() + 1).padStart(2, '0')}`;
  const closedRecords = modeTrades.filter(t => t.status === 'CLOSED' && tradeDate(t.exit_date).startsWith(prefix));
  const closed = closedRecords.filter(hasVerifiedNetPnl);
  const monthEnd = calendarDate(new Date(month.getFullYear(), month.getMonth() + 1, 0));
  const cumulativePnl = modeTrades.filter(t => t.status === 'CLOSED' && hasVerifiedNetPnl(t) && tradeDate(t.exit_date) && tradeDate(t.exit_date) <= monthEnd)
    .reduce((sum, t) => sum + (t.net_pnl ?? 0), 0);
  const monthly = closed.reduce((sum, trade) => sum + (trade.net_pnl ?? 0), 0);
  const wins = closed.filter(t => (t.net_pnl ?? 0) > 0).length;
  const grossWin = closed.reduce((sum, t) => sum + Math.max(0, t.net_pnl ?? 0), 0);
  const grossLoss = Math.abs(closed.reduce((sum, t) => sum + Math.min(0, t.net_pnl ?? 0), 0));
  const chosen = dailyRecords.get(selected) ?? [];
  const unverifiedCount = closedRecords.filter(t => !hasVerifiedNetPnl(t)).length;

  return <Panel title="P&L Calendar">
    {error && <Alert severity="warning">{error}</Alert>}
    <Select size="small" value={tradingMode} onChange={event => setTradingMode(event.target.value)} sx={{ mb: 1 }}>
      <MenuItem value="ALL">Combined Swing + Intraday</MenuItem><MenuItem value="SWING">Swing</MenuItem><MenuItem value="INTRADAY">Intraday</MenuItem>
    </Select>
    <Stack direction="row" alignItems="center" spacing={1} sx={{ my: 2 }}>
      <Button onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}>Previous</Button>
      <Typography fontWeight={700} sx={{ minWidth: 150, textAlign: 'center' }}>{month.toLocaleString('en-US', { month: 'long', year: 'numeric' })}</Typography>
      <Button onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}>Next</Button>
      <Box sx={{ flex: 1 }} />
      <Typography variant="body2">Net {money(monthly)} · cumulative {money(cumulativePnl)} · {closedRecords.length} closed trades ({closed.length} cost-verified; {unverifiedCount} unverified) · Win {closed.length ? `${(wins / closed.length * 100).toFixed(1)}%` : '—'} · PF {grossLoss ? (grossWin / grossLoss).toFixed(2) : grossWin ? '∞' : '—'}</Typography>
    </Stack>
    <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(7,minmax(0,1fr))', gap: .75 }}>
      {['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map(day => <Typography key={day} variant="caption" align="center" color="text.secondary">{day}</Typography>)}
      {days.map(day => {
        const key = calendarDate(day); const trades = daily.get(key) ?? [];
        const legacy = (dailyRecords.get(key) ?? []).filter(t => !hasVerifiedNetPnl(t));
        const pnl = trades.reduce((sum, t) => sum + (t.net_pnl ?? 0), 0);
        const inMonth = day.getMonth() === month.getMonth();
        return <Box key={key} role="button" tabIndex={0} onClick={() => setSelected(key)} onKeyDown={event => event.key === 'Enter' && setSelected(key)} sx={{ minHeight: 70, p: 1, borderRadius: 1, border: '1px solid', borderColor: selected === key ? 'primary.main' : 'divider', opacity: inMonth ? 1 : .4, bgcolor: trades.length ? (pnl >= 0 ? 'success.light' : 'error.light') : 'action.hover', cursor: 'pointer' }}>
          <Typography variant="caption">{day.getDate()}</Typography>
          <Typography variant="caption" display="block">{trades.length ? money(pnl) : '—'}</Typography>
          <Typography variant="caption" color="text.secondary">{trades.length ? `${trades.length} net${legacy.length ? ` · ${legacy.length} unverified` : ''}` : legacy.length ? `${legacy.length} unverified` : ''}</Typography>
        </Box>;
      })}
    </Box>
    <Typography variant="h6" sx={{ mt: 3 }}>Closed trades · {selected || 'select a day'}</Typography>
    {chosen.length ? <Table size="small"><TableHead><TableRow><TableCell>Symbol</TableCell><TableCell>Strategy / source</TableCell><TableCell>Exit</TableCell><TableCell>Result basis</TableCell></TableRow></TableHead><TableBody>
      {chosen.map(t => <TableRow key={t.id}><TableCell>{t.symbol}</TableCell><TableCell>{strategyOf(t)}</TableCell><TableCell>{t.exit_reason ?? '—'}</TableCell><TableCell>{hasVerifiedNetPnl(t) ? `${money(t.net_pnl)} net` : t.gross_pnl_before_costs != null ? `${money(t.gross_pnl_before_costs)} gross · costs unknown` : t.net_pnl != null ? `${money(t.net_pnl)} · ${t.accounting_basis ?? 'basis unknown'}` : 'P&L unknown'}</TableCell></TableRow>)}
    </TableBody></Table> : <Typography color="text.secondary">No closed trades recorded for this date.</Typography>}
    <Typography variant="caption" display="block" sx={{ mt: 2 }}>Calendar totals use closed forward-paper net P&L only when fees and slippage are recorded. Legacy gross-only and cost-unverified records appear in date detail but do not enter net totals.</Typography>
  </Panel>;
}

function TradeContextChart({ trade, history }: { trade: ForwardTrade; history: KiteHistoryResult }) {
  const candles = history.candles;
  if (!candles.length) return <Typography color="text.secondary">No archived daily candles cover this trade.</Typography>;
  const levels = [trade.entry_price, trade.stop_loss, trade.target_price, ...candles.flatMap(c => [c.low, c.high])]
    .filter((value): value is number => value != null && Number.isFinite(value));
  const low = Math.min(...levels); const high = Math.max(...levels);
  const spread = Math.max(high - low, Math.abs(high) * 0.01, 0.01);
  const min = low - spread * 0.06; const max = high + spread * 0.06;
  const y = (price: number) => 275 - ((price - min) / (max - min)) * 235;
  const step = 780 / Math.max(candles.length, 1);
  const markX = (date: string | null | undefined) => {
    if (!date) return null;
    const index = candles.findIndex(c => c.timestamp.slice(0, 10) === date);
    return index < 0 ? null : 42 + index * step + step / 2;
  };
  const events = [
    { label: 'Entry', date: trade.entry_date, color: '#1565c0' },
    { label: 'Exit', date: trade.exit_date, color: '#6a1b9a' },
  ].map(event => ({ ...event, x: markX(event.date) })).filter(event => event.x != null);
  const lineLevels = [
    { label: 'Entry', value: trade.entry_price, color: '#1565c0' },
    { label: 'Stop', value: trade.stop_loss, color: '#c62828' },
    { label: 'Target', value: trade.target_price, color: '#2e7d32' },
  ].filter((level): level is { label: string; value: number; color: string } => level.value != null && Number.isFinite(level.value));
  return <Box sx={{ width: '100%', overflowX: 'auto' }}>
    <svg viewBox="0 0 840 320" role="img" aria-label={`${trade.symbol} daily candles with trade levels`} style={{ width: '100%', minWidth: 560, height: 320 }}>
      {[0, 1, 2, 3, 4].map(i => { const gy = 40 + i * 58; return <line key={i} x1="42" x2="822" y1={gy} y2={gy} stroke="#dddddd" />; })}
      {lineLevels.map(level => <g key={level.label}><line x1="42" x2="822" y1={y(level.value)} y2={y(level.value)} stroke={level.color} strokeDasharray="6 4" /><text x="46" y={y(level.value) - 3} fill={level.color} fontSize="11">{level.label} {level.value.toFixed(2)}</text></g>)}
      {candles.map((candle, index) => {
        const x = 42 + index * step + step / 2; const up = candle.close >= candle.open;
        const color = up ? '#2e7d32' : '#c62828'; const bodyTop = y(Math.max(candle.open, candle.close));
        const bodyHeight = Math.max(1, Math.abs(y(candle.open) - y(candle.close)));
        return <g key={candle.timestamp}><line x1={x} x2={x} y1={y(candle.high)} y2={y(candle.low)} stroke={color} /><rect x={x - Math.max(1.5, step * 0.28)} y={bodyTop} width={Math.max(3, step * 0.56)} height={bodyHeight} fill={color} /></g>;
      })}
      {events.map(event => <g key={event.label}><line x1={event.x!} x2={event.x!} y1="32" y2="282" stroke={event.color} strokeDasharray="3 3" /><text x={event.x! + 3} y="24" fill={event.color} fontSize="11">{event.label}</text></g>)}
      <text x="42" y="306" fontSize="11">{candles[0].timestamp.slice(0, 10)}</text>
      <text x="822" y="306" textAnchor="end" fontSize="11">{candles[candles.length - 1].timestamp.slice(0, 10)}</text>
    </svg>
    <Typography variant="caption" color="text.secondary">Daily Kite candles · {history.adjustment_status.replaceAll('_', ' ')} · entry/exit markers appear when that date is in the archive. Context only; these candles do not change paper accounting.</Typography>
  </Box>;
}

export function TradeHistory() {
  const { book, error } = usePaperBook();
  const [status, setStatus] = useState('ALL'); const [outcome, setOutcome] = useState('ALL');
  const [tradingMode, setTradingMode] = useState('ALL');
  const [strategy, setStrategy] = useState('ALL'); const [period, setPeriod] = useState('ALL');
  const [from, setFrom] = useState(''); const [to, setTo] = useState('');
  const [selectedTrade, setSelectedTrade] = useState<ForwardTrade | null>(null);
  const [tradeChart, setTradeChart] = useState<KiteHistoryResult | null>(null);
  const [chartLoading, setChartLoading] = useState(false); const [chartError, setChartError] = useState('');
  const todayText = exchangeDate(new Date());
  const monday = new Date(`${todayText}T00:00:00Z`);
  monday.setUTCDate(monday.getUTCDate() - ((monday.getUTCDay() + 6) % 7));
  const weekStart = monday.toISOString().slice(0, 10);
  const effectiveFrom = period === 'DAILY' ? todayText : period === 'WEEKLY' ? weekStart
    : period === 'MONTHLY' ? `${todayText.slice(0, 7)}-01` : period === 'CUSTOM' ? from : '';
  const effectiveTo = ['DAILY', 'WEEKLY', 'MONTHLY'].includes(period) ? todayText : period === 'CUSTOM' ? to : '';
  const recordDate = (trade: ForwardTrade) => tradeDate(trade.entry_date ?? trade.signal_date);
  const strategies = [...new Set((book?.trades ?? []).map(strategyOf))];
  const trades = useMemo(() => (book?.trades ?? []).filter(t =>
    (status === 'ALL' || (status === 'OPEN' ? t.status === 'OPEN' : t.status === 'CLOSED'))
    && (outcome === 'ALL' || (t.status === 'CLOSED' && hasVerifiedNetPnl(t) && (outcome === 'WIN' ? Number(t.net_pnl) > 0 : Number(t.net_pnl) < 0)))
    && (strategy === 'ALL' || strategyOf(t) === strategy)
    && (tradingMode === 'ALL' || tradingModeOf(t) === tradingMode.toLowerCase())
    && (!effectiveFrom || recordDate(t) >= effectiveFrom) && (!effectiveTo || recordDate(t) <= effectiveTo)),
  [book, status, outcome, strategy, tradingMode, effectiveFrom, effectiveTo]);
  const resultLabel = (trade: ForwardTrade) => hasVerifiedNetPnl(trade) ? `${money(trade.net_pnl)} net`
    : trade.net_pnl != null ? `${money(trade.net_pnl)} · ${trade.accounting_basis ?? 'basis unknown'}`
    : trade.gross_pnl_before_costs != null ? `${money(trade.gross_pnl_before_costs)} gross · costs unknown` : '—';
  const inspectTrade = async (trade: ForwardTrade) => {
    setSelectedTrade(trade); setTradeChart(null); setChartError(''); setChartLoading(true);
    const anchor = trade.entry_date ?? trade.signal_date;
    const start = new Date(`${anchor}T00:00:00Z`); start.setUTCDate(start.getUTCDate() - 25);
    const end = trade.exit_date ?? todayText;
    try {
      setTradeChart(await api.kiteHistorical({ symbol: trade.symbol, interval: 'day', start_date: start.toISOString().slice(0, 10), end_date: end }));
    } catch (reason) {
      setChartError(reason instanceof Error ? reason.message : 'Could not load daily chart context from the Kite archive.');
    } finally { setChartLoading(false); }
  };

  return <Panel title="Trade History">
    {error && <Alert severity="warning">{error}</Alert>}
    <Stack direction="row" spacing={1} flexWrap="wrap" sx={{ my: 2 }}>
      <Select size="small" value={tradingMode} onChange={e => setTradingMode(e.target.value)}><MenuItem value="ALL">Swing + Intraday</MenuItem><MenuItem value="SWING">Swing</MenuItem><MenuItem value="INTRADAY">Intraday</MenuItem></Select>
      <Select size="small" value={period} onChange={e => setPeriod(e.target.value)}><MenuItem value="ALL">All dates</MenuItem><MenuItem value="DAILY">Daily</MenuItem><MenuItem value="WEEKLY">This week</MenuItem><MenuItem value="MONTHLY">This month</MenuItem><MenuItem value="CUSTOM">Custom dates</MenuItem></Select>
      <Select size="small" value={status} onChange={e => setStatus(e.target.value)}><MenuItem value="ALL">All states</MenuItem><MenuItem value="OPEN">Open</MenuItem><MenuItem value="CLOSED">Closed</MenuItem></Select>
      <Select size="small" value={outcome} onChange={e => setOutcome(e.target.value)}><MenuItem value="ALL">All results</MenuItem><MenuItem value="WIN">Winners</MenuItem><MenuItem value="LOSS">Losers</MenuItem></Select>
      <Select size="small" value={strategy} onChange={e => setStrategy(e.target.value)}><MenuItem value="ALL">All strategies</MenuItem>{strategies.map(s => <MenuItem key={s} value={s}>{s}</MenuItem>)}</Select>
      {period === 'CUSTOM' && <><TextField size="small" label="From" type="date" InputLabelProps={{ shrink: true }} value={from} onChange={e => setFrom(e.target.value)} /><TextField size="small" label="To" type="date" InputLabelProps={{ shrink: true }} value={to} onChange={e => setTo(e.target.value)} /></>}
    </Stack>
    <Box sx={{ overflowX: 'auto' }}><Table size="small"><TableHead><TableRow>
      {['Symbol', 'Strategy', 'Signal / proxy', 'Entry', 'Exit', 'Stop / target', 'Qty', 'Initial risk', 'R', 'P&L / basis', 'Charges', 'Slippage', 'Sessions', 'Exit reason', 'Status'].map(x => <TableCell key={x}>{x}</TableCell>)}
    </TableRow></TableHead><TableBody>
      {trades.map(t => { const initialRisk = t.actual_risk ?? t.planned_risk; const pnl = t.status === 'CLOSED' ? t.net_pnl : t.unrealized_pnl; return <TableRow key={t.id}><TableCell><Button size="small" onClick={() => void inspectTrade(t)}>{t.symbol}</Button></TableCell><TableCell title={t.possible_duplicate_ids?.join(', ')}>{strategyOf(t)}{t.possible_duplicate_across_legacy_stores ? ` · possible duplicate${t.possible_duplicate_ids?.length ? `: ${t.possible_duplicate_ids.join(', ')}` : ''}${t.duplicate_conflict_fields?.length ? ` · conflicts: ${t.duplicate_conflict_fields.join(', ')}` : ''}` : ''}</TableCell><TableCell>{t.signal_date}{t.signal_date_is_entry_proxy ? ' · entry proxy' : ''}</TableCell><TableCell>{t.entry_date ?? '—'} / {money(t.entry_price)}</TableCell><TableCell>{t.exit_date ?? '—'} / {money(t.exit_price)}</TableCell><TableCell>{money(t.stop_loss)} / {money(t.target_price)}</TableCell><TableCell>{t.quantity || '—'}{t.entry_fill_status === 'PARTIAL' ? ` · partial (${t.unfilled_quantity ?? 0} expired)` : ''}</TableCell><TableCell>{money(initialRisk)}</TableCell><TableCell>{initialRisk && pnl != null && (t.status !== 'CLOSED' || hasVerifiedNetPnl(t)) ? (pnl / initialRisk).toFixed(2) : '—'}</TableCell><TableCell>{t.record_source ? resultLabel(t) : money(pnl)}</TableCell><TableCell>{money(t.fees)}</TableCell><TableCell>{money(t.slippage)}</TableCell><TableCell>{t.holding_sessions ?? '—'}</TableCell><TableCell>{t.exit_reason ?? '—'}</TableCell><TableCell>{t.status}</TableCell></TableRow>; })}
      {!trades.length && <TableRow><TableCell colSpan={15} align="center">No matching paper trades.</TableCell></TableRow>}
    </TableBody></Table></Box>
    <Typography variant="caption" display="block" sx={{ mt: 1 }}>Select a symbol for its daily chart and entry/exit context. Legacy manual rows are preserved here with their source and before-costs result; unknown fees/slippage remain blank. Their entry date is used as a signal-date proxy. Date filters use exchange dates; realized forward performance uses exit dates.</Typography>
    <Dialog open={selectedTrade != null} onClose={() => setSelectedTrade(null)} fullWidth maxWidth="md">
      <DialogTitle>{selectedTrade?.symbol} · trade context</DialogTitle>
      <DialogContent>
        {selectedTrade && <Stack spacing={1}>
          <Typography variant="body2">{strategyOf(selectedTrade)} · signal {selectedTrade.signal_date} · entry {selectedTrade.entry_date ?? '—'} at {money(selectedTrade.entry_price)} · exit {selectedTrade.exit_date ?? 'open'} at {money(selectedTrade.exit_price)}</Typography>
          <Typography variant="body2">Stop {money(selectedTrade.stop_loss)} · target {money(selectedTrade.target_price)} · {selectedTrade.exit_reason ?? 'position open'}</Typography>
        </Stack>}
        {chartLoading && <Typography sx={{ py: 4 }} color="text.secondary">Loading daily candles from the Kite history archive…</Typography>}
        {chartError && <Alert severity="warning" sx={{ mt: 2 }}>{chartError} Chart context requires Kite history access for any missing archived sessions.</Alert>}
        {tradeChart && selectedTrade && <TradeContextChart trade={selectedTrade} history={tradeChart} />}
      </DialogContent>
    </Dialog>
  </Panel>;
}

export function StrategyAnalytics({ startingCapital = 100_000 }: { startingCapital?: number }) {
  const { book, error } = usePaperBook(); const [historical, setHistorical] = useState<HistoricalReplay | null>(null);
  const [intradayResearch, setIntradayResearch] = useState<Awaited<ReturnType<typeof api.intradayResearch>> | null>(null);
  useEffect(() => { void api.historicalBacktest().then(v => setHistorical(v.available && v.metrics ? v : null)).catch(() => setHistorical(null)); }, []);
  useEffect(() => { void api.intradayResearch().then(setIntradayResearch).catch(() => setIntradayResearch(null)); }, []);
  const groups = useMemo(() => {
    const map = new Map<string, ForwardTrade[]>();
    for (const trade of book?.trades ?? []) {
      if (trade.status === 'CLOSED' && !hasVerifiedNetPnl(trade)) continue;
      if (trade.record_source?.startsWith('legacy_')) continue;
      const key = `${tradingModeOf(trade)} · ${strategyOf(trade)}`;
      map.set(key, [...(map.get(key) ?? []), trade]);
    }
    return [...map.entries()];
  }, [book]);
  const monthGroups = useMemo(() => {
    const map = new Map<string, ForwardTrade[]>();
    for (const trade of book?.trades ?? []) if (trade.status === 'CLOSED' && hasVerifiedNetPnl(trade) && trade.exit_date) {
      const key = `${tradingModeOf(trade)} · ${strategyOf(trade)} · ${tradeDate(trade.exit_date).slice(0, 7)}`;
      map.set(key, [...(map.get(key) ?? []), trade]);
    }
    return [...map.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [book]);
  const regimeGroups = useMemo(() => {
    const map = new Map<string, ForwardTrade[]>();
    for (const trade of book?.trades ?? []) if (trade.status === 'CLOSED' && hasVerifiedNetPnl(trade)) {
      const regime = `${tradingModeOf(trade)} · ${trade.market_regime ?? 'UNCLASSIFIED'}`;
      map.set(regime, [...(map.get(regime) ?? []), trade]);
    }
    return [...map.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [book]);
  const distribution = useMemo(() => {
    const closed = (book?.trades ?? []).filter(t => t.status === 'CLOSED' && hasVerifiedNetPnl(t));
    const bands: [string, number, number][] = [['Under ₹500', 0, 500], ['₹500–₹2,000', 500, 2000], ['Over ₹2,000', 2000, Infinity]];
    return (['swing', 'intraday'] as const).flatMap(mode => bands.map(([label, low, high]) => ({
      label: `${mode} · ${label}`,
      wins: closed.filter(t => tradingModeOf(t) === mode && (t.net_pnl ?? 0) > 0 && (t.net_pnl ?? 0) >= low && (t.net_pnl ?? 0) < high).length,
      losses: closed.filter(t => tradingModeOf(t) === mode && (t.net_pnl ?? 0) < 0 && Math.abs(t.net_pnl ?? 0) >= low && Math.abs(t.net_pnl ?? 0) < high).length,
    })));
  }, [book]);
  return <Panel title="Strategy Analytics">
    {error && <Alert severity="warning">{error}</Alert>}
    <Alert severity="warning" sx={{ mb: 2 }}>No strategy is currently validated for out-of-sample trading. Historical baseline and forward paper results below are separate; paper returns do not certify strategy performance.</Alert>
    <Typography variant="h6">Intraday top-five research leaderboard</Typography>
    <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>Selected: {intradayResearch?.accepted.length ?? 0} · maximum 5. Blank metrics mean the history is insufficient; no performance is inferred from tick-observed bars.</Typography>
    <Table size="small"><TableHead><TableRow>{['Strategy', 'Trades', 'Win rate', 'Net P&L', 'Profit factor', 'Average win', 'Average loss', 'Expectancy', 'Max drawdown', 'Out-of-sample', 'Stocks', 'Status / rejection reason'].map(x => <TableCell key={x}>{x}</TableCell>)}</TableRow></TableHead><TableBody>
      {(intradayResearch?.leaderboard ?? []).map(row => <TableRow key={row.strategy_id}>
        <TableCell>{row.strategy_name}</TableCell><TableCell>{row.total_trades ?? '—'}</TableCell><TableCell>{row.win_rate_pct ?? '—'}</TableCell>
        <TableCell>{row.net_profit ?? '—'}</TableCell><TableCell>{row.profit_factor ?? '—'}</TableCell><TableCell>{row.average_win ?? '—'}</TableCell>
        <TableCell>{row.average_loss ?? '—'}</TableCell><TableCell>{row.expectancy ?? '—'}</TableCell><TableCell>{row.maximum_drawdown ?? '—'}</TableCell>
        <TableCell>{row.out_of_sample == null ? '—' : String(row.out_of_sample)}</TableCell><TableCell>{row.stocks_tested ?? '—'}</TableCell>
        <TableCell>{row.status} · {row.reason}</TableCell>
      </TableRow>)}
      {!intradayResearch?.leaderboard.length && <TableRow><TableCell colSpan={12} align="center">Intraday strategy research is unavailable.</TableCell></TableRow>}
    </TableBody></Table>
    <Typography variant="caption" color="text.secondary">Legacy manual records remain visible in Trade History and are excluded here because their strategy, fees, and slippage provenance is incomplete.</Typography>
    <Typography variant="h6">Forward paper by version</Typography>
    <Table size="small"><TableHead><TableRow>{['Version', 'Closed', 'Wins', 'Losses', 'Win rate', 'Net P&L', 'Avg win', 'Avg loss', 'Expectancy', 'Profit factor', 'Avg R', 'Max drawdown', 'Average hold', 'Open'].map(x => <TableCell key={x}>{x}</TableCell>)}</TableRow></TableHead><TableBody>
      {groups.map(([version, rows]) => {
        const closed = rows.filter(t => t.status === 'CLOSED' && t.net_pnl != null); const wins = closed.filter(t => (t.net_pnl ?? 0) > 0);
        const grossWin = closed.reduce((sum, t) => sum + Math.max(0, t.net_pnl ?? 0), 0);
        const grossLoss = Math.abs(closed.reduce((sum, t) => sum + Math.min(0, t.net_pnl ?? 0), 0));
        const pnl = closed.reduce((sum, t) => sum + (t.net_pnl ?? 0), 0);
        let equity = startingCapital; let peak = equity; let maxDd = 0;
        for (const trade of [...closed].sort((a, b) => (a.exit_date ?? '').localeCompare(b.exit_date ?? ''))) {
          equity += trade.net_pnl ?? 0; peak = Math.max(peak, equity);
          if (peak > 0) maxDd = Math.max(maxDd, (peak - equity) / peak * 100);
        }
        const avgWin = wins.length ? grossWin / wins.length : null;
        const avgLoss = closed.length > wins.length ? grossLoss / (closed.length - wins.length) : null;
        const avgR = closed.filter(t => (t.actual_risk ?? 0) > 0).map(t => (t.net_pnl ?? 0) / (t.actual_risk ?? 1));
        return <TableRow key={version}><TableCell>{version}</TableCell><TableCell>{closed.length}</TableCell><TableCell>{wins.length}</TableCell><TableCell>{closed.length - wins.length}</TableCell><TableCell>{closed.length ? `${(wins.length / closed.length * 100).toFixed(1)}%` : '—'}</TableCell><TableCell>{money(pnl)}</TableCell><TableCell>{money(avgWin)}</TableCell><TableCell>{money(avgLoss)}</TableCell><TableCell>{closed.length ? money(pnl / closed.length) : '—'}</TableCell><TableCell>{grossLoss ? (grossWin / grossLoss).toFixed(2) : grossWin ? '∞' : '—'}</TableCell><TableCell>{avgR.length ? (avgR.reduce((sum, value) => sum + value, 0) / avgR.length).toFixed(2) : '—'}</TableCell><TableCell>{maxDd.toFixed(2)}%</TableCell><TableCell>{closed.length ? (closed.reduce((sum, t) => sum + (t.holding_sessions ?? 0), 0) / closed.length).toFixed(1) : '—'}</TableCell><TableCell>{rows.filter(t => t.status === 'OPEN').length}</TableCell></TableRow>;
      })}
      {!groups.length && <TableRow><TableCell colSpan={14} align="center">No paper trades available.</TableCell></TableRow>}
    </TableBody></Table>
    <Typography variant="h6" sx={{ mt: 3 }}>Monthly pattern performance</Typography>
    <Table size="small"><TableHead><TableRow>{['Version · month', 'Closed trades', 'Net P&L'].map(x => <TableCell key={x}>{x}</TableCell>)}</TableRow></TableHead><TableBody>
      {monthGroups.map(([period, trades]) => <TableRow key={period}><TableCell>{period}</TableCell><TableCell>{trades.length}</TableCell><TableCell>{money(trades.reduce((sum, t) => sum + (t.net_pnl ?? 0), 0))}</TableCell></TableRow>)}
      {!monthGroups.length && <TableRow><TableCell colSpan={3} align="center">No closed paper trades.</TableCell></TableRow>}
    </TableBody></Table>
    <Typography variant="h6" sx={{ mt: 3 }}>Market regime</Typography>
    <Table size="small"><TableHead><TableRow>{['Regime', 'Closed', 'Wins', 'Net P&L'].map(x => <TableCell key={x}>{x}</TableCell>)}</TableRow></TableHead><TableBody>
      {regimeGroups.map(([regime, trades]) => <TableRow key={regime}><TableCell>{regime}</TableCell><TableCell>{trades.length}</TableCell><TableCell>{trades.filter(t => (t.net_pnl ?? 0) > 0).length}</TableCell><TableCell>{money(trades.reduce((sum, t) => sum + (t.net_pnl ?? 0), 0))}</TableCell></TableRow>)}
      {!regimeGroups.length && <TableRow><TableCell colSpan={4} align="center">No closed paper trades.</TableCell></TableRow>}
    </TableBody></Table>
    <Typography variant="h6" sx={{ mt: 3 }}>Winner / loser size distribution</Typography>
    <Table size="small"><TableHead><TableRow>{['Net result band', 'Winners', 'Losers'].map(x => <TableCell key={x}>{x}</TableCell>)}</TableRow></TableHead><TableBody>
      {distribution.map(row => <TableRow key={row.label}><TableCell>{row.label}</TableCell><TableCell>{row.wins}</TableCell><TableCell>{row.losses}</TableCell></TableRow>)}
    </TableBody></Table>
    <Typography variant="h6" sx={{ mt: 3 }}>Frozen historical baseline</Typography>
    {historical?.metrics ? <><Alert severity="warning" sx={{ my: 1 }}>Exploratory development replay · {String(historical.data_manifest?.universe_scope ?? historical.assumptions.universe ?? 'universe scope unavailable')} · {String(historical.metrics.start_date ?? historical.data_manifest?.performance_start ?? '—')} to {String(historical.metrics.end_date ?? historical.data_manifest?.performance_end ?? '—')}. This is not the Nifty 100 scanner universe; current PIT/action/adjustment audit is incomplete, and no out-of-sample result is available.</Alert><Stack direction="row" spacing={1} flexWrap="wrap">{['trade_count', 'total_return_pct', 'expectancy_net_rupees', 'profit_factor', 'max_drawdown_pct', 'nifty50_tri_return_pct'].map(key => <Chip key={key} variant="outlined" label={`${key}: ${String(historical.metrics?.[key] ?? '—')}`} />)}</Stack></> : <Typography color="text.secondary">No readable historical replay bundle is available.</Typography>}
    <Typography variant="caption" display="block" sx={{ mt: 2 }}>Versions are never combined. Historical development results are not out-of-sample results.</Typography>
  </Panel>;
}

export function SettingsPage({ dashboard, onUniverseChange }: { dashboard: Dashboard; onUniverseChange?: () => void }) {
  const [health, setHealth] = useState<Record<string, unknown> | null>(null);
  const [riskProfile, setRiskProfile] = useState('baseline_fixed_v1');
  const [riskConfig, setRiskConfig] = useState<PaperRiskConfig | null>(null);
  const [intradayRiskConfig, setIntradayRiskConfig] = useState<IntradayRiskConfig | null>(null);
  const [audit, setAudit] = useState<{ changed_at: string; source: string; changes: Record<string, { from: unknown; to: unknown }> }[]>([]);
  const [message, setMessage] = useState(''); const [messageError, setMessageError] = useState(false);
  const [marketToolsOpen, setMarketToolsOpen] = useState(false);
  const [swingUniverse, setSwingUniverse] = useState<{universe_id: string; label: string; constituent_count: number; verified: boolean; retrieved_at_utc: string | null; source_type?: string | null; membership_effective_date?: string | null} | null>(null);
  const [universeBusy, setUniverseBusy] = useState(false);
  useEffect(() => {
    void api.kiteHealth().then(v => setHealth(v as unknown as Record<string, unknown>)).catch(() => setHealth(null));
    void api.swingUniverse().then(setSwingUniverse).catch(() => setSwingUniverse(null));
    void api.forwardPaper().then(v => setRiskProfile(v.summary.risk_profile));
    void api.forwardPaperRiskConfig().then(setRiskConfig).catch(reason => setMessage(reason instanceof Error ? reason.message : 'Risk settings unavailable.'));
    void api.intradayRiskConfig().then(setIntradayRiskConfig).catch(reason => setMessage(reason instanceof Error ? reason.message : 'Intraday risk settings unavailable.'));
    void api.forwardPaperRiskAudit().then(value => setAudit(value.changes)).catch(() => setAudit([]));
  }, []);
  const setRisk = async (value: string) => {
    setRiskProfile(value);
    try { await api.setForwardPaperRiskProfile(value); setMessageError(false); setMessage('Risk profile saved for new paper signals.'); }
    catch (reason) { setMessageError(true); setMessage(reason instanceof Error ? reason.message : 'Could not save risk profile.'); }
  };
  const changeNumber = (key: keyof PaperRiskConfig, value: string) => setRiskConfig(old => old ? { ...old, [key]: Number(value) } : old);
  const saveConfig = async () => {
    if (!riskConfig) return;
    try {
      setRiskConfig(await api.updateForwardPaperRiskConfig(riskConfig));
      const result = await api.forwardPaperRiskAudit(); setAudit(result.changes);
      setMessageError(false); setMessage('Validated risk settings saved and logged.');
    }
    catch (reason) { setMessageError(true); setMessage(reason instanceof Error ? reason.message : 'Could not save risk settings.'); }
  };
  const changeIntradayNumber = (key: keyof IntradayRiskConfig, value: string) =>
    setIntradayRiskConfig(old => old ? { ...old, [key]: Number(value) } : old);
  const saveIntradayConfig = async () => {
    if (!intradayRiskConfig) return;
    try {
      setIntradayRiskConfig(await api.updateIntradayRiskConfig(intradayRiskConfig));
      setMessageError(false); setMessage('Separate intraday risk settings saved.');
    } catch (reason) {
      setMessageError(true); setMessage(reason instanceof Error ? reason.message : 'Could not save intraday risk settings.');
    }
  };
  const changeSwingUniverse = async (universeId: string) => {
    setUniverseBusy(true); setMessage('Verifying constituents and switching the swing scanner…');
    try {
      const result = await api.setSwingUniverse(universeId);
      setSwingUniverse(old => old ? { ...old, ...result } : null);
      setMessageError(false);
      setMessage(result.message);
      onUniverseChange?.();
    } catch (reason) {
      setMessageError(true);
      setMessage(reason instanceof Error ? reason.message : 'Could not change swing scanner universe.');
    } finally { setUniverseBusy(false); }
  };
  const fields: [keyof PaperRiskConfig, string][] = [
    ['starting_capital', 'Starting capital (₹)'], ['max_deployment', 'Maximum deployment (₹)'],
    ['max_positions', 'Maximum positions'], ['max_position_value', 'Maximum position value (₹)'],
    ['reduced_risk_pct', 'Reduced risk (%)'], ['standard_risk_pct', 'Standard risk (%)'],
    ['exceptional_risk_pct', 'Exceptional risk (%)'], ['max_risk_per_trade_pct', 'Maximum risk per trade (%)'],
    ['max_aggregate_open_risk_pct', 'Maximum aggregate risk (%)'], ['daily_loss_limit_pct', 'Daily loss limit (%)'],
    ['max_drawdown_limit_pct', 'Maximum drawdown (%)'], ['max_entries_per_day', 'Maximum entries per day'],
    ['minimum_net_reward_risk', 'Minimum net reward-to-risk'], ['maximum_holding_sessions', 'Maximum holding sessions'],
  ];
  const intradayFields: [keyof IntradayRiskConfig, string][] = [
    ['starting_capital', 'Intraday starting capital (₹)'], ['max_deployment', 'Intraday deployment cap (₹)'],
    ['max_positions', 'Maximum concurrent positions'], ['max_position_value', 'Maximum position value (₹)'],
    ['minimum_average_daily_traded_value', 'Minimum average daily traded value (₹)'],
    ['maximum_spread_pct', 'Maximum spread (%)'],
    ['reduced_risk_pct', 'Reduced risk (%)'], ['standard_risk_pct', 'Standard risk (%)'],
    ['exceptional_risk_pct', 'Exceptional risk (%)'], ['max_risk_per_trade_pct', 'Maximum risk per trade (%)'],
    ['max_aggregate_risk_pct', 'Maximum aggregate risk (%)'], ['daily_loss_limit_pct', 'Daily loss limit (%)'],
    ['max_entries_per_day', 'Maximum entries per day'], ['minimum_net_reward_risk', 'Minimum net reward-to-risk'],
  ];
  return <Panel title="Settings">
    <Alert severity="info" sx={{ mb: 2 }}>Paper trading only. Broker order placement is disabled and cannot be activated here.</Alert>
    {message && <Alert severity={messageError ? 'warning' : 'success'} sx={{ mb: 2 }}>{message}</Alert>}
    <Typography variant="h6">Swing scanner universe</Typography>
    <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>This selection controls daily swing analysis, live Kite subscriptions, and which new signals can enter the paper book. A switch requires a fresh full scan; Nifty 500 can take longer.</Typography>
    <Select size="small" disabled={universeBusy} value={swingUniverse?.universe_id ?? dashboard.swing_universe.universe_id}
      onChange={event => void changeSwingUniverse(event.target.value)} sx={{ minWidth: 220 }}>
      <MenuItem value="NIFTY50">Nifty 50 · 50 stocks</MenuItem>
      <MenuItem value="NIFTY100">Nifty 100 · 100 stocks</MenuItem>
      <MenuItem value="NIFTY500">Nifty 500 · 500 stocks</MenuItem>
    </Select>
    <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.75 }}>
      {swingUniverse?.verified ? `${swingUniverse.constituent_count} verified EQ constituents · source snapshot ${swingUniverse.retrieved_at_utc ? new Date(swingUniverse.retrieved_at_utc).toLocaleString() : ''}${swingUniverse.membership_effective_date ? ` · official exclusion applied effective ${swingUniverse.membership_effective_date}` : ''}${swingUniverse.source_type === 'LEGACY_OFFICIAL_DOWNLOADER_CACHE_SOURCE_URL_UNRECORDED' ? ' · using the existing local NSE source cache because NSE is unreachable' : ''}` : 'Constituent list must be verified from NSE before scanning.'}
    </Typography>
    <Typography variant="h6">Account defaults</Typography>
    <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>Dashboard reports maximum risk per trade: {money(dashboard.risk_config.max_risk_per_trade)}. Settings below are validated before use.</Typography>
    {riskConfig && <><FormControlLabel control={<Switch checked={riskConfig.automatic_paper_trading_enabled} onChange={event => setRiskConfig(old => old ? { ...old, automatic_paper_trading_enabled: event.target.checked } : old)} />} label="Automatic paper entries enabled" /><Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'repeat(2,minmax(0,1fr))', lg: 'repeat(3,minmax(0,1fr))' }, gap: 1.5 }}>
      {fields.map(([key, label]) => <TextField key={key} size="small" type="number" label={label} value={riskConfig[key] as number} inputProps={{ min: 0, step: Number.isInteger(Number(riskConfig[key])) ? 1 : 'any' }} onChange={event => changeNumber(key, event.target.value)} />)}
    </Box><Button variant="contained" sx={{ mt: 1.5 }} onClick={() => void saveConfig()}>Save risk settings</Button></>}
    <Typography variant="h6" sx={{ mt: 3 }}>Separate intraday risk</Typography>
    <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>Forward paper experiments use live completed candles because historical validation data is unavailable. Results remain experimental and cannot enable broker orders.</Typography>
    {intradayRiskConfig && <>
      <Stack direction="row" spacing={2} flexWrap="wrap">
        <FormControlLabel control={<Switch checked={intradayRiskConfig.automatic_paper_trading_enabled} onChange={event => setIntradayRiskConfig(old => old ? { ...old, automatic_paper_trading_enabled: event.target.checked } : old)} />} label="Automatic intraday paper entries" />
        <FormControlLabel control={<Switch checked={intradayRiskConfig.allow_unvalidated_experimental} onChange={event => setIntradayRiskConfig(old => old ? { ...old, allow_unvalidated_experimental: event.target.checked } : old)} />} label="Experimental strategies" />
        <Chip color={intradayRiskConfig.automatic_paper_trading_enabled && intradayRiskConfig.allow_unvalidated_experimental ? 'success' : 'warning'} variant="outlined" label={intradayRiskConfig.automatic_paper_trading_enabled && intradayRiskConfig.allow_unvalidated_experimental ? 'Forward trial enabled' : 'Forward trial paused'} />
      </Stack>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'repeat(2,minmax(0,1fr))', lg: 'repeat(3,minmax(0,1fr))' }, gap: 1.5 }}>
        {intradayFields.map(([key, label]) => <TextField key={key} size="small" type="number" label={label}
          value={intradayRiskConfig[key] as number} inputProps={{ min: 0, step: Number.isInteger(Number(intradayRiskConfig[key])) ? 1 : 'any' }}
          onChange={event => changeIntradayNumber(key, event.target.value)} />)}
        <TextField size="small" label="Mandatory square-off (IST)" value={intradayRiskConfig.square_off_time}
          onChange={event => setIntradayRiskConfig(old => old ? { ...old, square_off_time: event.target.value } : old)} />
      </Box>
      <Typography variant="body2" sx={{ mt: 1 }}>Paper only · no live orders · max risk/trade {intradayRiskConfig.max_risk_per_trade_pct}% · aggregate risk {intradayRiskConfig.max_aggregate_risk_pct}% · daily loss {intradayRiskConfig.daily_loss_limit_pct}%.</Typography>
      <Button variant="outlined" sx={{ mt: 1 }} onClick={() => void saveIntradayConfig()}>Save intraday settings</Button>
    </>}
    <Typography variant="h6" sx={{ mt: 2 }}>Recent settings changes</Typography>
    {audit.length ? audit.slice(0, 5).map(item => <Typography key={`${item.changed_at}-${item.source}`} variant="body2" color="text.secondary">{item.changed_at} · {Object.entries(item.changes).map(([key, value]) => `${key}: ${String(value.from)} → ${String(value.to)}`).join(' · ')}</Typography>) : <Typography variant="body2" color="text.secondary">No risk setting changes recorded.</Typography>}
    <Typography variant="h6" sx={{ mt: 3 }}>Paper strategy and execution</Typography>
    <Select size="small" value={riskProfile} onChange={event => void setRisk(event.target.value)}><MenuItem value="baseline_fixed_v1">Fixed baseline risk</MenuItem><MenuItem value="adaptive_risk_v1">Adaptive risk</MenuItem></Select>
    <Typography variant="body2" sx={{ mt: 1 }}>{riskConfig?.automatic_paper_trading_enabled ? 'Automatic entries and exits enabled' : 'New entries paused; open positions continue to be monitored and exited automatically'} · minimum net reward-to-risk {riskConfig?.minimum_net_reward_risk ?? '—'} · maximum holding {riskConfig?.maximum_holding_sessions ?? '—'} sessions.</Typography>
    <Typography variant="body2" sx={{ mt: 2 }}>Selected historically validated strategies: 0 (research gate incomplete).</Typography>
    <Typography variant="h6" sx={{ mt: 3 }}>Provider health</Typography>
    <Typography variant="body2">Kite: {health ? String(health.status ?? health.authenticated ?? 'status available') : 'Unavailable or not authenticated'}</Typography>
    <Typography variant="caption">Kite access is read-only; live orders remain disabled.</Typography>
    <Accordion expanded={marketToolsOpen} onChange={(_, expanded) => setMarketToolsOpen(expanded)} sx={{ mt: 2 }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography fontWeight={650}>Kite connection and market-data tools · separate Nifty 500 quotes</Typography></AccordionSummary>
      <AccordionDetails>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>Connect or refresh Kite, inspect archived history, and review quote monitoring. Open positions are subscribed for exit triggers; next-session queued entries are subscribed for limit-touch observation. A quote touch is audited, while daily OHLC and risk gates remain the authority for simulated fills.</Typography>
        {marketToolsOpen && <LiveMarket swingUniverseLabel={swingUniverse?.label ?? dashboard.swing_universe.label} />}
      </AccordionDetails>
    </Accordion>
  </Panel>;
}
