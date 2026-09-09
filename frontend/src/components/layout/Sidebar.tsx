import { NavLink } from 'react-router-dom'
import {
  Activity, BarChart3, Brain, Crosshair, Database, Gauge, History,
  LayoutDashboard, Moon, Monitor, Radar, RotateCcw, ShieldCheck, Sparkles,
  Target, UserRound, Workflow,
} from 'lucide-react'

type NavItem = { to: string; icon: typeof Activity; label: string; hint?: string }
type NavGroup = { label: string; items: NavItem[] }

const GROUPS: NavGroup[] = [
  {
    label: 'Command center',
    items: [
      { to: '/app/cockpit', icon: LayoutDashboard, label: 'Trading OS', hint: 'All desks in one view' },
      { to: '/app/terminal', icon: Monitor, label: 'Trade Terminal', hint: 'Execute and manage orders' },
      { to: '/app/daily-setup', icon: Gauge, label: 'Daily Setup', hint: 'Market plan and guardrails' },
    ],
  },
  {
    label: 'Signals & execution',
    items: [
      { to: '/app/signals', icon: Activity, label: 'Live Signals', hint: 'Real-time CE / PE calls' },
      { to: '/app/decision', icon: Target, label: 'Trade Decision', hint: 'Entry, stop and targets' },
      { to: '/app/option-chain', icon: BarChart3, label: 'Option Chain', hint: 'OI, Greeks and max pain' },
      { to: '/app/sniper', icon: Crosshair, label: 'Sniper Levels', hint: 'Precision levels' },
      { to: '/app/reversals', icon: RotateCcw, label: 'Reversals', hint: 'Turning-point setups' },
    ],
  },
  {
    label: 'Intelligence engines',
    items: [
      { to: '/app/patterns', icon: Brain, label: 'Pattern AI', hint: 'Structure and pattern scan' },
      { to: '/app/safety', icon: ShieldCheck, label: 'Safety Score', hint: 'Risk gates before entry' },
      { to: '/app/night-plan', icon: Moon, label: 'Night Plan', hint: 'Next-session preparation' },
      { to: '/app/historical', icon: Database, label: 'Historical Data', hint: 'Market archive' },
      { to: '/app/backtest', icon: History, label: 'Backtest Lab', hint: 'Validate a strategy' },
    ],
  },
]

function NavSection({ group }: { group: NavGroup }) {
  return (
    <section className="mb-5">
      <div className="px-3 mb-2 text-[9px] font-bold uppercase tracking-[0.18em] text-slate-600">{group.label}</div>
      <div className="space-y-0.5">
        {group.items.map(({ to, icon: Icon, label, hint }) => (
          <NavLink
            key={to}
            to={to}
            title={hint}
            className={({ isActive }) => `group flex items-center gap-3 px-3 py-2 rounded-lg text-[12px] font-semibold transition-all no-underline cursor-pointer relative ${
              isActive
                ? 'text-white bg-[#7C3AED]/15 shadow-[inset_3px_0_0_#8B5CF6,0_0_18px_rgba(124,58,237,.08)]'
                : 'text-slate-400 hover:bg-white/[0.045] hover:text-slate-200'
            }`}
          >
            {({ isActive }) => (
              <>
                <span className={`grid h-7 w-7 shrink-0 place-items-center rounded-md border ${isActive ? 'border-[#8B5CF6]/30 bg-[#8B5CF6]/15 text-[#A78BFA]' : 'border-white/[0.06] bg-white/[0.025] text-slate-500 group-hover:text-slate-300'}`}>
                  <Icon className="h-3.5 w-3.5" />
                </span>
                <span className="truncate">{label}</span>
                {isActive && <span className="ml-auto h-1.5 w-1.5 rounded-full bg-[#00D6A0] shadow-[0_0_8px_#00D6A0]" />}
              </>
            )}
          </NavLink>
        ))}
      </div>
    </section>
  )
}

export function Sidebar() {
  return (
    <aside className="hidden w-[252px] shrink-0 bg-[var(--sidebar)] border-r border-white/[0.07] md:flex flex-col h-full overflow-y-auto">
      <div className="relative border-b border-white/[0.07] px-5 py-5 shrink-0 overflow-hidden">
        <div className="absolute inset-x-0 top-0 h-px gradient-accent opacity-80" />
        <div className="flex items-center gap-3">
          <div className="grid h-9 w-9 place-items-center rounded-xl border border-[#8B5CF6]/40 bg-[#10102B] text-[#A78BFA] shadow-[0_0_22px_rgba(139,92,246,.22)]"><Sparkles className="h-4 w-4" /></div>
          <div>
            <div className="text-[15px] font-black tracking-tight text-white">TradeAssist <span className="text-[#A78BFA]">Pro</span></div>
            <div className="mt-0.5 text-[9px] font-bold uppercase tracking-[0.2em] text-[#00C896]">F&amp;O intelligence</div>
          </div>
        </div>
        <div className="mt-4 flex items-center justify-between rounded-lg border border-[#00C896]/15 bg-[#00C896]/[0.05] px-3 py-2">
          <div className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-wider text-[#00C896]"><span className="h-1.5 w-1.5 rounded-full bg-[#00C896] live-pulse" /> Engine online</div>
          <span className="font-mono text-[9px] text-slate-500">v2.0</span>
        </div>
      </div>
      <nav className="flex-1 px-3 py-5">{GROUPS.map((group) => <NavSection key={group.label} group={group} />)}</nav>
      <div className="border-t border-white/[0.07] p-3 shrink-0">
        <div className="mb-2 px-3 text-[9px] font-bold uppercase tracking-[0.18em] text-slate-600">Workspace</div>
        <div className="grid grid-cols-2 gap-1.5">
          <a href="/profile/" className="flex items-center gap-2 rounded-lg border border-white/[0.06] px-2.5 py-2 text-[10px] font-semibold text-slate-500 no-underline hover:border-white/15 hover:text-slate-300"><UserRound className="h-3.5 w-3.5" />Profile</a>
          <a href="/guide/" className="flex items-center gap-2 rounded-lg border border-white/[0.06] px-2.5 py-2 text-[10px] font-semibold text-slate-500 no-underline hover:border-white/15 hover:text-slate-300"><Workflow className="h-3.5 w-3.5" />Guide</a>
        </div>
        <div className="mt-2 flex items-center justify-between px-2 text-[9px] text-slate-600"><span className="flex items-center gap-1.5"><Radar className="h-3 w-3" /> Data feed</span><span className="text-[#00C896]">READY</span></div>
      </div>
    </aside>
  )
}
