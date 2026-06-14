import { type ReactNode, Suspense } from 'react'
import { GripVertical, Loader2 } from 'lucide-react'
import { useWidgetStore } from '../../store/widgetStore'

interface Props {
  id: string
  title: string
  error?: string | null
  children: ReactNode
  actions?: ReactNode
}

export function WidgetShell({ id, title, error, children, actions }: Props) {
  const editMode = useWidgetStore((s) => s.editMode)

  return (
    <div
      data-widget-id={id}
      className={`group relative flex flex-col overflow-hidden rounded-[10px] border transition-all ${
        error
          ? 'border-red-500/20 bg-red-950/10'
          : 'border border-[rgba(148,163,184,.08)] bg-[var(--bg-panel)] shadow-[0_0_0_1px_rgba(255,255,255,.02),0_10px_30px_rgba(0,0,0,.35)]'
      } ${editMode ? 'ring-1 ring-[#8B5CF6]/30' : ''}`}
    >
      <div className="radial-overlay" />
      {/* Title bar */}
      <div className={`relative z-10 flex items-center justify-between px-3 py-2 border-b shrink-0 ${
        error ? 'border-red-500/10' : 'border-white/5'
      }`}>
        <div className="flex items-center gap-2">
          {editMode && (
            <GripVertical className="h-3.5 w-3.5 text-slate-500 cursor-grab active:cursor-grabbing" />
          )}
          <span className={`text-[10px] font-bold tracking-widest uppercase ${
            error ? 'text-red-400' : 'text-slate-400'
          }`}>{title}</span>
        </div>
        {actions && <div className="flex items-center gap-1">{actions}</div>}
      </div>

      {/* Body */}
      <div className="relative z-10 flex-1 p-3 min-h-0 overflow-auto">
        {error ? (
          <div className="flex flex-col items-center justify-center h-full gap-2 text-slate-500">
            <span className="text-xs">{error}</span>
          </div>
        ) : (
          <Suspense
            fallback={
              <div className="flex items-center justify-center h-full">
                <Loader2 className="h-5 w-5 animate-spin text-slate-500" />
              </div>
            }
          >
            {children}
          </Suspense>
        )}
      </div>
    </div>
  )
}

export function WidgetErrorFallback() {
  return (
    <div className="flex flex-col items-center justify-center h-full gap-2 text-slate-500 py-8">
      <div className="text-xs">Widget failed to load</div>
    </div>
  )
}
