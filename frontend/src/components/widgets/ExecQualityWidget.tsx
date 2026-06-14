import { useRealtime } from '../../api/realtime'
// no unused imports

interface ExecScore {
  timing: number
  rr: number
  confidence: number
  structure: number
  emotional: number
  volSuitability: number
  overall: number
  grade: string
  comment: string
}

function computeExecScore(sig: any): ExecScore {
  if (!sig) {
    return { timing: 0, rr: 0, confidence: 0, structure: 0, emotional: 100, volSuitability: 0, overall: 0, grade: 'AVOID', comment: 'No signal data available' }
  }

  const dConf = (sig.confidence_decomposed as any)?.direction_confidence ?? 50
  const eConf = (sig.confidence_decomposed as any)?.execution_confidence ?? 50
  const cConf = (sig.confidence_decomposed as any)?.continuation_confidence ?? 50
  const rrVal = (sig.entry_trigger as any)?.rr ?? 0
  const quality = sig.quality_grade || ''
  const stability = sig.stability_index ?? 0.5
  const iv = sig.iv ?? 20
  const hasBlockers = (sig.safety_blockers?.length ?? 0) > 0

  const timing = hasBlockers ? 15 : Math.round((eConf + stability * 40) / 1.4)
  const rrScore = Math.min(100, rrVal * 25)
  const confidence = Math.round((dConf + cConf) / 2)
  const structure = quality.startsWith('A') ? 92 : quality.startsWith('B') ? 75 : quality.startsWith('C') ? 55 : quality.startsWith('D') ? 35 : 20
  const emotional = hasBlockers ? 95 : stability > 0.7 ? 88 : stability > 0.4 ? 70 : 50
  const volSuitability = iv > 30 ? 20 : iv > 22 ? 55 : iv > 14 ? 85 : 60

  const overall = Math.round(
    timing * 0.20 + rrScore * 0.20 + confidence * 0.20 + structure * 0.15 + emotional * 0.10 + volSuitability * 0.15
  )

  let grade: string
  let comment: string
  if (overall >= 85) { grade = 'A+'; comment = 'Exceptional setup — all dimensions aligned' }
  else if (overall >= 75) { grade = 'A'; comment = 'High-quality setup — minor trade-offs acceptable' }
  else if (overall >= 60) { grade = 'B'; comment = 'Decent setup — manage position size' }
  else if (overall >= 45) { grade = 'C'; comment = 'Marginal — reduce exposure, tight stops' }
  else { grade = 'AVOID'; comment = 'Poor structure — capital protection advised' }

  return {
    timing: Math.min(100, Math.max(0, timing)),
    rr: Math.min(100, Math.max(0, Math.round(rrScore))),
    confidence: Math.min(100, Math.max(0, confidence)),
    structure: Math.min(100, Math.max(0, structure)),
    emotional: Math.min(100, Math.max(0, emotional)),
    volSuitability: Math.min(100, Math.max(0, volSuitability)),
    overall, grade, comment,
  }
}

function ScoreBar({ label, value }: { label: string; value: number }) {
  const barColor = value >= 80 ? 'bg-green-500' : value >= 60 ? 'bg-blue-500' : value >= 40 ? 'bg-yellow-500' : 'bg-red-500'
  return (
    <div className="flex items-center gap-2 text-[10px]">
      <span className="w-20 shrink-0 text-slate-500 font-medium">{label}</span>
      <div className="flex-1 h-2 rounded-full bg-white/5 overflow-hidden">
        <div
          className={`h-full rounded-full transition-all ${barColor}`}
          style={{ width: `${value}%` }}
        />
      </div>
      <span className={`w-8 text-right font-mono font-bold ${value >= 80 ? 'text-green-400' : value >= 60 ? 'text-blue-400' : value >= 40 ? 'text-yellow-400' : 'text-red-400'}`}>
        {value}
      </span>
    </div>
  )
}

export function ExecQualityWidget() {
  const { data } = useRealtime()
  const sig = data?.signal
  const score = computeExecScore(sig)

  const gradeColor = score.grade === 'A+' ? 'text-green-400' : score.grade === 'A' ? 'text-blue-400' : score.grade === 'B' ? 'text-yellow-400' : score.grade === 'C' ? 'text-orange-400' : 'text-red-400'

  return (
    <div className="h-full flex flex-col gap-3">
      {/* Overall grade */}
      <div className={`rounded-lg border-2 p-3 text-center ${
        score.grade === 'A+' ? 'border-green-500/20 bg-green-950/10' :
        score.grade === 'A' ? 'border-blue-500/20 bg-blue-950/10' :
        score.grade === 'B' ? 'border-yellow-500/20 bg-yellow-950/10' :
        score.grade === 'C' ? 'border-orange-500/20 bg-orange-950/10' :
        'border-red-500/20 bg-red-950/10'
      }`}>
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Execution Grade</div>
        <div className={`text-3xl font-black font-mono tracking-tight ${gradeColor}`}>{score.grade}</div>
        <div className="text-[10px] text-slate-400 mt-1">{score.comment}</div>
      </div>

      {/* Score bars */}
      <div className="space-y-2">
        <ScoreBar label="Timing" value={score.timing} />
        <ScoreBar label="R:R Quality" value={score.rr} />
        <ScoreBar label="Confidence" value={score.confidence} />
        <ScoreBar label="Structure" value={score.structure} />
        <ScoreBar label="Emotional Risk" value={score.emotional} />
        <ScoreBar label="Vol Suitability" value={score.volSuitability} />
      </div>

      {/* Overall bar */}
      <div className="border-t border-white/5 pt-2 mt-auto">
        <ScoreBar label="Overall" value={score.overall} />
      </div>
    </div>
  )
}
