import { useState } from 'react'
import { ChevronDown, LineChart, SlidersHorizontal } from 'lucide-react'
import type { PositionData } from '../../../store/positionStore'
import { fmtRaw, fmtRs, fmtSigned, pnlClass, hasLiveLtp } from './format'
import { ModeBadge, QuoteStatusChip, StrategyTag } from './badges'

interface Props {
  positions: PositionData[]
  onAnalyse: (p: PositionData) => void
  onEdit: (p: PositionData) => void
}

function PosCard({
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
  const g = p.greeks ?? {}

  return (
    <div className="rounded-[12px] border border-white/[0.06] bg-[var(--bg-panel)] overflow-hidden card">
      {/* Header */}
      <div className="px-4 pt-3 pb-2 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="text-[14px] font-extrabold text-[var(--t1)]">{p.index}</span>
            <span className={`text-[12px] font-bold font-mono ${p.option_type === 'CE' ? 'text-[var(--green)]' : 'text-[var(--red)]'}`}>
              {p.option_type} {p.strike}
            </span>
            <ModeBadge paper={p.paper_trade} />
          </div>
          <div className="flex items-center gap-1.5 mt-1 flex-wrap">
            <StrategyTag label={p.strategy_label} />
            <span className="text-[8px] text-slate-600 font-mono">{p.quantity} qty · {p.lots} {p.lots === 1 ? 'lot' : 'lots'} · {p.product_type || 'MIS'}</span>
          </div>
        </div>
        <button onClick={onToggle} className="flex items-center gap-1 shrink-0 cursor-pointer" aria-label="Toggle details">
          <div className={`text-right ${known ? pnlClass(p.pnl_rs) : 'text-amber-400/70'}`}>
            <div className="font-mono text-[15px] font-extrabold leading-none">{known ? fmtRs(p.pnl_rs) : 'P&L —'}</div>
            {known && <div className={`font-mono text-[9px] font-semibold mt-0.5 ${pnlClass(p.pnl_pct)}`}>{fmtSigned(p.pnl_pct)}%</div>}
          </div>
          <ChevronDown className={`h-4 w-4 text-slate-600 transition-transform ${expanded ? 'rotate-180' : ''}`} />
        </button>
      </div>

      {/* Avg / LTP / SL / T1 grid */}
      <div className="px-4 pb-3 grid grid-cols-4 gap-2">
        <Mini label="Avg." value={fmtRaw(p.entry_price)} />
        <Mini label="LTP" value={p.ltp != null ? fmtRaw(p.ltp) : '—'} accent={p.ltp != null && !live ? 'text-amber-300/90' : undefined} />
        <Mini label="SL" value={fmtRaw(p.sl_price)} muted />
        <Mini label="T1" value={fmtRaw(p.target_price)} muted />
      </div>

      <div className="px-4 pb-2 flex items-center justify-between">
        <QuoteStatusChip p={p} />
        {!live && p.ltp != null && <span className="text-[8px] text-amber-400/80">Not a live mark</span>}
        <span className="text-[8px] text-slate-600 font-mono">{p.status} · {p.created_at}</span>
      </div>

      {/* Actions */}
      <div className="px-4 pb-3 flex items-center gap-2">
        <button
          onClick={onAnalyse}
          className="flex-1 flex items-center justify-center gap-1.5 py-2 rounded-[9px] border border-white/[0.08] text-[10px] font-bold text-slate-300 cursor-pointer"
        >
          <LineChart className="h-3.5 w-3.5" /> Analyse
        </button>
        <button
          onClick={onEdit}
          className="flex-1 flex items-center justify-center gap-1.5 py-2 rounded-[9px] border border-[#00C896]/25 bg-[#00C896]/[0.07] text-[10px] font-bold text-emerald-300 cursor-pointer"
        >
          <SlidersHorizontal className="h-3.5 w-3.5" /> Edit
        </button>
      </div>

      {/* Expanded detail */}
      {expanded && (
        <div className="px-4 pb-3 pt-1 border-t border-white/[0.04] grid grid-cols-2 gap-x-4 gap-y-2">
          <Mini label="Target 2" value={fmtRaw(p.target2_price)} muted />
          <Mini label="Trail SL" value={p.trailing_sl ? fmtRaw(p.trailing_sl) : '—'} muted />
          <Mini label="Half exited" value={p.half_exited ? 'Yes' : 'No'} muted />
          <Mini label="Quote age" value={p.quote_age_s != null ? `${p.quote_age_s.toFixed(1)}s` : '—'} muted />
          <Mini label="Δ / Γ" value={`${g.delta != null ? g.delta.toFixed(1) : '—'} / ${g.gamma != null ? g.gamma.toFixed(2) : '—'}`} muted />
          <Mini label="Θ / V" value={`${g.theta != null ? g.theta.toFixed(0) : '—'} / ${g.vega != null ? g.vega.toFixed(0) : '—'}`} muted />
          {p.quote_source && <Mini label="Quote source" value={p.quote_source} muted />}
        </div>
      )}
    </div>
  )
}

function Mini({ label, value, accent, muted }: { label: string; value: string; accent?: string; muted?: boolean }) {
  return (
    <div className="rounded-[8px] bg-white/[0.025] border border-white/[0.04] px-2 py-1.5 min-w-0">
      <div className="text-[8px] font-bold uppercase tracking-[0.12em] text-slate-600">{label}</div>
      <div className={`text-[11px] font-mono font-semibold mt-0.5 truncate ${accent ?? (muted ? 'text-slate-400' : 'text-[var(--t1)]')}`}>{value}</div>
    </div>
  )
}

/** Mobile/compact positions cards. Visible below md. */
export function PositionCards({ positions, onAnalyse, onEdit }: Props) {
  const [openId, setOpenId] = useState<number | null>(null)

  if (positions.length === 0) {
    return null
  }

  return (
    <div className="md:hidden space-y-3">
      {positions.map((p) => (
        <PosCard
          key={p.id}
          p={p}
          expanded={openId === p.id}
          onToggle={() => setOpenId(openId === p.id ? null : p.id)}
          onAnalyse={() => onAnalyse(p)}
          onEdit={() => onEdit(p)}
        />
      ))}
    </div>
  )
}