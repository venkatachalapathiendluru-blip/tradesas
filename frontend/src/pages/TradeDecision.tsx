import { useRealtime } from '../api/realtime'
import { useStore } from '../store'
import { Target, AlertTriangle, Brain, Activity } from 'lucide-react'

export function TradeDecision() {
  const { index } = useStore()
  const { data } = useRealtime()
  const sig = data?.signal

  return (
    <div className="p-3 md:p-4 max-w-4xl mx-auto space-y-3">
      <div>
        <div className="text-label text-slate-500">Decision Support</div>
        <h1 className="text-page-title text-white">{index} Trade Decision</h1>
      </div>

      {!sig ? (
        <div className="text-center py-16 text-slate-500">Cache warming…</div>
      ) : (
        <>
          <ActionCallout sig={sig} />
          <TradeMatrix data={data} />
          <RiskRewardTable sig={sig} />
          {sig.explanation && <CoachNote text={sig.explanation} />}
        </>
      )}
    </div>
  )
}

function ActionCallout({ sig }: { sig: any }) {
  const action = sig.trade_permission
  const isTradeable = action === 'BUY_CE' || action === 'BUY_PE'
  if (!isTradeable) {
    return (
      <div className="glow-sell rounded-[14px] border border-[#FF4D6D]/20 bg-[#FF4D6D]/5 p-6 text-center">
        <AlertTriangle className="h-8 w-8 text-[#FF4D6D] mx-auto mb-2" />
        <div className="text-lg font-black text-[#FF4D6D] mb-1">HOLD — No Actionable Setup</div>
        <div className="text-sm text-slate-400">
          {sig.safety_blockers?.length > 0
            ? sig.safety_blockers.join(' · ')
            : 'Current market conditions do not support a high-confidence trade'}
        </div>
      </div>
    )
  }

  return (
    <div className="glow-buy rounded-[14px] border border-[#00C896]/20 bg-[#00C896]/5 p-5">
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div>
          <div className="text-label text-slate-500">Recommended Action</div>
          <div className="text-2xl font-black text-[#00C896] font-mono">{action}</div>
        </div>
        <div className="text-right">
          <div className="text-[28px] font-black font-mono text-white">₹{sig.premium || 0}</div>
          <div className="text-[11px] text-slate-500">{sig.direction_bias} bias</div>
        </div>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mt-4">
        <Metric label="Entry" value={`₹${sig.entry_lo}–${sig.entry_hi}`} />
        <Metric label="Stop Loss" value={`₹${sig.sl}`} color="text-[#FF4D6D]" />
        <Metric label="Target 1" value={`₹${sig.t1}`} color="text-[#00C896]" />
        <Metric label="Target 2" value={`₹${sig.t2}`} color="text-[#00C896]" />
      </div>
    </div>
  )
}

function Metric({ label, value, color = 'text-blue-300' }: { label: string; value: string; color?: string }) {
  return (
    <div className="card-sm p-3">
      <div className="text-label text-slate-500">{label}</div>
      <div className={`text-base font-black font-mono mt-1 ${color}`}>{value}</div>
    </div>
  )
}

function TradeMatrix({ data }: { data: any }) {
  const sig = data.signal
  const rows = [
    { l: 'Direction', v: sig.direction_bias, c: 'text-white' },
    { l: 'Confidence', v: sig.confidence_label, c: sig.confidence_label === 'HIGH' ? 'text-green-400' : sig.confidence_label === 'MEDIUM' ? 'text-yellow-400' : 'text-red-400' },
    { l: 'Quality Grade', v: sig.quality_grade, c: 'text-blue-400' },
    { l: 'Market Regime', v: sig.market_regime?.replace(/_/g, ' ') || '—', c: 'text-slate-300' },
    { l: 'Stability Index', v: sig.stability_index?.toFixed(2), c: (sig.stability_index || 0) > 0.7 ? 'text-green-400' : (sig.stability_index || 0) > 0.4 ? 'text-yellow-400' : 'text-red-400' },
    { l: 'Trend Strength', v: `${sig.trend_strength?.toFixed(0)}%`, c: 'text-slate-300' },
  ]
  return (
    <div className="card overflow-hidden">
      <div className="px-4 py-3 border-b border-white/5 flex items-center gap-2">
        <Activity className="h-4 w-4 text-[#8B5CF6]" />
        <span className="text-label text-slate-500">Trade Matrix</span>
      </div>
      <div className="p-4 grid grid-cols-2 md:grid-cols-3 gap-3">
        {rows.map((r, i) => (
          <div key={i}>
            <div className="text-label text-slate-500">{r.l}</div>
            <div className={`text-sm font-black font-mono ${r.c}`}>{r.v}</div>
          </div>
        ))}
      </div>
    </div>
  )
}

function RiskRewardTable({ sig }: { sig: any }) {
  if (!sig) return null
  const items = [
    { l: 'Risk per Unit', v: sig.sl ? `₹${sig.sl}` : '—' },
    { l: 'Reward (T1)', v: sig.t1 ? `₹${sig.t1}` : '—' },
    { l: 'Reward (T2)', v: sig.t2 ? `₹${sig.t2}` : '—' },
    { l: 'Breakeven', v: sig.breakeven ? `₹${sig.breakeven.toFixed(1)}` : '—' },
    { l: 'ATR Protection', v: sig.atr ? `₹${sig.atr.toFixed(1)}` : '—' },
    { l: 'Entry Window', v: sig.entry_window || '—' },
  ]
  return (
    <div className="card overflow-hidden">
      <div className="px-4 py-3 border-b border-white/5 flex items-center gap-2">
        <Target className="h-4 w-4 text-[#8B5CF6]" />
        <span className="text-label text-slate-500">Risk / Reward</span>
      </div>
      <div className="divide-y divide-white/5">
        {items.map((r, i) => (
          <div key={i} className="px-4 py-2.5 flex items-center justify-between text-sm">
            <span className="text-slate-400">{r.l}</span>
            <span className="font-mono font-bold text-white">{r.v}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

function CoachNote({ text }: { text: string }) {
  return (
    <div className="card p-4">
      <div className="absolute inset-0 bg-gradient-to-r from-[#8B5CF6]/5 to-transparent rounded-[inherit]" />
      <div className="relative z-10 flex items-center gap-2 mb-2">
        <Brain className="h-4 w-4 text-[#8B5CF6]" />
        <span className="text-label text-slate-500">Decision Rationale</span>
      </div>
      <p className="relative z-10 text-sm text-slate-300 leading-relaxed">{text}</p>
    </div>
  )
}
