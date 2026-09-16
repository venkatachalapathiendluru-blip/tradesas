import { Activity, ShieldAlert, ExternalLink, Wallet, Layers, Gauge } from 'lucide-react'
import { usePositionStore } from '../../../store/positionStore'
import { fmtRs, pnlClass } from './format'

function Stat({ label, value, accent }: { label: string; value: string; accent?: string }) {
  return (
    <div className="text-right shrink-0">
      <div className="text-[9px] font-bold uppercase tracking-[0.14em] text-slate-500">{label}</div>
      <div className={`text-sm font-bold font-mono mt-0.5 ${accent ?? 'text-[var(--t1)]'}`}>{value}</div>
    </div>
  )
}

/** Groww-style portfolio summary built exclusively from the existing
 *  api_live_positions summary + portfolio contracts.
 */
export function PortfolioSummary() {
  const summary = usePositionStore((s) => s.summary)
  const portfolio = usePositionStore((s) => s.portfolio)
  const positions = usePositionStore((s) => s.positions)
  const hasPositions = positions.length > 0

  if (!summary || !hasPositions) return null

  const pnl = summary.total_pnl_rs
  const pct = summary.total_pnl_pct
  const known = pnl != null

  return (
    <div className="rounded-[14px] border border-white/[0.06] bg-[var(--bg-panel)] overflow-hidden card">
      <div className="px-5 py-4 flex flex-wrap items-center gap-x-8 gap-y-4">
        {/* Overall P&L (authoritative running day number: booked + unrealized) */}
        <div className="min-w-[180px]">
          <div className="text-[9px] font-bold uppercase tracking-[0.14em] text-slate-500 flex items-center gap-1.5">
            <Activity className="h-3 w-3" /> Overall P&L
          </div>
          <div className="flex items-baseline gap-2.5 mt-1">
            <span className={`text-[30px] font-black font-mono tracking-tight leading-none ${known ? pnlClass(pnl) : 'text-slate-500'}`}>
              {known ? fmtRs(pnl) : '₹—'}
            </span>
            {known && pct != null && (
              <span className={`text-sm font-bold font-mono ${pnlClass(pct)}`}>
                {pct > 0 ? '+' : ''}{pct.toFixed(2)}%
              </span>
            )}
          </div>
          {!known && (
            <div className="text-[10px] text-amber-400/80 mt-1.5">
              Live quotes unavailable — P&L needs a market quote
            </div>
          )}
        </div>

        {/* Stats */}
        <div className="flex items-center gap-6 flex-wrap">
          <Stat label="Open" value={String(summary.open_count)} />
          <div className="hidden sm:block w-px h-9 bg-white/[0.06]" />
          <Stat label="Invested" value={fmtRs(summary.total_invested, { sign: false })} accent="text-[var(--t1)]" />
          <div className="hidden sm:block w-px h-9 bg-white/[0.06]" />
          <Stat label="Booked today" value={summary.today_pnl != null ? fmtRs(summary.today_pnl) : '—'} accent={summary.today_pnl != null && summary.today_pnl !== 0 ? pnlClass(summary.today_pnl) : 'text-[var(--t1)]'} />
        </div>

        {/* Net Greeks from existing portfolio contract */}
        {portfolio && (
          <div className="flex items-center gap-2 py-1 px-3 rounded-[10px] bg-white/[0.025] border border-white/[0.05] min-w-0 overflow-x-auto">
            <Gauge className="h-3.5 w-3.5 text-slate-500 shrink-0" />
            <span className="flex items-center gap-2 text-[10px] font-mono text-slate-400 whitespace-nowrap">
              Δ <b className="text-[var(--t1)]">{portfolio.net_delta.toFixed(1)}</b>
            </span>
            <span className="w-px h-3.5 bg-white/[0.08]" />
            <span className="flex items-center gap-2 text-[10px] font-mono text-slate-400 whitespace-nowrap">
              Θ <b className="text-[var(--t1)]">{portfolio.net_theta.toFixed(0)}</b>
            </span>
            <span className="w-px h-3.5 bg-white/[0.08]" />
            <span className="flex items-center gap-2 text-[10px] font-mono text-slate-400 whitespace-nowrap">
              V <b className="text-[var(--t1)]">{portfolio.net_vega.toFixed(0)}</b>
            </span>
          </div>
        )}

        {/* Safe Exit — no authoritative backend today: explicit unavailable state */}
        <a
          href="/autotrade/broker-setup/"
          className="ml-auto flex items-center gap-2 rounded-[10px] border border-amber-500/20 bg-amber-500/[0.06] px-3 py-2 no-underline transition-colors hover:bg-amber-500/[0.1]"
          title="Bulk safe-exit requires backend support which is not available in this build. Manage mode and daily loss limits in AutoTrade settings."
        >
          <ShieldAlert className="h-4 w-4 text-amber-400" />
          <span className="leading-tight">
            <span className="block text-[11px] font-bold text-amber-300">Set Auto Exit</span>
            <span className="block text-[9px] font-medium text-amber-500/80">Unavailable · Manage in Settings</span>
          </span>
          <ExternalLink className="h-3 w-3 text-amber-500" />
        </a>
      </div>

      {/* Contribution bar */}
      {positions.length > 1 && (() => {
        const total = Math.abs(positions.reduce((acc, p) => acc + Math.abs(p.pnl_rs ?? 0), 0))
        return (
          <div className="h-1.5 flex" aria-hidden>
            {positions.map((p) => (
              <div
                key={p.id}
                className="first:rounded-l-full last:rounded-r-full transition-all duration-500"
                style={{
                  width: total > 0 ? `${(Math.abs(p.pnl_rs ?? 0) / total) * 100}%` : '0%',
                  backgroundColor: (p.pnl_rs ?? 0) > 0 ? 'var(--green)' : (p.pnl_rs ?? 0) < 0 ? 'var(--red)' : '#64748b',
                  opacity: 0.6,
                }}
                title={`${p.index} ${p.option_type} ${p.strike}: ${fmtRs(p.pnl_rs)}`}
              />
            ))}
          </div>
        )
      })()}

      <div className="px-4 py-2 border-t border-white/[0.04] flex items-center gap-4 text-[9px] text-slate-600">
        <span className="flex items-center gap-1"><Wallet className="h-3 w-3" /> Paper {summary.paper_count ?? 0} · Live {summary.live_count ?? 0}</span>
        <span className="flex items-center gap-1"><Layers className="h-3 w-3" /> Day P&L = booked today + unrealized on open quantity</span>
        {summary.timestamp && <span className="ml-auto font-mono">Updated {summary.timestamp}</span>}
      </div>
    </div>
  )
}