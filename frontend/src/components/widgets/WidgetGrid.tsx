import { type ReactNode } from 'react'
import { useWidgetStore } from '../../store/widgetStore'

interface Props {
  children: (widgets: ReturnType<typeof useWidgetStore.getState>['widgets']) => ReactNode
}

export function WidgetGrid({ children }: Props) {
  const widgets = useWidgetStore((s) => s.widgets)
  const visible = widgets.filter((w) => w.visible)

  return (
    <div className="flex-1 overflow-y-auto p-3 md:p-4">
      <div className="mx-auto max-w-7xl">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 auto-rows-min">
          {children(visible)}
        </div>
      </div>
    </div>
  )
}

export function gridClass(colSpan: number, rowSpan: number) {
  const cols: Record<number, string> = { 1: 'md:col-span-1', 2: 'md:col-span-2', 3: 'md:col-span-3', 4: 'md:col-span-4' }
  const rows: Record<number, string> = { 1: 'md:row-span-1', 2: 'md:row-span-2', 3: 'md:row-span-3' }
  return `${cols[colSpan] || 'md:col-span-1'} ${rows[rowSpan] || 'md:row-span-1'}`
}
