import { useState, useCallback } from 'react'
import { useRealtime } from '../../api/realtime'
import { Volume2, VolumeX, Mic, Brain } from 'lucide-react'

const VOICE_LINES: Record<string, string[]> = {
  bullish: [
    'Bullish bias detected. Smart money is accumulating. Consider call setups with defined risk.',
    'Momentum is building in the direction of the trend. Quality setups have clear risk-reward.',
    'The market is expressing confidence on the upside. Let the trade come to you.',
  ],
  bearish: [
    'Bearish pressure confirmed. Smart money distribution in progress. Put side has an edge.',
    'Selling pressure is dominant. Avoid buying dips until structure changes.',
    'Institutional selling detected. Patience is your edge while the trend resolves.',
  ],
  trap: [
    'Trap environment active. Smart money is fading the obvious move. Caution advised.',
    'What looks like a breakout may be a trap. Wait for confirmation before acting.',
    'Retail is being trapped at the extremes. Let the fake move play out.',
  ],
  caution: [
    'Caution mode. The market lacks clear directional conviction. Reduce trade size.',
    'Choppy conditions favor the patient. Overtrading is the biggest risk right now.',
    'Capital protection first. Wait for high-probability structure to emerge.',
  ],
  blocked: [
    'No actionable setup. Capital preservation is the correct decision.',
    'Safety conditions active. The best trade today may be no trade at all.',
    'Market conditions do not support high-confidence execution. Stay on the sidelines.',
  ],
}

function getVoiceLine(sig: any): string {
  if (!sig) return VOICE_LINES.blocked[Math.floor(Math.random() * VOICE_LINES.blocked.length)]
  const hasBlockers = (sig.safety_blockers?.length ?? 0) > 0
  const trapActive = String((sig.smart_money as any)?.direction ?? '') === 'TRAP'
  if (hasBlockers || sig.trade_permission === 'AVOID') return VOICE_LINES.blocked[Math.floor(Math.random() * VOICE_LINES.blocked.length)]
  if (trapActive) return VOICE_LINES.trap[Math.floor(Math.random() * VOICE_LINES.trap.length)]
  if (sig.direction === 'CE' && (sig.confidence ?? 0) > 50) return VOICE_LINES.bullish[Math.floor(Math.random() * VOICE_LINES.bullish.length)]
  if (sig.direction === 'PE' && (sig.confidence ?? 0) > 50) return VOICE_LINES.bearish[Math.floor(Math.random() * VOICE_LINES.bearish.length)]
  return VOICE_LINES.caution[Math.floor(Math.random() * VOICE_LINES.caution.length)]
}

export function VoiceAIWidget() {
  const { data } = useRealtime()
  const sig = data?.signal
  const [muted, setMuted] = useState(true)
  const [listening, setListening] = useState(false)
  const [lineIndex, setLineIndex] = useState(0)

  const lines = getVoiceLine(sig)
  const currentLine = [lines, VOICE_LINES.caution[0], VOICE_LINES.bullish[0]][lineIndex % 3]

  const speak = useCallback((text: string) => {
    if (muted || !('speechSynthesis' in window)) return
    window.speechSynthesis.cancel()
    const utterance = new SpeechSynthesisUtterance(text)
    utterance.rate = 0.9
    utterance.pitch = 1.0
    window.speechSynthesis.speak(utterance)
  }, [muted])

  const cycleLine = () => {
    const next = (lineIndex + 1) % 3
    setLineIndex(next)
    const text = [lines, VOICE_LINES.caution[0], VOICE_LINES.bullish[0]][next]
    speak(text)
  }

  return (
    <div className="h-full flex flex-col gap-3">
      {/* AI Voice card */}
      <div className="rounded-lg bg-gradient-to-r from-blue-950/20 to-purple-950/20 border border-blue-500/10 p-3 flex-1 flex flex-col">
        <div className="flex items-center gap-2 mb-2">
          <Brain className="h-4 w-4 text-blue-400" />
          <span className="text-[9px] font-bold tracking-widest text-blue-400 uppercase">AI Voice</span>
          <div className="flex items-center gap-1 ml-auto">
            <span className={`w-1.5 h-1.5 rounded-full ${listening ? 'bg-green-400 animate-pulse' : 'bg-slate-600'}`} />
            <span className="text-[8px] text-slate-500">{listening ? 'Listening' : 'Standby'}</span>
          </div>
        </div>

        <div className="flex-1 flex items-center justify-center">
          <div className="text-center">
            <div className={`relative inline-flex mb-3 ${!muted && listening ? 'animate-pulse' : ''}`}>
              <div className={`w-16 h-16 rounded-full flex items-center justify-center border-2 ${
                listening ? 'border-blue-400 bg-blue-950/30' : 'border-white/10 bg-white/5'
              }`}>
                {listening ? <Mic className="h-6 w-6 text-blue-400" /> : <Volume2 className="h-6 w-6 text-slate-400" />}
              </div>
            </div>
            <p className="text-[11px] text-slate-300 leading-relaxed max-w-xs">{currentLine}</p>
          </div>
        </div>
      </div>

      {/* Controls */}
      <div className="flex items-center justify-between border-t border-white/5 pt-2">
        <div className="flex items-center gap-2">
          <button
            onClick={() => setMuted(!muted)}
            className={`p-2 rounded-lg transition-all ${muted ? 'text-slate-500 hover:text-white' : 'text-blue-400 bg-blue-900/20'}`}
          >
            {muted ? <VolumeX className="h-4 w-4" /> : <Volume2 className="h-4 w-4" />}
          </button>
          <button
            onClick={() => setListening(!listening)}
            className={`p-2 rounded-lg transition-all ${listening ? 'text-green-400 bg-green-900/20 border border-green-500/20' : 'text-slate-500 hover:text-white'}`}
          >
            <Mic className="h-4 w-4" />
          </button>
        </div>
        <button
          onClick={cycleLine}
          className="px-3 py-1.5 rounded-lg text-[10px] font-bold text-slate-400 hover:text-white hover:bg-white/5 transition-all"
        >
          New insight
        </button>
      </div>
    </div>
  )
}
