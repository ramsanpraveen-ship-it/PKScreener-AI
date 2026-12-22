import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Alert, AppBar, Box, Button, Card, CardContent, Chip, CircularProgress, Container, IconButton, Stack, Tabs, Tab, TextField, ToggleButton, ToggleButtonGroup, Toolbar, Typography } from '@mui/material';
import RefreshIcon from '@mui/icons-material/Refresh';
import ShowChartIcon from '@mui/icons-material/ShowChart';
import { api, clearApiToken, setApiToken, type Dashboard } from './api';
import ForwardTrading from './ForwardTrading';
import LiveSwingScanner from './LiveSwingScanner';
import IntradayScanner from './IntradayScanner';
import { PnlCalendar, TradeHistory, StrategyAnalytics, SettingsPage } from './ProductPages';

const money = (value: number | string | null | undefined) => {
  const number = Number(value);
  return Number.isFinite(number) ? `₹${number.toLocaleString('en-IN', { maximumFractionDigits: 2 })}` : '—';
};

export default function App() {
  const [apiToken, setApiTokenState] = useState(() => sessionStorage.getItem('pkscreener.localApiToken') || '');
  const [tokenInput, setTokenInput] = useState('');
  const [data, setData] = useState<Dashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [page, setPage] = useState(0);
  const [scannerMode, setScannerMode] = useState<'swing' | 'intraday'>('swing');

  const refresh = useCallback(async () => {
    try { setData(await api.dashboard()); setError(''); }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'The local API is unavailable.'); }
    finally { setLoading(false); }
  }, [apiToken]);
  useEffect(() => { void refresh(); const timer = window.setInterval(() => void refresh(), 60_000); return () => window.clearInterval(timer); }, [refresh]);
  const submitToken = (event: FormEvent) => {
    event.preventDefault(); if (!tokenInput.trim()) return;
    setApiToken(tokenInput.trim()); setApiTokenState(tokenInput.trim()); setTokenInput(''); setLoading(true);
  };
  const freshness = data?.freshness;
  const fresh = freshness?.status === 'FRESH';
  const universeLabel = data?.swing_universe?.label ?? 'Nifty 100';

  return <Box sx={{ minHeight: '100vh', pb: 6 }}>
    <AppBar position="static" color="transparent" elevation={0}>
      <Toolbar sx={{ maxWidth: 1440, width: '100%', mx: 'auto', px: { xs: 2, md: 4 } }}>
        <ShowChartIcon color="primary" sx={{ mr: 1.5 }} />
        <Box sx={{ flexGrow: 1 }}><Typography variant="h6" fontWeight={800}>PKScreener AI</Typography><Typography variant="caption" color="text.secondary">{universeLabel} swing trading · paper only</Typography></Box>
        <Chip size="small" color="success" variant="outlined" label="NO BROKER ORDERS" />
        {apiToken && <Button size="small" onClick={() => { clearApiToken(); setApiTokenState(''); setData(null); }}>Sign out</Button>}
        <IconButton onClick={() => void refresh()} aria-label="Refresh" sx={{ ml: 1 }}><RefreshIcon /></IconButton>
      </Toolbar>
    </AppBar>

    <Container maxWidth="xl" sx={{ mt: 2 }}>
      {!apiToken && <Card sx={{ maxWidth: 520, mx: 'auto', mt: 8 }}><CardContent>
        <Typography variant="h5" fontWeight={700} gutterBottom>Local API sign in</Typography>
        <Typography color="text.secondary" sx={{ mb: 2 }}>Enter the token configured for your local API. It stays in this browser tab session.</Typography>
        <Box component="form" onSubmit={submitToken}><Stack spacing={2}><TextField label="Local API token" type="password" autoComplete="current-password" value={tokenInput} onChange={event => setTokenInput(event.target.value)} required /><Button type="submit" variant="contained">Connect</Button></Stack></Box>
        {error && <Alert severity="warning" sx={{ mt: 2 }}>{error}</Alert>}
      </CardContent></Card>}

      {apiToken && <>
        {error && <Alert severity="error" sx={{ mb: 2 }}>{error} Start the local API to load the application.</Alert>}
        {loading && !data ? <Box sx={{ display: 'grid', placeItems: 'center', minHeight: 320 }}><CircularProgress /></Box> : data && <>
          <Tabs value={page} onChange={(_, value: number) => setPage(value)} variant="scrollable" allowScrollButtonsMobile sx={{ mb: 2 }} aria-label="Main navigation">
            <Tab label="Scanner" /><Tab label="P&L Calendar" /><Tab label="Trade History" /><Tab label="Strategy Analytics" /><Tab label="Settings" />
          </Tabs>
          {page === 0 && <Stack spacing={2}>
            <Stack direction={{ xs: 'column', md: 'row' }} justifyContent="space-between" alignItems={{ md: 'center' }} spacing={1}>
              <Box><Typography variant="h4" fontWeight={800}>Scanner</Typography><Typography color="text.secondary">Separate swing and intraday signal engines · maximum 10 qualified stocks</Typography></Box>
              <ToggleButtonGroup size="small" exclusive value={scannerMode} onChange={(_, value: 'swing' | 'intraday' | null) => value && setScannerMode(value)} aria-label="Scanner trading mode">
                <ToggleButton value="swing">Swing</ToggleButton><ToggleButton value="intraday">Intraday</ToggleButton>
              </ToggleButtonGroup>
            </Stack>
            {scannerMode === 'swing' ? <>
              {!fresh && <Alert severity="warning">{freshness?.message ?? 'No validated scan is available.'} Candidate rows stay hidden until every {universeLabel} stock and the benchmark match the expected NSE session.{freshness?.latest_data_date && <> Latest: {freshness.latest_data_date}; expected: {freshness.expected_session}.</>}</Alert>}
              <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
                <Chip variant="outlined" label={`Universe: ${universeLabel} EQ`} /><Chip variant="outlined" label={`Max positions: ${data.risk_config.max_open_positions}`} /><Chip variant="outlined" label={`Max position: ${money(data.risk_config.max_position_value)}`} />
                <Chip variant="outlined" color="warning" label="Validated strategy versions: 0" />
              </Stack>
              <ForwardTrading fresh={fresh} expectedSession={freshness?.expected_session ?? null} candidates={freshness?.candidates ?? []} universeLabel={universeLabel} />
            </> : null}
            <Box sx={{ display: scannerMode === 'swing' ? 'block' : 'none' }}>
              <LiveSwingScanner active={scannerMode === 'swing'} />
            </Box>
            <Box sx={{ display: scannerMode === 'intraday' ? 'block' : 'none' }}>
              <IntradayScanner active={scannerMode === 'intraday'} />
            </Box>
          </Stack>}
          {page === 1 && <PnlCalendar />}
          {page === 2 && <TradeHistory />}
          {page === 3 && <StrategyAnalytics startingCapital={data.risk_config.total_capital} />}
          {page === 4 && <SettingsPage dashboard={data} onUniverseChange={() => void refresh()} />}
        </>}
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 4 }}>Paper simulation only. Entries require fresh validated scan data; Kite remains read-only and broker order placement is disabled.</Typography>
      </>}
    </Container>
  </Box>;
}
