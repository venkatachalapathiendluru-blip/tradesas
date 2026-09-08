import { useRealtime } from '../api/realtime'
import { SignalCard } from '../components/trading/SignalCard'
import { ThetaWarnBanner } from '../components/trading/ExpiryBadge'
import { ProDeskRail } from '../components/trading/ProDeskRail'
import { DataQualityBadge } from '../components/trading/DataQualityBadge'
import { useStore } from '../store'

export function Signals() {
  const { index } = useStore()
  const { data, isLoading } = useRealtime()

  return (
    <div className="p-3 md:p-4 max-w-6xl mx-auto">
      <ThetaWarnBanner />

      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="text-label text-slate-500">Live Desk</div>
          <h1 className="text-page-title text-white">{index} Trade Signal</h1>
        </div>
        <div className="text-xs text-slate-500 mt-1 flex items-center gap-2">
          <DataQualityBadge source={data?.source} age={data?.age_s} />
          <span>Updated every 2s · {data?.ts}</span>
        </div>
      </div>

      {isLoading ? (
        <DeskLoading />
      ) : data ? (
        <>
          <SignalCard index={index} spot={data.spot} atm={data.atm} signal={data.signal} />

          <div className="grid grid-cols-3 gap-2 mt-3">
            {[
              { label: 'VIX', value: data.vix.toFixed(2), color: data.vix > 20 ? 'text-red-400' : data.vix < 13 ? 'text-green-400' : 'text-slate-200' },
              { label: 'PCR', value: data.pcr.toFixed(2), color: 'text-slate-200' },
              { label: 'ATM', value: data.atm.toLocaleString(), color: 'text-blue-300' },
            ].map(({ label, value, color }) => (
              <div key={label} className="card-sm p-3 text-center">
                <div className="text-label text-slate-500 mb-1">{label}</div>
                <div className={`text-metric ${color}`}>{value}</div>
              </div>
            ))}
          </div>

          <div className="grid grid-cols-1 gap-2 mt-2 md:grid-cols-2">
            <div className="card-sm p-3">
              <div className="text-label text-slate-500 mb-1.5">OI Walls</div>
              <div className="flex justify-between text-metric">
                <span className="text-[#FF4D6D]">CE {data.ce_wall.toLocaleString()}</span>
                <span className="text-[#00C896]">PE {data.pe_wall.toLocaleString()}</span>
              </div>
            </div>
            <div className="card-sm p-3">
              <div className="text-label text-slate-500 mb-1.5">Max Pain</div>
              <div className="text-metric text-[#F59E0B]">{data.max_pain.toLocaleString()}</div>
              <div className="text-[10px] text-slate-500">Expiry: {data.expiry}</div>
            </div>
          </div>

          <div className="mt-3">
            <ProDeskRail />
          </div>

          <div className="sticky bottom-3 z-20 mt-4 text-center md:hidden">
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

function DeskLoading() {
  return (
    <div className="rounded-xl border border-white/10 bg-[var(--bg-panel)] p-4 md:p-5">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <div className="h-3 w-28 animate-pulse rounded bg-white/10" />
          <div className="mt-3 h-9 w-40 animate-pulse rounded bg-white/10" />
        </div>
        <div className="h-7 w-24 animate-pulse rounded bg-white/10" />
      </div>
      <div className="grid gap-3 md:grid-cols-[1.2fr_.8fr]">
        <div className="space-y-3">
          <div className="grid grid-cols-3 gap-2">
            {[0, 1, 2].map((i) => <div key={i} className="h-16 animate-pulse rounded-lg bg-white/5" />)}
          </div>
          <div className="h-24 animate-pulse rounded-lg bg-white/5" />
          <div className="h-28 animate-pulse rounded-lg bg-white/5" />
        </div>
        <div className="space-y-3">
          <div className="h-20 animate-pulse rounded-lg bg-blue-950/20" />
          <div className="grid grid-cols-2 gap-2">
            {[0, 1, 2, 3].map((i) => <div key={i} className="h-14 animate-pulse rounded-lg bg-white/5" />)}
          </div>
          <div className="h-24 animate-pulse rounded-lg bg-white/5" />
        </div>
      </div>
      <div className="mt-4 text-xs font-semibold text-slate-500">Cache warming. Waiting for live decision payload.</div>
    </div>
  )
}
