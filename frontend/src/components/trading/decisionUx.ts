import type { Signal } from '../../api/types'

export type DecisionTone = 'bullish' | 'bearish' | 'caution' | 'sideways' | 'blocked'

const n = (value: unknown, fallback = 0) => {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

export function pct(value: unknown) {
  return `${n(value).toFixed(0)}%`
}

export function professionalLabel(value?: string) {
  return (value || 'Range-bound market structure')
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase())
}

export function decisionTone(signal?: Signal): DecisionTone {
  if (!signal) return 'blocked'
  if (signal.action_code === 'NO_TRADE_EXPIRY_RISK' || signal.trade_permission === 'AVOID') return 'blocked'
  if (signal.direction === 'CE') return 'bullish'
  if (signal.direction === 'PE') return 'bearish'
  if (signal.market_regime === 'SIDEWAYS' || signal.direction_bias === 'SIDEWAYS') return 'sideways'
  return 'caution'
}

export function toneClasses(tone: DecisionTone) {
  return {
    bullish: 'border-green-400/30 bg-green-950/25 text-green-200',
    bearish: 'border-red-400/30 bg-red-950/25 text-red-200',
    caution: 'border-yellow-400/30 bg-yellow-950/20 text-yellow-200',
    sideways: 'border-purple-400/30 bg-purple-950/25 text-purple-200',
    blocked: 'border-slate-500/25 bg-slate-900/70 text-slate-200',
  }[tone]
}

export function marketPersonality(signal?: Signal) {
  if (!signal) return 'NO DATA'
  if (signal.news_impact?.is_news_driven) return 'NEWS DRIVEN CHAOS'
  const smart = String(signal.smart_money?.direction || '')
  if (smart === 'TRAP') return 'TRAP HEAVY'
  if (smart === 'BULLISH') return 'SMART MONEY ACCUMULATION'
  if (smart === 'BEARISH') return 'SMART MONEY DISTRIBUTION'
  if (signal.market_regime === 'VOLATILE') return 'BREAKOUT MODE'
  if (signal.market_regime === 'EXPIRY_TRAP') return 'TRAP HEAVY'
  if (signal.market_regime === 'SIDEWAYS') return 'CHOPPY'
  if (signal.market_regime?.includes('TRENDING')) return 'TREND DAY'
  return 'LOW PARTICIPATION'
}

export function tradeQuality(signal?: Signal) {
  if (!signal) return 'AVOID'
  if (signal.trade_permission === 'AVOID' || signal.safety_blockers?.length) return 'AVOID'
  const c = signal.confidence_decomposed || {}
  const rr = n(signal.entry_trigger?.rr, 0)
  const historical = n(signal.historical_analog?.bearish_continuation) + n(signal.historical_analog?.bullish_reversal)
  const score =
    n(c.direction_confidence) * 0.22 +
    n(c.execution_confidence) * 0.26 +
    n(c.continuation_confidence) * 0.22 +
    Math.min(100, rr * 28) * 0.15 +
    Math.min(100, historical) * 0.15
  if (score >= 82) return 'A+'
  if (score >= 72) return 'A'
  if (score >= 62) return 'B'
  if (score >= 50) return 'C'
  return 'D'
}

export function psychologyGuidance(signal?: Signal) {
  if (!signal) return 'Wait for reliable market data before acting.'
  if (signal.news_impact?.is_news_driven) return 'News-driven market. Reduce urgency and wait for volatility to settle.'
  if (signal.safety_blockers?.length) return 'Capital preservation is the correct decision while safety blockers are active.'
  if (signal.market_regime === 'SIDEWAYS') return 'Sideways market detected. Overtrading risk is high.'
  if (signal.market_regime === 'EXPIRY_TRAP') return 'Expiry conditions reward patience. Avoid forcing overnight trades.'
  if (signal.entry_state === 'FORMING') return 'Bias exists, but confirmation is incomplete. Wait for structure.'
  if (signal.entry_state === 'READY') return 'Plan is ready. Execute only if the trigger confirms.'
  if (signal.entry_state === 'ACTIVE') return 'Trade is active. Manage risk, not emotion.'
  return 'Patience and selectivity are your edge today.'
}

export function actionText(signal?: Signal) {
  if (!signal) return 'WAIT'
  if (signal.direction === 'CE') return 'BUY CE'
  if (signal.direction === 'PE') return 'BUY PE'
  if (signal.action_code === 'NO_TRADE_EXPIRY_RISK') return 'AVOID'
  return signal.trade_permission === 'AVOID' ? 'AVOID' : 'WAIT'
}

export function whyBullets(signal?: Signal) {
  if (!signal) return ['Market data is still warming.', 'No execution plan is armed.', 'Capital stays protected.']
  const bullets = []
  if (signal.safety_blockers?.length) bullets.push(`Safety blocker: ${signal.safety_blockers[0]}.`)
  if (signal.smart_money?.direction) bullets.push(`Smart money: ${professionalLabel(String(signal.smart_money.direction))}.`)
  if (signal.market_regime) bullets.push(`Regime: ${signal.regime_label || professionalLabel(signal.market_regime)}.`)
  if (signal.news_impact?.is_news_driven) bullets.push('News override is active; confidence is reduced.')
  if (bullets.length < 3 && signal.explanation) bullets.push(signal.explanation.split('. ')[0] + '.')
  if (bullets.length < 3) bullets.push('Waiting for structural confirmation before execution.')
  return bullets.slice(0, 3)
}
