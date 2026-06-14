import { useRealtime } from '../../api/realtime'
import { Brain, AlertTriangle } from 'lucide-react'

interface PsychProfile {
  discipline: number
  emotionalRisk: number
  patience: number
  fomoRisk: number
  revengeRisk: number
  overtradeRisk: number
  guidance: string
  flags: string[]
}

function analyzePsychology(sig: any): PsychProfile {
  if (!sig) {
    return {
      discipline: 75, emotionalRisk: 30, patience: 70,
      fomoRisk: 25, revengeRisk: 15, overtradeRisk: 20,
      guidance: 'No signal data — maintain discipline and wait for clear setup.',
      flags: [],
    }
  }

  const hasBlockers = (sig.safety_blockers?.length ?? 0) > 0
  const sideways = sig.market_regime === 'range_bound' || sig.market_regime === 'neutral'
  const highVol = (sig.iv ?? 20) > 25
  const lowConfidence = (sig.confidence ?? 50) < 40
  const trapActive = String((sig.smart_money as any)?.direction ?? '') === 'TRAP'
  const newsDriven = Boolean((sig.news_impact as any)?.is_news_driven)
  const qualityLow = (sig.quality_grade || 'B').startsWith('C') || (sig.quality_grade || 'B').startsWith('D')

  const flags: string[] = []
  if (hasBlockers && lowConfidence) flags.push('Overtrading risk — safety blockers active, confidence low')
  if (sideways) flags.push('Choppy market — patience required, avoid forcing entries')
  if (trapActive) flags.push('Trap environment detected — smart money fading retail direction')
  if (newsDriven) flags.push('News-driven moves — FOMO risk elevated')
  if (highVol && qualityLow) flags.push('Low quality setup in high volatility — revenge trading risk')

  const fomoRisk = newsDriven ? 65 : trapActive ? 55 : lowConfidence ? 40 : 20
  const revengeRisk = hasBlockers && lowConfidence ? 60 : qualityLow ? 45 : 15
  const overtradeRisk = sideways ? 55 : hasBlockers ? 45 : lowConfidence ? 35 : 15
  const patience = sideways ? 35 : trapActive ? 45 : hasBlockers ? 85 : 70
  const emotionalRisk = Math.round((fomoRisk + revengeRisk + overtradeRisk) / 3)
  const discipline = Math.max(0, 100 - emotionalRisk - (hasBlockers ? 10 : 0) + (patience > 60 ? 5 : 0))

  let guidance: string
  if (flags.length > 1) {
    guidance = 'Multiple psychological risks detected. Step back and wait for a cleaner setup.'
  } else if (hasBlockers) {
    guidance = 'Safety blockers protect you from yourself. Capital preservation is the winning move.'
  } else if (sideways) {
    guidance = 'Sideways markets punish the impatient. Overtrading risk is your biggest enemy.'
  } else if (fomoRisk > 50) {
    guidance = 'FOMO is detectable. If the setup is gone, let it go. Another will come.'
  } else {
    guidance = 'Psychological profile clean. Execute the plan, not the emotion.'
  }

  return {
    discipline: Math.min(100, Math.max(0, Math.round(discipline))),
    emotionalRisk: Math.min(100, Math.max(0, emotionalRisk)),
    patience: Math.min(100, Math.max(0, Math.round(patience))),
    fomoRisk: Math.min(100, Math.max(0, fomoRisk)),
    revengeRisk: Math.min(100, Math.max(0, revengeRisk)),
    overtradeRisk: Math.min(100, Math.max(0, overtradeRisk)),
    guidance,
    flags,
  }
}

function PsychGauge({ label, value, color }: { label: string; value: number; color: string }) {
  const barColor = value >= 70 ? 'bg-green-500' : value >= 45 ? 'bg-yellow-500' : 'bg-red-500'
  return (
    <div className="flex items-center gap-2 text-[10px]">
      <span className="w-20 shrink-0 text-slate-500">{label}</span>
      <div className="flex-1 h-2 rounded-full bg-white/5 overflow-hidden">
        <div className={`h-full rounded-full transition-all ${barColor}`} style={{ width: `${value}%` }} />
      </div>
      <span className="w-8 text-right font-mono font-bold" style={{ color }}>{value}</span>
    </div>
  )
}

export function PsychAIWidget() {
  const { data } = useRealtime()
  const sig = data?.signal
  const psych = analyzePsychology(sig)

  return (
    <div className="h-full flex flex-col gap-3">
      {/* Discipline score */}
      <div className={`rounded-lg border-2 p-3 text-center ${
        psych.discipline >= 75 ? 'border-green-500/20 bg-green-950/10' :
        psych.discipline >= 50 ? 'border-yellow-500/20 bg-yellow-950/10' :
        'border-red-500/20 bg-red-950/10'
      }`}>
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Discipline Score</div>
        <div className={`text-2xl font-black font-mono ${
          psych.discipline >= 75 ? 'text-green-400' : psych.discipline >= 50 ? 'text-yellow-400' : 'text-red-400'
        }`}>{psych.discipline}</div>
        <div className="text-[10px] text-slate-500 mt-0.5">/100</div>
      </div>

      {/* Risk bars */}
      <div className="space-y-1.5">
        <PsychGauge label="FOMO Risk" value={psych.fomoRisk} color={psych.fomoRisk > 50 ? '#f43f5e' : psych.fomoRisk > 30 ? '#f59e0b' : '#22c55e'} />
        <PsychGauge label="Revenge Risk" value={psych.revengeRisk} color={psych.revengeRisk > 50 ? '#f43f5e' : psych.revengeRisk > 30 ? '#f59e0b' : '#22c55e'} />
        <PsychGauge label="Overtrade Risk" value={psych.overtradeRisk} color={psych.overtradeRisk > 50 ? '#f43f5e' : psych.overtradeRisk > 30 ? '#f59e0b' : '#22c55e'} />
        <PsychGauge label="Patience" value={psych.patience} color={psych.patience >= 60 ? '#22c55e' : psych.patience >= 40 ? '#f59e0b' : '#f43f5e'} />
      </div>

      {/* Flags */}
      {psych.flags.length > 0 && (
        <div className="space-y-1">
          {psych.flags.map((f, i) => (
            <div key={i} className="flex items-start gap-1.5 text-[10px] text-red-400 bg-red-950/20 border border-red-500/10 rounded-lg p-2">
              <AlertTriangle className="h-3 w-3 shrink-0 mt-0.5" />
              <span>{f}</span>
            </div>
          ))}
        </div>
      )}

      {/* Guidance */}
      <div className="flex items-start gap-2 rounded-lg bg-gradient-to-r from-blue-950/20 to-purple-950/20 border border-blue-500/10 p-2.5 mt-auto">
        <Brain className="h-4 w-4 text-blue-400 shrink-0 mt-0.5" />
        <p className="text-[10px] text-slate-300 leading-relaxed">{psych.guidance}</p>
      </div>
    </div>
  )
}
