import type { SafetyScore } from '../../api/types'

interface Props { score: SafetyScore }

export function SafetyRing({ score }: Props) {
  const s = score.overall_score
  const color = s >= 65 ? '#22c55e' : s >= 50 ? '#f59e0b' : '#f43f5e'
  const radius = 52
  const circ = 2 * Math.PI * radius
  const dash = circ * (1 - s / 100)

  const verdictColor = score.verdict.startsWith('SAFE') ? 'text-green-400 border-green-500/30 bg-green-950/30'
    : score.verdict === 'NEUTRAL' ? 'text-yellow-400 border-yellow-500/30 bg-yellow-950/20'
    : 'text-red-400 border-red-500/30 bg-red-950/30'

  return (
    <div className="bg-[var(--bg-panel)] border border-white/7 rounded-2xl p-5 text-center">
      <div className="text-[10px] font-bold tracking-widest text-slate-500 uppercase mb-3">{score.index}</div>

      {/* SVG ring */}
      <div className="relative w-32 h-32 mx-auto mb-3">
        <svg viewBox="0 0 120 120" className="w-full h-full -rotate-90">
          <circle cx="60" cy="60" r={radius} fill="none" stroke="rgba(255,255,255,.07)" strokeWidth="10" />
          <circle
            cx="60" cy="60" r={radius} fill="none"
            stroke={color} strokeWidth="10" strokeLinecap="round"
            strokeDasharray={circ} strokeDashoffset={dash}
            style={{ transition: 'stroke-dashoffset 1.5s ease' }}
          />
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-3xl font-black font-mono" style={{ color }}>{s}</span>
          <span className="text-[9px] text-slate-500 uppercase tracking-widest">/100</span>
        </div>
      </div>

      <div className={`rounded-xl border p-2 mb-3 text-[13px] font-black ${verdictColor}`}>
        {score.verdict}
      </div>
      <div className="text-[11px] text-slate-400 mb-3">{score.suggested_side}</div>

      {/* Factor bars */}
      {[
        { label: 'ATR',       val: score.atr_score },
        { label: 'VIX',       val: score.vix_score },
        { label: 'OI',        val: score.oi_score },
        { label: 'IV/PCR',    val: score.iv_score },
        { label: 'Structure', val: score.structure_score },
      ].map(({ label, val }) => (
        <div key={label} className="flex items-center gap-2 mb-1.5">
          <span className="text-[10px] text-slate-500 w-16 text-right shrink-0">{label}</span>
          <div className="flex-1 h-1.5 bg-white/5 rounded-full overflow-hidden">
            <div
              className="h-full rounded-full transition-all"
              style={{ width: `${val}%`, background: val >= 65 ? '#22c55e' : val >= 45 ? '#f59e0b' : '#f43f5e' }}
            />
          </div>
          <span className="text-[10px] font-mono text-slate-400 w-6">{val}</span>
        </div>
      ))}

      {/* Positives/Negatives */}
      {score.positive_factors.length > 0 && (
        <div className="mt-3 text-left space-y-0.5">
          {score.positive_factors.slice(0, 3).map((f, i) => (
            <div key={i} className="text-[10px] text-green-400">✓ {f}</div>
          ))}
        </div>
      )}
      {score.negative_factors.length > 0 && (
        <div className="mt-1 text-left space-y-0.5">
          {score.negative_factors.slice(0, 3).map((f, i) => (
            <div key={i} className="text-[10px] text-red-400">✗ {f}</div>
          ))}
        </div>
      )}
    </div>
  )
}
