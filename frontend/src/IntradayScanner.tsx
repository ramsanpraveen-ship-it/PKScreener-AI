import { useEffect, useState } from 'react';
import { Alert, Box, Card, CardContent, Chip, CircularProgress, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import { api, type IntradayResearch, type IntradayScannerSnapshot } from './api';

export default function IntradayScanner({ active = true }: { active?: boolean }) {
  const [scan, setScan] = useState<IntradayScannerSnapshot | null>(null);
  const [research, setResearch] = useState<IntradayResearch | null>(null);
  const [error, setError] = useState('');
  const liveAnalysis = scan?.live_analysis ?? [];
  const validatedSetups = scan?.candidates ?? [];

  useEffect(() => {
    if (!active) return;
    let mounted = true;
    const refresh = async () => {
      try {
        const [nextScan, nextResearch] = await Promise.all([api.intradayScanner(), api.intradayResearch()]);
        if (mounted) { setScan(nextScan); setResearch(nextResearch); setError(''); }
      } catch (reason) {
        if (mounted) setError(reason instanceof Error ? reason.message : 'Intraday scanner is unavailable.');
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 10_000);
    return () => { mounted = false; window.clearInterval(timer); };
  }, [active]);

  return <Stack spacing={2}>
    {error && <Alert severity="error">{error}</Alert>}
    <Stack direction="row" spacing={1} flexWrap="wrap">
      <Chip color={scan?.stream_connected ? 'success' : 'warning'} variant="outlined" label={`Kite stream: ${scan?.stream_state ?? 'loading'}`} />
      <Chip variant="outlined" label={`Nifty 100 EQ · ${scan?.universe_count ?? 100}`} />
      <Chip variant="outlined" label={`Fresh quotes: ${scan?.fresh_live_quote_count ?? 0}`} />
      <Chip color={scan?.market_filters?.allow_entry ? 'success' : 'warning'} variant="outlined" label={`Historical filters: ${scan?.market_filters?.status ?? 'loading'}`} />
      <Chip color="warning" variant="outlined" label="Validated strategies: 0" />
      <Chip color={scan?.paper_trial?.enabled ? 'success' : 'default'} variant="outlined" label={`Experimental paper trial: ${scan?.paper_trial?.enabled ? 'ON' : 'OFF'}`} />
    </Stack>
    <Alert severity="warning">{scan?.message ?? 'Loading separate intraday scanner.'} No unqualified symbols are shown or backfilled. Tick-observed WebSocket candles are not historical validation evidence.</Alert>
    {scan?.market_filters && <Typography variant="body2" color="text.secondary">
      Nifty 50 {scan.market_filters.nifty50_change_pct == null ? '—' : `${scan.market_filters.nifty50_change_pct.toFixed(2)}%`} ·
      Nifty 100 advancing {scan.market_filters.nifty100_advancing_pct == null ? '—' : `${scan.market_filters.nifty100_advancing_pct.toFixed(0)}%`} ({scan.market_filters.nifty100_compared_count} quotes) ·
      Index range {scan.market_filters.nifty50_intraday_range_pct == null ? '—' : `${scan.market_filters.nifty50_intraday_range_pct.toFixed(2)}%`}.
      {' '}Historical validation waits on: {scan.market_filters.missing_inputs.join(', ')}. The paper trial checks current-session Kite VWAP separately.
    </Typography>}
    <Card><CardContent>
      <Typography variant="h6" fontWeight={700}>Live Nifty 100 stock analysis</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
        Ranked from fresh Kite quotes using change, Nifty 50 relative strength, live average price/VWAP, and day range. These are market observations, not validated strategy entries.
      </Typography>
      {!scan ? <CircularProgress size={24} /> : scan.live_analysis === undefined ? <Box sx={{ py: 2 }}>
        <Typography fontWeight={600}>Live analysis API needs reload</Typography>
        <Typography variant="body2" color="text.secondary">The connected API is returning quotes without the live-analysis fields. Restart the local API service to load the updated scanner endpoint.</Typography>
      </Box> : liveAnalysis.length ? <Table size="small"><TableHead><TableRow>
        {['Symbol', 'Live price', 'Change', 'Vs Nifty 50', 'VWAP', 'Day range', 'Volume', 'Spread', 'Read'].map(label => <TableCell key={label}>{label}</TableCell>)}
      </TableRow></TableHead><TableBody>{liveAnalysis.map(row => <TableRow key={row.symbol}>
        <TableCell>{row.symbol}</TableCell><TableCell>{row.live_price.toFixed(2)}</TableCell>
        <TableCell>{row.change_pct > 0 ? '+' : ''}{row.change_pct.toFixed(2)}%</TableCell>
        <TableCell>{row.relative_strength_pct == null ? '—' : `${row.relative_strength_pct > 0 ? '+' : ''}${row.relative_strength_pct.toFixed(2)}%`}</TableCell>
        <TableCell>{row.vwap_position}{row.vwap_distance_pct == null ? '' : ` ${row.vwap_distance_pct > 0 ? '+' : ''}${row.vwap_distance_pct.toFixed(2)}%`}</TableCell>
        <TableCell>{row.day_range_position_pct == null ? '—' : `${row.day_range_position_pct.toFixed(0)}%`}</TableCell>
        <TableCell>{row.volume_so_far.toLocaleString('en-IN')}</TableCell>
        <TableCell>{row.spread_pct == null ? '—' : `${row.spread_pct.toFixed(3)}%`}</TableCell>
        <TableCell>{row.analysis.replaceAll('_', ' ')}</TableCell>
      </TableRow>)}</TableBody></Table> : <Box sx={{ py: 2 }}>
        <Typography fontWeight={600}>No fresh analyzable quotes</Typography>
        <Typography variant="body2" color="text.secondary">Connect Kite and wait for exchange-timestamped Nifty 100 quotes with usable daily OHLC.</Typography>
      </Box>}
    </CardContent></Card>
    <Card><CardContent>
      <Typography variant="h6" fontWeight={700}>Forward paper experiment</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
        Rule v2 waits until 10:00 and requires rising VWAP, aligned rising EMAs, a strong green close, and one entry per stock per session. Uses live-only completed candles; this remains experimental forward evidence, not historical validation. Broker orders are disabled.
      </Typography>
      {scan?.paper_trial?.enabled ? <>
        <Typography variant="body2" sx={{ mb: 1 }}>
          Open {scan.paper_trial.summary.open_trades} · Closed {scan.paper_trial.summary.closed_trades} ·
          Win rate {scan.paper_trial.summary.win_rate_percent == null ? '—' : `${scan.paper_trial.summary.win_rate_percent.toFixed(1)}%`} ·
          Net P&amp;L ₹{scan.paper_trial.summary.net_realized_pnl.toLocaleString('en-IN')} ·
          Open P&amp;L ₹{scan.paper_trial.summary.unrealized_pnl.toLocaleString('en-IN')}
        </Typography>
        {scan.paper_trial.strategy_performance.length > 0 && <Table size="small"><TableHead><TableRow>
          {['Strategy', 'Trades', 'Closed', 'Win rate', 'Net P&L', 'Profit factor'].map(label => <TableCell key={label}>{label}</TableCell>)}
        </TableRow></TableHead><TableBody>{scan.paper_trial.strategy_performance.map(row => <TableRow key={row.strategy_id}>
          <TableCell>{row.strategy_name}</TableCell><TableCell>{row.trade_count}</TableCell><TableCell>{row.closed_count}</TableCell>
          <TableCell>{row.win_rate_pct == null ? '—' : `${row.win_rate_pct.toFixed(1)}%`}</TableCell>
          <TableCell>₹{row.net_pnl.toLocaleString('en-IN')}</TableCell><TableCell>{row.profit_factor ?? '—'}</TableCell>
        </TableRow>)}</TableBody></Table>}
        {scan.paper_trial.trades.length > 0 && <Table size="small"><TableHead><TableRow>
          {['Symbol', 'Strategy', 'Entry time', 'Entry', 'LTP', 'Paper qty', 'Stop', 'Target', 'Status', 'Exit', 'Net P&L'].map(label => <TableCell key={label}>{label}</TableCell>)}
        </TableRow></TableHead><TableBody>{scan.paper_trial.trades.map(row => <TableRow key={row.id}>
          <TableCell>{row.symbol}</TableCell><TableCell>{row.strategy_version?.split(':').slice(1).join(' ').replaceAll('_', ' ') ?? '—'}</TableCell>
          <TableCell>{row.entry_date ?? row.signal_date}</TableCell><TableCell>{row.entry_price?.toFixed(2) ?? '—'}</TableCell>
          <TableCell>{row.ltp == null ? '—' : row.ltp.toFixed(2)}</TableCell><TableCell>{row.quantity.toLocaleString('en-IN')}</TableCell>
          <TableCell>{row.stop_loss?.toFixed(2) ?? '—'}</TableCell><TableCell>{row.target_price?.toFixed(2) ?? '—'}</TableCell>
          <TableCell>{row.status}</TableCell><TableCell>{row.exit_price?.toFixed(2) ?? '—'}</TableCell>
          <TableCell>{row.net_pnl == null ? '—' : `₹${row.net_pnl.toLocaleString('en-IN')}`}</TableCell>
        </TableRow>)}</TableBody></Table>}
        {scan.paper_trial.trades.length > 0 && <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 0.5 }}>
          LTP is shown only while the Kite quote is fresh (3 seconds or newer). Paper qty is the simulated share count at the assumed entry fill; no broker execution occurred.
        </Typography>}
        {scan.paper_trial.trades.length === 0 && <>
          <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>No paper signals yet. Candle readiness shows which forward rules can currently be evaluated:</Typography>
          <Stack direction="row" spacing={1} flexWrap="wrap" sx={{ mt: 1 }}>
            {scan.paper_trial.strategy_readiness?.map(row => <Chip key={row.strategy_id} variant="outlined"
              label={`${row.strategy_name}: ${row.ready_symbols}/${row.universe_symbols} ready`} />)}
          </Stack>
        </>}
      </> : <Typography variant="body2" color="text.secondary">Enable automatic intraday entries and experimental strategies in Settings to start the paper-only trial.</Typography>}
    </CardContent></Card>
    <Card><CardContent>
      <Typography variant="h6" fontWeight={700}>Validated paper setups</Typography>
      <Typography color="text.secondary" sx={{ mb: 1 }}>Refreshes every 10 seconds. This list contains historically validated setups; experimental forward paper trades are tracked above.</Typography>
      {!scan ? <CircularProgress size={24} /> : validatedSetups.length ? <Table size="small"><TableHead><TableRow>
        {['Symbol', 'Live price', 'Strategy', 'Entry', 'Stop', 'Target', 'R:R', 'State'].map(label => <TableCell key={label}>{label}</TableCell>)}
      </TableRow></TableHead><TableBody>{validatedSetups.map(item => <TableRow key={item.symbol}>
        <TableCell>{item.symbol}</TableCell><TableCell>{item.live_price ?? '—'}</TableCell><TableCell>{item.strategy_name ?? '—'}</TableCell>
        <TableCell>{item.entry_price ?? '—'}</TableCell><TableCell>{item.stop_loss ?? '—'}</TableCell><TableCell>{item.target_price ?? '—'}</TableCell>
        <TableCell>{item.reward_risk ?? '—'}</TableCell><TableCell>{item.state ?? '—'}</TableCell>
      </TableRow>)}</TableBody></Table> : <Box sx={{ py: 3 }}>
        <Typography fontWeight={600}>No qualified intraday stocks</Typography>
        <Typography variant="body2" color="text.secondary">The evidence gate currently accepts zero strategies, so this list stays empty until historical validation passes.</Typography>
      </Box>}
    </CardContent></Card>
    <Card><CardContent>
      <Typography variant="h6" fontWeight={700}>Candidate strategy research</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
        Local archive: {research?.coverage.bar_count.toLocaleString('en-IN') ?? '—'} tick-observed bars · {research?.coverage.aggregation_windows_closed.toLocaleString('en-IN') ?? '—'} aggregation windows closed · {research?.coverage.symbol_count ?? '—'} symbols · {research?.coverage.session_count ?? '—'} sessions · {research?.coverage.coverage_start ?? '—'} to {research?.coverage.coverage_end ?? '—'}.
      </Typography>
      <Table size="small"><TableHead><TableRow><TableCell>Strategy</TableCell><TableCell>Status</TableCell><TableCell>Trades</TableCell><TableCell>Expectancy</TableCell><TableCell>Reason</TableCell></TableRow></TableHead>
        <TableBody>{research?.leaderboard.map(row => <TableRow key={row.strategy_id}>
          <TableCell>{row.strategy_name}</TableCell><TableCell>{row.status}</TableCell><TableCell>{row.total_trades ?? '—'}</TableCell>
          <TableCell>{row.expectancy ?? '—'}</TableCell><TableCell>{row.reason}</TableCell>
        </TableRow>)}</TableBody></Table>
      <Typography variant="caption" display="block" sx={{ mt: 1 }}>{research?.coverage.limitation}</Typography>
    </CardContent></Card>
  </Stack>;
}
