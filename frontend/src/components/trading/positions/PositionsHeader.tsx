import { useNavigate } from 'react-router-dom'
import { ArrowLeft, Search, RefreshCw } from 'lucide-react'
import { usePositionStore } from '../../../store/positionStore'

export type PositionsTab = 'positions' | 'orders'

interface Props {
  tab: PositionsTab
  onTabChange: (tab: PositionsTab) => void
  onRefresh: () => void
  refreshing?: boolean
}

function TabButton({
  active, onClick, children,
}: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      className={`relative px-4 py-2 rounded-[9px] text-[12px] font-bold transition-all no-underline cursor-pointer ${
        active
          ? 'text-[var(--t1)] bg-white/[0.06]'
          : 'text-slate-500 hover:text-slate-300 hover:bg-white/[0.03]'
      }`}
    >
      {children}
      {active && <span className="absolute -bottom-[14px] left-1/2 -translate-x-1/2 w-8 h-0.5 rounded-full bg-[#8B5CF6] shadow-[0_0_10px_#8B5CF6]" />}
    </button>
  )
}

/** Groww-style F&O header with Explore / Positions / Orders tabs. */
export function PositionsHeader({ tab, onTabChange, onRefresh, refreshing }: Props) {
  const navigate = useNavigate()
  const conn = usePositionStore((s) => s.connState)

  return (
    <div className="shrink-0 px-4 md:px-6 border-b border-white/5 bg-white/[0.015]">
      <div className="flex items-center justify-between gap-3 py-3">
        <div className="flex items-center gap-3">
          <button
            onClick={() => navigate('/app/cockpit')}
            className="grid h-8 w-8 place-items-center rounded-[9px] border border-white/[0.07] text-slate-500 hover:text-slate-200 hover:bg-white/[0.04] transition-colors"
            title="Back to Trading OS"
          >
            <ArrowLeft className="h-4 w-4" />
          </button>
          <div>
            <div className="text-label text-slate-500">F&amp;O · {tab === 'positions' ? 'Positions' : 'Orders'}</div>
            <div className="text-[20px] font-extrabold tracking-tight text-[var(--t1)] leading-tight">
              {tab === 'positions' ? 'Live Positions' : 'Order History'}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={onRefresh}
            disabled={refreshing}
            title="Refresh positions"
            className="grid h-8 w-8 place-items-center rounded-[9px] border border-white/[0.07] text-slate-500 hover:text-slate-200 disabled:opacity-50 transition-colors"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
          </button>
          <div className="hidden sm:flex items-center gap-1 px-2 py-1 rounded-[8px] border border-white/[0.06] text-[9px] font-bold text-slate-500 font-mono">
            <span className={`w-1.5 h-1.5 rounded-full ${conn === 'open' ? 'bg-emerald-400 animate-pulse' : conn === 'connecting' ? 'bg-amber-400' : 'bg-slate-600'}`} />
            {conn === 'open' ? 'STREAMING' : conn === 'connecting' ? 'CONNECTING' : 'RECONNECTING'}
          </div>
        </div>
      </div>

      <div className="flex items-center gap-3 border-b border-white/[0.04] -mx-4 md:-mx-6 px-4 md:px-6 overflow-x-auto">
        <TabButton active={tab === 'positions'} onClick={() => onTabChange('positions')}>
          Positions
        </TabButton>
        <TabButton active={tab === 'orders'} onClick={() => onTabChange('orders')}>
          Orders
        </TabButton>
        <a
          href="/option_chain/"
          className="flex items-center gap-1.5 px-4 py-2 rounded-[9px] text-[12px] font-bold text-slate-500 no-underline hover:text-slate-300 hover:bg-white/[0.03] transition-all"
        >
          <Search className="h-3.5 w-3.5" /> Explore
        </a>
      </div>
    </div>
  )
}