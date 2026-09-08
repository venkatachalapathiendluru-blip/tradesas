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
  sl_price: number
  target_price: number
  target2_price: number
  pnl_pts: number
  pnl_rs: number
  pnl_pct: number
  paper_trade: boolean
  status: string
  created_at: string
  is_profit: boolean
  progress_pct: number
  sl_distance_pct: number
  t1_distance_pct: number
}

export interface PositionSummary {
  open_count: number
  total_pnl_rs: number
  total_invested: number
  total_pnl_pct: number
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
