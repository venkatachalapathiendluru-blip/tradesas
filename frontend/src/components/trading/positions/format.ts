import type { PositionData } from '../../../store/positionStore'

/** ₹ formatter with sign + compact units (L = lakh, K = thousand). */
export function fmtRs(n: number | null | undefined, opts?: { sign?: boolean; decimals?: number }): string {
  if (n == null || Number.isNaN(n)) return '—'
  const sign = opts?.sign ?? true
  const dec = opts?.decimals ?? 0
  const abs = Math.abs(n)
  let body: string
  if (abs >= 100000) body = `${(abs / 100000).toFixed(2)}L`
  else if (abs >= 10000) body = `${(abs / 1000).toFixed(1)}K`
  else body = abs.toFixed(dec)
  const prefix = n < 0 ? '-' : sign && n > 0 ? '+' : ''
  return `${prefix}₹${body}`
}

/** Points / percentage with sign, mono friendly. */
export function fmtSigned(n: number | null | undefined, suffix = ''): string {
  if (n == null || Number.isNaN(n)) return '—'
  const s = n > 0 ? '+' : ''
  return `${s}${n.toFixed(2)}${suffix}`
}

/** Small mono ₹ without sign, for LTP / entry / SL columns. */
export function fmtRaw(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return '—'
  return `₹${n.toLocaleString('en-IN', { maximumFractionDigits: n % 1 === 0 ? 0 : 2 })}`
}

export interface QuoteBadge {
  label: string
  className: string
  text: string
}

/** Provenance badge for a position's LTP, from existing quote_status field. */
export function quoteBadge(p: Pick<PositionData, 'ltp' | 'quote_status' | 'is_stale'>): QuoteBadge {
  if (p.ltp == null) {
    return { label: 'LTP UNAVAILABLE', className: 'bg-slate-500/10 text-slate-400 border-slate-500/20', text: 'Unavailable' }
  }
  switch ((p.quote_status ?? '').toUpperCase()) {
    case 'LIVE':
      return { label: 'LIVE', className: 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20', text: 'Live' }
    case 'STALE':
      return { label: 'STALE', className: 'bg-amber-500/10 text-amber-400 border-amber-500/20', text: 'Stale' }
    case 'SYNTHETIC':
      return { label: 'SYNTHETIC', className: 'bg-violet-500/10 text-violet-400 border-violet-500/25', text: 'Synthetic' }
    default:
      return { label: 'QUOTE UNKNOWN', className: 'bg-slate-500/10 text-slate-400 border-slate-500/20', text: 'Unknown' }
  }
}

/** Text + class for a P&L number (null = neutral). */
export function pnlClass(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return 'text-slate-400'
  if (n > 0) return 'text-[var(--green)]'
  if (n < 0) return 'text-[var(--red)]'
  return 'text-slate-300'
}

/** Whether live / stale / unknown display contexts apply. */
export function hasLiveLtp(p: Pick<PositionData, 'ltp' | 'quote_status' | 'is_stale'>): boolean {
  return p.ltp != null && (p.quote_status ?? '').toUpperCase() === 'LIVE'
}

/** Human contract string like "NIFTY CE 23400". */
export function contractLabel(p: Pick<PositionData, 'index' | 'option_type' | 'strike'>): string {
  return `${p.index} ${p.option_type} ${p.strike}`
}