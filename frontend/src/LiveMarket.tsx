import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Box, Button, Card, CardContent, CircularProgress, Divider,
  MenuItem, Table, TableBody, TableCell, TableHead, TableRow, TextField,
  Typography,
} from '@mui/material';
import RefreshIcon from '@mui/icons-material/Refresh';
import { api, localDate, type KiteHealth, type KiteHistoryResult, type KiteMinuteObservation, type KiteQualityReport, type KiteStreamObservations, type KiteStreamStatus, type LiveMarket as LiveMarketData, type LivePaperMonitor } from './api';

const money = (value: number | null | undefined) =>
  value == null || !Number.isFinite(value) ? '—' : `₹${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;
const volume = (value: number | null | undefined) =>
  value == null || !Number.isFinite(value) ? '—' : value.toLocaleString('en-IN');
const turnover = (price: number | null | undefined, shares: number | undefined) =>
  price == null || !shares ? '—' : `₹${(price * shares / 10_000_000).toLocaleString('en-IN', { maximumFractionDigits: 1 })} Cr`;
const dateString = (value: Date) => new Date(value.getTime() - value.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);

export default function LiveMarket({ swingUniverseLabel = 'Nifty 100' }: { swingUniverseLabel?: string }) {
  const [data, setData] = useState<LiveMarketData | null>(null);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState('');
  const [connectError, setConnectError] = useState('');
  const [health, setHealth] = useState<KiteHealth | null>(null);
  const [healthError, setHealthError] = useState('');
  const [history, setHistory] = useState<KiteHistoryResult | null>(null);
  const [qualityReport, setQualityReport] = useState<KiteQualityReport | null>(null);
  const [historyError, setHistoryError] = useState('');
  const [qualityError, setQualityError] = useState('');
  const [historyLoading, setHistoryLoading] = useState(false);
  const [qualityLoading, setQualityLoading] = useState(false);
  const [masterLoading, setMasterLoading] = useState(false);
  const [masterMessage, setMasterMessage] = useState('');
  const [stream, setStream] = useState<KiteStreamStatus | null>(null);
  const [observations, setObservations] = useState<KiteStreamObservations | null>(null);
  const [paperMonitor, setPaperMonitor] = useState<LivePaperMonitor | null>(null);
  const [streamSymbols, setStreamSymbols] = useState('INFY, RELIANCE, TCS');
  const [streamBusy, setStreamBusy] = useState(false);
  const streamRef = useRef<KiteStreamStatus | null>(null);
  const lastPaperSubscribeAttempt = useRef(0);
  const [historySymbol, setHistorySymbol] = useState('INFY');
  const [historyInterval, setHistoryInterval] = useState('day');
  const [historyEnd, setHistoryEnd] = useState(localDate());
  const [historyStart, setHistoryStart] = useState(() => {
    const start = new Date();
    start.setDate(start.getDate() - 30);
    return dateString(start);
  });

  const refresh = useCallback(async (force = false) => {
    setLoading(true);
    try { setData(await api.liveMarket(force)); }
    catch (error) {
      setData({
        available: false,
        status: 'API_ERROR',
        message: error instanceof Error ? error.message : 'Live quote service is unavailable.',
        live_orders_enabled: false,
        quotes: [],
      });
    } finally { setLoading(false); }
  }, []);

  const refreshHealth = useCallback(async () => {
    try {
      const result = await api.kiteHealth();
      setHealth(result);
      if (result.stream) setStream(result.stream);
      setHealthError('');
    } catch (error) {
      setHealthError(error instanceof Error ? error.message : 'Kite status is unavailable.');
    }
  }, []);

  const refreshStream = useCallback(async () => {
    let currentStream = streamRef.current;
    try { currentStream = await api.kiteStreamStatus(); streamRef.current = currentStream; setStream(currentStream); } catch { /* Health panel reports API availability. */ }
    try { setObservations(await api.kiteStreamObservations()); } catch { /* Stream status remains available independently. */ }
    try {
      const monitor = await api.forwardPaperLiveMonitor();
      setPaperMonitor(monitor);
      const missingPositionQuoteSubscription = monitor.positions.some(position => !currentStream?.symbols.includes(position.symbol));
      if (missingPositionQuoteSubscription && Date.now() - lastPaperSubscribeAttempt.current >= 30_000) {
        lastPaperSubscribeAttempt.current = Date.now();
        const updated = await api.ensureKitePaperStream();
        currentStream = updated;
        streamRef.current = updated;
        setStream(updated);
        setConnectError('');
      }
    } catch (error) {
      if (lastPaperSubscribeAttempt.current && Date.now() - lastPaperSubscribeAttempt.current < 35_000) {
        setConnectError(error instanceof Error ? `Automatic paper quote monitoring could not start: ${error.message}` : 'Automatic paper quote monitoring could not start.');
      }
    }
  }, []);

  useEffect(() => {
    void refresh();
    void refreshHealth();
    void refreshStream();
    const timer = window.setInterval(() => void refresh(), 60_000);
    const streamTimer = window.setInterval(() => void refreshStream(), 5_000);
    return () => { window.clearInterval(timer); window.clearInterval(streamTimer); };
  }, [refresh, refreshHealth, refreshStream]);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== 'http://127.0.0.1:8000' || event.data?.type !== 'kite-auth-complete') return;
      if (!event.data.success) setConnectError('Kite login did not complete. Check the Kite app redirect URL, then try again.');
      else { setConnectError(''); void refresh(true); void refreshHealth(); }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [refresh, refreshHealth]);

  const connectKite = async () => {
    const popup = window.open('about:blank', 'kite-connect', 'popup,width=520,height=720');
    if (!popup) { setConnectError('Allow pop-ups for this local dashboard, then try Connect Kite again.'); return; }
    try {
      const { login_url: loginUrl } = await api.kiteConnect();
      popup.location.href = loginUrl;
      setConnectError('');
    } catch (error) {
      popup.close();
      setConnectError(error instanceof Error ? error.message : 'Could not start Kite login.');
    }
  };

  const downloadHistory = async () => {
    setHistoryLoading(true);
    setHistoryError('');
    setHistory(null);
    try {
      const result = await api.kiteHistorical({
        symbol: historySymbol.trim().toUpperCase(), interval: historyInterval,
        start_date: historyStart, end_date: historyEnd,
      });
      setHistory(result);
      setQualityReport(await api.kiteQuality(result.symbol, result.interval));
      await refreshHealth();
    } catch (error) {
      setHistoryError(error instanceof Error ? error.message : 'Historical candle request failed.');
    } finally { setHistoryLoading(false); }
  };

  const checkArchivedQuality = async () => {
    setQualityLoading(true);
    setQualityError('');
    try {
      const report = await api.kiteQuality(historySymbol.trim().toUpperCase(), historyInterval);
      setQualityReport(report);
    } catch (error) {
      setQualityError(error instanceof Error ? error.message : 'Could not inspect archived data quality.');
    } finally { setQualityLoading(false); }
  };

  const refreshInstruments = async () => {
    setMasterLoading(true);
    setMasterMessage('');
    try {
      const result = await api.refreshKiteInstruments() as { instrument_count: number; snapshot: string };
      setMasterMessage(`Archived ${result.instrument_count} current NSE instruments (${result.snapshot}).`);
      await refreshHealth();
    } catch (error) {
      setMasterMessage(error instanceof Error ? error.message : 'Instrument refresh failed.');
    } finally { setMasterLoading(false); }
  };

  const refreshClassifications = async () => {
    setMasterLoading(true);
    setMasterMessage('');
    try {
      const result = await api.refreshKiteClassifications();
      setMasterMessage(`Archived ${result.symbol_count} current NSE classifications (${result.snapshot}); not historical data.`);
      await refreshHealth();
    } catch (error) {
      setMasterMessage(error instanceof Error ? error.message : 'NSE classification refresh failed.');
    } finally { setMasterLoading(false); }
  };

  const startStream = async () => {
    setStreamBusy(true);
    try {
      const symbols = [...new Set(streamSymbols.split(',').map(value => value.trim().toUpperCase()).filter(Boolean))];
      setStream(await api.startKiteStream(symbols));
    } catch (error) {
      setConnectError(error instanceof Error ? error.message : 'Could not start Kite WebSocket stream.');
    } finally { setStreamBusy(false); }
  };

  const quotes = useMemo(() => (data?.quotes ?? [])
    .filter(row => row.symbol.includes(search.trim().toUpperCase()))
    .slice()
    .sort((a, b) => (b.change_pct ?? -Infinity) - (a.change_pct ?? -Infinity)), [data, search]);

  return <Card sx={{ mt: 3 }}><CardContent>
    <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: { xs: 'stretch', sm: 'center' }, gap: 1, flexDirection: { xs: 'column', sm: 'row' } }}>
      <Box>
        <Typography variant="h6" fontWeight={700}>Nifty 500 quote list · Kite Connect</Typography>
        <Typography variant="body2" color="text.secondary">Read-only quotes for the local Nifty 500 list, refreshed every minute. This is separate from the active {swingUniverseLabel} swing scanner and does not change its stock count.</Typography>
      </Box>
      <Button variant="outlined" startIcon={loading ? <CircularProgress size={16} /> : <RefreshIcon />} disabled={loading} onClick={() => void refresh(true)}>Refresh quotes</Button>
    </Box>

    {connectError && <Alert severity="warning" sx={{ mt: 2 }} onClose={() => setConnectError('')}>{connectError}</Alert>}
    <Divider sx={{ my: 2 }} />
    <Typography variant="subtitle1" fontWeight={700}>Managed read-only WebSocket monitor</Typography>
    <Typography variant="body2" color="text.secondary">Quote ticks are timestamp-checked, saved locally, and never create signals or orders. Subscriptions require the latest archived NSE instrument master.</Typography>
    <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', mt: 1 }}>
      <TextField size="small" label="Extra NSE symbols to monitor" value={streamSymbols} onChange={event => setStreamSymbols(event.target.value)} sx={{ minWidth: 310 }} />
      <Button variant="outlined" disabled={streamBusy} onClick={() => void startStream()}>Add symbols</Button>
      <Typography variant="body2">{stream?.state ?? 'DISCONNECTED'} · {stream?.subscribed_symbols ?? 0} symbols · {stream?.accepted_tick_count ?? 0} ticks · last tick {stream?.last_tick_age_seconds == null ? '—' : `${stream.last_tick_age_seconds}s ago`}</Typography>
    </Box>
    {stream?.last_error && <Alert severity="warning" sx={{ mt: 1 }}>{stream.last_error}</Alert>}
    <Alert severity="info" sx={{ mt: 1 }}>Intraday candles use observed ticks only. Live setup confirmation uses completed one-minute candles; forming bars never confirm an entry. The stream subscribes the selected {swingUniverseLabel} swing universe and open paper positions. Fresh in-session ticks simulate risk-checked paper entries plus stop-market or target-limit exits. No broker orders are placed.</Alert>
    <Typography variant="subtitle2" sx={{ mt: 1 }}>Current one-minute observations</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small"><TableHead><TableRow><TableCell>Symbol</TableCell><TableCell>Minute UTC</TableCell><TableCell>O / H / L / C</TableCell><TableCell>Ticks</TableCell></TableRow></TableHead><TableBody>
      {(observations?.current_minute_bars ?? []).map((bar: KiteMinuteObservation) => <TableRow key={bar.symbol}><TableCell>{bar.symbol}</TableCell><TableCell>{bar.minute_utc}</TableCell><TableCell>{[bar.open, bar.high, bar.low, bar.close].map(value => value.toFixed(2)).join(' / ')}</TableCell><TableCell>{bar.tick_count}{bar.complete ? '' : ' · forming'}</TableCell></TableRow>)}
      {!observations?.current_minute_bars.length && <TableRow><TableCell colSpan={4} align="center">No timestamped minute observations yet.</TableCell></TableRow>}
    </TableBody></Table></Box>
    <Typography variant="subtitle2" sx={{ mt: 1 }}>Open paper position alerts</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small"><TableHead><TableRow><TableCell>Symbol</TableCell><TableCell>Live price</TableCell><TableCell>Stop</TableCell><TableCell>Target</TableCell><TableCell>Monitor status</TableCell></TableRow></TableHead><TableBody>
      {(paperMonitor?.positions ?? []).map(position => <TableRow key={position.symbol}><TableCell>{position.symbol}</TableCell><TableCell>{money(position.last_price)}</TableCell><TableCell>{money(position.stop_loss)}</TableCell><TableCell>{money(position.target_price)}</TableCell><TableCell>{position.state}{position.quote_age_seconds != null ? ` · ${position.quote_age_seconds}s` : ''}</TableCell></TableRow>)}
      {!paperMonitor?.positions.length && <TableRow><TableCell colSpan={5} align="center">No open forward paper positions.</TableCell></TableRow>}
    </TableBody></Table></Box>
    {data && !data.available && <Alert severity={data.status === 'NOT_CONFIGURED' ? 'info' : 'warning'} sx={{ mt: 2 }}>
      {data.message} {data.status === 'NOT_CONFIGURED' && <>Create a Kite Connect app and set <code>KITE_API_KEY</code>, <code>KITE_API_SECRET</code>, and the registered <code>KITE_REDIRECT_URL</code> in your ignored local <code>.env</code>; then restart the API.</>}
      {(data.status === 'AUTH_REQUIRED' || data.status === 'AUTH_ERROR') && <Button size="small" sx={{ ml: 1 }} onClick={() => void connectKite()}>Connect Kite</Button>}
    </Alert>}

    {data?.available && <>
      <Alert severity="info" sx={{ mt: 2 }}>
        Live quotes are ranked by change from Kite’s previous close and help surface active stocks. Estimated turnover uses average price × traded volume. This live view does not create strategy signals, paper trades, or broker orders. Reconnect after Kite’s daily access-token expiry.
      </Alert>
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 1, flexWrap: 'wrap', mt: 2, mb: 1 }}>
        <Typography variant="caption" color="text.secondary">
          {data.symbol_count} / {data.requested_symbol_count} symbols · {data.universe_label ?? 'Nifty 500'} · Updated {data.fetched_at ? new Date(data.fetched_at).toLocaleTimeString() : '—'}
        </Typography>
        <TextField size="small" label="Filter symbol" value={search} onChange={event => setSearch(event.target.value)} sx={{ width: 190 }} />
      </Box>
      <Box sx={{ maxHeight: 520, overflow: 'auto' }}>
        <Table size="small" stickyHeader>
          <TableHead><TableRow><TableCell>Symbol</TableCell><TableCell align="right">Live LTP</TableCell><TableCell align="right">Prior close</TableCell><TableCell align="right">Change</TableCell><TableCell align="right">Volume</TableCell><TableCell align="right">Est. turnover</TableCell></TableRow></TableHead>
          <TableBody>
            {quotes.map(row => <TableRow key={row.symbol} hover>
              <TableCell>{row.symbol}</TableCell>
              <TableCell align="right">{money(row.ltp)}</TableCell>
              <TableCell align="right">{money(row.previous_close)}</TableCell>
              <TableCell align="right" sx={{ color: row.change_pct == null ? 'text.secondary' : row.change_pct >= 0 ? 'success.main' : 'error.main' }}>
                {row.change_pct == null ? '—' : `${row.change_pct >= 0 ? '+' : ''}${row.change_pct.toFixed(2)}%`}
              </TableCell>
              <TableCell align="right">{volume(row.volume)}</TableCell>
              <TableCell align="right">{turnover(row.average_price, row.volume)}</TableCell>
            </TableRow>)}
            {!quotes.length && <TableRow><TableCell colSpan={6} align="center">No matching quotes.</TableCell></TableRow>}
          </TableBody>
        </Table>
      </Box>
    </>}

    <Divider sx={{ my: 2 }} />
    <Typography variant="subtitle1" fontWeight={700}>Historical data and provider health</Typography>
    {healthError && <Alert severity="warning" sx={{ mt: 1 }}>{healthError}</Alert>}
    {health && <>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', mt: 1 }}>
        <Typography variant="body2" color="text.secondary">
          Credentials {health.configured ? 'configured' : 'missing'} · Session {health.authenticated ? 'connected' : 'disconnected'} · Instrument snapshots {health.instrument_snapshot_count} · Classifications {health.sector_classification_status ?? 'unknown'} · Orders disabled
        </Typography>
        {health.configured && !health.authenticated && <Button size="small" onClick={() => void connectKite()}>Connect Kite</Button>}
        {health.authenticated && <Button size="small" variant="outlined" disabled={masterLoading} onClick={() => void refreshInstruments()}>
          {masterLoading ? <CircularProgress size={16} /> : 'Refresh NSE instrument master'}
        </Button>}
        <Button size="small" variant="outlined" disabled={masterLoading} onClick={() => void refreshClassifications()}>
          {masterLoading ? <CircularProgress size={16} /> : 'Refresh NSE sector file'}
        </Button>
      </Box>
      {masterMessage && <Alert severity={masterMessage.startsWith('Archived') ? 'success' : 'warning'} sx={{ mt: 1 }}>{masterMessage}</Alert>}
      {health.sector_classification_status === 'AVAILABLE' && <Typography variant="caption" color="text.secondary">
        {health.sector_classification_count} symbols · as of {health.sector_classification_as_of ?? '—'} · industry group is a proxy, not measured return correlation.
      </Typography>}
      {!health.configured && <Alert severity="info" sx={{ mt: 1 }}>
        Set <code>KITE_API_KEY</code>, <code>KITE_API_SECRET</code>, and the registered <code>KITE_REDIRECT_URL</code> in the ignored local <code>.env</code>, then restart the API.
      </Alert>}
    </>}

    <Box component="form" onSubmit={event => { event.preventDefault(); void downloadHistory(); }} sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', alignItems: 'center', mt: 2 }}>
      <TextField size="small" label="NSE symbol" value={historySymbol} onChange={event => setHistorySymbol(event.target.value.toUpperCase())} sx={{ width: 150 }} />
      <TextField size="small" select label="Interval" value={historyInterval} onChange={event => setHistoryInterval(event.target.value)} sx={{ width: 140 }}>
        {['day', 'minute', '3minute', '5minute', '10minute', '15minute', '30minute', '60minute'].map(value => <MenuItem key={value} value={value}>{value}</MenuItem>)}
      </TextField>
      <TextField size="small" type="date" label="From" value={historyStart} onChange={event => setHistoryStart(event.target.value)} InputLabelProps={{ shrink: true }} />
      <TextField size="small" type="date" label="To" value={historyEnd} onChange={event => setHistoryEnd(event.target.value)} InputLabelProps={{ shrink: true }} />
      <Button type="submit" variant="contained" disabled={!health?.authenticated || historyLoading || !historySymbol || !historyStart || !historyEnd}>
        {historyLoading ? <CircularProgress size={18} color="inherit" /> : 'Fetch and archive candles'}
      </Button>
      <Button type="button" variant="outlined" disabled={qualityLoading || !historySymbol} onClick={() => void checkArchivedQuality()}>
        {qualityLoading ? <CircularProgress size={18} /> : 'Check archived quality'}
      </Button>
    </Box>
    <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>
      History is stored locally as raw and normalized data. Provider candles are unadjusted, and session coverage is unverified; these records do not feed the scanner or backtest.
    </Typography>
    {historyError && <Alert severity="warning" sx={{ mt: 1 }}>{historyError}</Alert>}
    {qualityError && <Alert severity="warning" sx={{ mt: 1 }}>{qualityError}</Alert>}
    {qualityReport && <Alert severity="info" sx={{ mt: 1 }}>
      Archived {qualityReport.row_count} bars for {qualityReport.symbol}: {qualityReport.session_coverage_verified ? `session check ${qualityReport.coverage_method}` : `session coverage unverified${qualityReport.calendar_unavailable_reason ? ` (${qualityReport.calendar_unavailable_reason})` : ''}`}; missing {qualityReport.missing_sessions?.length ?? 'unknown'}, unexpected {qualityReport.unexpected_sessions?.length ?? 'unknown'}, duplicates {qualityReport.duplicate_rows}, zero-volume {qualityReport.zero_volume_rows}, price gaps {qualityReport.price_discontinuities_20pct.length}, volume spikes {qualityReport.volume_spikes_over_10x_prior_median.length}. Corporate actions: {qualityReport.corporate_actions_status}. Backtest eligible: no.
    </Alert>}
    {history && <>
      <Alert severity="warning" sx={{ mt: 1 }}>
        Archived {history.candle_count} {history.interval} candles for {history.symbol} ({history.start_date} to {history.end_date}). Adjustment: {history.adjustment_status}; corporate actions: {history.corporate_actions_status ?? 'not verified'}; session coverage verified: {history.session_coverage_verified ? 'yes' : 'no'}; missing sessions: {history.missing_sessions?.length ?? 'unknown'}; unexpected sessions: {history.unexpected_sessions?.length ?? 'unknown'}; price jumps over 20%: {history.price_discontinuities_20pct?.length ?? 0}. Backtest eligible: no. {history.calendar_unavailable_reason ?? ''}
      </Alert>
      <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>
        Files: {history.normalized_archive} · {history.raw_archive} · {history.manifest ?? 'manifest unavailable'} · zero-volume rows: {history.zero_volume_rows} · duplicates: {history.duplicate_rows}
      </Typography>
      <Box sx={{ maxHeight: 300, overflow: 'auto', mt: 1 }}>
        <Table size="small" stickyHeader>
          <TableHead><TableRow><TableCell>Timestamp</TableCell><TableCell align="right">Open</TableCell><TableCell align="right">High</TableCell><TableCell align="right">Low</TableCell><TableCell align="right">Close</TableCell><TableCell align="right">Volume</TableCell></TableRow></TableHead>
          <TableBody>
            {history.candles.slice(-30).reverse().map(row => <TableRow key={row.timestamp} hover>
              <TableCell>{new Date(row.timestamp).toLocaleString()}</TableCell>
              <TableCell align="right">{money(row.open)}</TableCell><TableCell align="right">{money(row.high)}</TableCell>
              <TableCell align="right">{money(row.low)}</TableCell><TableCell align="right">{money(row.close)}</TableCell>
              <TableCell align="right">{volume(row.volume)}</TableCell>
            </TableRow>)}
          </TableBody>
        </Table>
      </Box>
    </>}
  </CardContent></Card>;
}
