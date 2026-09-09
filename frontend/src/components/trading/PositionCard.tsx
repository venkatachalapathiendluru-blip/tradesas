import { TrendingUp, TrendingDown, Activity } from 'lucide-react'
import type { PositionData } from '../../store/positionStore'

function fmt(n: number | null): string {
  if (n == null) return 'N/A'
  return n >= 0 ? `+${n.toFixed(2)}` : n.toFixed(2)
}

function fmtRs(n: number | null): string {
  if (n == null) return 'N/A'
  const abs = Math.abs(n)
  const s = abs >= 10000
    ? `₹${(abs / 1000).toFixed(1)}K`
    : `₹${abs.toFixed(0)}`
  return n >= 0 ? `+${s}` : `-${s}`
}

const PROGRESS_COLORS = [
  'bg-red-500',       // -100% to -50%
  'bg-red-400',       // -50% to -10%
  'bg-slate-500',     // -10% to 0%
  'bg-amber-500',     // 0% to 25%
  'bg-emerald-400',   // 25% to 50%
  'bg-emerald-500',   // 50% to 75%
  'bg-emerald-600',   // 75% to 100%
  'bg-[#8B5CF6]',     // 100% to 150%
  'bg-violet-500',    // 150%+
]

function progressColor(pct: number): string {
  if (pct >= 150) return PROGRESS_COLORS[8]
  if (pct >= 100) return PROGRESS_COLORS[7]
  if (pct >= 75) return PROGRESS_COLORS[6]
  if (pct >= 50) return PROGRESS_COLORS[5]
  if (pct >= 25) return PROGRESS_COLORS[4]
  if (pct >= 0) return PROGRESS_COLORS[3]
  if (pct >= -10) return PROGRESS_COLORS[2]
  if (pct >= -50) return PROGRESS_COLORS[1]
  return PROGRESS_COLORS[0]
}

interface Props {
  position: PositionData
}

export function PositionCard({ position }: Props) {
  const p = position
  const isKnown = p.pnl_rs != null
  const isProfit = isKnown && p.is_profit
  const pnlColor = !isKnown ? 'text-slate-400' : isProfit ? 'text-[var(--green)]' : 'text-[var(--red)]'
  const iconColor = pnlColor
  const bgColor = !isKnown ? 'bg-white/5' : isProfit ? 'bg-[var(--green-d)]' : 'bg-[var(--red-d)]'

  // Determine if T1 or T2 has been hit (no LTP during a stale quote → never hit)
  const hasLtp = p.ltp != null && !p.is_stale
  const t1Hit = hasLtp && p.ltp! >= p.target_price
  const t2Hit = hasLtp && p.ltp! >= p.target2_price
  const slNear = p.sl_distance_pct != null && p.sl_distance_pct > 0 && p.sl_distance_pct < 5

  return (
    <div className="rounded-[12px] border border-white/[0.06] bg-[var(--bg-panel)] overflow-hidden card">
      {/* Header: Index + Type + Status badges */}
      <div className="flex items-center justify-between px-4 pt-3 pb-2">
        <div className="flex items-center gap-2.5">
          <div className={`w-9 h-9 rounded-[8px] flex items-center justify-center ${bgColor}`}>
            {!isKnown ? <Activity className={`h-4.5 w-4.5 ${iconColor}`} /> : isProfit ? <TrendingUp className={`h-4.5 w-4.5 ${iconColor}`} /> : <TrendingDown className={`h-4.5 w-4.5 ${iconColor}`} />}
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-bold text-white">{p.index}</span>
              <span className="text-xs font-bold text-white/80">{p.option_type} {p.strike}</span>
              {p.paper_trade && (
                <span className="px-1.5 py-0.5 rounded-[4px] text-[9px] font-bold bg-amber-500/15 text-amber-400 border border-amber-500/20">PAPER</span>
              )}
              {t2Hit && (
                <span className="px-1.5 py-0.5 rounded-[4px] text-[9px] font-bold bg-[#8B5CF6]/15 text-[#8B5CF6] border border-[#8B5CF6]/25">T2✓</span>
              )}
              {t1Hit && !t2Hit && (
                <span className="px-1.5 py-0.5 rounded-[4px] text-[9px] font-bold bg-blue-500/15 text-blue-400 border border-blue-500/20">T1✓</span>
              )}
            </div>
            <div className="text-[10px] text-slate-500 mt-0.5">
              {p.lots} {p.lots > 1 ? 'lots' : 'lot'} · Qty {p.quantity} · Entry ₹{p.entry_price}
            </div>
          </div>
        </div>
        <div className="text-right">
          <div className={`text-lg font-bold font-mono tracking-tight ${pnlColor}`}>
            {fmtRs(p.pnl_rs)}
          </div>
          <div className={`text-[10px] font-medium font-mono ${pnlColor}`}>
            {fmt(p.pnl_pct)}%
          </div>
        </div>
      </div>

      {/* Close-up Progress bar */}
      <div className="px-4 pb-2">
        <div className="flex items-center justify-between text-[9px] text-slate-500 mb-1">
          <span>SL · ₹{p.sl_price}</span>
          <span>{hasLtp ? `LTP · ₹${p.ltp!.toFixed(1)}` : (p.is_stale ? 'LTP · STALE' : 'LTP · N/A')}</span>
          <span>T1 · ₹{p.target_price}</span>
          <span>T2 · ₹{p.target2_price}</span>
        </div>
        <div className="relative h-2 rounded-full bg-white/5 overflow-hidden">
          {/* Gray bar for full range */}
          <div className="absolute inset-0 rounded-full bg-white/5" />
          {/* Progress fill */}
          <div
            className={`absolute inset-y-0 left-0 rounded-full transition-all duration-700 ease-out ${progressColor(p.progress_pct ?? 0)}`}
            style={{ width: `${hasLtp ? Math.min(100, Math.max(0, (p.ltp! - p.sl_price) / (p.target2_price - p.sl_price) * 100)) : 0}%`, opacity: 0.7 }}
          />
          {/* Entry point marker */}
          <div
            className="absolute top-0 bottom-0 w-0.5 bg-white/40"
            style={{ left: `${(p.entry_price - p.sl_price) / (p.target2_price - p.sl_price) * 100}%` }}
          />
          {/* Current LTP marker */}
          {hasLtp && (
            <div
              className="absolute top-[-2px] w-1.5 h-[200%] rounded-sm transition-all duration-700"
              style={{
                left: `calc(${Math.min(100, Math.max(0, (p.ltp! - p.sl_price) / (p.target2_price - p.sl_price) * 100))}% - 3px)`,
                backgroundColor: isProfit ? 'var(--green)' : 'var(--red)',
              }}
            />
          )}
        </div>
      </div>

      {/* Stats grid */}
      <div className="grid grid-cols-4 gap-px bg-white/[0.04]">
        {[
          { label: 'P&L (pts)', value: fmt(p.pnl_pts), color: pnlColor },
          { label: 'SL dist', value: `${fmt(p.sl_distance_pct)}%`, color: slNear ? 'text-red-400' : 'text-slate-300' },
          { label: 'T1 dist', value: `${fmt(p.t1_distance_pct)}%`, color: 'text-slate-300' },
          { label: 'Progress', value: p.progress_pct == null ? 'N/A' : `${p.progress_pct}%`, color: p.progress_pct != null && p.progress_pct >= 100 ? 'text-[var(--green)]' : 'text-slate-300' },
        ].map((stat) => (
          <div key={stat.label} className="px-3 py-2 bg-[var(--bg-panel)] text-center">
            <div className="text-[9px] text-slate-500 uppercase tracking-wider">{stat.label}</div>
            <div className={`text-xs font-bold font-mono mt-0.5 ${stat.color}`}>{stat.value}</div>
          </div>
        ))}
      </div>

      {/* Footer: timestamp + status */}
      <div className="px-4 py-2 flex items-center justify-between border-t border-white/[0.04]">
        <div className="flex items-center gap-2 text-[9px] text-slate-600">
          <Activity className="h-2.5 w-2.5" />
          {p.created_at}
        </div>
        <span className={`text-[9px] px-1.5 py-0.5 rounded-[4px] font-medium ${
          p.status === 'OPEN' ? 'bg-emerald-500/10 text-emerald-400' : 'bg-slate-500/10 text-slate-400'
        }`}>
          {p.status}
        </span>
      </div>
    </div>
  )
}
