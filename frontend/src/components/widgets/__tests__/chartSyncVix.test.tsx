import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'

// The widget renders whatever useRealtime returns; mock it per state.
const state: { data: Record<string, unknown> | undefined } = { data: undefined }
vi.mock('../../../api/realtime', () => ({ useRealtime: () => ({ data: state.data }) }))

import { ChartSyncWidget } from '../ChartSyncWidget'

const base = { status: 'live', ms: 12, pcr: 1.1, spot: 22550, atm: 22550, change_pct: 0.4, signal: null, ts: '' }

function vixChip() {
  const label = screen.getByText('VIX')
  return label.parentElement as HTMLElement
}
/** The value <span> (second span) — its class is the VIX colour. */
const valueClass = () => (vixChip().querySelectorAll('span')[1] as HTMLElement).className

describe('ChartSyncWidget VIX chip', () => {
  beforeEach(() => { state.data = undefined })

  it('available: number with its band colour', () => {
    state.data = { ...base, vix: 15.25, vix_status: 'available', vix_source: 'upstox', vix_observed_at: 1791867600 }
    render(<ChartSyncWidget />)
    expect(vixChip().textContent).toContain('15.25')
    expect(valueClass()).toContain('text-slate-300')
  })

  it('unavailable: "N/A", muted — not 0.00 and not the green low-volatility colour', () => {
    state.data = { ...base, vix: 0, vix_status: 'unavailable' }
    render(<ChartSyncWidget />)
    expect(vixChip().textContent).toContain('N/A')
    expect(vixChip().textContent).not.toContain('0.00')
    expect(valueClass()).not.toContain('text-green-400')
    expect(valueClass()).toContain('text-slate-500')
  })

  it('stale: "N/A", never the old value', () => {
    state.data = { ...base, vix: 0, vix_status: 'stale', vix_observed_at: 1791867600 }
    render(<ChartSyncWidget />)
    expect(vixChip().textContent).toContain('N/A')
    expect(valueClass()).toContain('text-slate-500')
  })

  it('a low reading is green (the band still works when the reading is real)', () => {
    state.data = { ...base, vix: 11.2, vix_status: 'available', vix_source: 'upstox', vix_observed_at: 1791867600 }
    render(<ChartSyncWidget />)
    expect(valueClass()).toContain('text-green-400')
  })
})
