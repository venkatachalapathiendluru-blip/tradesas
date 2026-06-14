import { Plus, X, LayoutGrid } from 'lucide-react'
import { WidgetGrid, gridClass, WidgetShell, AICmdCenter, MarketRegimeWidget, InstLevelsWidget, SmartMoneyFlowWidget, OptionFlowWidget, ExecQualityWidget, PsychAIWidget, ReplayEngine, PerfAnalyticsWidget, PredictiveAIWidget, AutoAssistant } from '../components/widgets'
import { PrimaryExecutionCard } from '../components/trading/PrimaryExecutionCard'
import { useWidgetStore, type WidgetConfig } from '../store/widgetStore'

const WIDGET_MAP: Record<string, { comp: React.ComponentType }> = {
  'ai-cmd-center': { comp: AICmdCenter },
  'market-regime':  { comp: MarketRegimeWidget },
  'inst-levels':    { comp: InstLevelsWidget },
  'smart-money':    { comp: SmartMoneyFlowWidget },
  'option-flow':    { comp: OptionFlowWidget },
  'exec-quality':   { comp: ExecQualityWidget },
  'psychology':     { comp: PsychAIWidget },
  'replay-engine':  { comp: ReplayEngine },
  'perf-analytics': { comp: PerfAnalyticsWidget },
  'predictive-ai':  { comp: PredictiveAIWidget },
}

export function TradingCockpit() {
  const { editMode, toggleEditMode, toggleWidget, widgets } = useWidgetStore()

  return (
    <div className="flex flex-col h-full">
      {/* Cockpit header — minimal */}
      <div className="shrink-0 px-4 py-3 border-b border-white/5 flex items-center justify-between">
        <div>
          <div className="text-label text-slate-500">Widget OS</div>
          <div className="text-section-title text-white">Execution Cockpit</div>
        </div>
        <div className="flex items-center gap-2">
          <div className="relative group">
            <button className="flex items-center gap-1 px-3 py-1.5 rounded-[8px] text-[10px] font-bold text-slate-400 hover:text-white hover:bg-white/5 transition-all border border-white/5">
              <Plus className="h-3 w-3" /> Add Widget
            </button>
            <div className="absolute right-0 top-full mt-1 w-48 rounded-[10px] border border-white/5 bg-[var(--sidebar)] shadow-xl opacity-0 invisible group-hover:opacity-100 group-hover:visible transition-all z-50 card">
              <div className="p-2 space-y-0.5">
                {widgets.filter((w) => !w.visible).map((w) => (
                  <button
                    key={w.id}
                    onClick={() => toggleWidget(w.id)}
                    className="w-full text-left px-3 py-1.5 rounded-[6px] text-xs text-slate-400 hover:text-white hover:bg-white/5 transition-all"
                  >
                    + {w.title}
                  </button>
                ))}
                {widgets.filter((w) => !w.visible).length === 0 && (
                  <div className="px-3 py-4 text-center text-[10px] text-slate-600">All widgets active</div>
                )}
              </div>
            </div>
          </div>
          <button
            onClick={toggleEditMode}
            className={`flex items-center gap-1 px-3 py-1.5 rounded-[8px] text-[10px] font-bold transition-all border ${
              editMode ? 'bg-[#8B5CF6]/15 text-[#8B5CF6] border-[#8B5CF6]/25' : 'text-slate-400 hover:text-white hover:bg-white/5 border-white/5'
            }`}
          >
            <LayoutGrid className="h-3 w-3" /> {editMode ? 'Done' : 'Edit'}
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-3 md:p-4">
        <div className="mx-auto max-w-7xl space-y-3">
          {/* PRIMARY EXECUTION CARD — always on top, always visible */}
          <PrimaryExecutionCard />

          {/* WIDGET GRID — secondary content below */}
          <WidgetGrid>
            {(visible) => (
              <div className="grid grid-cols-1 md:grid-cols-4 gap-3 auto-rows-min">
                {visible.map((w: WidgetConfig) => {
                  const def = WIDGET_MAP[w.id]
                  if (!def) return null
                  const Comp = def.comp
                  return (
                    <div key={w.id} className={gridClass(w.colSpan, w.rowSpan)}>
                      <WidgetShell
                        id={w.id}
                        title={w.title}
                        actions={
                          editMode ? (
                            <button
                              onClick={() => toggleWidget(w.id)}
                              className="text-slate-500 hover:text-red-400 transition-colors"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          ) : undefined
                        }
                      >
                        <Comp />
                      </WidgetShell>
                    </div>
                  )
                })}
              </div>
            )}
          </WidgetGrid>
        </div>
      </div>

      {/* Floating AI Assistant */}
      <AutoAssistant />
    </div>
  )
}
