import { useState, useRef, useEffect } from 'react'
import { useRealtime } from '../../api/realtime'
import { Brain, MessageSquare, X, Send } from 'lucide-react'

interface Message {
  role: 'assistant' | 'user'
  text: string
  time: string
}

function generateResponse(sig: any, mode: string): string {
  if (!sig) return 'Cache warming — waiting for live market data.'
  const hasBlockers = (sig.safety_blockers?.length ?? 0) > 0
  const dir = sig.direction === 'CE' ? 'BULLISH' : sig.direction === 'PE' ? 'BEARISH' : 'NEUTRAL'
  const confidence = sig.confidence ?? 0

  if (hasBlockers) {
    const blocker = sig.safety_blockers[0]
    return `⚠️ Safety blocker active: "${blocker}". Capital protection is advised. ${mode === 'aggressive' ? 'Wait for blocker to clear before considering entry.' : 'No trade recommended until conditions improve.'}`
  }
  if (dir === 'NEUTRAL' || confidence < 40) {
    return `Market lacks clear conviction (${confidence.toFixed(0)}% confidence). Best action: wait. ${mode === 'scalper' ? 'Look for quick mean reversion if structure aligns.' : 'No structural edge — patience is the trade.'}`
  }
  if (confidence >= 70) {
    return `✅ High-confidence ${dir} setup detected (${confidence.toFixed(0)}% confidence). ${sig.quality_grade || ''} grade. Entry range: ₹${sig.entry_lo ?? 'N/A'}–${sig.entry_hi ?? 'N/A'}. ${mode === 'scalper' ? 'Quick execution window — be ready.' : mode === 'conservative' ? 'Half-size recommended until first target confirms.' : 'Full setup is active. Manage risk.'}`
  }
  return `${dir} bias forming at ${confidence.toFixed(0)}% confidence. ${mode === 'conservative' ? 'Wait for higher confidence before committing capital.' : 'Setup is developing — prepare but do not force entry.'}`
}

export function AutoAssistant() {
  const { data } = useRealtime()
  const sig = data?.signal
  const [open, setOpen] = useState(false)
  const [mode, setMode] = useState<'conservative' | 'aggressive' | 'scalper' | 'positional'>('conservative')
  const [messages, setMessages] = useState<Message[]>([{ role: 'assistant', text: generateResponse(sig, 'conservative'), time: new Date().toLocaleTimeString() }])
  const [input, setInput] = useState('')
  const [modeOpen, setModeOpen] = useState(false)
  const endRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (data?.signal) {
      setMessages((prev) => {
        const last = prev[prev.length - 1]
        const newResp = generateResponse(data.signal, mode)
        if (last?.role === 'assistant' && last.text === newResp) return prev
        return [...prev, { role: 'assistant', text: newResp, time: new Date().toLocaleTimeString() }]
      })
    }
  }, [data?.signal, mode])

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages])

  const send = () => {
    if (!input.trim()) return
    setMessages((prev) => [...prev, { role: 'user', text: input.trim(), time: new Date().toLocaleTimeString() }])
    setTimeout(() => {
      const resp = generateResponse(sig, mode)
      setMessages((prev) => [...prev, { role: 'assistant', text: resp, time: new Date().toLocaleTimeString() }])
    }, 600)
    setInput('')
  }

  return (
    <>
      {/* Floating button */}
      {!open && (
        <button
          onClick={() => setOpen(true)}
          className="fixed bottom-20 right-4 z-50 w-12 h-12 rounded-full bg-gradient-to-br from-blue-500 to-purple-600 flex items-center justify-center shadow-lg hover:shadow-xl transition-all md:bottom-6"
        >
          <MessageSquare className="h-5 w-5 text-white" />
        </button>
      )}

      {/* Panel */}
      {open && (
        <div className="fixed bottom-4 right-4 z-50 w-80 md:w-96 rounded-xl border border-white/10 bg-[var(--sidebar)] shadow-2xl flex flex-col max-h-[70vh]">
          {/* Header */}
          <div className="flex items-center justify-between px-3 py-2.5 border-b border-white/10">
            <div className="flex items-center gap-2">
              <Brain className="h-4 w-4 text-blue-400" />
              <span className="text-xs font-bold text-white">AI Assistant</span>
            </div>
            <div className="flex items-center gap-1">
              {/* Mode selector */}
              <div className="relative">
                <button
                  onClick={() => setModeOpen(!modeOpen)}
                  className="px-2 py-0.5 rounded text-[9px] font-bold bg-blue-900/30 text-blue-300 border border-blue-500/20"
                >
                  {mode}
                </button>
                {modeOpen && (
                  <div className="absolute right-0 top-full mt-1 w-32 rounded-lg border border-white/10 bg-[var(--sidebar)] shadow-xl z-50">
                    {(['conservative', 'aggressive', 'scalper', 'positional'] as const).map((m) => (
                      <button key={m} onClick={() => { setMode(m); setModeOpen(false) }} className={`w-full text-left px-3 py-1.5 text-[10px] ${mode === m ? 'text-blue-300 bg-blue-900/20' : 'text-slate-400 hover:text-white'} transition-all`}>
                        {m}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <button onClick={() => setOpen(false)} className="p-1 text-slate-500 hover:text-white"><X className="h-3.5 w-3.5" /></button>
            </div>
          </div>

          {/* Messages */}
          <div className="flex-1 overflow-y-auto p-3 space-y-2 min-h-[200px]">
            {messages.map((m, i) => (
              <div key={i} className={`flex ${m.role === 'assistant' ? 'justify-start' : 'justify-end'}`}>
                <div className={`max-w-[85%] rounded-xl px-3 py-2 text-[10px] leading-relaxed ${
                  m.role === 'assistant' ? 'bg-blue-950/20 border border-blue-500/10 text-slate-200' : 'bg-blue-900/30 text-blue-200'
                }`}>
                  {m.text}
                  <div className="text-[8px] text-slate-600 mt-1">{m.time}</div>
                </div>
              </div>
            ))}
            <div ref={endRef} />
          </div>

          {/* Input */}
          <div className="border-t border-white/10 p-2 flex items-center gap-2">
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && send()}
              placeholder="Ask about the setup..."
              className="flex-1 bg-black/30 border border-white/10 rounded-lg px-3 py-1.5 text-[11px] text-white placeholder-slate-600 outline-none focus:border-blue-500/30"
            />
            <button onClick={send} className="p-1.5 rounded-lg bg-blue-900/30 text-blue-300 hover:bg-blue-900/50 transition-all">
              <Send className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}
    </>
  )
}
