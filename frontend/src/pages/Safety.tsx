import { useSafety } from '../api/safety'
import { SafetyRing } from '../components/trading/SafetyRing'

export function Safety() {
  const { data, isLoading } = useSafety()

  return (
    <div className="p-4 max-w-4xl mx-auto">
      <div className="mb-5">
        <div className="text-[10px] font-bold tracking-widest text-blue-400 uppercase mb-1">🛡 Safety Score</div>
        <h1 className="text-2xl font-black text-white">Option Buyer Safety Dashboard</h1>
        <div className="text-xs text-slate-500 mt-1">
          Should you buy options right now? Check the safety score first.
        </div>
      </div>

      {isLoading ? (
        <div className="grid grid-cols-3 gap-4">
          {[0,1,2].map(i => <div key={i} className="animate-pulse rounded-2xl bg-white/5 h-72" />)}
        </div>
      ) : data && data.scores.length > 0 ? (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          {data.scores.map(s => <SafetyRing key={s.index} score={s} />)}
        </div>
      ) : (
        <div className="text-center py-16 text-slate-500">
          <div className="text-4xl mb-3 opacity-25">🛡</div>
          <p>Cache warming — prices loading…</p>
          <p className="text-xs mt-1">Start the Django server to warm the cache</p>
        </div>
      )}

      {/* Beginner guide */}
      <div className="mt-6 rounded-2xl bg-[var(--bg-panel)] border border-white/7 p-5">
        <div className="text-[10px] font-bold tracking-widest text-slate-500 uppercase mb-3">
          📖 What is the Safety Score?
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-sm text-slate-400">
          <div className="space-y-2">
            <div className="flex gap-2"><span className="text-green-400">●</span> Score 70–100 = SAFE TO BUY — all conditions good</div>
            <div className="flex gap-2"><span className="text-yellow-400">●</span> Score 40–70 = CAUTION — trade smaller quantities</div>
            <div className="flex gap-2"><span className="text-red-400">●</span> Score 0–40 = AVOID BUYING — high risk conditions</div>
          </div>
          <div className="space-y-1.5">
            <div><b className="text-white">ATR Score</b> — Is the market moving enough?</div>
            <div><b className="text-white">VIX Score</b> — Is volatility in sweet spot?</div>
            <div><b className="text-white">OI Score</b> — Is directional signal strong?</div>
            <div><b className="text-white">IV/PCR Score</b> — Are premiums priced fairly?</div>
            <div><b className="text-white">Structure Score</b> — Is trend supporting direction?</div>
          </div>
        </div>
      </div>
    </div>
  )
}
