import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export interface WidgetConfig {
  id: string
  title: string
  colSpan: 1 | 2 | 3 | 4
  rowSpan: 1 | 2 | 3
  visible: boolean
  settings: Record<string, unknown>
}

interface WidgetStore {
  widgets: WidgetConfig[]
  editMode: boolean
  toggleEditMode: () => void
  toggleWidget: (id: string) => void
  setWidgetSpan: (id: string, colSpan: 1 | 2 | 3 | 4, rowSpan: 1 | 2 | 3) => void
  updateSettings: (id: string, patch: Record<string, unknown>) => void
  resetLayout: () => void
}

const DEFAULT_WIDGETS: WidgetConfig[] = [
  { id: 'ai-cmd-center',  title: 'AI Command Center',     colSpan: 2, rowSpan: 2, visible: true, settings: {} },
  { id: 'market-regime',   title: 'Market Regime Engine',  colSpan: 2, rowSpan: 1, visible: true, settings: {} },
  { id: 'inst-levels',     title: 'Institutional Levels',  colSpan: 2, rowSpan: 1, visible: true, settings: {} },
  { id: 'chart-sync',      title: 'Chart Sync',            colSpan: 4, rowSpan: 1, visible: true, settings: {} },
  { id: 'smart-money',     title: 'Smart Money Flow',      colSpan: 2, rowSpan: 1, visible: true, settings: {} },
  { id: 'option-flow',     title: 'Option Flow',           colSpan: 2, rowSpan: 1, visible: true, settings: {} },
  { id: 'exec-quality',    title: 'Execution Quality',     colSpan: 2, rowSpan: 1, visible: true, settings: {} },
  { id: 'replay-engine',   title: 'AI Replay Lab',         colSpan: 2, rowSpan: 1, visible: false, settings: {} },
  { id: 'psychology',      title: 'Trader Psychology',     colSpan: 2, rowSpan: 1, visible: true, settings: {} },
  { id: 'perf-analytics',  title: 'Performance Analytics',  colSpan: 2, rowSpan: 1, visible: true, settings: {} },
  { id: 'voice-ai',        title: 'Voice AI Mode',          colSpan: 1, rowSpan: 1, visible: false, settings: {} },
  { id: 'predictive-ai',   title: 'Predictive AI',          colSpan: 2, rowSpan: 1, visible: true, settings: {} },
]

export const useWidgetStore = create<WidgetStore>()(
  persist(
    (set) => ({
      widgets: DEFAULT_WIDGETS,
      editMode: false,
      toggleEditMode: () => set((s) => ({ editMode: !s.editMode })),
      toggleWidget: (id) =>
        set((s) => ({ widgets: s.widgets.map((w) => (w.id === id ? { ...w, visible: !w.visible } : w)) })),
      setWidgetSpan: (id, colSpan, rowSpan) =>
        set((s) => ({ widgets: s.widgets.map((w) => (w.id === id ? { ...w, colSpan, rowSpan } : w)) })),
      updateSettings: (id, patch) =>
        set((s) => ({
          widgets: s.widgets.map((w) => (w.id === id ? { ...w, settings: { ...w.settings, ...patch } } : w)),
        })),
      resetLayout: () => set({ widgets: DEFAULT_WIDGETS }),
    }),
    { name: 'ta-widgets', partialize: (s) => ({ widgets: s.widgets }) }
  )
)
