import { History, Inbox } from 'lucide-react'
import { useOrders, type TradeOrderRow } from '../../../api/positions'
import { fmtRaw, fmtRs, pnlClass } from './format'

const TH = 'px-3 py-2 text-[9px] font-black uppercase tracking-[0.14em] text-slate-500 text-left whitespace-nowrap'

function StatusChip({ row }: { row: TradeOrderRow }) {
  if (row.status === 'OPEN') {
    return <span className="px-1.5 py-0.5 rounded-[4px] text-[8px] font-black bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">OPEN</span>
  }
  const reason = row.exit_reason
  const cls = reason === 'TARGET' || reason === 'WIN_T2' || reason === 'WIN_T1'
    ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20'
    : reason === 'SL' || reason === 'LOSS' || reason === 'DRAWDOWN'
      ? 'bg-red-500/10 text-red-400 border-red-500/20'
      : reason === 'EOD' || reason === 'TIMESTOP'
        ? 'bg-amber-500/10 text-amber-400 border-amber-500/20'
        : 'bg-slate-500/10 text-slate-400 border-slate-500/20'
  return <span className={`px-1.5 py-0.5 rounded-[4px] text-[8px] font-black border ${cls}`}>{reason || 'CLOSED'}</span>
}

/** Read-only order log — from the existing api_trades endpoint. Distinct
 *  open vs closed rows, no invented fields.
 */
export function OrdersTab() {
  const { data, isLoading, error } = useOrders()
  const orders = data ?? []

  if (isLoading && orders.length === 0) {
    return (
      <div className="flex items-center justify-center py-16 text-[11px] text-slate-500">Loading orders…</div>
    )
  }

  if (error && orders.length === 0) {
    return (
      <div className="flex items-center justify-center py-16 text-[11px] text-amber-400/80">
        Failed to load order history — check Django (:8002)
      </div>
    )
  }

  if (orders.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-16 text-center">
        <div className="grid place-items-center w-14 h-14 rounded-[16px] bg-white/[0.03]"><Inbox className="h-6 w-6 text-slate-600" /></div>
        <div className="mt-3 text-[13px] font-semibold text-slate-400">No trades yet</div>
        <div className="mt-1 text-[10px] text-slate-600">Signals and AutoTrade executions appear here, open and closed.</div>
      </div>
    )
  }

  const open = orders.filter((o) => o.status === 'OPEN')
  const closed = orders.filter((o) => o.status !== 'OPEN')

  return (
    <div className="space-y-4">
      {open.length > 0 && (
        <section>
          <div className="flex items-center gap-2 px-1 mb-2 text-[9px] font-bold uppercase tracking-[0.18em] text-emerald-400/80">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" /> Open ({open.length})
          </div>
          <OrderRows rows={open} />
        </section>
      )}
      {closed.length > 0 && (
        <section>
          <div className="flex items-center gap-2 px-1 mb-2 text-[9px] font-bold uppercase tracking-[0.18em] text-slate-500">
            <History className="h-3 w-3" /> Closed ({closed.length})
          </div>
          <OrderRows rows={closed} />
        </section>
      )}
    </div>
  )
}

function OrderRows({ rows }: { rows: TradeOrderRow[] }) {
  return (
    <>
      {/* Desktop table */}
      <div className="hidden md:block rounded-[12px] border border-white/[0.06] bg-[var(--bg-panel)] overflow-hidden card">
        <table className="w-full border-collapse text-left">
          <thead>
            <tr className="border-b border-white/[0.06]">
              <th className={TH}>Instrument</th>
              <th className={TH}>Side</th>
              <th className={TH}>Qty</th>
              <th className={TH}>Entry</th>
              <th className={TH}>Exit</th>
              <th className={`${TH} text-right`}>P&amp;L</th>
              <th className={TH}>Status</th>
              <th className={TH}>Time</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((o) => (
              <tr key={o.id} className="border-t border-white/[0.04] hover:bg-white/[0.02]">
                <td className="px-3 py-2.5 font-mono text-[12px] font-bold text-[var(--t1)]">
                  {o.index} {o.type} {o.strike}
                </td>
                <td className="px-3 py-2.5"><span className="text-[9px] font-black text-slate-500">{o.paper ? 'PAPER' : 'LIVE'}</span></td>
                <td className="px-3 py-2.5 font-mono text-[11px] text-slate-400">{o.lots}</td>
                <td className="px-3 py-2.5 font-mono text-[11px] text-slate-400">{fmtRaw(o.entry)}</td>
                <td className="px-3 py-2.5 font-mono text-[11px] text-slate-400">{fmtRaw(o.exit)}</td>
                <td className={`px-3 py-2.5 text-right font-mono text-[12px] font-bold ${pnlClass(o.pnl)}`}>{fmtRs(o.pnl)}</td>
                <td className="px-3 py-2.5"><StatusChip row={o} /></td>
                <td className="px-3 py-2.5 font-mono text-[10px] text-slate-600">{o.created}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Mobile list */}
      <div className="md:hidden space-y-2">
        {rows.map((o) => (
          <div key={o.id} className="rounded-[12px] border border-white/[0.06] bg-[var(--bg-panel)] px-3 py-2.5 flex items-center gap-3 card-sm">
            <div className="min-w-0 flex-1">
              <div className="font-mono text-[12px] font-bold text-[var(--t1)]">{o.index} {o.type} {o.strike}</div>
              <div className="text-[9px] text-slate-600 mt-0.5 font-mono">{o.created} · {o.paper ? 'PAPER' : 'LIVE'} · {o.lots} lot</div>
              <div className="text-[9px] text-slate-600 font-mono mt-0.5">E {fmtRaw(o.entry)} · X {fmtRaw(o.exit)}</div>
            </div>
            <div className="text-right shrink-0">
              <div className={`font-mono text-[13px] font-bold ${pnlClass(o.pnl)}`}>{fmtRs(o.pnl)}</div>
              <div className="mt-0.5"><StatusChip row={o} /></div>
            </div>
          </div>
        ))}
      </div>
    </>
  )
}