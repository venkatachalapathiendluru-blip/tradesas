import { Activity, BarChart3, LayoutDashboard, Target, Shield, Monitor } from 'lucide-react'
import { NavLink } from 'react-router-dom'

const LINKS = [
  { to: '/app/cockpit',      icon: LayoutDashboard, label: 'OS' },
  { to: '/app/terminal',     icon: Monitor,         label: 'Terminal' },
  { to: '/app/daily-setup',  icon: Target,          label: 'Setup' },
  { to: '/app/option-chain', icon: BarChart3,       label: 'Chain' },
  { to: '/app/signals',      icon: Activity,        label: 'Signals' },
  { to: '/app/safety',       icon: Shield,          label: 'Safety' },
]

export function MobileNav() {
  return (
    <nav className="grid grid-cols-6 border-t border-white/5 bg-[var(--sidebar)] md:hidden">
      {LINKS.map(({ to, icon: Icon, label }) => (
        <NavLink
          key={to}
          to={to}
          className={({ isActive }) =>
            `flex flex-col items-center gap-0.5 px-1 py-1.5 text-[9px] font-bold tracking-tight no-underline cursor-pointer transition-all ${
              isActive
                ? 'text-[#8B5CF6] bg-[#8B5CF6]/10 border-t-2 border-[#8B5CF6] -mt-px'
                : 'text-slate-500 border-t-2 border-transparent hover:text-slate-300'
            }`
          }
        >
          <Icon className="h-4 w-4" />
          {label}
        </NavLink>
      ))}
    </nav>
  )
}
