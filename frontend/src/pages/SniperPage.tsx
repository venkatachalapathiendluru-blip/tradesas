import { useRealtime } from '../api/realtime'
import { useStore } from '../store'
import { Crosshair, TrendingUp, Shield } from 'lucide-react'

export function SniperPage() {
  const { index } = useStore()
  const { data } = useRealtime()
  const sig = data?.signal

  return (
    <div className="p-3 md:p-4 max-w-4xl mx-auto space-y-3">
      <div className="flex items-center gap-3">
        <Crosshair className="h-5 w-5 text-[#FF4D6D]" />
        <div>
          <div className="text-label text-slate-500">Precision Entry</div>
          <h1 className="text-page-title text-white">{index} Sniper</h1>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div className="card p-4">
          <div className="flex items-center gap-2 mb-3">
            <TrendingUp className="h-4 w-4 text-[#00C896]" />
            <span className="text-label text-slate-500">Entry Zones</span>
          </div>
          {sig ? (
            <div className="space-y-2 text-sm">
              <div className="flex justify-between"><span className="text-slate-400">Entry Range</span><span className="font-mono font-black text-[#00C896]">₹{sig.entry_lo ?? '—'}–{sig.entry_hi ?? '—'}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">Window</span><span className="font-mono font-black text-white">{sig.entry_window || '—'}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">Status</span><span className="font-mono font-black text-[#F59E0B]">{sig.entry_state || 'waiting'}</span></div>
            </div>
          ) : <p className="text-slate-500 text-sm">Awaiting signal data…</p>}
        </div>

        <div className="card p-4">
          <div className="flex items-center gap-2 mb-3">
            <Shield className="h-4 w-4 text-[#FF4D6D]" />
            <span className="text-label text-slate-500">Safety Filters</span>
          </div>
          {sig?.safety_blockers && sig.safety_blockers.length > 0 ? (
            <ul className="space-y-1">
              {sig.safety_blockers.map((b: string, i: number) => (
                <li key={i} className="text-xs text-[#FF4D6D] flex items-center gap-1">
                  <span className="w-1 h-1 bg-[#FF4D6D] rounded-full" /> {b}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-[#00C896] text-sm font-bold">All clear — no blockers</p>
          )}
        </div>
      </div>

      <div className="card p-8 text-center">
        <Crosshair className="h-8 w-8 text-slate-600 mx-auto mb-2" />
        <h3 className="text-sm font-bold text-slate-400">Price Action Monitor</h3>
        <p className="text-xs text-slate-600 mt-1">Real-time tick-level entry detection coming soon</p>
      </div>
    </div>
  )
}
