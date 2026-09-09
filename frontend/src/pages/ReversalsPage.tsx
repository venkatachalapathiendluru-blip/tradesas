import { useQuery } from '@tanstack/react-query'
import { RotateCcw, TrendingUp, TrendingDown, RefreshCw, Layers } from 'lucide-react'
import { useRealtime } from '../api/realtime'
import { useStore } from '../store'

interface PerfData {
  total_signals: number
  pass: number
  fail: number
  hold: number
  success_ratio: number
  resolution_rate: number
  avg_profit_pct: number
  avg_drawdown_pct: number
  by_signal_type: {
    buy_ce: { total: number; passed: number; success_rate: number }
    buy_pe: { total: number; passed: number; success_rate: number }
    best_performing: string
  }
  best_confidence_range: string
  best_confidence_success: number
}

function Stat({ label, value, color }: { label: string; value: string | number; color?: string }) {
  return (
    <div className="card p-3">
      <div className="text-[9px] uppercase tracking-widest text-slate-500 mb-1">{label}</div>
      <div className={`text-xl font-black font-mono ${color ?? 'text-white'}`}>{value}</div>
    </div>
  )
}

export function ReversalsPage() {
  const { index } = useStore()
  const { data: rt, isLoading: rtLoading } = useRealtime()
  const sig = rt?.signal

  const { data: perf, isLoading: perfLoading, refetch, isFetching } = useQuery<PerfData>({
    queryKey: ['reversal-perf'],
    queryFn: async () => {
      const r = await fetch('/reversal-signals/api/performance/?days=30')
      if (!r.ok) throw new Error(`reversal perf → ${r.status}`)
      return r.json()
    },
    staleTime: 60000,
    refetchInterval: 120000,
  })

  const ceWall = sig?.ce_wall
  const peWall = sig?.pe_wall
  const spot = rt?.spot
  const atm = rt?.atm
  const maxPain = rt?.max_pain
  const straddle = sig?.straddle

  const ceFromSpot = ceWall && spot ? ((ceWall - spot) / spot * 100).toFixed(2) : null
  const peFromSpot = peWall && spot ? ((spot - peWall) / spot * 100).toFixed(2) : null

  return (
    <div className="p-3 md:p-4 max-w-5xl mx-auto space-y-3">
      {/* Header */}
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <RotateCcw className="h-5 w-5 text-[#8B5CF6]" />
          <div>
            <div className="text-label text-slate-500">OI-Based Reversal Detection</div>
            <h1 className="text-page-title text-white">Option Reversals</h1>
          </div>
        </div>
        <button onClick={() => refetch()} className="p-1.5 rounded-md bg-white/5 hover:bg-white/10 transition-colors">
          <RefreshCw className={`h-3.5 w-3.5 text-slate-400 ${isFetching ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {/* Live OI walls */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {/* CE Wall */}
        <div className={`card border p-4 ${ceWall ? 'border-red-500/30 bg-red-950/10' : ''}`}>
          <div className="flex items-center gap-2 mb-3">
            <TrendingDown className="h-4 w-4 text-red-400" />
            <div className="text-sm font-bold text-white">CE Wall (Call OI Barrier)</div>
          </div>
          {rtLoading ? (
            <div className="text-slate-500 text-sm">Loading…</div>
          ) : ceWall ? (
            <div>
              <div className="text-3xl font-black font-mono text-red-400">{ceWall.toLocaleString('en-IN')}</div>
              <div className="text-xs text-slate-500 mt-1">
                {ceFromSpot && <span>{ceFromSpot}% above spot</span>}
                <span className="ml-2">→ Major resistance</span>
              </div>
              <div className="mt-3 text-xs text-slate-400 bg-red-950/20 rounded-lg p-2">
                Heavy call writing at this strike. A breakout above would trigger reversal (CE writers scramble → fast up move).
              </div>
            </div>
          ) : (
            <div className="text-slate-600 text-sm">No data</div>
          )}
        </div>

        {/* PE Wall */}
        <div className={`card border p-4 ${peWall ? 'border-emerald-500/30 bg-emerald-950/10' : ''}`}>
          <div className="flex items-center gap-2 mb-3">
            <TrendingUp className="h-4 w-4 text-emerald-400" />
            <div className="text-sm font-bold text-white">PE Wall (Put OI Barrier)</div>
          </div>
          {rtLoading ? (
            <div className="text-slate-500 text-sm">Loading…</div>
          ) : peWall ? (
            <div>
              <div className="text-3xl font-black font-mono text-emerald-400">{peWall.toLocaleString('en-IN')}</div>
              <div className="text-xs text-slate-500 mt-1">
                {peFromSpot && <span>{peFromSpot}% below spot</span>}
                <span className="ml-2">→ Major support</span>
              </div>
              <div className="mt-3 text-xs text-slate-400 bg-emerald-950/20 rounded-lg p-2">
                Heavy put writing at this strike. A breakdown below would trigger reversal (PE writers panic → sharp down move).
              </div>
            </div>
          ) : (
            <div className="text-slate-600 text-sm">No data</div>
          )}
        </div>
      </div>

      {/* Key levels from live data */}
      {rt && (
        <div className="card p-4">
          <div className="flex items-center gap-2 mb-3">
            <Layers className="h-4 w-4 text-[#8B5CF6]" />
            <div className="text-label text-slate-500">Live Reference Levels — {index}</div>
          </div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            {[
              { label: 'Spot', value: spot?.toLocaleString('en-IN', { maximumFractionDigits: 2 }), cls: 'text-white' },
              { label: 'ATM Strike', value: atm, cls: 'text-amber-400' },
              { label: 'Max Pain', value: maxPain?.toLocaleString('en-IN'), cls: 'text-amber-400' },
              { label: 'Straddle', value: straddle ? `₹${straddle.toFixed(0)}` : '—', cls: 'text-[#8B5CF6]' },
            ].map(({ label, value, cls }) => (
              <div key={label} className="bg-black/20 rounded-lg p-3 text-center">
                <div className="text-[9px] uppercase tracking-widest text-slate-500">{label}</div>
                <div className={`text-base font-black font-mono ${cls}`}>{value ?? '—'}</div>
              </div>
            ))}
          </div>

          {/* CE vs PE wall distance bar */}
          {ceWall && peWall && spot && (
            <div className="mt-3 pt-3 border-t border-white/[0.04]">
              <div className="text-[10px] text-slate-500 mb-1.5">Price position between walls</div>
              <div className="relative h-5 bg-black/30 rounded-full overflow-hidden">
                <div className="absolute inset-0 flex">
                  <div className="bg-emerald-900/40 flex-1" />
                  <div className="bg-red-900/40 flex-1" />
                </div>
                {(() => {
                  const range = ceWall - peWall
                  const pos = ((spot - peWall) / range) * 100
                  return (
                    <div
                      className="absolute top-0.5 bottom-0.5 w-2 bg-white rounded-full shadow-lg"
                      style={{ left: `calc(${Math.max(2, Math.min(98, pos))}% - 4px)` }}
                    />
                  )
                })()}
              </div>
              <div className="flex justify-between text-[9px] text-slate-600 mt-1">
                <span className="text-emerald-500">{peWall} (PE Wall)</span>
                <span className="text-red-500">{ceWall} (CE Wall)</span>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Performance stats */}
      <div className="text-label text-slate-500 px-1">Signal Performance (30 days)</div>
      {perfLoading ? (
        <div className="card p-4 text-center text-slate-500 text-sm">Loading performance data…</div>
      ) : perf && perf.total_signals > 0 ? (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <Stat label="Total Signals" value={perf.total_signals} />
            <Stat label="Success Rate" value={`${perf.success_ratio}%`} color={perf.success_ratio >= 55 ? 'text-emerald-400' : 'text-red-400'} />
            <Stat label="Avg Profit" value={`${perf.avg_profit_pct.toFixed(1)}%`} color="text-emerald-400" />
            <Stat label="Avg Drawdown" value={`${perf.avg_drawdown_pct.toFixed(1)}%`} color="text-red-400" />
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3">Call vs Put Signals</div>
              {[
                { label: 'BUY CE (Bullish)', data: perf.by_signal_type.buy_ce, cls: 'bg-emerald-500' },
                { label: 'BUY PE (Bearish)', data: perf.by_signal_type.buy_pe, cls: 'bg-red-500' },
              ].map(({ label, data, cls }) => (
                <div key={label} className="mb-3 last:mb-0">
                  <div className="flex justify-between text-xs mb-1">
                    <span className="text-slate-400">{label}</span>
                    <span className="font-bold text-white">{data.total} signals · {data.success_rate}%</span>
                  </div>
                  <div className="h-1.5 bg-black/40 rounded-full overflow-hidden">
                    <div className={`h-full rounded-full ${cls}`} style={{ width: `${data.success_rate}%` }} />
                  </div>
                </div>
              ))}
              <div className="mt-3 text-xs text-slate-500">Best: <span className="text-white font-bold">{perf.by_signal_type.best_performing}</span></div>
            </div>
            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3">Signal Outcomes</div>
              {[
                { label: 'Pass (Hit T1)', value: perf.pass, cls: 'bg-emerald-500' },
                { label: 'Fail (Hit SL)', value: perf.fail, cls: 'bg-red-500' },
                { label: 'Hold (Pending)', value: perf.hold, cls: 'bg-amber-500' },
              ].map(({ label, value, cls }) => (
                <div key={label} className="flex items-center gap-2 mb-2">
                  <div className={`w-2 h-2 rounded-full ${cls}`} />
                  <span className="text-xs text-slate-400 flex-1">{label}</span>
                  <span className="text-xs font-bold text-white">{value}</span>
                </div>
              ))}
              <div className="mt-2 text-[10px] text-slate-600">
                Best confidence range: <span className="text-slate-300">{perf.best_confidence_range}</span>
                {perf.best_confidence_success > 0 && <span className="text-emerald-400 ml-1">{perf.best_confidence_success}%</span>}
              </div>
            </div>
          </div>
        </>
      ) : (
        <div className="card p-6 text-center">
          <RotateCcw className="h-8 w-8 text-slate-700 mx-auto mb-2" />
          <div className="text-sm text-slate-400">No reversal signals recorded yet</div>
          <div className="text-xs text-slate-600 mt-1">Performance stats will appear as signals are generated and tracked.</div>
        </div>
      )}
    </div>
  )
}
