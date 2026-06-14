import { useRealtime } from '../../api/realtime'
import { Brain, AlertTriangle } from 'lucide-react'

export function PrimaryExecutionCard() {
  const { data } = useRealtime()
  const sig = data?.signal

  const action = sig?.trade_permission === 'BUY_CE' ? 'BUY CE' : sig?.trade_permission === 'BUY_PE' ? 'BUY PE' : sig?.trade_permission === 'AVOID' ? 'AVOID' : 'WAIT'
  const isTradeable = action === 'BUY CE' || action === 'BUY PE'
  const grade = sig?.quality_grade || '—'
  const risk = sig?.risk_level || '—'

  const actionColor = action === 'BUY CE' ? 'text-[#00C896]' : action === 'BUY PE' ? 'text-[#FF4D6D]' : action === 'AVOID' ? 'text-[#FF7A00]' : 'text-[#F59E0B]'
  const gradeColor = grade.startsWith('A') ? 'text-[#00C896]' : grade === 'B' ? 'text-blue-400' : grade === 'C' ? 'text-[#F59E0B]' : 'text-[#FF4D6D]'
  const glowClass = action === 'BUY CE' ? 'glow-buy' : action === 'BUY PE' ? 'glow-sell' : ''

  return (
    <div className={`relative overflow-hidden rounded-[14px] p-5 ${glowClass}`}
      style={{ background: 'linear-gradient(180deg, #0B1120 0%, #080D1A 100%)', border: '1px solid rgba(139,92,246,.12)' }}
    >
      {/* Radial overlay */}
      <div className="radial-overlay"
        style={{ background: `radial-gradient(ellipse at 20% 30%, ${action === 'BUY CE' ? 'rgba(0,200,150,.06)' : action === 'BUY PE' ? 'rgba(255,77,109,.06)' : 'rgba(139,92,246,.04)'} 0%, transparent 60%)` }}
      />

      {/* Row 1: Action + Grade */}
      <div className="relative z-10 flex items-start justify-between mb-4">
        <div>
          <div className="text-label text-slate-600 mb-2">AI Decision</div>
          <div className="flex items-center gap-4">
            <div className={`text-[42px] font-black tracking-tight leading-none ${actionColor}`}>{action}</div>
            {sig?.confidence && (
              <span className={`px-3 py-1 rounded-full text-[12px] font-bold border ${
                sig.confidence >= 70 ? 'bg-[#00C896]/10 text-[#00C896] border-[#00C896]/20' :
                sig.confidence >= 45 ? 'bg-[#F59E0B]/10 text-[#F59E0B] border-[#F59E0B]/20' :
                'bg-[#FF4D6D]/10 text-[#FF4D6D] border-[#FF4D6D]/20'
              }`}>
                {sig.confidence.toFixed(0)}% confidence
              </span>
            )}
          </div>
        </div>
        <div className="text-center px-4 py-2 rounded-[10px] bg-black/30 border border-white/5">
          <div className="text-label text-slate-600 mb-1">Grade</div>
          <div className={`text-[26px] font-bold font-mono leading-none ${gradeColor}`}>{grade}</div>
        </div>
      </div>

      {/* Row 2: AI Reasoning */}
      <div className="relative z-10 flex items-start gap-3 mb-4 p-4 rounded-[10px] bg-black/40 border border-white/5">
        <Brain className="h-5 w-5 text-[#8B5CF6] shrink-0 mt-0.5" />
        <div>
          <div className="text-label text-slate-600 mb-1">AI Reasoning</div>
          <p className="text-sm text-slate-300 leading-relaxed">
            {sig?.explanation || 'Awaiting signal data from the unified engine…'}
          </p>
        </div>
      </div>

      {/* Row 3: Execution Levels */}
      {isTradeable && (
        <div className="relative z-10 grid grid-cols-4 gap-3 mb-4">
          <ExecBox label="Entry" value={sig?.entry_lo ? `₹${sig.entry_lo}–${sig.entry_hi}` : '—'} />
          <ExecBox label="Stop Loss" value={sig?.sl ? `₹${sig.sl}` : '—'} color="text-[#FF4D6D]" />
          <ExecBox label="Target 1" value={sig?.t1 ? `₹${sig.t1}` : '—'} color="text-[#00C896]" />
          <ExecBox label="Target 2" value={sig?.t2 ? `₹${sig.t2}` : '—'} color="text-[#00C896]" />
        </div>
      )}

      {/* Row 4: Context Badges */}
      <div className="relative z-10 flex flex-wrap items-center gap-2 text-[10px]">
        <span className={`px-2.5 py-1 rounded-[6px] font-bold border ${
          risk === 'LOW' ? 'bg-[#00C896]/10 text-[#00C896] border-[#00C896]/15' :
          risk === 'HIGH' ? 'bg-[#FF4D6D]/10 text-[#FF4D6D] border-[#FF4D6D]/15' :
          'bg-[#F59E0B]/10 text-[#F59E0B] border-[#F59E0B]/15'
        }`}>
          Risk: {risk}
        </span>
        {sig?.stability_index && (
          <span className="px-2.5 py-1 rounded-[6px] bg-black/40 border border-white/5 font-bold text-slate-400">
            Stability: {(sig.stability_index * 100).toFixed(0)}%
          </span>
        )}
        {sig?.market_regime && (
          <span className="px-2.5 py-1 rounded-[6px] bg-black/40 border border-white/5 font-bold text-slate-400">
            {sig.regime_label || sig.market_regime.replace(/_/g, ' ')}
          </span>
        )}
        {(sig?.safety_blockers?.length ?? 0) > 0 && (
          <span className="flex items-center gap-1 px-2.5 py-1 rounded-[6px] bg-[#FF4D6D]/10 border border-[#FF4D6D]/15 font-bold text-[#FF4D6D]">
            <AlertTriangle className="h-3 w-3" /> {(sig?.safety_blockers?.length ?? 0)} blockers
          </span>
        )}
        {sig?.iv && (
          <span className="px-2.5 py-1 rounded-[6px] bg-black/40 border border-white/5 font-mono font-bold text-slate-400">
            IV {sig.iv.toFixed(1)}
          </span>
        )}
        {sig?.premium && (
          <span className="px-2.5 py-1 rounded-[6px] bg-black/40 border border-white/5 font-mono font-bold text-slate-400">
            ₹{sig.premium.toFixed(0)}
          </span>
        )}
      </div>
    </div>
  )
}

function ExecBox({ label, value, color = 'text-blue-300' }: { label: string; value: string; color?: string }) {
  return (
    <div className="rounded-[10px] bg-black/30 border border-white/5 p-3">
      <div className="text-label text-slate-600 mb-1">{label}</div>
      <div className={`text-base font-black font-mono ${color}`}>{value}</div>
    </div>
  )
}
