interface Props {
  source?: string
  age?: number
}

/**
 * Shows whether the current quote is genuine broker tape or a fallback.
 * The backend marks estimated (Black-Scholes) payloads `source: 'synthetic'`;
 * the UI must never present that as live market data.
 */
export function DataQualityBadge({ source, age }: Props) {
  const stale = typeof age === 'number' && age > 60
  const estimated = source === 'synthetic'
  const known = source === 'upstox' || source === 'angelone'

  let cls = 'bg-slate-500/10 text-slate-400 border-slate-500/20'
  let label = 'NO DATA'
  if (stale) {
    cls = 'bg-amber-500/15 text-amber-400 border-amber-500/25'
    label = 'STALE'
  } else if (estimated) {
    cls = 'bg-amber-500/15 text-amber-400 border-amber-500/25'
    label = 'ESTIMATED'
  } else if (known) {
    cls = 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20'
    label = 'LIVE'
  }
  return (
    <span className={`px-1.5 py-0.5 rounded-[4px] text-[9px] font-bold border ${cls}`}>
      {label}
    </span>
  )
}