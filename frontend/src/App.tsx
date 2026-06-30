import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Layout } from './components/layout/Layout'
import { Signals, OptionChainPage, Safety, DailySetup, TradeDecision, SniperPage, ReversalsPage, BacktestPage, NightPlanPage, PatternAIPage, TradingCockpit, HistoricalDataPage, TradeTerminal } from './pages'
import { useRealtimeStream } from './api/realtime'

const qc = new QueryClient({
  defaultOptions: { queries: { retry: 2, refetchOnWindowFocus: false } }
})

function AppRoutes() {
  // Phase 3: enable WebSocket push alongside polling
  useRealtimeStream()

  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Navigate to="/app/signals" replace />} />
        <Route path="/app/signals"      element={<Signals />} />
        <Route path="/app/option-chain" element={<OptionChainPage />} />
        <Route path="/app/safety"       element={<Safety />} />

        {/* Native React pages — migrated from DjangoEmbed */}
        <Route path="/app/daily-setup"  element={<DailySetup />} />
        <Route path="/app/decision"     element={<TradeDecision />} />
        <Route path="/app/sniper"       element={<SniperPage />} />
        <Route path="/app/reversals"    element={<ReversalsPage />} />
        <Route path="/app/backtest"     element={<BacktestPage />} />
        <Route path="/app/night-plan"   element={<NightPlanPage />} />
        <Route path="/app/patterns"     element={<PatternAIPage />} />
        <Route path="/app/cockpit"      element={<TradingCockpit />} />
        <Route path="/app/terminal"    element={<TradeTerminal />} />
        <Route path="/app/historical"   element={<HistoricalDataPage />} />
      </Route>

      {/* Redirect root to app */}
      <Route path="/" element={<Navigate to="/app/signals" replace />} />
    </Routes>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={qc}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  )
}
