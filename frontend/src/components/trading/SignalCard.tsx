import type { Signal } from '../../api/types'

interface Props {
  index: string
  spot: number
  atm: number
  signal: Signal
}

export function SignalCard({ index, spot, atm, signal }: Props) {
  const { direction, confidence_label, premium, sl, t1, t2, ce_wall, pe_wall } = signal
  const isCE = direction === 'CE'
  const isPE = direction === 'PE'
  const isWait = direction === 'WAIT'

  const cardColor = isCE
    ? 'border-green-500/40 bg-green-950/30'
    : isPE
    ? 'border-red-500/40 bg-red-950/30'
    : 'border-yellow-500/30 bg-yellow-950/20'

  const dirColor = isCE ? 'text-green-400' : isPE ? 'text-red-400' : 'text-yellow-400'
  const confColor = confidence_label === 'HIGH' ? 'bg-green-900/40 text-green-300 border-green-500/30'
    : confidence_label === 'MEDIUM' ? 'bg-yellow-900/40 text-yellow-300 border-yellow-500/30'
    : 'bg-slate-800 text-slate-400 border-slate-600/30'

  return (
    <div className={`rounded-2xl border p-4 ${cardColor}`}>
      {/* Header */}
      <div className="flex items-center justify-between mb-3">
        <div>
          <div className="text-[10px] font-bold tracking-widest text-slate-400 uppercase mb-1">{index} Signal</div>
          <div className={`text-2xl font-black ${dirColor}`}>
            {isCE ? '▲ BUY CE' : isPE ? '▼ BUY PE' : '— WAIT'}
          </div>
          {!isWait && (
            <div className="text-sm font-mono font-bold text-slate-300 mt-0.5">
              {atm} {direction} &nbsp;·&nbsp; Spot ₹{spot.toLocaleString('en-IN')}
            </div>
          )}
        </div>
        <span className={`text-[11px] font-bold border rounded-lg px-2 py-1 ${confColor}`}>
          {confidence_label}
        </span>
      </div>

      {isWait ? (
        <div className="text-sm text-slate-400">Signals are mixed — wait for alignment</div>
      ) : (
        <>
          {/* Entry Zone */}
          <div className={`rounded-lg p-3 mb-3 ${isCE ? 'bg-green-900/20 border border-green-500/20' : 'bg-red-900/20 border border-red-500/20'}`}>
            <div className="text-[10px] font-bold tracking-wider text-slate-400 uppercase mb-1">Entry Zone</div>
            {confidence_label === 'HIGH' ? (
              <>
                <div className={`text-lg font-black ${dirColor}`}>BUY AT MARKET</div>
                <div className="text-xs text-slate-400 mt-0.5">
                  ~₹{premium.toFixed(0)} — strong signal, don't wait for dip
                </div>
              </>
            ) : (
              <>
                <div className="text-lg font-black font-mono text-blue-300">
                  ₹{(premium * 0.90).toFixed(0)}–₹{premium.toFixed(0)}
                </div>
                <div className="text-xs text-slate-400 mt-0.5">Wait for price to dip into range</div>
              </>
            )}
          </div>

          {/* Levels grid */}
          <div className="grid grid-cols-3 gap-2 mb-3">
            <div className="rounded-lg bg-white/5 p-2 text-center">
              <div className="text-[9px] text-slate-500 uppercase tracking-wider mb-1">Target 1</div>
              <div className="text-sm font-black text-green-400 font-mono">₹{t1.toFixed(0)}</div>
            </div>
            <div className="rounded-lg bg-white/5 p-2 text-center">
              <div className="text-[9px] text-slate-500 uppercase tracking-wider mb-1">Target 2</div>
              <div className="text-sm font-black font-mono" style={{color:'#00c853'}}>₹{t2.toFixed(0)}</div>
            </div>
            <div className="rounded-lg bg-white/5 p-2 text-center">
              <div className="text-[9px] text-slate-500 uppercase tracking-wider mb-1">Stop Loss</div>
              <div className="text-sm font-black text-red-400 font-mono">₹{sl.toFixed(0)}</div>
            </div>
          </div>

          {/* OI walls */}
          <div className="flex items-center justify-between text-xs text-slate-400 border-t border-white/5 pt-2">
            <span>CE Wall <span className="font-mono font-bold text-red-400">{ce_wall.toLocaleString()}</span></span>
            <span>PE Wall <span className="font-mono font-bold text-green-400">{pe_wall.toLocaleString()}</span></span>
            <span>R/R <span className="font-mono font-bold text-purple-300">1:{(t1/Math.max(sl,1)).toFixed(1)}</span></span>
          </div>
        </>
      )}
    </div>
  )
}
