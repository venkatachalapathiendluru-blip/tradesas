import { AlertTriangle, Ban, Brain, CheckCircle2 } from 'lucide-react'
import type { ReactNode } from 'react'
import type { Signal } from '../../api/types'
import {
  actionText,
  decisionTone,
  marketPersonality,
  pct,
  professionalLabel,
  psychologyGuidance,
  toneClasses,
  tradeQuality,
  whyBullets,
} from './decisionUx'

interface Props {
  index: string
  spot: number
  atm: number
  signal: Signal
}

const num = (value: unknown, fallback = 0) => {
  const n = Number(value)
  return Number.isFinite(n) ? n : fallback
}

export function SignalCard({ spot, atm, signal }: Props) {
  const tone = decisionTone(signal)
  const isTrade = signal.direction === 'CE' || signal.direction === 'PE'
  const isBlocked = signal.trade_permission === 'AVOID' || signal.action_code === 'NO_TRADE_EXPIRY_RISK'
  const trigger = signal.entry_trigger || {}
  const smartMoney = signal.smart_money || {}
  const newsImpact = signal.news_impact || {}
  const mtf = signal.multi_timeframe || {}
  const decomposition = (signal.confidence_decomposed || {}) as Record<string, unknown>
  const scenario = signal.scenario || {}
  const quality = tradeQuality(signal)
  const ActionIcon = isTrade ? CheckCircle2 : isBlocked ? Ban : AlertTriangle

  return (
    <section className={`rounded-[10px] border ${toneClasses(tone)} ${newsImpact.is_news_driven ? 'news-priority-glow' : ''}`}>
      <div className="grid gap-0 lg:grid-cols-[1.1fr_.9fr]">
        <div className="p-4 md:p-5">
          <div className="mb-3 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-[10px] font-black uppercase tracking-widest opacity-70">
              <ActionIcon className="h-4 w-4" />
              Market Action
            </div>
            <span className="rounded-md border border-white/10 bg-black/20 px-2 py-1 text-[10px] font-black text-white">
              Quality {quality}
            </span>
          </div>

          <div className="flex flex-wrap items-end gap-3">
            <h2 className="text-4xl font-black leading-none text-white md:text-5xl">{actionText(signal)}</h2>
            <div className="pb-1 text-sm font-bold text-slate-300">
              {marketPersonality(signal)} · {professionalLabel(signal.entry_state)}
            </div>
          </div>

          <div className="mt-4 grid grid-cols-3 gap-2">
            <HeroMetric label="Risk" value={professionalLabel(signal.risk_level)} />
            <HeroMetric label="Confidence" value={pct(signal.confidence)} />
            <HeroMetric label="Regime" value={signal.regime_label || professionalLabel(signal.market_regime)} />
          </div>

          <Section title="Why" level={1}>
            <ul className="space-y-2">
              {whyBullets(signal).map((item) => (
                <li key={item} className="flex gap-2 text-sm leading-5 text-slate-200">
                  <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-current opacity-70" />
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          </Section>

          <Section title="Entry" level={1}>
            <div className="grid gap-2 md:grid-cols-[1.4fr_.8fr]">
              <div className="rounded-lg border border-white/10 bg-black/20 p-3 text-sm leading-6 text-slate-200">
                {trigger.trigger_rule ? String(trigger.trigger_rule) : 'Waiting for structural confirmation before execution.'}
              </div>
              <div className="grid grid-cols-2 gap-2">
                <MiniMetric label="Strike" value={isTrade ? `${trigger.strike || atm} ${signal.direction}` : 'Not armed'} />
                <MiniMetric label="Entry" value={trigger.entry_lo ? `Rs ${num(trigger.entry_lo).toFixed(0)}-${num(trigger.entry_hi).toFixed(0)}` : 'Pending'} />
                <MiniMetric label="Target" value={trigger.t1 ? `Rs ${num(trigger.t1).toFixed(0)} / ${num(trigger.t2).toFixed(0)}` : 'Pending'} />
                <MiniMetric label="Stop" value={trigger.sl ? `Rs ${num(trigger.sl).toFixed(0)}` : 'Pending'} tone="bad" />
              </div>
            </div>
          </Section>
        </div>

        <div className="border-t border-white/10 p-4 md:p-5 lg:border-l lg:border-t-0">
          <CoachPanel signal={signal} />
          <SafetyCenter signal={signal} />
          <ConfidenceBars decomposition={decomposition} />
          <MarketContext signal={signal} spot={spot} smartMoney={smartMoney} mtf={mtf} />
        </div>
      </div>

      <div className="border-t border-white/10 p-4">
        <LifecycleTimeline current={signal.entry_state} />
      </div>

      <details className="border-t border-white/10 p-4">
        <summary className="cursor-pointer text-[10px] font-black uppercase tracking-widest text-slate-400">Deep Analytics</summary>
        <div className="mt-3 grid gap-3 md:grid-cols-3">
          <Panel title="Tomorrow Expectation">
            <Bar label="Sideways Probability" value={scenario.sideways_prob} />
            <Bar label="Bearish Continuation Probability" value={scenario.bearish_prob} />
            <Bar label="Bullish Continuation Probability" value={scenario.bullish_prob} />
          </Panel>
          <Panel title="Historical Similarity">
            <MiniMetric label="Similar Setups" value={`${num(signal.historical_analog?.similar_setups).toFixed(0)} / ${num(signal.historical_analog?.lookback_sessions, 180).toFixed(0)}`} />
            <Bar label="Sideways Next Day" value={signal.historical_analog?.sideways_next_day} />
            <Bar label="Bearish Continuation" value={signal.historical_analog?.bearish_continuation} />
          </Panel>
          <Panel title="Desk Notes">
            <div className="space-y-2 text-xs leading-5 text-slate-300">
              <div>Spot: Rs {spot.toLocaleString('en-IN')}</div>
              <div>ATM: {atm.toLocaleString('en-IN')}</div>
              <div>News: {newsImpact.action ? String(newsImpact.action) : 'No news override'}</div>
            </div>
          </Panel>
        </div>
      </details>
    </section>
  )
}

function CoachPanel({ signal }: { signal: Signal }) {
  return (
    <div className="mb-3 rounded-lg border border-blue-300/15 bg-blue-950/20 p-3">
      <div className="mb-2 flex items-center gap-2 text-[10px] font-black uppercase tracking-widest text-blue-200">
        <Brain className="h-4 w-4" />
        AI Trade Coach
      </div>
      <div className="text-sm leading-5 text-slate-200">{psychologyGuidance(signal)}</div>
    </div>
  )
}

function SafetyCenter({ signal }: { signal: Signal }) {
  const blockers = signal.safety_blockers || []
  const items = [
    { label: 'Fake Breakout Risk', active: blockers.some((b) => b.includes('fake')) },
    { label: 'Expiry Risk', active: signal.market_regime === 'EXPIRY_TRAP' },
    { label: 'News Risk', active: Boolean(signal.news_impact?.is_news_driven) },
    { label: 'Chop Risk', active: signal.market_regime === 'SIDEWAYS' || blockers.some((b) => b.includes('chop')) },
    { label: 'Smart Money Conflict', active: blockers.some((b) => b.includes('smart money')) },
  ]
  return (
    <Section title="Safety" level={1}>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-1">
        {items.map((item) => (
          <div key={item.label} className={`flex items-center justify-between rounded-md border px-2.5 py-2 text-xs ${item.active ? 'border-red-400/20 bg-red-950/25 text-red-200' : 'border-white/10 bg-black/20 text-slate-300'}`}>
            <span>{item.label}</span>
            <span className="font-black">{item.active ? 'ACTIVE' : 'Clear'}</span>
          </div>
        ))}
      </div>
    </Section>
  )
}

function ConfidenceBars({ decomposition }: { decomposition: Record<string, unknown> }) {
  return (
    <Section title="Confidence" level={2}>
      <Bar label="Direction Confidence" value={decomposition.direction_confidence} />
      <Bar label="Execution Confidence" value={decomposition.execution_confidence} />
      <Bar label="Continuation Confidence" value={decomposition.continuation_confidence} />
      <Bar label="Volatility Confidence" value={decomposition.volatility_confidence ?? decomposition.execution_confidence} />
      <Bar label="Historical Confidence" value={decomposition.historical_confidence ?? decomposition.continuation_confidence} />
    </Section>
  )
}

function MarketContext({ signal, spot, smartMoney, mtf }: { signal: Signal; spot: number; smartMoney: Record<string, unknown>; mtf: Record<string, unknown> }) {
  return (
    <Section title="Market Context" level={2}>
      <div className="grid grid-cols-2 gap-2">
        <MiniMetric label="Spot" value={`Rs ${spot.toLocaleString('en-IN')}`} />
        <MiniMetric label="Smart Money" value={professionalLabel(String(smartMoney.direction || 'Neutral'))} />
        <MiniMetric label="MTF Score" value={pct(mtf.score)} />
        <MiniMetric label="Personality" value={marketPersonality(signal)} />
      </div>
    </Section>
  )
}

function LifecycleTimeline({ current }: { current?: string }) {
  const states = ['WATCHING', 'READY', 'TRIGGERED', 'ACTIVE', 'T1', 'T2', 'EXIT']
  const normalized = current === 'FORMING' ? 'WATCHING' : current === 'TARGET_HIT' ? 'T1' : current || 'WATCHING'
  const activeIndex = Math.max(0, states.indexOf(normalized))
  return (
    <div>
      <div className="mb-3 text-[10px] font-black uppercase tracking-widest text-slate-400">Trade Lifecycle</div>
      <div className="grid grid-cols-7 gap-1">
        {states.map((state, i) => (
          <div key={state} className={`rounded-md border px-1.5 py-2 text-center text-[10px] font-black ${i <= activeIndex ? 'border-blue-300/30 bg-blue-950/30 text-blue-100 signal-glow' : 'border-white/10 bg-black/20 text-slate-500'}`}>
            {state}
          </div>
        ))}
      </div>
    </div>
  )
}

function Section({ title, level, children }: { title: string; level: 1 | 2 | 3; children: ReactNode }) {
  const mt = level === 1 ? 'mt-4' : 'mt-3'
  return (
    <div className={mt}>
      <div className="mb-2 text-[10px] font-black uppercase tracking-widest text-slate-400">{title}</div>
      {children}
    </div>
  )
}

function HeroMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-white/10 bg-black/20 p-3">
      <div className="mb-1 text-[9px] font-black uppercase tracking-widest text-slate-500">{label}</div>
      <div className="truncate text-sm font-black text-white">{value}</div>
    </div>
  )
}

function MiniMetric({ label, value, tone }: { label: string; value: string; tone?: 'good' | 'bad' }) {
  const color = tone === 'good' ? 'text-green-300' : tone === 'bad' ? 'text-red-300' : 'text-white'
  return (
    <div className="rounded-md border border-white/10 bg-black/20 p-2">
      <div className="mb-1 text-[8px] font-black uppercase tracking-widest text-slate-500">{label}</div>
      <div className={`truncate text-xs font-black ${color}`}>{value}</div>
    </div>
  )
}

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded-lg border border-white/10 bg-black/20 p-3">
      <div className="mb-3 text-[10px] font-black uppercase tracking-widest text-slate-400">{title}</div>
      <div className="space-y-2">{children}</div>
    </div>
  )
}

function Bar({ label, value }: { label: string; value: unknown }) {
  const width = Math.max(0, Math.min(100, num(value)))
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-xs">
        <span className="text-slate-400">{label}</span>
        <span className="font-mono font-black text-slate-200">{pct(width)}</span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-white/10">
        <div className="confidence-fill h-full rounded-full bg-blue-300" style={{ width: `${width}%` }} />
      </div>
    </div>
  )
}
