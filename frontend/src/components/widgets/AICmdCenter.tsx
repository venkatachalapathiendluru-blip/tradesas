import { useRealtime } from '../../api/realtime'
import { useStore } from '../../store'
import { Brain, Shield, Activity, AlertTriangle } from 'lucide-react'

const REGIME_COLORS: Record<string, string | undefined> = {
  panic: 'text-red-400',
  high_volatility: 'text-orange-400',
  elevated_volatility: 'text-yellow-400',
  bullish: 'text-green-400',
  bearish: 'text-red-400',
  range_bound: 'text-blue-400',
  neutral: 'text-slate-400',
}

export function AICmdCenter() {
  const { index } = useStore()
  const { data } = useRealtime()
  const sig = data?.signal

  const dir = sig?.direction === 'CE' ? 'BULLISH' : sig?.direction === 'PE' ? 'BEARISH' : 'NEUTRAL'
  const dirColor = dir === 'BULLISH' ? 'text-green-400' : dir === 'BEARISH' ? 'text-red-400' : 'text-yellow-400'
  const confidence = sig?.confidence ?? 0
  const trapProb = (sig?.scenario as any)?.sideways_prob ?? 0
  const quality = sig?.quality_grade || '—'

  return (
    <div className="h-full flex flex-col gap-3">
      {/* Radar ring — direction + confidence */}
      <div className="flex items-center gap-4">
        <div className="relative w-20 h-20 shrink-0">
          <svg viewBox="0 0 80 80" className="w-full h-full -rotate-90">
            <circle cx="40" cy="40" r="34" fill="none" stroke="rgba(255,255,255,.06)" strokeWidth="6" />
            <circle
              cx="40" cy="40" r="34" fill="none"
              stroke={dir === 'BULLISH' ? '#22c55e' : dir === 'BEARISH' ? '#f43f5e' : '#f59e0b'}
              strokeWidth="6" strokeLinecap="round"
              strokeDasharray={2 * Math.PI * 34}
              strokeDashoffset={2 * Math.PI * 34 * (1 - confidence / 100)}
              style={{ transition: 'stroke-dashoffset 1s ease' }}
            />
          </svg>
          <div className="absolute inset-0 flex items-center justify-center">
            <Brain className={`h-7 w-7 ${dirColor}`} />
          </div>
        </div>

        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 mb-1">
            <span className={`text-lg font-black font-mono tracking-tight ${dirColor}`}>{dir}</span>
            <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
              confidence >= 70 ? 'bg-green-950/40 text-green-400 border border-green-500/20' :
              confidence >= 45 ? 'bg-yellow-950/40 text-yellow-400 border border-yellow-500/20' :
              'bg-red-950/40 text-red-400 border border-red-500/20'
            }`}>
              {confidence.toFixed(0)}%
            </span>
          </div>
          <div className="text-[10px] text-slate-500 font-mono">
            <span className="text-slate-400">{index}</span>
            {data?.spot && <span className="ml-2">₹{data.spot.toLocaleString('en-IN')}</span>}
          </div>
        </div>
      </div>

      {/* Metrics grid */}
      <div className="grid grid-cols-2 gap-2 text-[11px]">
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Quality</div>
          <div className={`font-black font-mono mt-0.5 ${
            quality.startsWith('A') ? 'text-green-400' : quality === 'B' ? 'text-blue-400' : quality === 'C' ? 'text-yellow-400' : 'text-red-400'
          }`}>{quality}</div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Trap Prob</div>
          <div className={`font-black font-mono mt-0.5 ${trapProb > 50 ? 'text-red-400' : trapProb > 30 ? 'text-yellow-400' : 'text-green-400'}`}>
            {trapProb.toFixed(0)}%
          </div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Regime</div>
          <div className={`font-bold font-mono mt-0.5 truncate ${(sig?.market_regime && REGIME_COLORS[sig.market_regime]) || 'text-slate-300'}`}>
            {sig?.regime_label || sig?.market_regime?.replace(/_/g, ' ') || '—'}
          </div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">SM Direction</div>
          <div className="font-bold font-mono mt-0.5 text-slate-300">
            {sig?.smart_money?.direction ? String(sig.smart_money.direction).replace(/_/g, ' ') : '—'}
          </div>
        </div>
      </div>

      {/* Status bar */}
      <div className="flex items-center gap-3 text-[10px] text-slate-500 border-t border-white/5 pt-2 mt-auto">
        <div className="flex items-center gap-1">
          <Shield className="h-3 w-3" />
          <span>{sig?.safety_blockers?.length || 0} blockers</span>
        </div>
        <div className="flex items-center gap-1">
          <Activity className="h-3 w-3" />
          <span>{sig?.entry_state || '—'}</span>
        </div>
        {Boolean((sig?.news_impact as any)?.is_news_driven) && (
          <div className="flex items-center gap-1 text-red-400">
            <AlertTriangle className="h-3 w-3" />
            <span>News</span>
          </div>
        )}
      </div>
    </div>
  )
}
