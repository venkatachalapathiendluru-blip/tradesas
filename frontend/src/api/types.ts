/** Mirrors FastAPI schemas.py */

export interface ConfidenceDecomposed {
  direction_confidence?: number
  execution_confidence?: number
  continuation_confidence?: number
}

export interface HistoricalAnalog {
  lookback_sessions?: number
  similar_setups?: number
  sideways_next_day?: number
  bearish_continuation?: number
  bullish_reversal?: number
}

export interface ScenarioProbabilities {
  bullish_prob?: number
  bearish_prob?: number
  sideways_prob?: number
}

export interface Signal {
  direction: 'CE' | 'PE' | 'WAIT'
  confidence: number
  confidence_label: 'HIGH' | 'MEDIUM' | 'LOW' | 'VERY_LOW'
  premium: number
  entry_lo?: number
  entry_hi?: number
  entry_window?: string
  sl: number
  t1: number
  t2: number
  dte?: number
  straddle: number
  iv: number
  iv_state: string
  breakeven: number
  ce_wall: number
  pe_wall: number
  direction_bias: string
  trend_strength: number
  trade_permission: 'BUY_CE' | 'BUY_PE' | 'WAIT' | 'AVOID' | string
  action_code: string
  action_message: string
  market_regime: string
  regime_label: string
  continuation_probability: number
  risk_level: string
  explanation: string
  scenario: ScenarioProbabilities
  confidence_decomposed: ConfidenceDecomposed
  historical_analog: HistoricalAnalog
  entry_state: string
  entry_trigger: Record<string, unknown>
  smart_money: Record<string, unknown>
  news_impact: Record<string, unknown>
  multi_timeframe: Record<string, unknown>
  safety_blockers: string[]
  phase2_unavailable?: boolean
  /** Unified engine extensions (written by data_cache.py signal_unified) */
  quality_grade?: 'A+' | 'A' | 'B+' | 'B' | 'C+' | 'C' | 'D+' | 'D'
  stability_index?: number
}

export interface ChainStrike {
  strike: number
  ce: number
  pe: number
  ce_oi: number
  pe_oi: number
  ce_chg_oi: number
  pe_chg_oi: number
  ce_iv: number
  pe_iv: number
  ce_theta: number
  pe_theta: number
}

export interface RealtimeData {
  status: 'live' | 'closed' | 'warming' | 'stale'
  index: string
  spot: number
  change: number
  change_pct: number
  vix: number
  vix_status?: 'available' | 'stale' | 'unavailable'
  vix_source?: string | null
  vix_observed_at?: number | null
  vix_age_s?: number | null
  pcr: number
  atm: number
  expiry: string
  max_pain: number
  ce_wall: number
  pe_wall: number
  signal: Signal
  chain: ChainStrike[]
  ts: string
  age_s: number
  ms: number
  source: string
}

export interface SafetyScore {
  index: string
  overall_score: number
  atr_score: number
  vix_score: number
  oi_score: number
  iv_score: number
  structure_score: number
  verdict: string
  risk_level: 'LOW' | 'MEDIUM' | 'HIGH'
  suggested_side: string
  reasoning: string
  positive_factors: string[]
  negative_factors: string[]
}

export interface SafetyResponse {
  scores: SafetyScore[]
  ts: string
}

export interface SignalHistoryItem {
  id: number
  generated_at: string
  index: string
  direction: string
  strike: number
  confidence: string
  confidence_score: number
  entry_lo: number
  entry_hi: number
  stop_loss: number
  target1: number
  target2: number
  outcome: string
  pnl_pct: number | null
}

export interface PositionSummary {
  open_count: number
  day_pnl: number
  unrealized_pnl: number
  risk_open: number
}

export interface WarRoomData extends RealtimeData {
  safety: SafetyScore | null
  recent_signals: SignalHistoryItem[]
  position_summary: PositionSummary
  recommendations: string[]
}

export interface OptionChainMeta {
  index: string; spot: number; atm: number; vix: number; pcr: number
  vix_status?: 'available' | 'stale' | 'unavailable'
  vix_source?: string | null
  vix_observed_at?: number | null
  vix_age_s?: number | null
  expiry: string; max_pain: number; ce_wall: number; pe_wall: number
  signal: Signal
}

export interface OptionChainResponse {
  meta: OptionChainMeta
  strikes: ChainStrike[]
  ms: number
}

export interface LiveTick {
  type: 'ltp'
  instrument: string
  index: string
  ltp: number
  strike?: number | null
  side?: 'ce' | 'pe' | null
  broker_timestamp?: string | number | null
  received_at: string
  source: string
  data_source: string
  sequence: number
}
