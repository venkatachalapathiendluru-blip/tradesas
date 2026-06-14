import { useRealtime } from '../../api/realtime'


const GAMMA_LEVELS = [
  { strike: -3, label: 'Deep ITM', ceGamma: 85, peGamma: 15 },
  { strike: -2, label: 'ITM', ceGamma: 70, peGamma: 30 },
  { strike: -1, label: 'Near ITM', ceGamma: 55, peGamma: 45 },
  { strike: 0, label: 'ATM', ceGamma: 50, peGamma: 50 },
  { strike: 1, label: 'Near OTM', ceGamma: 40, peGamma: 60 },
  { strike: 2, label: 'OTM', ceGamma: 25, peGamma: 75 },
  { strike: 3, label: 'Deep OTM', ceGamma: 10, peGamma: 90 },
]

function estimateGammaFlip(sig: any): { gammaExposure: string; flipZone: string; dealerPos: string } {
  const ceWall = sig?.ce_wall ?? 0
  const peWall = sig?.pe_wall ?? 0
  const pcr = sig?.pcr ?? 1

  const gammaRatio = peWall / (ceWall || 1)
  const gammaExposure = gammaRatio > 1.5 ? 'LONG GAMMA' : gammaRatio < 0.7 ? 'SHORT GAMMA' : 'NEUTRAL'
  const flipZone = pcr > 1.2 ? 'Put wall flip risk' : pcr < 0.7 ? 'Call wall flip risk' : 'No flip zone'
  const dealerPos = pcr > 1.2 ? 'Dealers short puts' : pcr < 0.8 ? 'Dealers short calls' : 'Dealers neutral'

  return { gammaExposure, flipZone, dealerPos }
}

export function OptionFlowWidget() {
  const { data } = useRealtime()
  const sig = data?.signal
  const spot = data?.spot ?? 0
  const pcr = data?.pcr ?? 1
  const { gammaExposure, flipZone, dealerPos } = estimateGammaFlip(sig)

  const ivCrushProb = sig?.iv && sig.iv > 30 ? 65 : sig?.iv && sig.iv > 22 ? 35 : 15
  const theta = (sig as any)?.theta
  const premiumDecay = theta
    ? Math.round(Math.abs(Number(theta)) * 100) / 100
    : sig?.straddle
    ? Math.round(sig.straddle * 0.03 * 100) / 100
    : '—'

  return (
    <div className="h-full flex flex-col gap-2.5">
      {/* Gamma exposure header */}
      <div className={`rounded-lg border px-3 py-2 ${
        gammaExposure === 'LONG GAMMA' ? 'border-green-500/20 bg-green-950/10' :
        gammaExposure === 'SHORT GAMMA' ? 'border-red-500/20 bg-red-950/10' :
        'border-white/5 bg-black/20'
      }`}>
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Gamma Exposure</div>
        <div className={`text-sm font-black font-mono ${
          gammaExposure === 'LONG GAMMA' ? 'text-green-400' : gammaExposure === 'SHORT GAMMA' ? 'text-red-400' : 'text-slate-300'
        }`}>{gammaExposure}</div>
      </div>

      {/* Gamma heatmap */}
      <div>
        <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase mb-1.5">Gamma Profile</div>
        <div className="space-y-1">
          {GAMMA_LEVELS.map((level) => {
            const total = level.ceGamma + level.peGamma
            const atmOffset = Math.abs(spot - (spot + level.strike * 50))
            const opacity = atmOffset < 200 ? 1 : Math.max(0.2, 1 - atmOffset / 800)
            return (
              <div key={level.strike} className="flex items-center gap-2 h-5" style={{ opacity }}>
                <span className="text-[8px] text-slate-600 w-12 shrink-0">{level.label}</span>
                <div className="flex-1 flex h-3 rounded-sm overflow-hidden">
                  <div
                    className="bg-green-500/40 transition-all"
                    style={{ width: `${(level.ceGamma / total) * 100}%` }}
                  />
                  <div
                    className="bg-red-500/40 transition-all"
                    style={{ width: `${(level.peGamma / total) * 100}%` }}
                  />
                </div>
              </div>
            )
          })}
        </div>
      </div>

      {/* Metrics grid */}
      <div className="grid grid-cols-2 gap-2 text-[10px]">
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">OI Activity</div>
          <div className="font-bold font-mono mt-0.5 text-slate-300">
            CE {sig?.ce_wall?.toLocaleString() || '—'} / PE {sig?.pe_wall?.toLocaleString() || '—'}
          </div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">PCR Trend</div>
          <div className="font-bold font-mono mt-0.5 text-slate-300">{pcr.toFixed(2)}</div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">IV Crush Prob</div>
          <div className={`font-black font-mono mt-0.5 ${ivCrushProb > 50 ? 'text-red-400' : ivCrushProb > 25 ? 'text-yellow-400' : 'text-green-400'}`}>
            {ivCrushProb}%
          </div>
        </div>
        <div className="rounded-lg bg-black/20 border border-white/5 p-2">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Decay /hr</div>
          <div className="font-black font-mono mt-0.5 text-yellow-400">₹{premiumDecay}</div>
        </div>
      </div>

      {/* Flip zone + dealer positioning */}
      <div className="flex gap-2 text-[10px] border-t border-white/5 pt-2 mt-auto">
        <div className="flex-1 rounded bg-black/20 border border-white/5 p-1.5">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Flip Zone</div>
          <div className="font-bold font-mono text-yellow-400">{flipZone}</div>
        </div>
        <div className="flex-1 rounded bg-black/20 border border-white/5 p-1.5">
          <div className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">Dealer Pos</div>
          <div className="font-bold font-mono text-blue-300">{dealerPos}</div>
        </div>
      </div>
    </div>
  )
}
