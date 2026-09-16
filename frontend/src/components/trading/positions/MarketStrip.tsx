import { useQuery } from '@tanstack/react-query'
import { apiFetch } from '../../../api/client'
import type { RealtimeData } from '../../../api/types'
import { useStore } from '../../../store'

const INDICES = ['NIFTY', 'SENSEX', 'BANKNIFTY'] as const

/** Existing realtime contract (/war-room/{index}) — same cache key as the
 *  global realtime hook, so the tick stream patches one shared entry.
 */
function useIndexQuote(index: string) {
  return useQuery<RealtimeData>({
    queryKey: ['realtime', index],
    queryFn: () => apiFetch<RealtimeData>(`/war-room/${index}`),
    refetchInterval: 5000,
    staleTime: 4000,
    retry: 1,
  })
}

function QuoteItem({ index }: { index: string }) {
  const { data, isFetching } = useIndexQuote(index)
  const chg = data?.change_pct
  const isUp = (chg ?? 0) > 0
  const isDown = (chg ?? 0) < 0

  return (
    <button
      className="flex items-center gap-2 px-3 py-1 rounded-[8px] hover:bg-white/[0.04] transition-colors text-left min-w-0"
      title={data?.status ? `Status: ${data.status}` : index}
    >
      <span className="w-11 text-[9px] font-black tracking-wider text-slate-500 uppercase shrink-0">{index}</span>
      <span className="text-[12px] font-mono font-bold text-[var(--t1)] whitespace-nowrap">
        {data?.spot ? `₹${data.spot.toLocaleString('en-IN', { maximumFractionDigits: 1 })}` : isFetching ? '…' : '—'}
      </span>
      {chg != null && chg !== 0 && (
        <span className={`text-[10px] font-mono font-semibold ${isUp ? 'text-[var(--green)]' : isDown ? 'text-[var(--red)]' : 'text-slate-500'}`}>
          {isUp ? '▲' : isDown ? '▼' : ''}{Math.abs(chg).toFixed(2)}%
        </span>
      )}
    </button>
  )
}

/** Groww-style live market strip (index quotes, existing realtime feed). */
export function MarketStrip() {
  const setIndex = useStore((s) => s.setIndex)
  return (
    <div className="flex items-center gap-1 overflow-x-auto whitespace-nowrap px-4 py-2 border-b border-white/5 bg-white/[0.015]">
      <div className="flex items-center gap-1.5 pr-2 shrink-0">
        <span className="w-1.5 h-1.5 rounded-full bg-[var(--green)] live-pulse" />
        <span className="text-[9px] font-bold tracking-[0.18em] text-slate-500 uppercase">Market</span>
      </div>
      {INDICES.map((i) => (
        <div key={i} onClick={() => setIndex(i)} role="button" tabIndex={0} aria-label={`Switch to ${i}`}>
          <QuoteItem index={i} />
        </div>
      ))}
    </div>
  )
}