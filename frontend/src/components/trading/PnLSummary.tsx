import { TrendingUp, TrendingDown, Activity } from 'lucide-react'
import { usePositionStore } from '../../store/positionStore'

function fmtRs(n: number | null): string {
  if (n == null) return 'N/A'
  const abs = Math.abs(n)
  if (abs >= 100000) return `${(n / 100000).toFixed(2)}L`
  if (abs >= 10000) return `${(n / 1000).toFixed(1)}K`
  return n.toFixed(0)
}

export function PnLSummary() {
  const summary = usePositionStore((s) => s.summary)
  const positions = usePositionStore((s) => s.positions)

  if (!summary || positions.length === 0) return null

  const isKnown = summary.total_pnl_rs != null && summary.total_pnl_pct != null
  const isProfit = isKnown && summary.total_pnl_rs! >= 0
  const pnlColor = isProfit ? 'text-[var(--green)]' : 'text-[var(--red)]'
  const bgColor = isProfit ? 'bg-[var(--green-d)]' : 'bg-[var(--red-d)]'
  const Icon = !isKnown ? Activity : isProfit ? TrendingUp : TrendingDown

  return (
    <div className="rounded-[12px] border border-white/[0.06] bg-[var(--bg-panel)] overflow-hidden card">
      <div className="px-5 py-4">
        <div className="flex items-center justify-between">
          {/* P&L big number */}
          <div className="flex items-center gap-4">
            <div className={`w-12 h-12 rounded-[10px] flex items-center justify-center ${bgColor}`}>
              <Icon className={`h-5.5 w-5.5 ${pnlColor}`} />
            </div>
            <div>
              <div className="text-[10px] text-slate-500 uppercase tracking-wider font-medium">Total P&L</div>
              <div className="flex items-baseline gap-2.5">
                <span className={`text-2xl font-bold font-mono tracking-tight ${pnlColor}`}>
                  {isProfit ? '+' : ''}₹{fmtRs(summary.total_pnl_rs)}
                </span>
                <span className={`text-xs font-bold font-mono ${pnlColor}`}>
                  {isKnown ? `${isProfit ? '+' : ''}${summary.total_pnl_pct!.toFixed(1)}%` : 'N/A'}
                </span>
              </div>
            </div>
          </div>

          {/* Stats chips */}
          <div className="flex items-center gap-4">
            <div className="text-right">
              <div className="text-[9px] text-slate-500 uppercase tracking-wider">Open</div>
              <div className="text-sm font-bold text-white">{summary.open_count}</div>
            </div>
            <div className="w-px h-8 bg-white/[0.06]" />
            <div className="text-right">
              <div className="text-[9px] text-slate-500 uppercase tracking-wider">Invested</div>
              <div className="text-sm font-bold text-white">₹{fmtRs(summary.total_invested)}</div>
            </div>
            <div className="w-px h-8 bg-white/[0.06]" />
            <div className="text-right">
              <div className="text-[9px] text-slate-500 uppercase tracking-wider">Updated</div>
              <div className="text-xs text-slate-400 font-mono">{summary.timestamp}</div>
            </div>
          </div>
        </div>
      </div>

      {/* Mini bar showing each position's contribution */}
      {positions.length > 1 && (
        <div className="h-1.5 flex">
          {positions.map((p) => {
            const share = p.pnl_rs != null && summary.total_pnl_rs != null && summary.total_invested > 0
              ? Math.abs(p.pnl_rs) / (Math.abs(summary.total_pnl_rs) || 1) * 100
              : 0
            return (
              <div
                key={p.id}
                className="first:rounded-l-full last:rounded-r-full transition-all duration-500"
                style={{
                  width: `${Math.min(share, 100)}%`,
                  backgroundColor: p.is_profit ? 'var(--green)' : 'var(--red)',
                  opacity: 0.6,
                }}
                title={`${p.index} ${p.option_type} ${p.strike}: ${p.pnl_rs == null ? 'N/A' : `${p.is_profit ? '+' : ''}₹${Math.abs(p.pnl_rs).toFixed(0)}`}`}
              />
            )
          })}
        </div>
      )}
    </div>
  )
}
