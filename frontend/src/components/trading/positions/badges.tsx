import type { PositionData } from '../../../store/positionStore'
import { quoteBadge } from './format'

export function ModeBadge({ paper }: { paper: boolean }) {
  return (
    <span className={`px-1.5 py-0.5 rounded-[4px] text-[9px] font-black tracking-wider ${
      paper ? 'bg-amber-500/15 text-amber-400 border border-amber-500/25' : 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/25'
    }`}>
      {paper ? 'PAPER' : 'LIVE'}
    </span>
  )
}

export function QuoteStatusChip({ p }: { p: Pick<PositionData, 'ltp' | 'quote_status' | 'is_stale' | 'quote_source'> }) {
  const b = quoteBadge(p)
  return (
    <span
      title={`${b.label} · ${p.quote_source || 'no source'}`}
      className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[4px] text-[8px] font-black tracking-wider border ${b.className}`}
    >
      <span
        className={`w-1 h-1 rounded-full ${b.text === 'Live' ? 'bg-emerald-400 animate-pulse' : 'bg-current opacity-60'}`}
      />
      {b.label}
    </span>
  )
}

export function StrategyTag({ label, variant }: { label?: string; variant?: string }) {
  const text = label || 'Manual'
  return (
    <span className={`px-1.5 py-0.5 rounded-[4px] text-[8px] font-bold ${
      variant === 'auto' ? 'bg-blue-500/10 text-blue-400 border border-blue-500/20' : 'bg-white/[0.04] text-slate-500 border border-white/[0.06]'
    }`}>
      {text}
    </span>
  )
}