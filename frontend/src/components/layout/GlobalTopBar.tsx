import { useRealtime } from '../../api/realtime'
import { useStore } from '../../store'
import { Bell, Command, Plus, Settings2 } from 'lucide-react'

const INDICES = ['NIFTY', 'SENSEX'] as const

const SESSION_MAP: Record<string, string> = {
  '09:15': 'OPEN DRIVE', '09:30': 'OPEN DRIVE', '10:00': 'MIDDAY',
  '11:00': 'MIDDAY', '12:00': 'MIDDAY', '13:00': 'MIDDAY',
  '14:00': 'POWER HOUR', '14:30': 'POWER HOUR', '15:00': 'CLOSING',
  '15:15': 'CLOSING', '15:30': 'POST CLOSE',
}

function getSession(): string {
  const h = new Date().getHours()
  const m = new Date().getMinutes()
  const t = `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`
  if (h < 9 || (h === 9 && m < 15)) return 'PRE MARKET'
  if (h >= 15 && m > 30) return 'POST CLOSE'
  if (h > 15 || (h === 15 && m > 15)) return 'CLOSED'
  for (const [k, v] of Object.entries(SESSION_MAP)) {
    if (t >= k) return v
  }
  return 'OPEN DRIVE'
}

function MarketSwitcher() {
  const current = useStore((s) => s.index)
  const setIndex = useStore((s) => s.setIndex)
  return (
    <div className="flex items-center gap-0.5 bg-black/50 rounded-[10px] p-0.5 border border-white/5">
      {INDICES.map((i) => (
        <button
          key={i}
          onClick={() => setIndex(i)}
          className={`px-4 py-1.5 rounded-[8px] text-[11px] font-bold font-mono transition-all duration-200 ${
            current === i
              ? 'bg-[#8B5CF6]/15 text-[#8B5CF6] shadow-[0_0_16px_rgba(139,92,246,.15)] border border-[#8B5CF6]/25'
              : 'text-slate-500 hover:text-slate-300 hover:bg-white/5'
          }`}
        >
          {i}
        </button>
      ))}
      <button
        className="px-3 py-1.5 rounded-[8px] text-[10px] font-bold font-mono text-slate-600 border border-transparent cursor-not-allowed"
      >
        FIN
      </button>
    </div>
  )
}

function TopBarSegment({ label, value, color }: { label: string; value: string; color?: string }) {
  return (
    <div className="flex items-center gap-1.5 px-3 py-1.5 rounded-[8px] bg-black/40 border border-white/5 min-w-0">
      <span className="text-[9px] font-bold tracking-widest text-slate-600 uppercase shrink-0">{label}</span>
      <span className={`text-[11px] font-bold font-mono truncate ${color || 'text-[#E5E7EB]'}`}>{value}</span>
    </div>
  )
}

export function GlobalTopBar() {
  const { data } = useRealtime()
  const index = useStore((s) => s.index)
  const sig = data?.signal
  const isLive = data?.status === 'live'
  const isClosed = data?.status === 'closed'
  const session = getSession()

  const action = sig?.trade_permission === 'BUY_CE' ? 'BUY CE' : sig?.trade_permission === 'BUY_PE' ? 'BUY PE' : sig?.trade_permission === 'AVOID' ? 'AVOID' : 'WAIT'
  const actionColor = action === 'BUY CE' ? 'text-[#00C896]' : action === 'BUY PE' ? 'text-[#FF4D6D]' : action === 'AVOID' ? 'text-[#FF7A00]' : 'text-[#F59E0B]'
  const grade = sig?.quality_grade || '—'
  const gradeColor = grade.startsWith('A') ? 'text-[#00C896]' : grade === 'B' ? 'text-blue-400' : grade === 'C' ? 'text-[#F59E0B]' : 'text-[#FF4D6D]'
  const risk = sig?.risk_level || '—'
  const riskColor = risk === 'LOW' ? 'text-[#00C896]' : risk === 'HIGH' ? 'text-[#FF4D6D]' : 'text-[#F59E0B]'
  const regime = sig?.regime_label || sig?.market_regime?.replace(/_/g, ' ') || '—'

  return (
    <div className="h-[68px] shrink-0 bg-[var(--topbar)] border-b border-white/5 flex items-center px-5 gap-3 relative z-30">
      <div className="absolute inset-x-0 bottom-0 h-px gradient-accent opacity-25" />

      {/* Brand */}
      <div className="flex items-center gap-3 shrink-0 mr-1">
        <div className="grid h-8 w-8 place-items-center rounded-lg border border-[#8B5CF6]/30 bg-[#8B5CF6]/10 text-xs font-black text-[#A78BFA]">TA</div>
        <div className="w-px h-7 bg-white/5" />
      </div>

      {/* Market Switcher */}
      <div className="hidden lg:block text-[9px] font-bold uppercase tracking-[0.18em] text-slate-600">Market</div>
      <MarketSwitcher />

      <div className="w-px h-7 bg-white/5 shrink-0" />

      {/* Market State */}
      <TopBarSegment label="State" value={regime} color={
        regime.includes('Bull') ? 'text-[#00C896]' : regime.includes('Bear') || regime.includes('Panic') ? 'text-[#FF4D6D]' : 'text-slate-300'
      } />

      {/* Primary Action */}
      <TopBarSegment label="Action" value={action} color={actionColor} />

      {/* Grade */}
      <TopBarSegment label="Grade" value={grade} color={gradeColor} />

      {/* Risk */}
      <TopBarSegment label="Risk" value={risk} color={riskColor} />

      {/* Session */}
      <TopBarSegment label="Session" value={session} color={session === 'CLOSED' ? 'text-red-400' : 'text-blue-300'} />

      {/* Spacer */}
      <div className="flex-1" />

      <button title="Command center" className="hidden xl:flex items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.025] px-3 py-2 text-[10px] font-bold text-slate-500 hover:text-slate-200"><Command className="h-3.5 w-3.5" />⌘K</button>
      <button title="Notifications" className="grid h-8 w-8 place-items-center rounded-lg border border-white/[0.07] text-slate-500 hover:bg-white/5 hover:text-slate-200"><Bell className="h-3.5 w-3.5" /></button>
      <button title="Workspace settings" className="grid h-8 w-8 place-items-center rounded-lg border border-white/[0.07] text-slate-500 hover:bg-white/5 hover:text-slate-200"><Settings2 className="h-3.5 w-3.5" /></button>

      {/* Live Status */}
      <div className={`flex items-center gap-2 px-3 py-1.5 rounded-[8px] ${
        isLive ? 'bg-[#00C896]/10 border border-[#00C896]/15 glow-buy' : 'bg-black/40 border border-white/5'
      }`}>
        <div className={`w-2 h-2 rounded-full ${isLive ? 'bg-[#00C896] live-pulse' : isClosed ? 'bg-slate-600' : 'bg-[#F59E0B]'}`} />
        <div>
          <div className={`text-[9px] font-bold tracking-widest uppercase ${isLive ? 'text-[#00C896]' : 'text-slate-500'}`}>
            {isLive ? 'LIVE' : isClosed ? 'CLOSED' : 'WARMUP'}
          </div>
          {data?.ms && <div className="text-[8px] font-mono text-slate-600">{data.ms}ms</div>}
        </div>
      </div>

      {/* Spot price */}
      {data?.spot && (
        <div className="text-right shrink-0 px-2">
          <div className="text-label text-slate-600">{index}</div>
          <div className="text-sm font-black font-mono text-[#E5E7EB]">₹{data.spot.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</div>
        </div>
      )}
      <button title="Add a watchlist item" className="hidden md:grid h-8 w-8 place-items-center rounded-lg bg-[#8B5CF6] text-white shadow-[0_0_18px_rgba(139,92,246,.25)] hover:bg-[#7C3AED]"><Plus className="h-4 w-4" /></button>
    </div>
  )
}
