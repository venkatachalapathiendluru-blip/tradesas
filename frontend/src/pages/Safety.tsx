import { useSafety } from '../api/safety'
import { SafetyRing } from '../components/trading/SafetyRing'

export function Safety() {
  const { data, isLoading, isError } = useSafety()

  return (
    <div className="p-4 max-w-4xl mx-auto">
      <div className="mb-5">
        <div className="text-label text-slate-500">Safety Center</div>
        <h1 className="text-page-title text-white">Option Buyer Safety Dashboard</h1>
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
      ) : isError ? (
        <div className="text-center py-16 text-red-400">
          <div className="text-sm font-black uppercase tracking-widest text-red-500 mb-3">Safety</div>
          <p>Failed to load — check FastAPI (:8003) is running</p>
        </div>
      ) : (
        <div className="text-center py-16 text-slate-500">
          <div className="text-sm font-black uppercase tracking-widest text-slate-600 mb-3">Safety</div>
          <p>Cache warming — prices loading…</p>
          <p className="text-xs mt-1">Start the Django server to warm the cache</p>
        </div>
      )}

      <div className="mt-6 card p-5">
        <div className="text-label text-slate-500 mb-3">
          Desk Risk Rules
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
