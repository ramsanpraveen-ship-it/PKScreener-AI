import { useCallback, useEffect, useState } from 'react';
import { Alert, Box, Button, Card, CardContent, Chip, CircularProgress, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import { api, type LiveSwingScan } from './api';

const number = (value: number | string | null | undefined, digits = 2) => {
  const n = value == null ? NaN : Number(value);
  return Number.isFinite(n) ? n.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits }) : '—';
};
const money = (value: number | string | null | undefined) => {
  const n = value == null ? NaN : Number(value);
  return Number.isFinite(n) ? `₹${n.toLocaleString('en-IN', { maximumFractionDigits: 2 })}` : '—';
};
const volume = (value: number | null | undefined) => value == null ? '—' : Number(value).toLocaleString('en-IN', { maximumFractionDigits: 0 });
const stateLabel: Record<string, string> = {
  SETUP_WATCH: 'Setup identified',
  BREAKOUT_CONFIRMED: 'Breakout confirmed · paper risk gates apply',
  WAITING_FOR_BREAKOUT: 'Waiting for breakout',
  WAITING_FOR_CANDLE_CONFIRMATION: 'Waiting for completed 1m candle',
  WAITING_FOR_VOLUME_CONFIRMATION: 'Waiting for volume confirmation',
  ENTRY_NO_LONGER_VALID: 'Entry no longer valid',
  LIVE_DATA_UNAVAILABLE: 'Live data unavailable',
  MARKET_CLOSED: 'Market closed',
};

export default function LiveSwingScanner({ active = true }: { active?: boolean }) {
  const [data, setData] = useState<LiveSwingScan | null>(null);
  const [error, setError] = useState('');
  const [scanActionError, setScanActionError] = useState('');
  const refresh = useCallback(async () => {
    try { setData(await api.liveSwing()); setError(''); }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Live swing scanner is unavailable.'); }
  }, []);
  const refreshDailyScan = async () => {
    setScanActionError('');
    try { await api.refreshLiveSwingDaily(); await refresh(); }
    catch (reason) { setScanActionError(reason instanceof Error ? reason.message : 'Could not start the Kite historical scan.'); }
  };
  useEffect(() => {
    if (!active) return;
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5_000);
    return () => window.clearInterval(timer);
  }, [active, refresh]);

  const stream = data?.stream;
  const healthy = stream?.state === 'LIVE' && (stream?.stale_instruments ?? 0) === 0;
  const dateTime = (value?: string | null) => value ? new Date(value).toLocaleString() : '—';
  return <Card variant="outlined">
    <CardContent>
      <Stack direction={{ xs: 'column', md: 'row' }} justifyContent="space-between" alignItems={{ md: 'center' }} spacing={1}>
        <Box>
          <Typography variant="h6" fontWeight={700}>Live swing analysis</Typography>
          <Typography variant="body2" color="text.secondary">Kite Historical API daily candles define setups; Kite full-mode WebSocket ticks and completed one-minute candles confirm them.</Typography>
        </Box>
        <Stack direction="row" spacing={1} alignItems="center">
          <Chip color={healthy ? 'success' : 'warning'} label={`${stream?.state ?? 'DISCONNECTED'} · ${data?.market_open ? 'Market open' : 'Market closed'}`} />
          {data?.kite_auth?.authenticated && data.historical_scan_status !== 'FRESH' && <Button variant="outlined" size="small" onClick={() => void refreshDailyScan()} disabled={data.daily_scan_refresh?.status === 'RUNNING'} startIcon={data.daily_scan_refresh?.status === 'RUNNING' ? <CircularProgress size={14} /> : undefined}>{data.daily_scan_refresh?.status === 'RUNNING' ? 'Refreshing Kite history…' : 'Refresh daily scan'}</Button>}
        </Stack>
      </Stack>
      <Stack direction="row" spacing={1} flexWrap="wrap" sx={{ my: 1.5 }}>
        <Chip size="small" variant="outlined" color={data?.kite_auth?.authenticated ? 'success' : 'warning'} label={`Kite auth: ${data?.kite_auth?.authenticated ? 'connected' : 'reconnect required'}`} />
        <Chip size="small" variant="outlined" label={`Kite stream: ${stream?.mode?.toUpperCase() ?? '—'}`} />
        <Chip size="small" variant="outlined" label={`${data?.universe_label ?? 'Nifty 100'} universe · ${data?.universe_count ?? 100} stocks`} />
        <Chip size="small" variant="outlined" label={`Receiving: ${stream?.receiving_instruments ?? 0}`} />
        <Chip size="small" variant="outlined" color={(stream?.stale_instruments ?? 0) ? 'warning' : 'default'} label={`No fresh tick: ${stream?.stale_instruments ?? 0}`} />
        <Chip size="small" variant="outlined" label={`Reconnects: ${stream?.reconnect_count ?? 0}`} />
        <Chip size="small" variant="outlined" label={`Last tick: ${stream?.last_tick_age_seconds == null ? '—' : `${stream.last_tick_age_seconds}s ago`}`} />
        <Chip size="small" variant="outlined" label={`Daily setup session: ${data?.expected_daily_session ?? '—'}`} />
        <Chip size="small" variant="outlined" label={`History sync: ${dateTime(data?.last_historical_sync_at)}`} />
      </Stack>
      {error && <Alert severity="error" sx={{ mb: 1 }}>{error}</Alert>}
      {data?.subscription_error && <Alert severity="warning" sx={{ mb: 1 }}>{data?.universe_label ?? 'Swing universe'} stream subscription failed: {data.subscription_error}</Alert>}
      {data?.historical_scan_status !== 'FRESH' && <Alert severity="warning" sx={{ mb: 1 }}>{data?.historical_scan_message ?? `A complete fresh ${data?.universe_label ?? 'swing universe'} daily scan is required before live setup analysis.`} Live setups and automatic entries remain disabled until it passes.</Alert>}
      {data?.daily_scan_refresh?.status === 'RUNNING' && <Alert severity="info" sx={{ mb: 1 }}>{data.daily_scan_refresh.queued_universe_id ? `Finishing the ${data.daily_scan_refresh.universe_id ?? 'current'} scan first; ${data.universe_label ?? 'the selected universe'} is queued next.` : `Refreshing two years of daily candles for the selected ${data?.universe_label ?? 'swing universe'} and Nifty 50 benchmark from Kite Historical API.`} This can take a few minutes; live paper entries stay gated until all dates pass freshness checks.</Alert>}
      {(data?.daily_scan_refresh?.status === 'FAILED' || scanActionError) && <Alert severity="error" sx={{ mb: 1 }}>{scanActionError || data?.daily_scan_refresh?.error || 'Kite historical scan failed.'}</Alert>}
      {data?.historical_scan_status === 'FRESH' && !healthy && <Alert severity="warning" sx={{ mb: 1 }}>The Kite stream is disconnected or at least one subscribed instrument has no fresh tick. No stale quote is shown as live and live entries are blocked.</Alert>}
      {stream?.last_error && <Alert severity="warning" sx={{ mb: 1 }}>{stream.last_error}</Alert>}
      {data?.kite_auth && !data.kite_auth.authenticated && <Alert severity="warning" sx={{ mb: 1 }}>Kite's daily access token is missing or expired. Reconnect Kite in Settings; no live analysis or entries can run without an authenticated feed.</Alert>}
      <Box sx={{ overflowX: 'auto' }}>
        <Table size="small" stickyHeader>
          <TableHead><TableRow>{['Symbol / setup','Live price','Change','Pivot / trigger','Stop','Target','Net R:R','Volume vs expected by now','Status','Last update'].map(label => <TableCell key={label}>{label}</TableCell>)}</TableRow></TableHead>
          <TableBody>
            {(data?.setups ?? []).map(row => <TableRow key={row.symbol} hover>
              <TableCell>{row.symbol}<Typography variant="caption" display="block" color="text.secondary">{row.pattern ?? row.candidate_status}</Typography></TableCell>
              <TableCell>{row.price_state === 'LIVE' ? money(row.live_price) : '—'}<Typography variant="caption" display="block" color="text.secondary">{row.price_state === 'LIVE' ? 'LIVE' : 'STALE / UNAVAILABLE'}</Typography></TableCell>
              <TableCell>{row.change_pct == null ? '—' : `${row.change_pct >= 0 ? '+' : ''}${number(row.change_pct)}%`}<Typography variant="caption" display="block" color="text.secondary">Prev close {money(row.previous_close)}</Typography></TableCell>
              <TableCell>{money(row.pivot_price)}<Typography variant="caption" display="block" color="text.secondary">Trigger {money(row.breakout_level)} · Ext {row.price_extension_pct == null ? '—' : `${number(row.price_extension_pct)}%`}</Typography></TableCell>
              <TableCell>{money(row.stop_loss)}</TableCell><TableCell>{money(row.target_price)}</TableCell>
              <TableCell>{number(row.expected_net_reward_risk)}R</TableCell>
              <TableCell>{volume(row.live_volume)}<Typography variant="caption" display="block" color="text.secondary">{row.live_volume_ratio_vs_expected_by_now == null ? 'volume reference unavailable' : `${number(row.live_volume_ratio_vs_expected_by_now)}× expected by now`}</Typography></TableCell>
              <TableCell>
                <Chip size="small" variant="outlined" color={row.live_status === 'BREAKOUT_CONFIRMED' ? 'success' : row.live_status === 'LIVE_DATA_UNAVAILABLE' || row.live_status === 'ENTRY_NO_LONGER_VALID' ? 'warning' : 'default'} label={stateLabel[row.live_status] ?? row.live_status} />
                {row.live_status === 'WAITING_FOR_CANDLE_CONFIRMATION' && <Typography variant="caption" display="block" color="text.secondary">
                  {row.completed_1m_timestamp
                    ? `1m close ${money(row.completed_1m_close)} · strength ${row.completed_1m_close_position == null ? '—' : `${number(row.completed_1m_close_position * 100)}%`} · ${row.completed_1m_age_seconds == null ? 'age —' : `age ${number(row.completed_1m_age_seconds)}s`}`
                    : 'No completed 1m candle received yet'}
                </Typography>}
              </TableCell>
              <TableCell>{dateTime(row.last_update)}<Typography variant="caption" display="block" color="text.secondary">Quote age {row.quote_age_seconds == null ? '—' : `${row.quote_age_seconds}s`}</Typography></TableCell>
            </TableRow>)}
            {!data?.setups.length && <TableRow><TableCell colSpan={10} align="center" sx={{ py: 2 }}>{data?.historical_scan_status === 'FRESH' ? 'No historically qualified setups to monitor.' : 'Waiting for a fresh validated daily scan.'}</TableCell></TableRow>}
          </TableBody>
        </Table>
      </Box>
      <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>
        Volume confirmation compares cumulative live volume with a linear estimate of expected volume by this time, based on the 20-day daily average. This is a proxy because historical same-time volume curves are unavailable. A signal requires the first completed 1-minute candle to cross and close above the trigger with at least 70% close strength, plus 1.5× the estimated expected volume before the one-minute confirmation window expires. Later candles cannot reuse an old breakout. Forming candles are never used. Paper only; broker orders disabled.
      </Typography>
    </CardContent>
  </Card>;
}
