import { useRealtime } from '../../api/realtime'


interface Prediction {
  timeframe: string
  direction: string
  probability: number
  confidence: string
  description: string
}

function generatePredictions(sig: any): Prediction[] {
  if (!sig) {
    return [
      { timeframe: '15 min', direction: 'NEUTRAL', probability: 55, confidence: 'LOW', description: 'No signal — wait for structure' },
      { timeframe: '1 hr', direction: 'NEUTRAL', probability: 50, confidence: 'LOW', description: 'Awaiting confirmation' },
      { timeframe: 'Today', direction: 'NEUTRAL', probability: 45, confidence: 'LOW', description: 'Insufficient data' },
    ]
  }

  const direction = sig.direction === 'CE' ? 'BULLISH' : sig.direction === 'PE' ? 'BEARISH' : 'NEUTRAL'
  const confidence = sig.confidence ?? 50
  const stability = sig.stability_index ?? 0.5
  const hasBlockers = (sig.safety_blockers?.length ?? 0) > 0
  const base = hasBlockers ? confidence * 0.5 : confidence
  const shortTerm = Math.min(95, Math.round(base * 0.7 + stability * 25))
  const mediumTerm = Math.min(90, Math.round(base * 0.6 + stability * 20 - 5))
  const longTerm = Math.min(85, Math.round(base * 0.5 + stability * 15 - 10))

  const grade = (p: number) => p >= 70 ? 'HIGH' : p >= 50 ? 'MEDIUM' : 'LOW'

  return [
    { timeframe: '15 min', direction, probability: shortTerm, confidence: grade(shortTerm), description: shortTerm >= 70 ? 'Short-term momentum aligns with signal' : shortTerm >= 50 ? 'Short-term structure forming' : 'No clear short-term edge' },
    { timeframe: '1 hr', direction, probability: mediumTerm, confidence: grade(mediumTerm), description: mediumTerm >= 65 ? 'Hourly trend supports trade direction' : mediumTerm >= 45 ? 'Hourly bias developing' : 'Hourly structure not aligned' },
    { timeframe: 'Today', direction, probability: longTerm, confidence: grade(longTerm), description: longTerm >= 60 ? 'Full session outlook favorable' : longTerm >= 40 ? 'Mixed session outlook' : 'Unfavorable day structure' },
  ]
}

export function PredictiveAIWidget() {
  const { data } = useRealtime()
  const sig = data?.signal
  const predictions = generatePredictions(sig)

  const overall = predictions.reduce((sum, p) => sum + p.probability, 0) / predictions.length
  const overallDir = overall >= 55 ? (sig?.direction === 'CE' ? 'BULLISH' : sig?.direction === 'PE' ? 'BEARISH' : 'NEUTRAL') : 'NEUTRAL'

  return (
    <div className="h-full flex flex-col gap-3">
      {/* Overall prediction */}
      <div className={`rounded-lg border-2 p-3 text-center ${
        overallDir === 'BULLISH' ? 'border-green-500/20 bg-green-950/10' :
        overallDir === 'BEARISH' ? 'border-red-500/20 bg-red-950/10' :
        'border-yellow-500/20 bg-yellow-950/10'
      }`}>
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">AI Prediction</div>
        <div className={`text-xl font-black font-mono ${
          overallDir === 'BULLISH' ? 'text-green-400' : overallDir === 'BEARISH' ? 'text-red-400' : 'text-yellow-400'
        }`}>{overallDir}</div>
        <div className={`text-[10px] font-mono mt-0.5 ${overall >= 60 ? 'text-green-400' : overall >= 45 ? 'text-yellow-400' : 'text-red-400'}`}>
          {overall.toFixed(0)}% confidence
        </div>
      </div>

      {/* Timeframe predictions */}
      <div className="space-y-2">
        {predictions.map((p, i) => (
          <div key={i} className="rounded-lg bg-black/20 border border-white/5 p-2.5">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[9px] font-bold tracking-widest text-slate-500">{p.timeframe}</span>
              <div className="flex items-center gap-2">
                <span className={`text-[9px] font-mono font-bold ${
                  p.direction === 'BULLISH' ? 'text-green-400' : p.direction === 'BEARISH' ? 'text-red-400' : 'text-yellow-400'
                }`}>{p.direction}</span>
                <span className={`text-[9px] font-mono font-bold ${p.confidence === 'HIGH' ? 'text-green-400' : p.confidence === 'MEDIUM' ? 'text-yellow-400' : 'text-red-400'}`}>
                  {p.probability}%
                </span>
              </div>
            </div>
            <div className="flex gap-1 h-1.5">
              <div className="flex-1 rounded-full bg-white/5 overflow-hidden">
                <div
                  className={`h-full rounded-full ${p.probability >= 70 ? 'bg-green-500' : p.probability >= 50 ? 'bg-yellow-500' : 'bg-red-500'}`}
                  style={{ width: `${p.probability}%` }}
                />
              </div>
            </div>
            <div className="text-[9px] text-slate-500 mt-1">{p.description}</div>
          </div>
        ))}
      </div>
    </div>
  )
}
