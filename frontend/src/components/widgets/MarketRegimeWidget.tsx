import { useRealtime } from '../../api/realtime'
import { formatVix, vixTextClass, vixTitle } from '../../lib/vix'
import { Activity, TrendingUp, TrendingDown, Minus, AlertTriangle } from 'lucide-react'

const REGIMES: Record<string, { label: string; icon: any; color: string; desc: string }> = {
  panic:              { label: 'Panic',           icon: AlertTriangle, color: 'text-red-400',  desc: 'Extreme fear — capital protection priority' },
  high_volatility:    { label: 'High Vol',        icon: Activity,      color: 'text-orange-400', desc: 'Large moves expected — reduce size' },
  elevated_volatility:{ label: 'Elevated Vol',    icon: Activity,      color: 'text-yellow-400', desc: 'Vol expanding — wait for setup' },
  bullish:            { label: 'Bullish',         icon: TrendingUp,    color: 'text-green-400', desc: 'Favorable for calls' },
  bearish:            { label: 'Bearish',         icon: TrendingDown,  color: 'text-red-400',  desc: 'Favorable for puts' },
  put_supported:      { label: 'Put Supported',   icon: TrendingDown,  color: 'text-green-400', desc: 'Put writing favored' },
  call_dominated:     { label: 'Call Dominated',  icon: TrendingUp,    color: 'text-red-400',  desc: 'Call writing favored' },
  range_bound:        { label: 'Range Bound',     icon: Minus,         color: 'text-blue-400', desc: 'Structured range — sell straddles' },
  neutral:            { label: 'Neutral',          icon: Minus,        color: 'text-slate-400', desc: 'No clear edge — wait' },
}

export function MarketRegimeWidget() {
  const { data } = useRealtime()
  const sig = data?.signal
  const regime = sig?.market_regime || ''
  const r = REGIMES[regime] || { label: regime.replace(/_/g, ' ') || 'Unknown', icon: Minus, color: 'text-slate-400', desc: 'Awaiting classification' }
  const Icon = r.icon

  const stability = sig?.stability_index ?? 0
  const confidence = sig?.confidence ?? 0

  return (
    <div className="h-full flex flex-col gap-3">
      {/* Regime badge */}
      <div className={`flex items-center gap-3 rounded-lg border px-3 py-2.5 ${r.color.replace('text-', 'border-').replace('400', '500/20')} ${r.color.replace('text-', 'bg-').replace('400', '950/10')} bg-opacity-5`}>
        <Icon className={`h-6 w-6 ${r.color}`} />
        <div>
          <div className={`text-sm font-black ${r.color}`}>{r.label}</div>
          <div className="text-[10px] text-slate-500">{r.desc}</div>
        </div>
      </div>

      {/* Metrics */}
      <div className="grid grid-cols-2 gap-2 text-[11px]">
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Stability</div>
          <div className={`font-black font-mono mt-0.5 ${stability >= 0.7 ? 'text-green-400' : stability >= 0.4 ? 'text-yellow-400' : 'text-red-400'}`}>
            {stability.toFixed(2)}
          </div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Signal Confidence</div>
          <div className="font-black font-mono mt-0.5 text-slate-300">{confidence.toFixed(0)}%</div>
        </div>
      </div>

      {/* PCR + VIX context */}
      {data && (
        <div className="text-[10px] text-slate-500 border-t border-white/5 pt-2 mt-auto space-y-1">
          <div className="flex justify-between">
            <span>VIX</span>
            <span title={vixTitle(data)} className={`font-mono font-bold ${vixTextClass(data, { normal: 'text-slate-300' })}`}>{formatVix(data)}</span>
          </div>
          <div className="flex justify-between">
            <span>PCR</span>
            <span className="font-mono font-bold text-slate-300">{data.pcr.toFixed(2)}</span>
          </div>
          <div className="flex justify-between">
            <span>Change</span>
            <span className={`font-mono font-bold ${(data.change_pct || 0) > 0 ? 'text-green-400' : 'text-red-400'}`}>
              {data.change_pct > 0 ? '+' : ''}{data.change_pct?.toFixed(2)}%
            </span>
          </div>
        </div>
      )}
    </div>
  )
}
