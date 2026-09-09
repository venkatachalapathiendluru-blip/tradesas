import { create } from 'zustand'

export interface PositionData {
  id: number
  index: string
  strike: number
  option_type: string
  lots: number
  quantity: number
  entry_price: number
  ltp: number | null
  is_stale?: boolean
  quote_source?: string
  quote_timestamp?: string | null
  quote_age?: number | null
  quote_status?: 'LIVE' | 'STALE' | 'UNAVAILABLE' | 'SYNTHETIC' | string
  sl_price: number
  target_price: number
  target2_price: number
  pnl_pts: number | null
  pnl_rs: number | null
  pnl_pct: number | null
  paper_trade: boolean
  status: string
  created_at: string
  is_profit: boolean
  progress_pct: number | null
  sl_distance_pct: number | null
  t1_distance_pct: number | null
}

export interface PositionSummary {
  open_count: number
  total_pnl_rs: number | null
  total_invested: number
  total_pnl_pct: number | null
  timestamp?: string
}

interface PositionState {
  positions: PositionData[]
  summary: PositionSummary | null
  setPositions: (positions: PositionData[]) => void
  setSummary: (summary: PositionSummary) => void
  clear: () => void
}

export const usePositionStore = create<PositionState>((set) => ({
  positions: [],
  summary: null,
  setPositions: (positions) => set({ positions }),
  setSummary: (summary) => set({ summary }),
  clear: () => set({ positions: [], summary: null }),
}))
