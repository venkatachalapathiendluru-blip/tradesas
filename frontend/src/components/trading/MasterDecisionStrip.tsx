import { Brain, ShieldCheck, Timer, Zap } from 'lucide-react'
import { useRealtime } from '../../api/realtime'
import { useStore } from '../../store'
import {
  actionText,
  decisionTone,
  marketPersonality,
  pct,
  professionalLabel,
  psychologyGuidance,
  toneClasses,
  tradeQuality,
} from './decisionUx'

export function MasterDecisionStrip() {
  const { index } = useStore()
  const { data } = useRealtime()
  const signal = data?.signal
  const tone = decisionTone(signal)
  const newsMode = Boolean(signal?.news_impact?.is_news_driven)

  return (
    <div className={`sticky top-0 z-40 border-b px-3 py-2 backdrop-blur-xl ${toneClasses(tone)} ${newsMode ? 'news-priority-glow' : ''}`}>
      {/* Gradient accent bar at bottom */}
      <div className="absolute inset-x-0 bottom-0 h-px gradient-accent opacity-30" />

      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-2 md:gap-3 relative z-10">
        <div className="flex min-w-[190px] items-center gap-2">
          <span className="live-pulse h-2 w-2 rounded-full bg-current" />
          <div>
            <div className="text-[9px] font-black uppercase tracking-widest opacity-60">AI Decision Strip</div>
            <div className="text-xs font-black text-white">{index} · {marketPersonality(signal)}</div>
          </div>
        </div>

        <StripMetric label="Market Mode" value={signal?.regime_label || professionalLabel(signal?.market_regime)} />
        <StripMetric label="Action" value={actionText(signal)} strong />
        <StripMetric label="Risk" value={professionalLabel(signal?.risk_level || 'Moderate')} />
        <StripMetric label="Confidence" value={pct(signal?.confidence)} />
        <StripMetric label="Session" value={professionalLabel(String(signal?.entry_state || 'Waiting'))} />
        <StripMetric label="Quality" value={tradeQuality(signal)} strong />

        <div className="ml-auto hidden min-w-[260px] items-center gap-2 rounded-md border border-white/10 bg-black/20 px-3 py-2 text-xs text-slate-200 lg:flex">
          <Brain className="h-4 w-4 shrink-0" />
          <span className="line-clamp-1">{psychologyGuidance(signal)}</span>
        </div>

        <div className="flex w-full items-center gap-2 text-[11px] text-slate-300 lg:hidden">
          <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
          <span>{psychologyGuidance(signal)}</span>
        </div>
      </div>
    </div>
  )
}

function StripMetric({ label, value, strong }: { label: string; value: string; strong?: boolean }) {
  return (
    <div className="min-w-[92px] rounded-md border border-white/10 bg-black/20 px-2.5 py-1.5">
      <div className="flex items-center gap-1 text-[8px] font-black uppercase tracking-widest opacity-50">
        {label === 'Session' ? <Timer className="h-3 w-3" /> : label === 'Action' ? <Zap className="h-3 w-3" /> : null}
        {label}
      </div>
      <div className={`truncate text-xs ${strong ? 'font-black text-white' : 'font-bold'}`}>{value}</div>
    </div>
  )
}
