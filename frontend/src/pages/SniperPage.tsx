import { useRealtime } from '../api/realtime'
import { apiFetch } from '../api/client'
import { useStore } from '../store'
import { Crosshair, TrendingUp, Shield, Activity, GitBranch } from 'lucide-react'
import { useEffect, useState } from 'react'

interface IsPayload {
  formula_version: string
  state: string
  signal_status: string
  signal: string | null
  trigger_reason: string | null
  status: string
  reference_candle: { open?: number; high?: number; low?: number; close?: number; finalised?: boolean; status?: string; ts_end?: string }
  inputs: { spot_close?: number; ce_strike?: number; ce_premium?: number; pe_strike?: number; pe_premium?: number }
  calculations: { combined_premium?: number; average_premium?: number; ce_intrinsic?: number; pe_intrinsic?: number; ce_base?: number; pe_base?: number }
  levels: { ce_base?: number; ce_levels?: number[]; pe_base?: number; pe_levels?: number[] }
  iv_check: { ce_ok?: boolean; pe_ok?: boolean; ce_value?: number; pe_value?: number }
  focus_rules: { provisional_enabled?: boolean; focus_ce?: { rule: string; threshold_value: number }; focus_pe?: { rule: string; threshold_value: number }; provisional_results?: { focus_ce?: boolean; focus_pe?: boolean; compare_note?: string } }
  live: { spot?: number; ce_ltp?: number; pe_ltp?: number; source?: string; age_s?: number } | null
}

export function SniperPage() {
  const { index } = useStore()
  const { data } = useRealtime()
  const sig = data?.signal

  const [isp, setIsp] = useState<IsPayload | null>(null)
  useEffect(() => {
    let stop = false
    const poll = () =>
      apiFetch<IsPayload>(`/sniper/intraday/${index}`)
        .then(d => { if (!stop) setIsp(d) })
        .catch(() => {})
    poll()
    const t = setInterval(poll, 5000)
    return () => { stop = true; clearInterval(t) }
  }, [index])

  const signal = isp?.signal
  const signalColor = signal === 'CE' ? '#00C896' : signal === 'PE' ? '#FF4D6D' : '#F59E0B'
  const signalLabel = signal === 'CE' ? '▲ FOCUS CE' : signal === 'PE' ? '▼ FOCUS PE' : 'WAIT · RULE UNRESOLVED'
  const levels = isp?.levels

  return (
    <div className="p-3 md:p-4 max-w-4xl mx-auto space-y-3">
      <div className="flex items-center gap-3">
        <Crosshair className="h-5 w-5 text-[#FF4D6D]" />
        <div>
          <div className="text-label text-slate-500">Precision Entry</div>
          <h1 className="text-page-title text-white">{index} Sniper</h1>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div className="card p-4">
          <div className="flex items-center gap-2 mb-3">
            <TrendingUp className="h-4 w-4 text-[#00C896]" />
            <span className="text-label text-slate-500">Entry Zones</span>
          </div>
          {sig ? (
            <div className="space-y-2 text-sm">
              <div className="flex justify-between"><span className="text-slate-400">Entry Range</span><span className="font-mono font-black text-[#00C896]">₹{sig.entry_lo ?? '—'}–{sig.entry_hi ?? '—'}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">Window</span><span className="font-mono font-black text-white">{sig.entry_window || '—'}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">Status</span><span className="font-mono font-black text-[#F59E0B]">{sig.entry_state || 'waiting'}</span></div>
            </div>
          ) : <p className="text-slate-500 text-sm">Awaiting signal data…</p>}
        </div>

        <div className="card p-4">
          <div className="flex items-center gap-2 mb-3">
            <Shield className="h-4 w-4 text-[#FF4D6D]" />
            <span className="text-label text-slate-500">Safety Filters</span>
          </div>
          {sig?.safety_blockers && sig.safety_blockers.length > 0 ? (
            <ul className="space-y-1">
              {sig.safety_blockers.map((b: string, i: number) => (
                <li key={i} className="text-xs text-[#FF4D6D] flex items-center gap-1">
                  <span className="w-1 h-1 bg-[#FF4D6D] rounded-full" /> {b}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-[#00C896] text-sm font-bold">All clear — no blockers</p>
          )}
        </div>
      </div>

      <div className="card p-4 space-y-3">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div className="flex items-center gap-2">
            <GitBranch className="h-4 w-4 text-[#3B82F6]" />
            <span className="text-label text-slate-500">Intraday Sniper · First 5-min candle</span>
          </div>
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs px-2 py-0.5 rounded-full border" style={{ color: signalColor, borderColor: signalColor + '55', background: signalColor + '11' }}>{signalLabel}</span>
            <span className="font-mono text-[10px] text-slate-500">{isp?.state || '—'}</span>
          </div>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
          <div className="rounded-lg bg-white/[0.03] border border-white/[0.06] p-2">
            <div className="text-[9px] uppercase tracking-wider text-slate-500">5m Ref</div>
            <div className="font-mono font-black text-white text-sm">O {isp?.reference_candle?.open ?? '—'}</div>
            <div className="font-mono text-[10px] text-slate-400">H {isp?.reference_candle?.high ?? '—'} · L {isp?.reference_candle?.low ?? '—'}</div>
            <div className="font-mono text-[10px] text-[#00C896]">C {isp?.reference_candle?.close ?? '—'}</div>
          </div>
          <div className="rounded-lg bg-white/[0.03] border border-white/[0.06] p-2">
            <div className="text-[9px] uppercase tracking-wider text-slate-500">Locked</div>
            <div className="font-mono text-[11px] text-white">{isp?.inputs?.ce_strike ?? '—'} CE ₹{isp?.inputs?.ce_premium ?? '—'}</div>
            <div className="font-mono text-[11px] text-white">{isp?.inputs?.pe_strike ?? '—'} PE ₹{isp?.inputs?.pe_premium ?? '—'}</div>
          </div>
          <div className="rounded-lg bg-white/[0.03] border border-white/[0.06] p-2">
            <div className="text-[9px] uppercase tracking-wider text-slate-500">Avg / Intrinsic</div>
            <div className="font-mono text-[11px] text-white">Avg ₹{isp?.calculations?.average_premium ?? '—'}</div>
            <div className="font-mono text-[10px] text-slate-400">CE {isp?.calculations?.ce_intrinsic ?? '—'} · PE {isp?.calculations?.pe_intrinsic ?? '—'}</div>
          </div>
          <div className="rounded-lg bg-white/[0.03] border border-white/[0.06] p-2">
            <div className="text-[9px] uppercase tracking-wider text-slate-500">IV Check</div>
            <div className="font-mono text-[11px]" style={{ color: isp?.iv_check?.ce_ok ? '#00C896' : '#FF4D6D' }}>CE &gt; 20 {isp?.iv_check?.ce_value ?? '—'}</div>
            <div className="font-mono text-[11px]" style={{ color: isp?.iv_check?.pe_ok ? '#00C896' : '#FF4D6D' }}>PE &gt; 100 {isp?.iv_check?.pe_value ?? '—'}</div>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div className="rounded-lg p-2 border border-[#00C896]/20 bg-[#00C896]/5">
            <div className="text-[9px] uppercase tracking-wider text-[#00C896] font-bold">CE Levels</div>
            <div className="font-mono font-black text-[#00C896] text-lg mt-1">{levels?.ce_base ?? '—'}</div>
            <div className="font-mono text-[11px] text-slate-300">{levels?.ce_levels?.[0] ?? '—'} / {levels?.ce_levels?.[1] ?? '—'} / {levels?.ce_levels?.[2] ?? '—'}</div>
          </div>
          <div className="rounded-lg p-2 border border-[#FF4D6D]/20 bg-[#FF4D6D]/5">
            <div className="text-[9px] uppercase tracking-wider text-[#FF4D6D] font-bold">PE Levels</div>
            <div className="font-mono font-black text-[#FF4D6D] text-lg mt-1">{levels?.pe_base ?? '—'}</div>
            <div className="font-mono text-[11px] text-slate-300">{levels?.pe_levels?.[0] ?? '—'} / {levels?.pe_levels?.[1] ?? '—'} / {levels?.pe_levels?.[2] ?? '—'}</div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Activity className="h-3 w-3 text-slate-500" />
          <span className="font-mono text-[10px] text-slate-500">
            spot {isp?.live?.spot ?? '—'} · CE {isp?.live?.ce_ltp ?? '—'} · PE {isp?.live?.pe_ltp ?? '—'} · {isp?.live?.source ?? '—'}
          </span>
          <span className="font-mono text-[10px] text-slate-600">v{isp?.formula_version ?? ''}</span>
        </div>
        {isp?.focus_rules?.provisional_enabled && (
          <p className="text-[11px] text-[#F59E0B] border-l-2 border-[#F59E0B] pl-2">
            Provisional trigger rules enabled — interpretation of the workbook prose, not confirmed by strategy owner. Not for execution.
          </p>
        )}
      </div>

      <div className="card p-8 text-center">
        <Crosshair className="h-8 w-8 text-slate-600 mx-auto mb-2" />
        <h3 className="text-sm font-bold text-slate-400">Price Action Monitor</h3>
        <p className="text-xs text-slate-600 mt-1">Real-time tick-level entry detection coming soon</p>
      </div>
    </div>
  )
}
