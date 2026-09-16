import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { X, LineChart, SlidersHorizontal, Lock, ExternalLink, CheckCircle2, AlertTriangle } from 'lucide-react'
import type { PositionData } from '../../../store/positionStore'
import { fetchTradeDetail, updateSl, updateTarget, closePosition, type TradeDetail } from '../../../api/positions'
import { contractLabel, fmtRaw, fmtRs, pnlClass, hasLiveLtp } from './format'
import { QuoteStatusChip } from './badges'

export type SheetMode = 'analyse' | 'edit'

interface Props {
  position: PositionData
  mode: SheetMode
  onClose: () => void
  onChanged: () => void
}

function Row({ label, value, accent }: { label: string; value: string; accent?: string }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-600">{label}</span>
      <span className={`text-[12px] font-mono font-semibold text-right ${accent ?? 'text-[var(--t1)]'}`}>{value}</span>
    </div>
  )
}

function LiveUnavailable({ action }: { action: string }) {
  return (
    <div className="rounded-[10px] border border-amber-500/20 bg-amber-500/[0.06] px-3 py-3 flex items-start gap-2.5">
      <Lock className="h-4 w-4 text-amber-400 shrink-0 mt-0.5" />
      <div className="text-[11px] leading-relaxed">
        <span className="font-bold text-amber-300">{action} isn't available for live positions in the React UI.</span>
        <span className="text-amber-200/70 block mt-0.5">
          Acting here would push a real broker order through the backend. Use the existing AutoTrade page instead.
        </span>
        <a href="/autotrade/open-trades/" className="inline-flex items-center gap-1 no-underline mt-1.5 text-[10px] font-bold text-amber-300 hover:text-amber-200">
          Open AutoTrade positions <ExternalLink className="h-3 w-3" />
        </a>
      </div>
    </div>
  )
}

function AnalyseBody({ p, detail }: { p: PositionData; detail: TradeDetail | null }) {
  const live = hasLiveLtp(p)
  const g = p.greeks ?? {}
  const tq = detail?.trigger_quote

  return (
    <div className="space-y-4">
      {/* Prices */}
      <div className="grid grid-cols-3 gap-2">
        <Pill label="Entry" value={fmtRaw(p.entry_price)} />
        <Pill label="LTP" value={p.ltp != null ? fmtRaw(p.ltp) : '—'} accent={p.ltp != null && !live ? 'text-amber-300/90' : undefined} />
        <Pill label="P&L" value={p.pnl_rs != null ? fmtRs(p.pnl_rs) : '—'} accent={p.pnl_rs != null ? pnlClass(p.pnl_rs) : undefined} />
        <Pill label="SL" value={fmtRaw(p.sl_price)} mute />
        <Pill label="T1" value={fmtRaw(p.target_price)} mute />
        <Pill label="T2" value={fmtRaw(p.target2_price)} mute />
      </div>

      <div className="space-y-2.5 rounded-[10px] border border-white/[0.05] bg-white/[0.02] p-3">
        <Row label="Strategy" value={p.strategy_label || 'Manual'} />
        <Row label="Status" value={p.status} accent={p.status === 'OPEN' ? 'text-emerald-400' : undefined} />
        <Row label="Product" value={p.product_type || 'MIS'} />
        <Row label="Script" value={`${p.index} ${p.option_type} ${p.strike}`} />
        <Row label="Quantity" value={`${p.quantity} qty (${p.lots} lot)`} />
        <Row label="Half exited" value={p.half_exited ? 'Yes — T1 booked' : 'No'} accent={p.half_exited ? 'text-blue-400' : undefined} />
        {p.trailing_sl && <Row label="Trail SL" value={fmtRaw(p.trailing_sl)} />}
        <Row label="Entry time" value={p.created_at || '—'} />
      </div>

      {/* Greeks (existing portfolio greeks per position) */}
      <div className="grid grid-cols-4 gap-2">
        <Pill label="Δ" value={g.delta != null ? g.delta.toFixed(2) : '—'} mute />
        <Pill label="Γ" value={g.gamma != null ? g.gamma.toFixed(3) : '—'} mute />
        <Pill label="Θ" value={g.theta != null ? g.theta.toFixed(0) : '—'} mute />
        <Pill label="V" value={g.vega != null ? g.vega.toFixed(0) : '—'} mute />
      </div>

      {/* Quote provenance */}
      <div className="rounded-[10px] border border-white/[0.05] bg-white/[0.02] p-3 space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-600">Quote provenance</span>
          <QuoteStatusChip p={p} />
        </div>
        <Row label="Source" value={p.quote_source || '—'} />
        <Row label="Age" value={p.quote_age_s != null ? `${p.quote_age_s.toFixed(1)}s` : p.quote_age != null ? `${p.quote_age.toFixed(2)}s` : '—'} />
        <Row label="Timestamp" value={p.quote_timestamp || '—'} />
      </div>

      {/* Filled / broker detail (from existing trade-detail endpoint) */}
      {detail && (
        <div className="rounded-[10px] border border-white/[0.05] bg-white/[0.02] p-3 space-y-2">
          <div className="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-600">Execution</div>
          <Row label={detail.buy_order_id && detail.buy_order_id !== '—' ? 'Buy order' : 'Buy order'} value={detail.buy_order_id} />
          <Row label="Product" value={detail.product} />
          <Row label="Brokerage" value={detail.brokerage ? `₹${detail.brokerage.toFixed(2)}` : '—'} />
          {detail.closed_at && <Row label="Closed" value={`${detail.created_date} · ${detail.closed_at}`} />}
          {detail.exit_reason && <Row label="Exit reason" value={detail.exit_reason} accent="text-slate-300" />}
          {detail.max_favorable_ltp != null && <Row label="Max favourable" value={fmtRaw(detail.max_favorable_ltp)} accent="text-emerald-400" />}
          {detail.max_adverse_ltp != null && <Row label="Max adverse" value={fmtRaw(detail.max_adverse_ltp)} accent="text-red-400" />}
          {tq && (
            <>
              <div className="pt-1 border-t border-white/[0.05] text-[10px] font-bold uppercase tracking-[0.12em] text-slate-600">SL/TARGET trigger quote</div>
              <Row label="Trigger LTP" value={fmtRaw(tq.ltp)} accent="text-red-300" />
              <Row label="Bid / Ask" value={`${tq.bid != null ? fmtRaw(tq.bid) : '—'} / ${tq.ask != null ? fmtRaw(tq.ask) : '—'}`} />
              <Row label="Provenance" value={tq.provenance || '—'} accent={tq.provenance === 'REAL_LIVE' ? 'text-emerald-400' : 'text-amber-300'} />
              <Row label="Source" value={tq.source || '—'} />
              <Row label="Quote age" value={tq.age_s != null ? `${tq.age_s}s` : '—'} />
            </>
          )}
        </div>
      )}
    </div>
  )
}

function Pill({ label, value, accent, mute }: { label: string; value: string; accent?: string; mute?: boolean }) {
  return (
    <div className="rounded-[9px] bg-white/[0.03] border border-white/[0.05] px-2.5 py-2">
      <div className="text-[8px] font-bold uppercase tracking-[0.12em] text-slate-600">{label}</div>
      <div className={`text-[12px] font-mono font-bold mt-0.5 truncate ${accent ?? (mute ? 'text-slate-400' : 'text-[var(--t1)]')}`}>{value}</div>
    </div>
  )
}

/** Groww-style Analyse / Edit sheet. Backed only by existing endpoints.
 *  Live positions: broker-touching actions render explicit-unavailable
 *  (REAL_BROKER_CALLS stays 0 — this UI never triggers a broker order).
 */
export function PositionSheet({ position, mode, onClose, onChanged }: Props) {
  const qc = useQueryClient()
  const [detail, setDetail] = useState<TradeDetail | null>(null)
  const [sl, setSl] = useState(String(position.sl_price ?? ''))
  const [target, setTarget] = useState(String(position.target_price ?? ''))
  const [busy, setBusy] = useState<'sl' | 'target' | 'close' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)
  const [confirmClose, setConfirmClose] = useState(false)

  const isPaper = position.paper_trade

    useEffect(() => {
    if (mode === 'analyse') {
      let cancelled = false
      fetchTradeDetail(position.id).then((d) => { if (!cancelled) setDetail(d) }).catch(() => { if (!cancelled) setDetail(null) })
      return () => { cancelled = true }
    }
    return undefined
  }, [position.id, mode])

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['live-positions'] })
    onChanged()
  }

  const run = async (kind: 'sl' | 'target' | 'close') => {
    setBusy(kind)
    setError(null)
    setSaved(null)
    try {
      if (kind === 'sl') {
        const v = Number(sl)
        if (!Number.isFinite(v) || v <= 0) throw new Error('Enter a valid positive SL')
        await updateSl(position.id, v)
        setSaved('Stop loss updated')
      } else if (kind === 'target') {
        const v = Number(target)
        if (!Number.isFinite(v) || v <= 0) throw new Error('Enter a valid positive target')
        await updateTarget(position.id, v)
        setSaved('Target updated')
      } else {
        await closePosition(position.id)
        setSaved('Position closed')
      }
      refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Request failed')
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center" role="dialog" aria-modal="true">
      <button className="absolute inset-0 bg-black/70 backdrop-blur-sm" onClick={onClose} aria-label="Close sheet" />
      <div className="relative w-full sm:max-w-lg max-h-[88vh] overflow-y-auto rounded-t-[16px] sm:rounded-[16px] border border-white/[0.08] bg-[var(--bg-panel)] shadow-[0_24px_70px_rgba(0,0,0,.5)] card">
        {/* Header */}
        <div className="sticky top-0 z-10 bg-[var(--bg-panel)] px-5 py-4 flex items-start justify-between gap-3 border-b border-white/[0.06]">
          <div>
            <div className="flex items-center gap-2 text-[10px] font-bold uppercase tracking-[0.14em] text-slate-500">
              {mode === 'analyse' ? <LineChart className="h-3.5 w-3.5" /> : <SlidersHorizontal className="h-3.5 w-3.5" />}
              {mode === 'analyse' ? 'Analyse' : 'Edit'}
            </div>
            <div className="text-[16px] font-extrabold text-[var(--t1)] mt-1 font-mono">{contractLabel(position)}</div>
            <div className="text-[9px] text-slate-600 mt-0.5 font-mono">
              {position.quantity} qty · {position.index} · {position.created_at} · {isPaper ? 'PAPER' : 'LIVE'}
            </div>
          </div>
          <button onClick={onClose} className="grid h-8 w-8 place-items-center rounded-[9px] border border-white/[0.07] text-slate-500 hover:text-slate-200 cursor-pointer">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="p-5">
          {mode === 'analyse' ? (
            <AnalyseBody p={position} detail={detail} />
          ) : isPaper ? (
            <div className="space-y-4">
              <p className="text-[11px] text-slate-500">
                Modify the open stop-loss / target or close the position. Changes apply to the open trade immediately.
              </p>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label htmlFor="sheet-sl" className="block text-[9px] font-bold uppercase tracking-[0.12em] text-slate-600 mb-1.5">Stop loss (₹)</label>
                  <input
                    id="sheet-sl"
                    value={sl}
                    onChange={(e) => setSl(e.target.value)}
                    type="number"
                    step="0.05"
                    className="w-full px-3 py-2 rounded-[9px] bg-white/[0.03] border border-white/[0.08] text-[13px] font-mono font-semibold text-[var(--t1)] outline-none focus:border-[#8B5CF6]/40"
                  />
                  <button
                    onClick={() => run('sl')}
                    disabled={busy !== null}
                    className="mt-2 w-full py-2 rounded-[9px] bg-[#8B5CF6]/15 border border-[#8B5CF6]/30 text-[11px] font-bold text-[#A78BFA] disabled:opacity-50 cursor-pointer"
                  >
                    {busy === 'sl' ? 'Saving…' : 'Update SL'}
                  </button>
                </div>
                <div>
                  <label htmlFor="sheet-target" className="block text-[9px] font-bold uppercase tracking-[0.12em] text-slate-600 mb-1.5">Target 1 (₹)</label>
                  <input
                    id="sheet-target"
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                    type="number"
                    step="0.05"
                    className="w-full px-3 py-2 rounded-[9px] bg-white/[0.03] border border-white/[0.08] text-[13px] font-mono font-semibold text-[var(--t1)] outline-none focus:border-[#8B5CF6]/40"
                  />
                  <button
                    onClick={() => run('target')}
                    disabled={busy !== null}
                    className="mt-2 w-full py-2 rounded-[9px] bg-[#8B5CF6]/15 border border-[#8B5CF6]/30 text-[11px] font-bold text-[#A78BFA] disabled:opacity-50 cursor-pointer"
                  >
                    {busy === 'target' ? 'Saving…' : 'Update Target'}
                  </button>
                </div>
              </div>

              {/* Close */}
              <div className="pt-3 border-t border-white/[0.05]">
                {!confirmClose ? (
                  <button
                    onClick={() => setConfirmClose(true)}
                    disabled={busy !== null}
                    className="w-full py-2.5 rounded-[9px] bg-[var(--red-d)] border border-[var(--red)]/25 text-[11px] font-bold text-[var(--red)] disabled:opacity-50 cursor-pointer"
                  >
                    Close position
                  </button>
                ) : (
                  <div className="rounded-[10px] border border-[var(--red)]/25 bg-[var(--red-d)] p-3 space-y-2.5">
                    <div className="flex items-start gap-2 text-[11px] text-red-300">
                      <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                      Close now at prevailing LTP? P&L is settled immediately.
                    </div>
                    <div className="flex gap-2">
                      <button
                        onClick={() => setConfirmClose(false)}
                        className="flex-1 py-2 rounded-[8px] border border-white/[0.1] text-[11px] font-bold text-slate-300 cursor-pointer"
                      >
                        Cancel
                      </button>
                      <button
                        onClick={() => run('close')}
                        disabled={busy !== null}
                        className="flex-1 py-2 rounded-[8px] bg-[var(--red)] text-white text-[11px] font-black disabled:opacity-50 cursor-pointer"
                      >
                        {busy === 'close' ? 'Closing…' : 'Confirm close'}
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {saved && (
                <div className="flex items-center gap-2 text-[11px] font-semibold text-emerald-400"><CheckCircle2 className="h-3.5 w-3.5" />{saved}</div>
              )}
              {error && <div className="text-[11px] font-semibold text-[var(--red)]">{error}</div>}
            </div>
          ) : (
            <div className="space-y-4">
              <LiveUnavailable action="Editing stop-loss / target or closing" />
              <p className="text-[10px] text-slate-600">
                The existing endpoint for SL changes cancels a live broker stop order; a close executes a market order.
                This UI keeps broker executions unchanged (REAL_BROKER_CALLS=0).
              </p>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}