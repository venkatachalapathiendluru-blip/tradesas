import { RefreshCw, AlertTriangle, Terminal } from 'lucide-react'
import { usePositions, usePositionStream } from '../api/positions'
import { usePositionStore } from '../store/positionStore'
import { PnLSummary } from '../components/trading/PnLSummary'
import { PositionCard } from '../components/trading/PositionCard'

export function TradeTerminal() {
  // Initial fetch + 3s polling
  const { isLoading, error } = usePositions()
  // WebSocket push for streaming updates (gracefully overlays polling)
  usePositionStream()

  const positions = usePositionStore((s) => s.positions)
  const summary = usePositionStore((s) => s.summary)

  return (
    <div className="flex flex-col h-full">
      {/* Terminal header */}
      <div className="shrink-0 px-4 py-3 border-b border-white/5 flex items-center justify-between">
        <div>
          <div className="text-label text-slate-500">Live Positions</div>
          <div className="text-section-title text-white">Trade Terminal</div>
        </div>
        <div className="flex items-center gap-2">
          {summary && (
            <div className="text-[9px] text-slate-600 font-mono">
              Streaming · {summary.timestamp}
            </div>
          )}
          <div className="flex items-center gap-1 px-2 py-1 rounded-[6px] text-[9px] font-bold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
            LIVE
          </div>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-3 md:p-4">
        <div className="mx-auto max-w-7xl space-y-4">
          {/* Summary strip */}
          <PnLSummary />

          {/* Loading / Error states */}
          {isLoading && positions.length === 0 && (
            <div className="flex items-center justify-center py-16">
              <div className="flex flex-col items-center gap-3 text-slate-500">
                <RefreshCw className="h-6 w-6 animate-spin" />
                <span className="text-xs">Loading positions...</span>
              </div>
            </div>
          )}

          {error && positions.length === 0 && (
            <div className="flex items-center justify-center py-16">
              <div className="flex flex-col items-center gap-3 text-slate-400">
                <AlertTriangle className="h-6 w-6 text-amber-400" />
                <span className="text-xs">Failed to load positions — check Django (:8002)</span>
              </div>
            </div>
          )}

          {/* Position cards grid */}
          {positions.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {positions.map((pos) => (
                <PositionCard key={pos.id} position={pos} />
              ))}
            </div>
          )}

          {/* No positions state */}
          {!isLoading && !error && positions.length === 0 && (
            <div className="flex items-center justify-center py-16">
              <div className="flex flex-col items-center gap-4 text-center">
                <div className="w-16 h-16 rounded-[16px] bg-white/[0.04] flex items-center justify-center">
                  <Terminal className="h-7 w-7 text-slate-600" />
                </div>
                <div>
                  <div className="text-sm font-medium text-slate-400">No Open Positions</div>
                  <div className="text-[10px] text-slate-600 mt-1">
                    Open trades from signals or AutoTrade will appear here in real-time
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Pro tip */}
          {positions.length > 0 && (
            <div className="text-[9px] text-slate-600 text-center pb-4">
              P&L updates every 3s · SL/T1/T2 auto-monitored · Market hours 9:15 AM – 3:30 PM IST
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
