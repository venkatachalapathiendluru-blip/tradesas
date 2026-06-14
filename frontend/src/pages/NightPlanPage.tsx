import { useQuery } from '@tanstack/react-query'
import { Moon, RefreshCw, TrendingUp, TrendingDown, Minus, AlertTriangle, Globe } from 'lucide-react'
import { useStore } from '../store'

interface NightPlan {
  index: string
  generated_at: string
  direction_bias: string
  trade_permission: string
  confidence: number
  confidence_label: string
  risk_level: string
  trend_strength: number
  market_regime: string
  wait_reason: string
  eod: {
    intraday_trend: string
    closing_strength: string
    last_60m_momentum: string
    smart_money_direction: string
    continuation_probability: number
    transition_phase: string
  }
  scenario: { bullish_prob: number; bearish_prob: number; sideways_prob: number }
  historical: { similar_days: number; accuracy: number; outcome_counts: Record<string, number> }
  trade: {
    side: string; strike: number; entry_lo: number; entry_hi: number
    sl: number; t1: number; t2: number; breakeven: number; capital: number; lot: number
  } | null
  key_levels: {
    support_strong: number; support: number; pivot: number
    resistance: number; resistance_strong: number
    ce_wall: number; pe_wall: number; max_pain: number
  }
  global_cues: Array<{ name: string; price: string; chg_pct: number }>
  risk_rules: string[]
  spot: number; atm: number; vix: number; pcr: number
  max_pain: number; expiry: string; dte: number
  atm_ce: number; atm_pe: number
}

const biasColor = (b: string) =>
  b === 'BULLISH' ? 'text-emerald-400' : b === 'BEARISH' ? 'text-red-400' : 'text-amber-400'

const biasBg = (b: string) =>
  b === 'BULLISH' ? 'border-emerald-500/40 bg-emerald-950/20' :
  b === 'BEARISH' ? 'border-red-500/40 bg-red-950/20' : 'border-amber-500/40 bg-amber-950/20'

const trendIcon = (v: string) =>
  v === 'BULLISH' || v === 'STRONG' ? <TrendingUp className="h-3 w-3 text-emerald-400 inline" /> :
  v === 'BEARISH' || v === 'WEAK' ? <TrendingDown className="h-3 w-3 text-red-400 inline" /> :
  <Minus className="h-3 w-3 text-slate-400 inline" />

const valColor = (v: string) =>
  ['BULLISH','STRONG','BUYING'].some(k => v.includes(k)) ? 'text-emerald-400' :
  ['BEARISH','WEAK','SELLING'].some(k => v.includes(k)) ? 'text-red-400' : 'text-amber-400'

function Row({ label, value, colored }: { label: string; value: string | number; colored?: boolean }) {
  const str = String(value)
  return (
    <div className="flex justify-between items-center py-1.5 border-b border-white/[0.04] last:border-0">
      <span className="text-xs text-slate-400">{label}</span>
      <span className={`text-xs font-bold ${colored ? valColor(str) : 'text-white'}`}>
        {colored && trendIcon(str)} {str}
      </span>
    </div>
  )
}

export function NightPlanPage() {
  const { index } = useStore()
  const { data, isLoading, error, refetch, isFetching } = useQuery<{ status: string; plan: NightPlan }>({
    queryKey: ['night-plan', index],
    queryFn: () => fetch(`/marketdata/api/night-plan/?index=${index}`).then(r => r.json()),
    refetchInterval: 90000,
    staleTime: 60000,
  })

  const plan = data?.plan

  return (
    <div className="p-3 md:p-4 max-w-5xl mx-auto space-y-3">
      {/* Header */}
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <Moon className="h-5 w-5 text-[#8B5CF6]" />
          <div>
            <div className="text-label text-slate-500">Pre-Market Intelligence</div>
            <h1 className="text-page-title text-white">Night Holding Plan</h1>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {plan && <span className="text-[10px] text-slate-500">{plan.generated_at}</span>}
          <button onClick={() => refetch()} className="p-1.5 rounded-md bg-white/5 hover:bg-white/10 transition-colors">
            <RefreshCw className={`h-3.5 w-3.5 text-slate-400 ${isFetching ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {isLoading && (
        <div className="card p-8 text-center text-slate-500 text-sm">Loading night plan…</div>
      )}
      {error && (
        <div className="card p-4 text-red-400 text-sm">Failed to load night plan.</div>
      )}

      {plan && (
        <>
          {/* Decision card */}
          <div className={`card border p-4 ${biasBg(plan.direction_bias)}`}>
            <div className="flex items-start justify-between flex-wrap gap-3">
              <div>
                <div className={`text-2xl font-black ${biasColor(plan.direction_bias)}`}>{plan.direction_bias}</div>
                <div className="text-sm text-slate-400 mt-0.5">
                  Trade: <span className="font-bold text-white">{plan.trade_permission}</span>
                  {plan.wait_reason && (
                    <span className="ml-2 text-xs text-slate-500">({plan.wait_reason.replace(/_/g, ' ')})</span>
                  )}
                </div>
              </div>
              <div className="text-right">
                <div className={`text-3xl font-black font-mono ${plan.confidence >= 65 ? 'text-emerald-400' : plan.confidence >= 40 ? 'text-amber-400' : 'text-red-400'}`}>
                  {plan.confidence}%
                </div>
                <div className="text-[10px] text-slate-500 uppercase tracking-widest">Confidence</div>
                <div className="mt-1 h-1.5 w-24 bg-black/40 rounded-full overflow-hidden ml-auto">
                  <div
                    className={`h-full rounded-full ${plan.confidence >= 65 ? 'bg-emerald-500' : plan.confidence >= 40 ? 'bg-amber-500' : 'bg-red-500'}`}
                    style={{ width: `${plan.confidence}%` }}
                  />
                </div>
              </div>
            </div>
            <div className="grid grid-cols-4 gap-3 mt-3 pt-3 border-t border-white/[0.06]">
              {[
                { label: 'Risk', value: plan.risk_level },
                { label: 'Regime', value: plan.market_regime },
                { label: 'Trend Str.', value: plan.trend_strength?.toFixed(1) },
                { label: 'Pattern', value: (plan as any).closing_pattern?.replace(/_/g, ' ') ?? '—' },
              ].map(({ label, value }) => (
                <div key={label} className="text-center">
                  <div className="text-[9px] uppercase tracking-widest text-slate-500">{label}</div>
                  <div className="text-xs font-bold text-white mt-0.5 capitalize">{value}</div>
                </div>
              ))}
            </div>
          </div>

          {/* Scenario + EOD grid */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3">Tomorrow Scenario</div>
              <div className="grid grid-cols-3 gap-2">
                {[
                  { label: 'Bullish', val: plan.scenario.bullish_prob, cls: 'text-emerald-400', bg: 'bg-emerald-500' },
                  { label: 'Sideways', val: plan.scenario.sideways_prob, cls: 'text-amber-400', bg: 'bg-amber-500' },
                  { label: 'Bearish', val: plan.scenario.bearish_prob, cls: 'text-red-400', bg: 'bg-red-500' },
                ].map(({ label, val, cls, bg }) => (
                  <div key={label} className="text-center">
                    <div className="text-[9px] uppercase tracking-widest text-slate-500">{label}</div>
                    <div className={`text-xl font-black font-mono ${cls}`}>{val}%</div>
                    <div className="h-1 bg-black/40 rounded-full mt-1 overflow-hidden">
                      <div className={`h-full rounded-full ${bg}`} style={{ width: `${val}%` }} />
                    </div>
                  </div>
                ))}
              </div>
              {plan.historical.similar_days > 0 && (
                <div className="mt-3 pt-3 border-t border-white/[0.04] text-center">
                  <div className="text-[9px] text-slate-500 uppercase tracking-widest">Historical Similar Patterns</div>
                  {Object.keys(plan.historical.outcome_counts || {}).length > 0 ? (
                    <div className="text-base font-bold text-white">{plan.historical.similar_days} days · {plan.historical.accuracy}% accuracy</div>
                  ) : (
                    <div className="text-base font-bold text-white">{plan.historical.similar_days} days · <span className="text-slate-400 text-sm font-normal">collecting outcomes…</span></div>
                  )}
                </div>
              )}
            </div>

            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3">EOD Structure</div>
              <Row label="Intraday Trend" value={plan.eod.intraday_trend} colored />
              <Row label="Closing Strength" value={plan.eod.closing_strength} colored />
              <Row label="Last 60m Momentum" value={plan.eod.last_60m_momentum} colored />
              <Row label="Smart Money" value={plan.eod.smart_money_direction} colored />
              <Row label="Continuation %" value={`${plan.eod.continuation_probability}%`} />
              <Row label="Transition" value={plan.eod.transition_phase.replace(/_/g, ' ')} />
            </div>
          </div>

          {/* Trade setup */}
          {plan.trade ? (
            <div className={`card border p-4 text-center ${plan.trade.side === 'CE' ? 'border-emerald-500/40 bg-emerald-950/10' : 'border-red-500/40 bg-red-950/10'}`}>
              <div className={`text-2xl font-black ${plan.trade.side === 'CE' ? 'text-emerald-400' : 'text-red-400'}`}>
                {index} {plan.trade.strike} {plan.trade.side}
              </div>
              <div className="text-xs text-slate-500 mt-0.5">
                Expiry {plan.expiry} · {plan.dte}d DTE · 1 lot = {plan.trade.lot} qty
              </div>
              <div className="grid grid-cols-3 md:grid-cols-6 gap-2 mt-3 max-w-lg mx-auto">
                {[
                  { label: 'Entry Zone', val: `₹${plan.trade.entry_lo}–${plan.trade.entry_hi}`, cls: 'text-cyan-400' },
                  { label: 'Stop Loss', val: `₹${plan.trade.sl}`, cls: 'text-red-400' },
                  { label: 'Target 1', val: `₹${plan.trade.t1}`, cls: 'text-emerald-400' },
                  { label: 'Target 2', val: `₹${plan.trade.t2}`, cls: 'text-emerald-400' },
                  { label: 'Breakeven', val: `₹${plan.trade.breakeven}`, cls: 'text-white' },
                  { label: 'Capital', val: `₹${plan.trade.capital?.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`, cls: 'text-white' },
                ].map(({ label, val, cls }) => (
                  <div key={label} className="bg-black/30 rounded-lg p-2">
                    <div className="text-[9px] uppercase tracking-widest text-slate-500">{label}</div>
                    <div className={`text-xs font-bold mt-0.5 ${cls}`}>{val}</div>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div className="card border border-amber-900/40 bg-amber-950/10 p-4">
              <div className="flex items-center gap-2 text-amber-400 font-bold">
                <AlertTriangle className="h-4 w-4" /> No overnight trade recommended
              </div>
              <div className="text-xs text-slate-500 mt-1">
                {plan.trade_permission} — {plan.wait_reason?.replace(/_/g, ' ') || 'Monitor 9:15 AM for fresh signals.'}
              </div>
            </div>
          )}

          {/* Market data + Key levels */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3">Market Data</div>
              <Row label="Spot" value={`₹${plan.spot?.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`} />
              <Row label="ATM Strike" value={plan.atm} />
              <Row label="VIX" value={plan.vix} />
              <Row label="PCR" value={plan.pcr} />
              <Row label="Max Pain" value={plan.max_pain} />
              <Row label="ATM CE" value={`₹${plan.atm_ce}`} />
              <Row label="ATM PE" value={`₹${plan.atm_pe}`} />
              <Row label="DTE" value={`${plan.dte}d`} />
            </div>

            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3">Key Levels (Tomorrow)</div>
              <div className="grid grid-cols-2 gap-1.5">
                {[
                  { label: 'R2', val: plan.key_levels.resistance_strong, cls: 'text-red-400' },
                  { label: 'R1', val: plan.key_levels.resistance, cls: 'text-red-400' },
                  { label: 'Pivot', val: plan.key_levels.pivot, cls: 'text-amber-400' },
                  { label: 'S1', val: plan.key_levels.support, cls: 'text-emerald-400' },
                  { label: 'S2', val: plan.key_levels.support_strong, cls: 'text-emerald-400' },
                  { label: 'CE Wall', val: plan.key_levels.ce_wall, cls: 'text-red-400' },
                  { label: 'PE Wall', val: plan.key_levels.pe_wall, cls: 'text-emerald-400' },
                  { label: 'Max Pain', val: plan.key_levels.max_pain, cls: 'text-amber-400' },
                ].map(({ label, val, cls }) => (
                  <div key={label} className="bg-black/20 rounded p-2 flex justify-between items-center">
                    <span className="text-[9px] uppercase tracking-widest text-slate-500">{label}</span>
                    <span className={`text-xs font-bold font-mono ${cls}`}>{val}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Risk rules + Global cues */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="card p-4">
              <div className="text-label text-slate-500 mb-3 flex items-center gap-1.5">
                <AlertTriangle className="h-3 w-3 text-amber-500" /> Risk Rules
              </div>
              <ol className="space-y-1.5">
                {plan.risk_rules.map((rule, i) => (
                  <li key={i} className="flex gap-2 text-xs text-slate-300">
                    <span className="text-emerald-400 font-bold shrink-0">{i + 1}.</span>
                    <span>{rule}</span>
                  </li>
                ))}
              </ol>
            </div>

            {plan.global_cues.length > 0 && (
              <div className="card p-4">
                <div className="text-label text-slate-500 mb-3 flex items-center gap-1.5">
                  <Globe className="h-3 w-3 text-blue-400" /> Global Cues (Check 8:45 AM)
                </div>
                <div className="space-y-1.5">
                  {plan.global_cues.map((cue, i) => (
                    <div key={i} className="flex items-center justify-between text-xs">
                      <span className="text-slate-400">{cue.name}</span>
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-white">{cue.price}</span>
                        <span className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${cue.chg_pct > 0.1 ? 'bg-emerald-950/50 text-emerald-400' : cue.chg_pct < -0.1 ? 'bg-red-950/50 text-red-400' : 'bg-slate-800 text-slate-400'}`}>
                          {cue.chg_pct > 0 ? '+' : ''}{cue.chg_pct}%
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  )
}
