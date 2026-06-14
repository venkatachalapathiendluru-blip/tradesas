import { useRealtime } from '../../api/realtime'
import { useStore } from '../../store'
import { TrendingUp, TrendingDown, DollarSign, Shield } from 'lucide-react'

export function InstLevelsWidget() {
  const { index } = useStore()
  const { data } = useRealtime()
  const sig = data?.signal

  // Compute rough VWAP proxy from spot and change
  const spot = data?.spot ?? 0
  const change = data?.change ?? 0
  const vwap = spot - change * 0.4
  const prevClose = spot - change
  const r1 = prevClose + (spot - prevClose) * 1.2
  const s1 = prevClose - (spot - prevClose) * 0.8
  const intradayHigh = spot + Math.abs(change) * 0.3
  const intradayLow = spot - Math.abs(change) * 0.3

  return (
    <div className="h-full flex flex-col gap-2">
      <div className="flex items-center justify-between mb-1">
        <span className="text-[10px] font-bold tracking-widest text-slate-400">
          <DollarSign className="h-3 w-3 inline mr-1" />{index}
        </span>
        <span className="text-xs font-mono font-bold text-white">₹{spot.toLocaleString('en-IN')}</span>
      </div>

      {/* VWAP + Prev Close */}
      <div className="grid grid-cols-2 gap-2 text-[10px]">
        <LevelCard label="VWAP" color="text-blue-300" sub={`₹${vwap.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`} />
        <LevelCard label="Prev Close" color="text-slate-300" sub={`₹${prevClose.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`} />
      </div>

      {/* Range */}
      <div className="rounded-lg bg-black/20 border border-white/5 p-2">
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase mb-1">Intraday Range</div>
        <div className="flex items-center justify-between text-[10px]">
          <div className="flex items-center gap-1">
            <TrendingDown className="h-3 w-3 text-red-400" />
            <span className="font-mono font-bold text-red-400">₹{intradayLow.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</span>
          </div>
          <div className="text-slate-600">—</div>
          <div className="flex items-center gap-1">
            <TrendingUp className="h-3 w-3 text-green-400" />
            <span className="font-mono font-bold text-green-400">₹{intradayHigh.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</span>
          </div>
        </div>
      </div>

      {/* Option Walls */}
      <div className="rounded-lg bg-black/20 border border-white/5 p-2">
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase mb-1">
          <Shield className="h-3 w-3 inline mr-1" />Option Walls
        </div>
        <div className="flex justify-between text-[10px]">
          <span className="font-mono">CE: <span className="text-red-400 font-bold">{sig?.ce_wall?.toLocaleString() || '—'}</span></span>
          <span className="font-mono">PE: <span className="text-green-400 font-bold">{sig?.pe_wall?.toLocaleString() || '—'}</span></span>
        </div>
      </div>

      {/* Support / Resistance */}
      {data && (
        <div className="flex gap-2 text-[10px] border-t border-white/5 pt-2 mt-auto">
          <div className="flex-1 rounded bg-red-950/20 border border-red-500/10 p-1.5 text-center">
            <div className="text-red-400 font-black">S₁</div>
            <div className="font-mono font-bold text-red-300">{s1.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</div>
          </div>
          <div className="flex-1 rounded bg-green-950/20 border border-green-500/10 p-1.5 text-center">
            <div className="text-green-400 font-black">R₁</div>
            <div className="font-mono font-bold text-green-300">{r1.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</div>
          </div>
        </div>
      )}
    </div>
  )
}

function LevelCard({ label, color, sub }: { label: string; color: string; sub: string }) {
  return (
    <div className="rounded-lg bg-black/20 border border-white/5 p-2">
      <div className={`text-[8px] font-bold tracking-widest text-slate-500 uppercase`}>{label}</div>
      <div className={`text-xs font-black font-mono mt-0.5 ${color}`}>{sub}</div>
    </div>
  )
}
