import { useRealtime } from '../api/realtime'
import { SignalCard } from '../components/trading/SignalCard'
import { ThetaWarnBanner } from '../components/trading/ExpiryBadge'
import { useStore } from '../store'

export function Signals() {
  const { index } = useStore()
  const { data, isLoading } = useRealtime()

  return (
    <div className="p-4 max-w-2xl mx-auto">
      <ThetaWarnBanner />

      <div className="mb-4">
        <div className="text-[10px] font-bold tracking-widest text-blue-400 uppercase mb-1">⚡ Live Signals</div>
        <h1 className="text-2xl font-black text-white">{index} Trade Signal</h1>
        <div className="text-xs text-slate-500 mt-1">Updated every 2 seconds · {data?.ts}</div>
      </div>

      {isLoading ? (
        <div className="animate-pulse rounded-2xl bg-white/5 h-64" />
      ) : data ? (
        <>
          <SignalCard index={index} spot={data.spot} atm={data.atm} signal={data.signal} />

          <div className="grid grid-cols-3 gap-3 mt-4">
            {[
              { label: 'VIX', value: data.vix.toFixed(2), color: data.vix > 20 ? 'text-red-400' : data.vix < 13 ? 'text-green-400' : 'text-slate-200' },
              { label: 'PCR', value: data.pcr.toFixed(2), color: 'text-slate-200' },
              { label: 'ATM', value: data.atm.toLocaleString(), color: 'text-blue-300' },
            ].map(({ label, value, color }) => (
              <div key={label} className="rounded-xl bg-[var(--bg-panel)] border border-white/7 p-3 text-center">
                <div className="text-[9px] font-bold tracking-widest text-slate-500 uppercase mb-1">{label}</div>
                <div className={`text-xl font-black font-mono ${color}`}>{value}</div>
              </div>
            ))}
          </div>

          <div className="grid grid-cols-2 gap-3 mt-3">
            <div className="rounded-xl bg-[var(--bg-panel)] border border-white/7 p-3">
              <div className="text-[9px] font-bold tracking-widest text-slate-500 uppercase mb-1.5">OI Walls</div>
              <div className="flex justify-between text-sm font-mono font-bold">
                <span className="text-red-400">CE {data.ce_wall.toLocaleString()}</span>
                <span className="text-green-400">PE {data.pe_wall.toLocaleString()}</span>
              </div>
            </div>
            <div className="rounded-xl bg-[var(--bg-panel)] border border-white/7 p-3">
              <div className="text-[9px] font-bold tracking-widest text-slate-500 uppercase mb-1.5">Max Pain</div>
              <div className="text-sm font-mono font-bold text-yellow-400">{data.max_pain.toLocaleString()}</div>
              <div className="text-[10px] text-slate-500">Expiry: {data.expiry}</div>
            </div>
          </div>

          <div className="mt-4 text-center">
            <div className={`inline-flex items-center gap-2 text-xs px-3 py-1.5 rounded-full ${
              data.status === 'live' ? 'bg-green-950/50 text-green-400 border border-green-500/20'
                : 'bg-yellow-950/50 text-yellow-400 border border-yellow-500/20'
            }`}>
              <span className={`w-1.5 h-1.5 rounded-full ${data.status === 'live' ? 'bg-green-400 animate-pulse' : 'bg-yellow-400'}`} />
              {data.status === 'live' ? `LIVE · ${data.ms}ms` : 'Cache warming…'}
            </div>
          </div>
        </>
      ) : (
        <div className="text-slate-500 text-center py-12">Failed to load — check if Django is running</div>
      )}
    </div>
  )
}
