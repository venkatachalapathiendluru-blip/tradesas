import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Layout } from './components/layout/Layout'
import { Signals, OptionChainPage, Safety, DjangoEmbed } from './pages'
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

        {/* Django pages — embedded until fully migrated to React */}
        <Route path="/app/daily-setup"  element={<DjangoEmbed djangoPath="/marketdata/daily-setup/"  title="Daily Setup" />} />
        <Route path="/app/decision"     element={<DjangoEmbed djangoPath="/marketdata/decision/"     title="Trade Decision" />} />
        <Route path="/app/sniper"       element={<DjangoEmbed djangoPath="/sniper/dashboard/"        title="Sniper" />} />
        <Route path="/app/reversals"    element={<DjangoEmbed djangoPath="/option-reversals/"        title="Option Reversals" />} />
        <Route path="/app/backtest"     element={<DjangoEmbed djangoPath="/marketdata/backtest/"     title="Backtest" />} />
        <Route path="/app/night-plan"   element={<DjangoEmbed djangoPath="/marketdata/night-plan/"   title="Night Plan" />} />
        <Route path="/app/patterns"     element={<DjangoEmbed djangoPath="/marketdata/patterns/"     title="Pattern AI" />} />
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
