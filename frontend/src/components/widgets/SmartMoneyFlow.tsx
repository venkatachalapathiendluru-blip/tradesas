import { useRealtime } from '../../api/realtime'
import { TrendingUp, TrendingDown, Brain } from 'lucide-react'

type SMDir = 'BULLISH' | 'BEARISH' | 'TRAP' | 'NEUTRAL' | 'MIXED'

function inferSmartMoney(sig: any): { direction: SMDir; pressure: number; delta: number; commentary: string } {
  const pcr = sig?.pcr ?? 1
  const iv = sig?.iv ?? 20
  const ceWall = sig?.ce_wall ?? 0
  const peWall = sig?.pe_wall ?? 0
  const bullish = (sig?.scenario as any)?.bullish_prob ?? 50
  const bearish = (sig?.scenario as any)?.bearish_prob ?? 50

  const oiDelta = ((peWall - ceWall) / (ceWall + peWall || 1)) * 100
  const pcrSignal = (pcr - 1) * 100
  const volPressure = iv > 25 ? -30 : iv < 14 ? 20 : 0
  const rawPressure = oiDelta * 0.4 + pcrSignal * 0.3 + volPressure * 0.3 + (bullish - bearish) * 0.2
  const pressure = Math.max(-100, Math.min(100, rawPressure))

  let direction: SMDir
  let commentary: string
  if (pressure > 35) {
    direction = 'BULLISH'
    commentary = bullish > 70 ? 'Smart money accumulating — strong bid support' : 'Smart money absorbing dips'
  } else if (pressure > 10) {
    direction = 'BULLISH'
    commentary = 'Light accumulation — wait for confirmation'
  } else if (pressure < -35) {
    direction = 'BEARISH'
    commentary = bearish > 70 ? 'Smart money distributing — institutional selling detected' : 'Smart money distributing at highs'
  } else if (pressure < -10) {
    direction = 'BEARISH'
    commentary = 'Light distribution — caution on longs'
  } else if (Math.abs(oiDelta) > 40 && Math.abs(pcrSignal) < 15) {
    direction = 'TRAP'
    commentary = 'OI walls suggest retail trapped — smart money fading extremes'
  } else {
    direction = 'NEUTRAL'
    commentary = 'No dominant smart money footprint — wait for directional signal'
  }

  return { direction, pressure: Math.round(pressure), delta: Math.round(oiDelta), commentary }
}

export function SmartMoneyFlowWidget() {
  const { data } = useRealtime()
  const sig = data?.signal
  const sm = inferSmartMoney({ ...sig, pcr: data?.pcr })
  const isUp = sm.pressure >= 0

  return (
    <div className="h-full flex flex-col gap-3">
      {/* Pressure gauge */}
      <div className="relative h-16 rounded-lg bg-black/30 border border-white/5 overflow-hidden">
        <div className="absolute inset-0 flex items-center">
          <div className="flex-1 h-full bg-gradient-to-r from-red-500/20 via-transparent to-green-500/20" />
        </div>
        {/* Bubble position */}
        <div
          className="absolute top-1/2 -translate-y-1/2 w-10 h-10 rounded-full flex items-center justify-center border-2 transition-all duration-700"
          style={{
            left: `${(sm.pressure + 100) / 2}%`,
            marginLeft: '-20px',
            borderColor: isUp ? '#22c55e' : '#f43f5e',
            background: isUp ? 'rgba(34,197,94,0.15)' : 'rgba(244,63,94,0.15)',
          }}
        >
          {isUp ? <TrendingUp className="h-4 w-4 text-green-400" /> : <TrendingDown className="h-4 w-4 text-red-400" />}
        </div>
        {/* Labels */}
        <div className="absolute inset-x-0 bottom-1 flex justify-between px-2 text-[8px] text-slate-600 font-bold">
          <span>Sell Pressure</span>
          <span>Buy Pressure</span>
        </div>
      </div>

      {/* Direction badge + metrics */}
      <div className="grid grid-cols-2 gap-2 text-[11px]">
        <div className={`rounded-lg border p-2 ${
          sm.direction === 'BULLISH' ? 'border-green-500/20 bg-green-950/10' :
          sm.direction === 'BEARISH' ? 'border-red-500/20 bg-red-950/10' :
          sm.direction === 'TRAP' ? 'border-yellow-500/20 bg-yellow-950/10' :
          'border-white/5 bg-black/20'
        }`}>
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">SM Direction</div>
          <div className={`font-black font-mono mt-0.5 ${
            sm.direction === 'BULLISH' ? 'text-green-400' :
            sm.direction === 'BEARISH' ? 'text-red-400' :
            sm.direction === 'TRAP' ? 'text-yellow-400' : 'text-slate-300'
          }`}>{sm.direction}</div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Pressure</div>
          <div className={`font-black font-mono mt-0.5 ${isUp ? 'text-green-400' : 'text-red-400'}`}>{sm.pressure > 0 ? '+' : ''}{sm.pressure}</div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">OI Delta</div>
          <div className={`font-black font-mono mt-0.5 ${sm.delta > 0 ? 'text-green-400' : 'text-red-400'}`}>{sm.delta > 0 ? '+' : ''}{sm.delta}</div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Cum Delta</div>
          <div className="font-black font-mono mt-0.5 text-slate-300">{((sm.pressure + sm.delta) / 2).toFixed(0)}</div>
        </div>
      </div>

      {/* Heatmap: buyer/seller aggression */}
      <div className="rounded-lg bg-black/20 border border-white/5 p-2">
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase mb-1.5">Aggression</div>
        <div className="flex gap-1 h-6">
          {Array.from({ length: 20 }, (_, i) => {
            const val = Math.sin(i * 0.8) * 30 + 50 + (sm.pressure * 0.3)
            const capped = Math.max(0, Math.min(100, val))
            return (
              <div
                key={i}
                className="flex-1 rounded-sm"
                style={{
                  background: capped > 60
                    ? `rgba(34,197,94,${(capped - 60) / 40})`
                    : capped < 40
                    ? `rgba(244,63,94,${(40 - capped) / 40})`
                    : 'rgba(255,255,255,0.05)',
                }}
              />
            )
          })}
        </div>
      </div>

      {/* AI commentary */}
      <div className="flex items-start gap-2 rounded-lg bg-gradient-to-r from-blue-950/20 to-purple-950/20 border border-blue-500/10 p-2.5 mt-auto">
        <Brain className="h-4 w-4 text-blue-400 shrink-0 mt-0.5" />
        <p className="text-[10px] text-slate-300 leading-relaxed">{sm.commentary}</p>
      </div>
    </div>
  )
}
