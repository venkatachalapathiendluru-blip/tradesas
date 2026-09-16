import { useState } from 'react'
import { Search } from 'lucide-react'
import type { PositionData } from '../../../store/positionStore'
import type { PositionFiltersState } from './selectors'

interface Props {
  positions: PositionData[]
  filters: PositionFiltersState
  onChange: (f: PositionFiltersState) => void
}

const SORTS: { value: PositionFiltersState['sort']; label: string }[] = [
  { value: 'none', label: 'Default order' },
  { value: 'pnl_desc', label: 'P&L: high to low' },
  { value: 'pnl_asc', label: 'P&L: low to high' },
  { value: 'invested_desc', label: 'Invested: high to low' },
]

function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      className={`px-3 py-1 rounded-[14px] text-[10px] font-bold transition-colors cursor-pointer ${
        active ? 'bg-[#8B5CF6]/15 text-[#A78BFA] border border-[#8B5CF6]/25' : 'text-slate-500 border border-white/[0.06] hover:text-slate-300 hover:bg-white/[0.04]'
      }`}
    >
      {children}
    </button>
  )
}

export function PositionFilters({ positions, filters, onChange }: Props) {
  const [q, setQ] = useState(filters.q)
  const indices = Array.from(new Set(positions.map((p) => p.index))).sort()

  const patch = (part: Partial<PositionFiltersState>) => onChange({ ...filters, ...part })

  return (
    <div className="flex flex-wrap items-center gap-2 px-1">
      <div className="relative min-w-[160px] flex-1 max-w-[240px]">
        <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-600" />
        <input
          value={q}
          onChange={(e) => { setQ(e.target.value); patch({ q: e.target.value }) }}
          placeholder="Search contract, strike, qty"
          className="w-full pl-8 pr-2 py-1.5 rounded-[9px] bg-white/[0.03] border border-white/[0.07] text-[11px] font-medium text-[var(--t1)] placeholder:text-slate-600 outline-none focus:border-[#8B5CF6]/40"
        />
      </div>

      <Chip active={filters.index === 'ALL'} onClick={() => patch({ index: 'ALL' })}>All indices</Chip>
      {indices.map((idx) => (
        <Chip key={idx} active={filters.index === idx} onClick={() => patch({ index: idx })}>{idx}</Chip>
      ))}

      <span className="w-px h-4 bg-white/[0.08] mx-1 hidden sm:block" />

      <Chip active={filters.mode === 'ALL'} onClick={() => patch({ mode: 'ALL' })}>All</Chip>
      <Chip active={filters.mode === 'PAPER'} onClick={() => patch({ mode: 'PAPER' })}>Paper</Chip>
      <Chip active={filters.mode === 'LIVE'} onClick={() => patch({ mode: 'LIVE' })}>Live</Chip>

      <select
        value={filters.sort}
        onChange={(e) => patch({ sort: e.target.value as PositionFiltersState['sort'] })}
        className="ml-auto px-2 py-1.5 rounded-[9px] bg-white/[0.03] border border-white/[0.07] text-[10px] font-bold text-slate-400 outline-none focus:border-[#8B5CF6]/40"
        aria-label="Sort positions"
      >
        {SORTS.map((s) => (
          <option key={s.value} value={s.value} className="bg-[var(--bg-panel)]">{s.label}</option>
        ))}
      </select>
    </div>
  )
}