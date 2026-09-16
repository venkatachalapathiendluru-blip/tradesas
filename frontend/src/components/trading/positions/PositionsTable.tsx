import { useState } from 'react'
import { ChevronDown, LineChart, SlidersHorizontal } from 'lucide-react'
import type { PositionData } from '../../../store/positionStore'
import { fmtRaw, fmtRs, fmtSigned, pnlClass, hasLiveLtp } from './format'
import { ModeBadge, QuoteStatusChip, StrategyTag } from './badges'

interface Props {
  positions: PositionData[]
  onAnalyse: (p: PositionData) => void
  onEdit: (p: PositionData) => void
  showClosedNote?: boolean
}

const TH = 'px-3 py-2 text-[9px] font-black uppercase tracking-[0.14em] text-slate-500 text-left whitespace-nowrap'

function DetailRow({ p }: { p: PositionData }) {
  const g = p.greeks ?? {}
  const live = hasLiveLtp(p)
  return (
    <tr className="bg-white/[0.015]">
      <td colSpan={8} className="px-4 py-3 border-t border-white/[0.03]">
        <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-x-6 gap-y-2">
          <Cell label="Stop loss" value={fmtRaw(p.sl_price)} />
          <Cell label="Target 1" value={fmtRaw(p.target_price)} />
          <Cell label="Target 2" value={fmtRaw(p.target2_price)} />
          <Cell label="Trail SL" value={p.trailing_sl ? fmtRaw(p.trailing_sl) : '—'} />
          <Cell label="Half exited" value={p.half_exited ? 'Yes (T1 booked)' : 'No'} accent={p.half_exited ? 'text-blue-400' : undefined} />
          <Cell label="Product" value={p.product_type || 'MIS'} />
          <Cell label="Net Delta" value={g.delta != null ? g.delta.toFixed(2) : '—'} />
          <Cell label="Net Gamma" value={g.gamma != null ? g.gamma.toFixed(4) : '—'} />
          <Cell label="Net Theta" value={g.theta != null ? g.theta.toFixed(0) : '—'} />
          <Cell label="Net Vega" value={g.vega != null ? g.vega.toFixed(0) : '—'} />
          <Cell label="Quote source" value={p.quote_source || '—'} accent={p.quote_status ? 'text-slate-300' : undefined} />
          <Cell label="Quote age" value={p.quote_age_s != null ? `${p.quote_age_s.toFixed(1)}s` : p.quote_age != null ? `${p.quote_age.toFixed(2)}s` : '—'} />
          <Cell label="Entry time" value={p.created_at || '—'} />
          <Cell label="Shell margin" value={`${p.lots} × ${p.quantity} (${p.quantity * p.lots})`} />
        </div>
        <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
          <QuoteStatusChip p={p} />
          {!live && p.ltp != null && (
            <span className="text-[9px] text-amber-400/80">Last known LTP shown — not a live mark</span>
          )}
          {p.half_exited && (
            <span className="text-[9px] text-slate-500">P&L reflects remaining open quantity</span>
          )}
        </div>
      </td>
    </tr>
  )
}

function Cell({ label, value, accent }: { label: string; value: string; accent?: string }) {
  return (
    <div>
      <div className="text-[8px] font-bold uppercase tracking-[0.14em] text-slate-600">{label}</div>
      <div className={`text-[11px] font-mono font-semibold mt-0.5 ${accent ?? 'text-[var(--t1)]'}`}>{value}</div>
    </div>
  )
}

function PositionRow({
  p, expanded, onToggle, onAnalyse, onEdit,
}: {
  p: PositionData
  expanded: boolean
  onToggle: () => void
  onAnalyse: () => void
  onEdit: () => void
}) {
  const live = hasLiveLtp(p)
  const known = p.pnl_rs != null
  return (
    <>
      <tr className="group border-t border-white/[0.04] hover:bg-white/[0.02] transition-colors">
        {/* Instrument */}
        <td className="px-3 py-2.5">
          <button onClick={onToggle} className="flex items-center gap-2 text-left cursor-pointer group/instr">
            <ChevronDown className={`h-3.5 w-3.5 text-slate-600 transition-transform ${expanded ? 'rotate-180' : ''}`} />
            <span>
              <span className="flex items-center gap-1.5">
                <span className="text-[13px] font-extrabold text-[var(--t1)]">{p.index}</span>
                <span className={`text-[12px] font-bold font-mono ${p.option_type === 'CE' ? 'text-[var(--green)]' : 'text-[var(--red)]'}`}>
                  {p.option_type} {p.strike}
                </span>
              </span>
              <span className="flex items-center gap-1.5 mt-0.5">
                <ModeBadge paper={p.paper_trade} />
                <StrategyTag label={p.strategy_label} variant={(p.strategy_label ?? '').toLowerCase().includes('auto') ? 'auto' : undefined} />
                <span className="text-[8px] text-slate-600 font-mono">{p.status} · {p.created_at}</span>
              </span>
            </span>
          </button>
        </td>

        {/* Position */}
        <td className="px-3 py-2.5 whitespace-nowrap">
          <div className="text-[12px] font-bold text-[var(--t1)]">{p.quantity} qty</div>
          <div className="text-[9px] text-slate-600">{p.lots} {p.lots === 1 ? 'lot' : 'lots'} · {p.product_type || 'MIS'}</div>
        </td>

        {/* Avg */}
        <td className="px-3 py-2.5 whitespace-nowrap font-mono text-[12px] font-semibold text-slate-300">{fmtRaw(p.entry_price)}</td>

        {/* LTP */}
        <td className="px-3 py-2.5 whitespace-nowrap">
          {p.ltp != null ? (
            <>
              <div className={`font-mono text-[12px] font-bold ${live ? 'text-[var(--t1)]' : 'text-amber-300/90'}`}>{fmtRaw(p.ltp)}</div>
              <div className="mt-0.5"><QuoteStatusChip p={p} /></div>
            </>
          ) : (
            <>
              <div className="font-mono text-[11px] text-slate-500">LTP unavailable</div>
              <div className="mt-0.5"><QuoteStatusChip p={p} /></div>
            </>
          )}
        </td>

        {/* SL */}
        <td className="px-3 py-2.5 whitespace-nowrap font-mono text-[11px] text-slate-400">{fmtRaw(p.sl_price)}</td>

        {/* T1 */}
        <td className="px-3 py-2.5 whitespace-nowrap font-mono text-[11px] text-slate-400">{fmtRaw(p.target_price)}</td>

        {/* P&L */}
        <td className="px-3 py-2.5 whitespace-nowrap text-right">
          {known ? (
            <>
              <div className={`font-mono text-[14px] font-extrabold ${pnlClass(p.pnl_rs)}`}>{fmtRs(p.pnl_rs)}</div>
              <div className={`font-mono text-[10px] font-semibold ${pnlClass(p.pnl_pct)}`}>
                {fmtSigned(p.pnl_pct)}% · {fmtSigned(p.pnl_pts)} pts
              </div>
            </>
          ) : (
            <div className="font-mono text-[11px] text-amber-400/70">P&L —</div>
          )}
        </td>

        {/* Actions */}
        <td className="px-3 py-2.5 whitespace-nowrap">
          <div className="flex items-center gap-1.5">
            <button
              onClick={onAnalyse}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-[8px] border border-white/[0.08] text-[10px] font-bold text-slate-300 hover:text-white hover:border-[#8B5CF6]/40 hover:bg-[#8B5CF6]/10 transition-colors cursor-pointer"
            >
              <LineChart className="h-3 w-3" /> Analyse
            </button>
            <button
              onClick={onEdit}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-[8px] border border-white/[0.08] text-[10px] font-bold text-slate-300 hover:text-white hover:border-[#00C896]/40 hover:bg-[#00C896]/10 transition-colors cursor-pointer"
            >
              <SlidersHorizontal className="h-3 w-3" /> Edit
            </button>
          </div>
        </td>
      </tr>
      {expanded && <DetailRow p={p} />}
    </>
  )
}

/** Desktop positions table (Groww-style). Hidden on small screens. */
export function PositionsTable({ positions, onAnalyse, onEdit }: Props) {
  const [openId, setOpenId] = useState<number | null>(null)

  if (positions.length === 0) {
    return (
      <div className="hidden md:flex flex-col items-center justify-center py-16 text-center">
        <div className="text-[13px] font-semibold text-slate-400">No positions match filters</div>
        <div className="text-[10px] text-slate-600 mt-1">Try clearing the search or segment chips</div>
      </div>
    )
  }

  return (
    <div className="hidden md:block rounded-[12px] border border-white/[0.06] bg-[var(--bg-panel)] overflow-hidden card">
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left">
          <thead>
            <tr className="border-b border-white/[0.06]">
              <th className={TH}>Instrument</th>
              <th className={TH}>Position</th>
              <th className={TH}>Avg.</th>
              <th className={TH}>LTP</th>
              <th className={TH}>SL</th>
              <th className={TH}>T1</th>
              <th className={`${TH} text-right`}>P&amp;L</th>
              <th className={TH}>Actions</th>
            </tr>
          </thead>
          <tbody>
            {positions.map((p) => (
              <PositionRow
                key={p.id}
                p={p}
                expanded={openId === p.id}
                onToggle={() => setOpenId(openId === p.id ? null : p.id)}
                onAnalyse={() => onAnalyse(p)}
                onEdit={() => onEdit(p)}
              />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}