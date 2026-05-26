/** Mirrors FastAPI schemas.py */

export interface Signal {
  direction: 'CE' | 'PE' | 'WAIT'
  confidence: number
  confidence_label: 'HIGH' | 'MEDIUM' | 'LOW'
  premium: number
  sl: number
  t1: number
  t2: number
  straddle: number
  iv: number
  iv_state: string
  bull_score: number
  bear_score: number
  breakeven: number
  ce_wall: number
  pe_wall: number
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

export interface OptionChainMeta {
  index: string; spot: number; atm: number; vix: number; pcr: number
  expiry: string; max_pain: number; ce_wall: number; pe_wall: number
  signal: Signal
}

export interface OptionChainResponse {
  meta: OptionChainMeta
  strikes: ChainStrike[]
  ms: number
}
