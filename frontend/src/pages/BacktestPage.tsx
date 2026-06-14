import { useState, useEffect } from 'react'
import { BarChart3, Play, RefreshCw, TrendingUp, TrendingDown, Minus } from 'lucide-react'
import { useStore } from '../store'

interface BacktestStatus {
  status: string
  run_id?: number
  period_days?: number
  run_date?: string
  accuracy_pct?: number
  total_trades?: number
  wins?: number
  losses?: number
  avg_rr?: number
  total_pnl_pct?: number
  data_quality?: string
  error_msg?: string
  trades?: BacktestTrade[]
}

interface BacktestTrade {
  trade_date: string
  signal_dir: string
  confidence: number
  spot_entry: number
  spot_exit: number
  spot_chg_pct: number
  option_entry: number
  option_exit: number
  pnl_pct: number
  outcome: string
  vix: number
  pcr: number
  data_source: string
}

const DAYS_OPTIONS = [30, 60, 90, 180]

export function BacktestPage() {
  const { index } = useStore()
  const [days, setDays] = useState(90)
  const [status, setStatus] = useState<BacktestStatus | null>(null)
  const [running, setRunning] = useState(false)
  const [polling, setPolling] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const fetchStatus = async () => {
    try {
      const r = await fetch(`/marketdata/api/backtest/status/?index=${index}`)
      const d = await r.json()
      setStatus(d)
      if (d.status === 'RUNNING') setPolling(true)
      else setPolling(false)
    } catch { /* ignore */ }
  }

  useEffect(() => { fetchStatus() }, [index])

  useEffect(() => {
    if (!polling) return
    const id = setInterval(fetchStatus, 3000)
    return () => clearInterval(id)
  }, [polling, index])

  const runBacktest = async () => {
    setRunning(true)
    setError(null)
    try {
      const r = await fetch('/marketdata/api/backtest/run/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ index, days }),
      })
      const d = await r.json()
      if (d.status === 'already_running') setError('Backtest already running — please wait.')
      else { setPolling(true); await fetchStatus() }
    } catch {
      setError('Failed to start backtest.')
    } finally {
      setRunning(false)
    }
  }

  const isRunning = status?.status === 'RUNNING' || polling
  const trades = status?.trades ?? []

  return (
    <div className="p-3 md:p-4 max-w-5xl mx-auto space-y-3">
      {/* Header */}
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <BarChart3 className="h-5 w-5 text-[#8B5CF6]" />
          <div>
            <div className="text-label text-slate-500">Signal Accuracy Verification</div>
            <h1 className="text-page-title text-white">Strategy Backtest</h1>
          </div>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <div className="flex gap-1 bg-black/30 p-0.5 rounded-lg">
            {DAYS_OPTIONS.map(d => (
              <button
                key={d}
                onClick={() => setDays(d)}
                className={`px-3 py-1 rounded-md text-[11px] font-bold transition-all ${days === d ? 'bg-[#8B5CF6] text-white' : 'text-slate-400 hover:text-white'}`}
              >
                {d}d
              </button>
            ))}
          </div>
          <button
            onClick={runBacktest}
            disabled={running || isRunning}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#8B5CF6] text-white text-[11px] font-bold hover:bg-[#7C3AED] transition-colors disabled:opacity-50"
          >
            {isRunning ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
            {isRunning ? 'Running…' : 'Run Backtest'}
          </button>
        </div>
      </div>

      {error && <div className="card border border-red-500/30 p-3 text-red-400 text-sm">{error}</div>}

      {/* Stats */}
      {status && status.status !== 'none' && status.status !== 'RUNNING' && (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            {[
              { label: 'Win Rate', value: `${status.accuracy_pct?.toFixed(1)}%`, sub: `${status.wins}W / ${status.losses}L`, color: (status.accuracy_pct ?? 0) >= 55 ? 'text-emerald-400' : 'text-red-400' },
              { label: 'Total Trades', value: status.total_trades, sub: `${status.period_days}d backtest`, color: 'text-white' },
              { label: 'Avg R:R', value: status.avg_rr?.toFixed(2), sub: 'Risk-Reward', color: (status.avg_rr ?? 0) >= 1 ? 'text-emerald-400' : 'text-amber-400' },
              { label: 'Total P&L', value: `${(status.total_pnl_pct ?? 0) >= 0 ? '+' : ''}${status.total_pnl_pct?.toFixed(1)}%`, sub: status.data_quality ?? '', color: (status.total_pnl_pct ?? 0) >= 0 ? 'text-emerald-400' : 'text-red-400' },
            ].map(({ label, value, sub, color }) => (
              <div key={label} className="card p-4">
                <div className="text-[9px] uppercase tracking-widest text-slate-500 mb-1">{label}</div>
                <div className={`text-2xl font-black font-mono ${color}`}>{value}</div>
                <div className="text-[10px] text-slate-500 mt-0.5">{sub}</div>
              </div>
            ))}
          </div>

          {/* Equity curve mini bar chart */}
          {trades.length > 0 && (
            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3">P&L Per Trade</div>
              <div className="flex items-end gap-0.5 h-14">
                {[...trades].reverse().map((t, i) => {
                  const pct = Math.min(Math.abs(t.pnl_pct), 20)
                  const isWin = t.outcome === 'WIN'
                  const isSkip = t.outcome === 'SKIP'
                  return (
                    <div
                      key={i}
                      title={`${t.trade_date} | ${t.signal_dir} | ${t.outcome} | ${t.pnl_pct > 0 ? '+' : ''}${t.pnl_pct.toFixed(1)}%`}
                      className={`flex-1 min-w-[3px] rounded-t transition-all ${isSkip ? 'bg-slate-700/50' : isWin ? 'bg-emerald-500/70' : 'bg-red-500/70'}`}
                      style={{ height: `${isSkip ? 15 : (pct / 20) * 100}%` }}
                    />
                  )
                })}
              </div>
              <div className="flex justify-between text-[9px] text-slate-600 mt-1">
                <span>Oldest</span><span>Latest</span>
              </div>
            </div>
          )}

          {/* Trade table */}
          {trades.length > 0 && (
            <div className="card p-0 overflow-hidden">
              <div className="px-4 py-2.5 border-b border-white/[0.05] flex items-center justify-between">
                <div className="text-label text-slate-500">Trade Log ({trades.length} trades)</div>
                {status.run_date && <div className="text-[10px] text-slate-600">Run: {status.run_date}</div>}
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="border-b border-white/[0.05]">
                      {['Date', 'Dir', 'Conf', 'Entry', 'Exit', 'Spot Δ%', 'P&L%', 'VIX', 'PCR', 'Result', 'Src'].map(h => (
                        <th key={h} className="px-3 py-2 text-left text-[9px] font-bold uppercase tracking-widest text-slate-600 whitespace-nowrap">{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {trades.map((t, i) => (
                      <tr key={i} className={`border-b border-white/[0.03] hover:bg-white/[0.02] ${t.outcome === 'WIN' ? 'bg-emerald-950/10' : t.outcome === 'LOSS' ? 'bg-red-950/10' : ''}`}>
                        <td className="px-3 py-1.5 text-slate-300 whitespace-nowrap">{t.trade_date}</td>
                        <td className="px-3 py-1.5">
                          <span className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${t.signal_dir === 'CE' ? 'bg-emerald-950/50 text-emerald-400' : t.signal_dir === 'PE' ? 'bg-red-950/50 text-red-400' : 'bg-slate-800 text-slate-400'}`}>
                            {t.signal_dir}
                          </span>
                        </td>
                        <td className="px-3 py-1.5 text-slate-300 font-mono">{t.confidence}%</td>
                        <td className="px-3 py-1.5 font-mono text-slate-300">₹{t.option_entry.toFixed(0)}</td>
                        <td className="px-3 py-1.5 font-mono text-slate-300">₹{t.option_exit.toFixed(0)}</td>
                        <td className={`px-3 py-1.5 font-mono font-bold ${t.spot_chg_pct >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                          {t.spot_chg_pct >= 0 ? '+' : ''}{t.spot_chg_pct.toFixed(2)}%
                        </td>
                        <td className={`px-3 py-1.5 font-mono font-bold ${t.pnl_pct >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                          {t.pnl_pct >= 0 ? '+' : ''}{t.pnl_pct.toFixed(1)}%
                        </td>
                        <td className="px-3 py-1.5 text-slate-400 font-mono">{t.vix.toFixed(1)}</td>
                        <td className="px-3 py-1.5 text-slate-400 font-mono">{t.pcr.toFixed(2)}</td>
                        <td className="px-3 py-1.5">
                          {t.outcome === 'WIN' ? <TrendingUp className="h-3.5 w-3.5 text-emerald-400" /> :
                           t.outcome === 'LOSS' ? <TrendingDown className="h-3.5 w-3.5 text-red-400" /> :
                           <Minus className="h-3.5 w-3.5 text-slate-500" />}
                        </td>
                        <td className="px-3 py-1.5 text-[9px] text-slate-600">{t.data_source}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}

      {status?.status === 'none' && !isRunning && (
        <div className="card p-8 text-center">
          <BarChart3 className="h-8 w-8 text-slate-700 mx-auto mb-3" />
          <div className="text-sm font-bold text-slate-400">No backtest run yet</div>
          <div className="text-xs text-slate-600 mt-1">Select a period and click Run Backtest to verify signal accuracy on historical data.</div>
        </div>
      )}

      {isRunning && (
        <div className="card p-8 text-center">
          <RefreshCw className="h-8 w-8 text-[#8B5CF6] mx-auto mb-3 animate-spin" />
          <div className="text-sm font-bold text-slate-400">Backtest running…</div>
          <div className="text-xs text-slate-600 mt-1">Replaying signals on {days} days of data. Auto-refreshing every 3s.</div>
        </div>
      )}
    </div>
  )
}
