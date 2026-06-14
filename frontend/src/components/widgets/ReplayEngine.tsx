import { useState, useCallback, useEffect, useRef } from 'react'
import { Play, Pause, SkipBack, SkipForward, RotateCcw } from 'lucide-react'

interface ReplayFrame {
  time: string
  label: string
  direction: string
  confidence: number
  quality: string
  regime: string
  description: string
}

const FAKE_HISTORY: ReplayFrame[] = [
  { time: '09:15', label: 'Open', direction: 'NEUTRAL', confidence: 35, quality: 'C', regime: 'neutral', description: 'Gap down open. No directional edge.' },
  { time: '09:30', label: 'First 15m', direction: 'BEARISH', confidence: 42, quality: 'C+', regime: 'bearish', description: 'Bearish engulfing on 5m. PE bias emerging.' },
  { time: '09:45', label: 'Range Forming', direction: 'BEARISH', confidence: 48, quality: 'B-', regime: 'bearish', description: 'Lower highs forming. Put wall building at ATM.' },
  { time: '10:00', label: 'Fake Breakout', direction: 'BULLISH', confidence: 55, quality: 'C', regime: 'trap', description: 'FAKE BREAKOUT — smart money fading the move.' },
  { time: '10:15', label: 'Trap Confirmed', direction: 'BEARISH', confidence: 68, quality: 'B', regime: 'bearish', description: 'Trap confirmed. Sharp reversal from highs.' },
  { time: '10:30', label: 'Breakdown', direction: 'BEARISH', confidence: 78, quality: 'B+', regime: 'high_volatility', description: 'Breakdown below support. PE momentum strong.' },
  { time: '10:45', label: 'Distribution', direction: 'BEARISH', confidence: 82, quality: 'A-', regime: 'panic', description: 'Smart money distributing at lower levels.' },
  { time: '11:00', label: 'Accumulation', direction: 'NEUTRAL', confidence: 55, quality: 'B-', regime: 'range_bound', description: 'Buying at support. Potential reversal setup.' },
  { time: '11:15', label: 'Reversal', direction: 'BULLISH', confidence: 62, quality: 'B', regime: 'bullish', description: 'Bullish reversal from demand zone. CE bias.' },
  { time: '11:30', label: 'Trend Resumes', direction: 'BULLISH', confidence: 72, quality: 'A-', regime: 'bullish', description: 'Higher highs. Momentum confirms uptrend.' },
]

export function ReplayEngine() {
  const [playing, setPlaying] = useState(false)
  const [frame, setFrame] = useState(0)
  const [speed, setSpeed] = useState(1)
  const intervalRef = useRef<number | null>(null)
  const f = FAKE_HISTORY[frame]

  const tick = useCallback(() => {
    setFrame((prev) => (prev < FAKE_HISTORY.length - 1 ? prev + 1 : 0))
  }, [])

  useEffect(() => {
    if (playing) {
      intervalRef.current = window.setInterval(tick, 2000 / speed)
    }
    return () => {
      if (intervalRef.current) clearInterval(intervalRef.current)
    }
  }, [playing, speed, tick])

  const togglePlay = () => setPlaying((p) => !p)
  const reset = () => { setPlaying(false); setFrame(0) }
  const next = () => setFrame((f) => Math.min(f + 1, FAKE_HISTORY.length - 1))
  const prev = () => setFrame((f) => Math.max(f - 1, 0))

  const dirColor = f.direction === 'BULLISH' ? 'text-green-400' : f.direction === 'BEARISH' ? 'text-red-400' : 'text-yellow-400'

  return (
    <div className="h-full flex flex-col gap-3">
      {/* Timeline slider */}
      <div className="flex items-center gap-2">
        <span className="text-[9px] text-slate-500 font-mono w-12">{FAKE_HISTORY[frame].time}</span>
        <input
          type="range"
          min={0}
          max={FAKE_HISTORY.length - 1}
          value={frame}
          onChange={(e) => { setPlaying(false); setFrame(Number(e.target.value)) }}
          className="flex-1 h-1 appearance-none rounded-full bg-white/10 accent-blue-500 cursor-pointer"
        />
        <span className="text-[9px] text-slate-500 font-mono w-12 text-right">{frame + 1}/{FAKE_HISTORY.length}</span>
      </div>

      {/* Current frame card */}
      <div className={`rounded-lg border-2 p-3 ${
        f.direction === 'BULLISH' ? 'border-green-500/20 bg-green-950/10' :
        f.direction === 'BEARISH' ? 'border-red-500/20 bg-red-950/10' :
        'border-yellow-500/20 bg-yellow-950/10'
      }`}>
        <div className="flex items-center justify-between mb-1">
          <div className="text-[9px] font-bold tracking-widest text-slate-500 uppercase">{f.label}</div>
          <div className={`text-xs font-black font-mono ${dirColor}`}>{f.direction}</div>
        </div>
        <div className="text-[10px] text-slate-300">{f.description}</div>
        <div className="flex gap-3 mt-2 text-[9px]">
          <span className="text-slate-500">Confidence: <span className="font-bold font-mono text-slate-300">{f.confidence}%</span></span>
          <span className="text-slate-500">Quality: <span className={`font-bold font-mono ${
            f.quality.startsWith('A') ? 'text-green-400' : f.quality.startsWith('B') ? 'text-blue-400' : 'text-yellow-400'
          }`}>{f.quality}</span></span>
          <span className="text-slate-500">Regime: <span className="font-bold font-mono text-slate-300">{f.regime.replace(/_/g, ' ')}</span></span>
        </div>
      </div>

      {/* Speed + controls */}
      <div className="flex items-center justify-between mt-auto border-t border-white/5 pt-2">
        <div className="flex items-center gap-1">
          {[0.5, 1, 2, 4].map((s) => (
            <button
              key={s}
              onClick={() => setSpeed(s)}
              className={`px-2 py-0.5 rounded text-[9px] font-mono font-bold transition-all ${
                speed === s ? 'bg-blue-900/40 text-blue-300 border border-blue-500/20' : 'text-slate-500 hover:text-slate-300'
              }`}
            >
              {s}x
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1">
          <button onClick={reset} className="p-1.5 rounded text-slate-500 hover:text-white hover:bg-white/5 transition-all"><RotateCcw className="h-3.5 w-3.5" /></button>
          <button onClick={prev} className="p-1.5 rounded text-slate-500 hover:text-white hover:bg-white/5 transition-all"><SkipBack className="h-3.5 w-3.5" /></button>
          <button onClick={togglePlay} className={`p-2 rounded-full transition-all ${playing ? 'bg-blue-900/40 text-blue-300' : 'bg-white/10 text-white hover:bg-white/20'}`}>
            {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
          </button>
          <button onClick={next} className="p-1.5 rounded text-slate-500 hover:text-white hover:bg-white/5 transition-all"><SkipForward className="h-3.5 w-3.5" /></button>
        </div>
      </div>
    </div>
  )
}
