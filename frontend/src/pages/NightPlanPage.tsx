import { useQuery } from '@tanstack/react-query'
import { useMemo, useEffect, useState } from 'react'
import { motion } from 'framer-motion'
import { RefreshCw } from 'lucide-react'
import { isVixReading } from '../lib/vix'

/* ─── Helpers ─── */

function getGrade(c: number): string {
  if (c <= 50) return 'C'
  if (c <= 65) return 'B'
  if (c <= 80) return 'A'
  return 'A+'
}

function getAccent(c: number): string {
  if (c <= 50) return '#FF5252'
  if (c <= 65) return '#FFB300'
  if (c <= 80) return '#00E676'
  return '#00FF9D'
}

function toINR(n: number): string {
  return Math.round(n).toLocaleString()
}

function useCountUp(target: number, duration = 600): number {
  const [v, setV] = useState(0)
  useEffect(() => {
    if (target <= 0) { setV(0); return }
    const t0 = performance.now()
    let raf: number
    const tick = () => {
      const p = Math.min((performance.now() - t0) / duration, 1)
      setV(Math.round(target * p))
      if (p < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [target, duration])
  return v
}

/* ─── Types ─── */

interface Trade {
  side: string; strike: number; entry_lo: number; entry_hi: number
  sl: number; t1: number; t2: number; breakeven: number
  capital: number; lot: number; rr: number
}
interface Eod {
  intraday_trend?: string; closing_strength?: string
  last_60m_momentum?: string; smart_money_direction?: string
  continuation_probability?: number
}
interface Scenario {
  bullish_prob: number; bearish_prob: number; sideways_prob: number
}
interface Plan {
  index: string; direction_bias: string; trade_permission: string
  confidence: number; expiry: string; vix: number; pcr: number
  spot: number; atm: number; max_pain: number; dte: number
  bull_score?: number; bear_score?: number
  market_regime?: string; risk_level?: string
  error?: string
  eod?: Eod; scenario?: Scenario
  trade: Trade | null
}

/* ─── Loading ─── */

function LoadingSkeleton() {
  return (
    <div className="flex-1 flex p-4 gap-4 overflow-hidden">
      <div className="w-[65%] bg-[#0F172A] border border-[#1E293B] rounded-2xl p-5 space-y-4">
        {[65, 45, 80, 55, 70, 40].map((w, i) => (
          <div key={i} className="h-3 bg-slate-800/60 rounded animate-pulse" style={{ width: `${w}%` }} />
        ))}
      </div>
      <div className="w-[35%] flex flex-col gap-3">
        {[80, 90].map((_, i) => (
          <div key={i} className="bg-[#0F172A] border border-[#1E293B] rounded-2xl p-4 space-y-3">
            {[50, 65, 55, 70, 60].map((w, j) => (
              <div key={j} className="h-2.5 bg-slate-800/60 rounded animate-pulse" style={{ width: `${w}%` }} />
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}

/* ─── Wait / Error ─── */

function WaitState({ plan, index: idx }: { plan?: Plan; index: string }) {
  return (
    <div className="flex-1 flex items-center justify-center p-4">
      <div className="bg-[#0F172A] border border-[#1E293B] rounded-2xl p-8 text-center max-w-[380px]">
        <div className="w-10 h-10 mx-auto mb-3 rounded-full bg-slate-800 flex items-center justify-center">
          <svg className="w-4 h-4 text-slate-500" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/>
          </svg>
        </div>
        <h2 className="text-sm font-semibold text-slate-200 mb-1">No Active Signal</h2>
        <p className="text-xs text-slate-500">{plan?.error || 'Market is closed or no setup available.'}</p>
        <div className="mt-4 text-[9px] text-slate-600 uppercase tracking-widest font-semibold">{idx} · NIGHT PLAN</div>
      </div>
    </div>
  )
}

/* ─── Market Snapshot ─── */

function MarketSnapshot({ plan }: { plan: Plan }) {
  const items = [
    { label: 'VIX', value: isVixReading(plan.vix) ? plan.vix : 'N/A', accent: isVixReading(plan.vix) ? (plan.vix > 22 ? '#EF4444' : plan.vix < 14 ? '#FFB300' : '#22C55E') : undefined },
    { label: 'PCR', value: plan.pcr ?? '—' },
    { label: 'Spot', value: plan.spot ?? '—' },
    { label: 'ATM', value: plan.atm ?? '—' },
    { label: 'Max Pain', value: plan.max_pain ?? '—' },
    { label: 'DTE', value: plan.dte != null ? `${plan.dte}d` : '—' },
  ]

  return (
    <div className="bg-[#0F172A] border border-[#1E293B] rounded-2xl p-4">
      <div className="text-[9px] font-bold tracking-[0.15em] text-slate-500 mb-3 uppercase">Market</div>
      <div className="space-y-2">
        {items.map(item => (
          <div key={item.label} className="flex items-center justify-between py-0.5">
            <span className="text-[10px] text-slate-500 font-medium uppercase tracking-wider">{item.label}</span>
            <span className="text-xs font-bold tabular-nums" style={{ color: (item as any).accent || '#F8FAFC' }}>
              {item.value}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

/* ─── Signal Quality ─── */

function SignalQuality({ plan, isBull }: { plan: Plan; isBull: boolean }) {
  const gates = [
    {
      label: 'Trend',
      value: plan.direction_bias?.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase()) || '—',
      pass: isBull ? !!plan.direction_bias?.includes('BULL') : !!plan.direction_bias?.includes('BEAR'),
    },
    {
      label: 'VIX',
      value: isVixReading(plan.vix) ? plan.vix : 'N/A',
      pass: isVixReading(plan.vix) && plan.vix < 18,     // a missing VIX never "passes"
    },
    {
      label: 'PCR',
      value: plan.pcr ?? '—',
      pass: isBull ? (plan.pcr != null && plan.pcr < 1.2) : (plan.pcr != null && plan.pcr > 0.8),
    },
    {
      label: 'Flow',
      value: plan.eod?.smart_money_direction?.replace(/_/g, ' ') || '—',
      pass: !!(plan.eod?.smart_money_direction?.includes(isBull ? 'BULL' : 'BEAR')),
    },
    {
      label: 'Structure',
      value: plan.market_regime?.replace(/_/g, ' ') || plan.eod?.closing_strength?.replace(/_/g, ' ') || '—',
      pass: plan.market_regime
        ? (isBull ? plan.market_regime.includes('BULL') : plan.market_regime.includes('BEAR'))
        : !!plan.eod?.closing_strength?.includes('REVERSAL'),
    },
  ]

  const passed = gates.filter(g => g.pass).length

  return (
    <div className="bg-[#0F172A] border border-[#1E293B] rounded-2xl p-4">
      <div className="text-[9px] font-bold tracking-[0.15em] text-slate-500 mb-3 uppercase">Quality</div>
      <div className="space-y-1">
        {gates.map(gate => (
          <div key={gate.label} className="flex items-center justify-between py-1">
            <div className="flex items-center gap-2 min-w-0">
              <span className="text-[10px] text-slate-500 font-medium uppercase tracking-wider shrink-0">{gate.label}</span>
              <span className="text-[9px] text-slate-600 font-mono truncate">{gate.value}</span>
            </div>
            <span className={`text-[11px] font-bold shrink-0 ml-2 ${gate.pass ? 'text-[#22C55E]' : 'text-[#EF4444]'}`}>
              {gate.pass ? '✓' : '✗'}
            </span>
          </div>
        ))}
      </div>
      {plan.scenario && (
        <div className="mt-3 pt-3 border-t border-[#1E293B]">
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-[9px] text-slate-500 uppercase tracking-wider font-medium">Scenario</span>
          </div>
          <div className="flex h-1.5 rounded-full overflow-hidden gap-px">
            <div className="bg-[#22C55E]" style={{ flex: plan.scenario.bullish_prob }} />
            <div className="bg-[#FFB300]" style={{ flex: plan.scenario.sideways_prob }} />
            <div className="bg-[#EF4444]" style={{ flex: plan.scenario.bearish_prob }} />
          </div>
          <div className="flex justify-between mt-0.5 text-[8px] font-mono text-slate-500">
            <span>{Math.round(plan.scenario.bullish_prob)}%</span>
            <span>{Math.round(plan.scenario.sideways_prob)}%</span>
            <span>{Math.round(plan.scenario.bearish_prob)}%</span>
          </div>
        </div>
      )}
      <div className="mt-3 pt-3 border-t border-[#1E293B] flex items-center justify-between">
        <span className="text-[10px] text-slate-500 uppercase tracking-wider font-medium">Conditions</span>
        <span className="text-xs font-bold" style={{ color: passed >= 3 ? '#22C55E' : '#FFB300' }}>
          {passed}/5
        </span>
      </div>
    </div>
  )
}

/* ─── Signal Card ─── */

function SignalCard({ plan }: { plan: Plan }) {
  const trade = plan.trade!
  const confidence = typeof plan.confidence === 'number' ? plan.confidence : 0
  const accent = getAccent(confidence)
  const grade = getGrade(confidence)
  const count = useCountUp(confidence)
  const isBull = plan.trade_permission === 'BUY_CE' || trade.side === 'CE'
  const directionLabel = isBull ? 'BUY CALL' : 'BUY PUT'

  const risk = useMemo(() => {
    const avg = (trade.entry_lo + trade.entry_hi) / 2
    return isBull ? (avg - trade.sl) * trade.lot : (trade.sl - avg) * trade.lot
  }, [trade, isBull])

  const potential = useMemo(() => {
    return isBull ? (trade.t2 - trade.entry_hi) * trade.lot : (trade.entry_lo - trade.t2) * trade.lot
  }, [trade, isBull])

  const expiryLabel = plan.expiry ? plan.expiry.split('-').slice(0, 2).join(' ') : ''

  const levels = [
    { label: 'Entry', value: `₹${trade.entry_lo} – ${trade.entry_hi}`, color: '#F8FAFC' },
    { label: 'SL', value: `₹${trade.sl}`, color: '#EF4444' },
    { label: 'T1', value: `₹${trade.t1}`, color: '#22C55E' },
    { label: 'T2', value: `₹${trade.t2}`, color: '#22C55E' },
  ]

  return (
    <motion.div
      className="bg-[#0F172A] border border-[#1E293B] rounded-2xl overflow-hidden h-full flex flex-col"
      whileHover={{ y: -1 }}
      transition={{ type: 'spring', stiffness: 300, damping: 20 }}
    >
      {/* ── Header ── */}
      <div className="px-5 pt-4 pb-2">
        <div className="flex items-center justify-between mb-0.5">
          <span
            className="inline-flex items-center px-2.5 py-1 rounded-md text-[10px] font-bold tracking-[0.12em] uppercase"
            style={{ backgroundColor: `${accent}18`, color: accent, border: `1px solid ${accent}30` }}
          >
            {directionLabel}
          </span>
          <span className="text-sm font-bold tabular-nums" style={{ color: accent }}>1:{trade.rr}</span>
        </div>
        <h2 className="text-base font-bold text-white tracking-tight">{plan.index} {trade.strike} {trade.side}</h2>
        <div className="text-[11px] text-slate-500 mt-0.5">
          {expiryLabel && <span>Exp {expiryLabel}</span>} · Lot {trade.lot}
        </div>
      </div>

      <div className="h-px bg-[#1E293B]" />

      {/* ── Confidence ── */}
      <div className="px-5 py-3">
        <div className="flex items-center gap-3">
          <span className="text-xl font-bold tabular-nums leading-none" style={{ color: accent }}>{count}%</span>
          <div className="flex-1">
            <div className="relative h-1.5 rounded-full bg-slate-800 overflow-hidden">
              <motion.div
                initial={{ width: 0 }}
                animate={{ width: `${confidence}%` }}
                transition={{ duration: 0.8, delay: 0.2, ease: 'easeOut' }}
                className="absolute inset-y-0 left-0 rounded-full"
                style={{ backgroundColor: accent, boxShadow: `0 0 6px ${accent}40` }}
              />
            </div>
            <div className="flex justify-between mt-0.5">
              {['Low', 'Med', 'High'].map((lbl, i) => (
                <span key={lbl} className="text-[9px] font-medium" style={{ color: confidence <= (i + 1) * 33.33 ? accent : '#475569' }}>
                  {lbl}
                </span>
              ))}
            </div>
          </div>
        </div>
      </div>

      <div className="h-px bg-[#1E293B]" />

      {/* ── Levels ── */}
      <div className="px-5 py-3">
        <div className="grid grid-cols-2 gap-px bg-[#1E293B] rounded-lg overflow-hidden">
          {levels.map(lvl => (
            <div key={lvl.label} className="bg-[#0F172A] p-2.5">
              <div className="text-[9px] font-semibold text-slate-500 uppercase tracking-wider mb-0.5">{lvl.label}</div>
              <div className="text-xs font-bold tabular-nums" style={{ color: lvl.color }}>{lvl.value}</div>
            </div>
          ))}
        </div>
        <div className="flex items-center justify-between mt-2 px-2.5 py-1.5 rounded-lg" style={{ background: 'rgba(0,0,0,.15)' }}>
          <span className="text-[9px] text-slate-500 uppercase tracking-wider font-medium">Breakeven</span>
          <span className="text-xs font-bold tabular-nums text-slate-300">₹{toINR(trade.breakeven)}</span>
        </div>
      </div>

      <div className="h-px bg-[#1E293B]" />

      {/* ── P&L ── */}
      <div className="flex items-center justify-between px-5 py-2.5 text-[11px]" style={{ background: 'rgba(0,0,0,.12)' }}>
        <span>Capital <strong style={{ color: '#F8FAFC' }}>₹{toINR(trade.capital)}</strong></span>
        <span className="text-slate-700">|</span>
        <span>Risk <strong style={{ color: '#EF4444' }}>₹{toINR(risk)}</strong></span>
        <span className="text-slate-700">|</span>
        <span>Potential <strong style={{ color: '#22C55E' }}>₹{toINR(Math.max(potential, 0))}</strong></span>
      </div>

      {/* ── Footer ── */}
      <div className="flex items-center justify-between px-5 py-2.5 mt-auto" style={{ background: '#0A0F1E', borderTop: '1px solid #1E293B' }}>
        <span className="text-xs font-bold tracking-wider uppercase" style={{ color: accent }}>Grade {grade}</span>
        <span className="text-[9px] tracking-[0.2em] text-slate-600 font-semibold uppercase">[ PAPER TRADE ]</span>
      </div>
    </motion.div>
  )
}

/* ─── Top Bar ─── */

type NightIndex = 'NIFTY' | 'SENSEX' | 'BANKNIFTY'
const NIGHT_INDICES: NightIndex[] = ['NIFTY', 'SENSEX', 'BANKNIFTY']

function TopBar({ index, isFetching, refetch, onSelect }: {
  index: NightIndex; isFetching: boolean; refetch: () => void; onSelect: (i: NightIndex) => void
}) {
  return (
    <div className="relative shrink-0 flex items-center justify-between px-4 py-2" style={{ borderBottom: '1px solid rgba(255,255,255,0.04)' }}>
      <div className="flex items-center gap-2">
        <span className="text-xs font-bold text-white/40 tracking-widest">NIGHT PLAN</span>
        {NIGHT_INDICES.map(idx => (
          <button
            key={idx}
            onClick={() => onSelect(idx)}
            className={`px-2 py-0.5 rounded text-[10px] font-bold transition-all ${index === idx ? 'text-white bg-white/10' : 'text-white/30 hover:text-white/50'}`}
          >{idx}</button>
        ))}
      </div>
      <button onClick={() => refetch()} className="p-1 rounded text-white/30 hover:text-white/50 transition-colors">
        <RefreshCw className={`h-3 w-3 ${isFetching ? 'animate-spin' : ''}`} />
      </button>
    </div>
  )
}

/* ─── Main ─── */

export function NightPlanPage() {
  const [index, setIndex] = useState<NightIndex>('NIFTY')
  const { data, isLoading, error, refetch, isFetching } = useQuery<{ status: string; plan: Plan }>({
    queryKey: ['night-plan', index],
    queryFn: async () => {
      const r = await fetch(`/marketdata/api/night-plan/?index=${index}`)
      if (!r.ok) throw new Error(`night-plan failed: HTTP ${r.status}`)
      return r.json()
    },
    refetchInterval: 90000,
    staleTime: 60000,
  })

  const plan = data?.plan

  if (isLoading) {
    return (
      <div className="fixed inset-0 flex flex-col" style={{ background: '#050816' }}>
        <TopBar index={index} isFetching={isFetching} refetch={refetch} onSelect={setIndex} />
        <LoadingSkeleton />
      </div>
    )
  }

  if (error || !plan || plan.error || plan.trade_permission === 'WAIT' || !plan.trade) {
    return (
      <div className="fixed inset-0 flex flex-col" style={{ background: '#050816' }}>
        <TopBar index={index} isFetching={isFetching} refetch={refetch} onSelect={setIndex} />
        <WaitState plan={plan} index={index} />
      </div>
    )
  }

  const isBull = plan.trade_permission === 'BUY_CE' || plan.trade.side === 'CE'

  return (
    <div className="fixed inset-0 flex flex-col" style={{ background: '#050816' }}>
      <TopBar index={index} isFetching={isFetching} refetch={refetch} onSelect={setIndex} />
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ duration: 0.3 }}
        className="flex-1 flex p-4 gap-4 overflow-hidden"
      >
        {/* Left: Signal Card */}
        <div className="w-[65%]">
          <SignalCard plan={plan} />
        </div>

        {/* Right: Market + Quality */}
        <div className="w-[35%] flex flex-col gap-3">
          <MarketSnapshot plan={plan} />
          <SignalQuality plan={plan} isBull={isBull} />
        </div>
      </motion.div>
    </div>
  )
}

export default NightPlanPage
