import type { PositionData } from '../../../store/positionStore'
import { contractLabel } from './format'

export interface PositionFiltersState {
  q: string
  index: string /** 'ALL' or an index name present in positions */
  mode: 'ALL' | 'PAPER' | 'LIVE'
  sort: 'none' | 'pnl_asc' | 'pnl_desc' | 'invested_desc'
}

export const DEFAULT_FILTERS: PositionFiltersState = { q: '', index: 'ALL', mode: 'ALL', sort: 'none' }

/** Pure filter/sort over the existing position fields — no invented metrics. */
export function filterPositions(positions: PositionData[], f: PositionFiltersState): PositionData[] {
  const q = f.q.trim().toLowerCase()
  let out = positions
  if (q) {
    out = out.filter((p) =>
      contractLabel(p).toLowerCase().includes(q) ||
      String(p.strike).includes(q) ||
      String(p.index).toLowerCase().includes(q) ||
      String(p.quantity).includes(q),
    )
  }
  if (f.index !== 'ALL') out = out.filter((p) => p.index === f.index)
  if (f.mode === 'PAPER') out = out.filter((p) => p.paper_trade)
  if (f.mode === 'LIVE') out = out.filter((p) => !p.paper_trade)
  switch (f.sort) {
    case 'pnl_asc':
      out = [...out].sort((a, b) => (a.pnl_rs ?? 0) - (b.pnl_rs ?? 0))
      break
    case 'pnl_desc':
      out = [...out].sort((a, b) => (b.pnl_rs ?? 0) - (a.pnl_rs ?? 0))
      break
    case 'invested_desc':
      out = [...out].sort((a, b) => b.entry_price * b.quantity - a.entry_price * a.quantity)
      break
    default:
      break
  }
  return out
}