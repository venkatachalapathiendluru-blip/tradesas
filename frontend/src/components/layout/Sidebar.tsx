import { NavLink } from 'react-router-dom'
import { Activity, BarChart3, Brain, Gauge, Target, RotateCcw, Shield, History, Moon, LayoutDashboard, Crosshair, BookOpen, User, Database, Monitor } from 'lucide-react'

const LINKS = [
  { to: '/app/cockpit',      icon: LayoutDashboard, label: 'Trading OS' },
  { to: '/app/terminal',     icon: Monitor,         label: 'Trade Terminal' },
  { to: '/app/daily-setup',  icon: Gauge,           label: 'Daily Setup' },
  { to: '/app/signals',      icon: Activity,        label: 'Signals' },
  { to: '/app/decision',     icon: Target,          label: 'Trade Decision' },
  { to: '/app/option-chain', icon: BarChart3,       label: 'Option Chain' },
  { to: '/app/sniper',       icon: Crosshair,       label: 'Sniper Levels' },
  { to: '/app/reversals',    icon: RotateCcw,       label: 'Reversals' },
  { to: '/app/patterns',     icon: Brain,           label: 'Pattern AI' },
  { to: '/app/safety',       icon: Shield,          label: 'Safety Score' },
  { to: '/app/backtest',     icon: History,         label: 'Backtest' },
  { to: '/app/night-plan',   icon: Moon,            label: 'Night Plan' },
  { to: '/app/historical',   icon: Database,        label: 'Historical Data' },
]

export function Sidebar() {
  return (
    <aside className="hidden w-52 shrink-0 bg-[var(--sidebar)] border-r border-white/5 md:flex flex-col h-full overflow-y-auto">
      {/* Brand */}
      <div className="px-4 py-4 border-b border-white/5 relative overflow-hidden shrink-0">
        <div className="absolute inset-x-0 top-0 h-px gradient-accent opacity-60" />
        <div className="text-lg font-black text-white tracking-tight relative z-10">TradeAssist</div>
        <div className="text-[10px] text-[#8B5CF6] font-bold tracking-widest uppercase relative z-10">F&amp;O Intelligence</div>
      </div>

      {/* Nav links */}
      <nav className="flex-1 py-2 px-3 space-y-0.5">
        {LINKS.map(({ to, icon: Icon, label }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              `flex items-center gap-2.5 px-2 py-1.5 rounded-md text-[12px] font-medium transition-all no-underline cursor-pointer relative ${
                isActive
                  ? 'text-[#8B5CF6] bg-[#8B5CF6]/10 after:absolute after:left-0 after:top-1 after:bottom-1 after:w-0.5 after:rounded-full after:bg-[#8B5CF6]'
                  : 'text-slate-400 hover:bg-white/5 hover:text-slate-200'
              }`
            }
          >
            <Icon className="h-3.5 w-3.5" />
            {label}
          </NavLink>
        ))}

      </nav>

      {/* Bottom section */}
      <div className="border-t border-white/5 p-3 space-y-1 shrink-0">
        <a
          href="/guide/"
          className="flex items-center gap-2.5 px-2 py-1.5 rounded-md text-[12px] font-medium text-slate-500 hover:bg-white/5 hover:text-slate-300 transition-all no-underline"
        >
          <BookOpen className="h-3.5 w-3.5" />
          How to Use
        </a>
        <a
          href="/profile/"
          className="flex items-center gap-2.5 px-2 py-1.5 rounded-md text-[12px] font-medium text-slate-500 hover:bg-white/5 hover:text-slate-300 transition-all no-underline"
        >
          <User className="h-3.5 w-3.5" />
          Profile & Token
        </a>
      </div>
    </aside>
  )
}
