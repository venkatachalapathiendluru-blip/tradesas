import { NavLink } from 'react-router-dom'
import { useStore } from '../../store'
import { ExpiryStrip } from '../trading/ExpiryBadge'

const LINKS = [
  { to: '/app/signals',       icon: '⚡', label: 'Signals' },
  { to: '/app/daily-setup',   icon: '🖥', label: 'Daily Setup' },
  { to: '/app/decision',      icon: '🎯', label: 'Trade Decision' },
  { to: '/app/option-chain',  icon: '📊', label: 'Option Chain' },
  { to: '/app/sniper',        icon: '🔭', label: 'Sniper' },
  { to: '/app/reversals',     icon: '🔄', label: 'Reversals' },
  { to: '/app/safety',        icon: '🛡', label: 'Safety Score' },
  { to: '/app/backtest',      icon: '📈', label: 'Backtest' },
  { to: '/app/night-plan',    icon: '🌙', label: 'Night Plan' },
  { to: '/app/patterns',      icon: '🧠', label: 'Pattern AI' },
]

export function Sidebar() {
  const { toggleTheme, theme } = useStore()

  return (
    <aside className="w-56 shrink-0 bg-[var(--sidebar)] border-r border-white/5 flex flex-col h-full overflow-y-auto">
      {/* Brand */}
      <div className="px-4 py-4 border-b border-white/5">
        <div className="text-lg font-black text-white tracking-tight">TradeAssist</div>
        <div className="text-[10px] text-blue-400 font-bold tracking-widest uppercase">F&amp;O Intelligence</div>
      </div>

      {/* Nav */}
      <nav className="flex-1 py-2 space-y-0.5 px-2">
        {LINKS.map(({ to, icon, label }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              `flex items-center gap-2.5 px-3 py-2 rounded-lg text-[13px] font-medium transition-all no-underline ${
                isActive
                  ? 'bg-blue-900/30 text-blue-300 border-l-2 border-blue-500'
                  : 'text-slate-400 hover:bg-white/5 hover:text-slate-200'
              }`
            }
          >
            <span className="text-base">{icon}</span>
            {label}
          </NavLink>
        ))}
      </nav>

      {/* Expiry strip */}
      <div className="px-3 pb-2">
        <ExpiryStrip />
      </div>

      {/* Theme toggle */}
      <div className="border-t border-white/5 p-3">
        <button
          onClick={toggleTheme}
          className="w-full text-[11px] text-slate-500 hover:text-slate-300 transition-colors flex items-center justify-center gap-2"
        >
          {theme === 'dark' ? '☀️ Light mode' : '🌙 Dark mode'}
        </button>
      </div>
    </aside>
  )
}
