import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Terminal } from 'lucide-react'
import { usePositions, usePositionStream } from '../api/positions'
import { usePositionStore, type PositionData } from '../store/positionStore'
import { PositionsHeader, type PositionsTab } from '../components/trading/positions/PositionsHeader'
import { MarketStrip } from '../components/trading/positions/MarketStrip'
import { PortfolioSummary } from '../components/trading/positions/PortfolioSummary'
import {
  PositionFilters,
} from '../components/trading/positions/PositionFilters'
import { DEFAULT_FILTERS, filterPositions, type PositionFiltersState } from '../components/trading/positions/selectors'
import { PositionsTable } from '../components/trading/positions/PositionsTable'
import { PositionCards } from '../components/trading/positions/PositionCards'
import { PositionSheet, type SheetMode } from '../components/trading/positions/PositionSheet'
import { OrdersTab } from '../components/trading/positions/OrdersTab'

/** Groww-style F&O Positions page — live positions + orders, with Analyse / Edit.
 *  Built exclusively on the existing position endpoints and realtime contracts.
 */
export function TradeTerminal() {
  const qc = useQueryClient()

  // HTTP poll + WS overlay (existing position contracts)
  const { isLoading, error } = usePositions()
  usePositionStream()

  const positions = usePositionStore((s) => s.positions)

  const [tab, setTab] = useState<PositionsTab>('positions')
  const [filters, setFilters] = useState<PositionFiltersState>(DEFAULT_FILTERS)
  const [sheet, setSheet] = useState<{ position: PositionData; mode: SheetMode } | null>(null)

  const filtered = tab === 'positions' ? filterPositions(positions, filters) : positions

  const doRefresh = () => {
    qc.invalidateQueries({ queryKey: ['live-positions'] })
    qc.invalidateQueries({ queryKey: ['autotrade-orders'] })
  }

  return (
    <div className="flex flex-col h-full">
      <PositionsHeader tab={tab} onTabChange={setTab} onRefresh={doRefresh} refreshing={false} />
      {tab === 'positions' && <MarketStrip />}

      <div className="flex-1 overflow-y-auto p-3 md:p-4 lg:p-6">
        <div className="mx-auto max-w-[1200px] space-y-4">

          {tab === 'positions' ? (
            <>
              <PortfolioSummary />

              {/* Loading / Error (first-load only) */}
              {isLoading && positions.length === 0 && (
                <div className="flex items-center justify-center py-16 text-[11px] text-slate-500">
                  <span className="mr-2 inline-block h-4 w-4 rounded-full border-2 border-[#8B5CF6] border-t-transparent animate-spin" />
                  Loading positions…
                </div>
              )}

              {error && positions.length === 0 && (
                <div className="flex items-center justify-center py-16 text-[11px] text-amber-400/80">
                  Failed to load positions — check Django (:8002)
                </div>
              )}

              {positions.length > 0 && (
                <>
                  <PositionFilters positions={positions} filters={filters} onChange={setFilters} />
                  <PositionsTable positions={filtered} onAnalyse={(p) => setSheet({ position: p, mode: 'analyse' })} onEdit={(p) => setSheet({ position: p, mode: 'edit' })} />
                  <PositionCards positions={filtered} onAnalyse={(p) => setSheet({ position: p, mode: 'analyse' })} onEdit={(p) => setSheet({ position: p, mode: 'edit' })} />
                </>
              )}

              {/* Empty / no-positions */}
              {!isLoading && !error && positions.length === 0 && (
                <div className="flex items-center justify-center py-16">
                  <div className="flex flex-col items-center gap-4 text-center">
                    <div className="w-16 h-16 rounded-[16px] bg-white/[0.04] flex items-center justify-center">
                      <Terminal className="h-7 w-7 text-slate-600" />
                    </div>
                    <div>
                      <div className="text-[13px] font-semibold text-slate-400">No Open Positions</div>
                      <div className="text-[10px] text-slate-600 mt-1">
                        Signals and AutoTrade executions appear here in real-time
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* Footer / provenance */}
              {positions.length > 0 && (
                <div className="text-[9px] text-slate-600 text-center pb-4">
                  LTP live via Upstox WS · QUOTE UNAVAILABLE = no genuine mark available · SL/T1 auto-monitored · 9:15 AM – 3:30 PM IST
                </div>
              )}
            </>
          ) : (
            <OrdersTab />
          )}
        </div>
      </div>

      {/* Analyse / Edit sheet */}
      {sheet && (
        <PositionSheet
          key={`${sheet.position.id}-${sheet.mode}`}
          position={sheet.position}
          mode={sheet.mode}
          onClose={() => setSheet(null)}
          onChanged={() => qc.invalidateQueries({ queryKey: ['live-positions'] })}
        />
      )}
    </div>
  )
}