import { useRealtime } from '../../api/realtime'
import { useStore } from '../../store'

const IDX = ['NIFTY', 'BANKNIFTY', 'SENSEX'] as const

function TickerItem({ index }: { index: string }) {
  const store = useStore()
  const { data } = useRealtime()
  const isActive = store.index === index
  const spot = isActive && data ? data.spot : 0
  const chgPct = isActive && data ? data.change_pct : 0
  const isUp = chgPct > 0
  const isDown = chgPct < 0

  return (
    <button
      onClick={() => store.setIndex(index as any)}
      className={`flex items-center gap-2 px-3 py-1.5 rounded-lg transition-all ${
        isActive ? 'bg-white/10' : 'hover:bg-white/5'
      }`}
    >
      <span className="text-[10px] text-slate-400 font-semibold">{index}</span>
      {spot > 0 && (
        <>
          <span className="text-xs font-mono font-bold text-white">
            ₹{spot.toLocaleString('en-IN', { maximumFractionDigits: 1 })}
          </span>
          {chgPct !== 0 && (
            <span className={`text-[10px] font-mono font-bold ${isUp ? 'text-green-400' : isDown ? 'text-red-400' : 'text-slate-500'}`}>
              {isUp ? '▲' : '▼'}{Math.abs(chgPct).toFixed(2)}%
            </span>
          )}
        </>
      )}
    </button>
  )
}

export function Ticker() {
  const { data } = useRealtime()
  const isLive = data?.status === 'live'
  const isClosed = data?.status === 'closed'

  return (
    <div className="h-9 bg-[#0a0f1a] border-b border-white/5 flex items-center px-3 gap-2 shrink-0">
      {/* Market status dot + label */}
      <div className="flex items-center gap-1.5 shrink-0">
        <div className={`w-2 h-2 rounded-full ${
          isLive ? 'bg-green-400 animate-pulse' : isClosed ? 'bg-slate-600' : 'bg-yellow-400'
        }`} />
        {isClosed && (
          <span className="text-[9px] font-bold tracking-widest text-slate-600 uppercase">CLOSED</span>
        )}
      </div>

      {IDX.map((i) => <TickerItem key={i} index={i} />)}

      <div className="ml-auto flex items-center gap-3">
        {data?.vix && data.vix > 0 && (
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            <span>VIX</span>
            <span className={`font-mono font-bold ${data.vix > 20 ? 'text-red-400' : data.vix < 13 ? 'text-green-400' : 'text-slate-300'}`}>
              {data.vix.toFixed(2)}
            </span>
          </div>
        )}
        {isClosed && (
          <span className="text-[9px] text-slate-600 font-mono">Last close</span>
        )}
      </div>
    </div>
  )
}
