import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from '../../../../test/utils'
import { PositionsTable } from '../PositionsTable'
import type { PositionData } from '../../../../store/positionStore'

const BASE: PositionData = {
  id: 1,
  index: 'NIFTY',
  strike: 23400,
  option_type: 'CE',
  lots: 1,
  quantity: 65,
  entry_price: 100,
  ltp: 110,
  sl_price: 85,
  target_price: 135,
  target2_price: 168.75,
  pnl_pts: 10,
  pnl_rs: 650,
  pnl_pct: 10,
  paper_trade: true,
  status: 'OPEN',
  created_at: '10:30 IST',
  is_profit: true,
  progress_pct: 60,
  sl_distance_pct: 29.4,
  t1_distance_pct: 18.8,
  quote_status: 'LIVE',
  quote_source: 'liveprice',
  greeks: { delta: 0.45, gamma: 0.012, theta: -2.0, vega: 0.5 },
  strategy_label: 'Manual',
  product_type: 'MIS',
  half_exited: false,
  trailing_sl: null,
  quote_age_s: 1.2,
  quote_timestamp: null,
  requested_quantity: 65,
  execution_state: 'FILLED',
  fill_qty_actual: 65,
  fill_price_actual: 100,
}

function p(overrides: Partial<PositionData> = {}): PositionData {
  return { ...BASE, ...overrides }
}

describe('PositionsTable', () => {
  it('renders empty state when no positions', () => {
    renderWithProviders(<PositionsTable positions={[]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getByText('No positions match filters')).toBeInTheDocument()
  })

  it('renders position row with contract, qty, avg', () => {
    renderWithProviders(<PositionsTable positions={[p()]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getByText('NIFTY')).toBeInTheDocument()
    expect(screen.getByText('CE 23400')).toBeInTheDocument()
    expect(screen.getByText('65 qty')).toBeInTheDocument()
    expect(screen.getByText('₹100')).toBeInTheDocument()
  })

  it('shows positive P&L in green', () => {
    renderWithProviders(<PositionsTable positions={[p()]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    const pnl = screen.getByText('+₹650')
    expect(pnl.className).toContain('var(--green)')
  })

  it('shows negative P&L in red', () => {
    renderWithProviders(<PositionsTable positions={[p({ pnl_rs: -650, pnl_pct: -10, is_profit: false })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    const pnl = screen.getByText('-₹650')
    expect(pnl.className).toContain('var(--red)')
  })

  it('shows neutral color when P&L is zero', () => {
    renderWithProviders(<PositionsTable positions={[p({ pnl_rs: 0, pnl_pct: 0, is_profit: true })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    const pnl = screen.getByText('₹0')
    expect(pnl.className).toContain('text-slate-300')
  })

  it('shows LTP unavailable when ltp is null', () => {
    renderWithProviders(<PositionsTable positions={[p({ ltp: null, quote_status: 'UNAVAILABLE' })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getByText('LTP unavailable')).toBeInTheDocument()
  })

  it('shows LIVE quote badge', () => {
    renderWithProviders(<PositionsTable positions={[p({ quote_status: 'LIVE', quote_source: 'liveprice' })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getAllByText('LIVE').length).toBeGreaterThanOrEqual(1)
  })

  it('shows SYNTHETIC provenance', () => {
    renderWithProviders(<PositionsTable positions={[p({ ltp: 110, quote_status: 'SYNTHETIC', quote_source: 'synthetic' })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getAllByText('SYNTHETIC').length).toBeGreaterThanOrEqual(1)
  })

  it('shows PAPER mode badge', () => {
    renderWithProviders(<PositionsTable positions={[p({ paper_trade: true })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getAllByText('PAPER', { selector: 'span' }).length).toBeGreaterThanOrEqual(1)
  })

  it('shows LIVE mode badge for non-paper', () => {
    renderWithProviders(<PositionsTable positions={[p({ paper_trade: false })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getAllByText('LIVE', { selector: 'span' }).length).toBeGreaterThanOrEqual(1)
  })

  it('calls onAnalyse when Analyse button is clicked', () => {
    const onAnalyse = vi.fn()
    renderWithProviders(<PositionsTable positions={[p()]} onAnalyse={onAnalyse} onEdit={vi.fn()} />)
    const btn = screen.getByRole('button', { name: /analyse/i })
    btn.click()
    expect(onAnalyse).toHaveBeenCalledWith(expect.objectContaining({ id: 1 }))
  })

  it('calls onEdit when Edit button is clicked', () => {
    const onEdit = vi.fn()
    renderWithProviders(<PositionsTable positions={[p()]} onAnalyse={vi.fn()} onEdit={onEdit} />)
    const btn = screen.getByRole('button', { name: /edit/i })
    btn.click()
    expect(onEdit).toHaveBeenCalledWith(expect.objectContaining({ id: 1 }))
  })

  it('shows product type in detail row', () => {
    renderWithProviders(<PositionsTable positions={[p({ product_type: 'MIS' })]} onAnalyse={vi.fn()} onEdit={vi.fn()} />)
    expect(screen.getByText(/lot.*MIS/)).toBeInTheDocument()
  })
})