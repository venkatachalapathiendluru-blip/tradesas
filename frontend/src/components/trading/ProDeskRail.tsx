import { Bookmark, Download, Lock, NotebookPen, Star } from 'lucide-react'

const ITEMS = [
  { label: 'Saved Watchlists', icon: Star, state: 'Pro' },
  { label: 'Favorite Setups', icon: Bookmark, state: 'Pro' },
  { label: 'Trade Journal', icon: NotebookPen, state: 'Pro' },
  { label: 'Daily Report', icon: Download, state: 'Pro' },
]

export function ProDeskRail() {
  return (
    <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
      {ITEMS.map(({ label, icon: Icon, state }) => (
        <button
          key={label}
          className="flex items-center justify-between rounded-lg border border-white/10 bg-[var(--bg-panel)] px-3 py-2 text-left text-xs text-slate-300 transition hover:border-blue-300/30 hover:text-white"
        >
          <span className="flex items-center gap-2">
            <Icon className="h-4 w-4 text-blue-300" />
            {label}
          </span>
          <span className="flex items-center gap-1 rounded bg-black/30 px-1.5 py-0.5 text-[9px] font-black uppercase tracking-wider text-slate-400">
            <Lock className="h-3 w-3" />
            {state}
          </span>
        </button>
      ))}
    </div>
  )
}
