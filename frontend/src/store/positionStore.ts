import { create } from 'zustand'

export interface Greeks {
  delta?: number
  gamma?: number
  theta?: number
  vega?: number
}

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
  quote_status?: 'LIVE' | 'STALE' | 'UNAVAILABLE' | 'SYNTHETIC' | string
  quote_timestamp?: string | null
  quote_age?: number | null
  quote_age_s?: number | null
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
  strategy_label?: string
  product_type?: string
  half_exited?: boolean
  trailing_sl?: number | null
  greeks?: Greeks
  requested_quantity?: number
  execution_state?: string
  fill_qty_actual?: number
  fill_price_actual?: number | null
}

export interface PositionSummary {
  open_count: number
  total_pnl_rs: number | null
  total_invested: number
  total_pnl_pct: number | null
  timestamp?: string
  today_pnl?: number
  paper_count?: number
  live_count?: number
}

export interface PortfolioSnapshot {
  total_pnl_inr: number | null
  net_delta: number
  net_theta: number
  net_vega: number
  open_count: number
}

interface PositionState {
  positions: PositionData[]
  summary: PositionSummary | null
  portfolio: PortfolioSnapshot | null
  connState: 'connecting' | 'open' | 'closed'
  setPositions: (positions: PositionData[]) => void
  setSummary: (summary: PositionSummary) => void
  setPortfolio: (portfolio: PortfolioSnapshot | null) => void
  setConnState: (state: 'connecting' | 'open' | 'closed') => void
  clear: () => void
}

export const usePositionStore = create<PositionState>((set) => ({
  positions: [],
  summary: null,
  portfolio: null,
  connState: 'connecting',
  setPositions: (positions) => set({ positions }),
  setSummary: (summary) => set({ summary }),
  setPortfolio: (portfolio) => set({ portfolio }),
  setConnState: (connState) => set({ connState }),
  clear: () => set({ positions: [], summary: null, portfolio: null }),
}))