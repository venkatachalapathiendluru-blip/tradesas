import { useRealtime } from '../../api/realtime'
import { formatVix, vixTextClass } from '../../lib/vix'
import { Zap } from 'lucide-react'

export function ChartSyncWidget() {
  const { data } = useRealtime()
  const sig = data?.signal

  return (
    <div className="h-full flex gap-3 items-center">
      {/* Mini price bar */}
      <div className="flex items-center gap-3 shrink-0">
        <div className="flex items-center gap-1.5">
          <span className={`w-2 h-2 rounded-full ${data?.status === 'live' ? 'bg-green-400 animate-pulse' : 'bg-yellow-400'}`} />
          <span className="text-[9px] font-bold tracking-widest uppercase text-slate-500">
            {data?.status === 'live' ? `LIVE ${data.ms || 0}ms` : data?.status || 'WARMUP'}
          </span>
        </div>
      </div>

      {/* Sync data bubbles */}
      {data && (
        <div className="flex items-center gap-2 text-[10px] font-mono">
          <SyncChip label="VIX" value={formatVix(data)} color={vixTextClass(data, { normal: 'text-slate-300' })} />
          <SyncChip label="PCR" value={data.pcr.toFixed(2)} />
          <SyncChip label="Spot" value={`₹${data.spot.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`} color="text-white" />
          <SyncChip label="ATM" value={data.atm.toLocaleString()} color="text-blue-300" />
          <SyncChip label="Change" value={`${data.change_pct > 0 ? '+' : ''}${data.change_pct?.toFixed(2)}%`} color={data.change_pct > 0 ? 'text-green-400' : 'text-red-400'} />
          {sig && (
            <>
              <SyncChip label="Bias" value={sig.direction_bias || '—'} color={sig.direction_bias === 'BULLISH' ? 'text-green-400' : sig.direction_bias === 'BEARISH' ? 'text-red-400' : 'text-yellow-400'} />
              <SyncChip label="Quality" value={sig.quality_grade || '—'} color={(sig.quality_grade || '').startsWith('A') ? 'text-green-400' : 'text-slate-300'} />
            </>
          )}
        </div>
      )}

      <div className="ml-auto flex items-center gap-2 text-[10px] text-slate-500">
        <Zap className="h-3 w-3" />
        <span>{data?.ts ? new Date(data.ts + 'Z').toLocaleTimeString('en-IN') : '—'}</span>
      </div>
    </div>
  )
}

function SyncChip({ label, value, color = 'text-slate-300' }: { label: string; value: string; color?: string }) {
  return (
    <div className="flex items-center gap-1 rounded-md bg-black/30 border border-white/5 px-2 py-1">
      <span className="text-[8px] font-bold tracking-widest text-slate-500 uppercase">{label}</span>
      <span className={`font-bold ${color}`}>{value}</span>
    </div>
  )
}
