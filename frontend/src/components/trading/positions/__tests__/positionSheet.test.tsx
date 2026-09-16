import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { renderWithProviders } from '../../../../test/utils'
import { PositionSheet } from '../PositionSheet'
import type { PositionData } from '../../../../store/positionStore'

vi.mock('../../../../api/positions', () => ({
  fetchTradeDetail: vi.fn(),
  updateSl: vi.fn(),
  updateTarget: vi.fn(),
  closePosition: vi.fn(),
}))

import { fetchTradeDetail, closePosition } from '../../../../api/positions'

const mockFetch = vi.mocked(fetchTradeDetail)
const mockClose = vi.mocked(closePosition)

function position(overrides: Partial<PositionData> = {}): PositionData {
  return {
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
    progress_pct: 50,
    sl_distance_pct: 0,
    t1_distance_pct: 0,
    ...overrides,
  }
}

const ANALYSE_DETAIL = {
  id: 1,
  instrument: 'NIFTY CE 23400',
  index: 'NIFTY',
  strike: 23400,
  option_type: 'CE',
  strategy_name: 'Auto Paper',
  status: 'OPEN',
  status_label: 'Open',
  order_type: 'MIS',
  product: 'INTRADAY MIS',
  contract: 'NIFTY CE',
  exchange: 'NSE',
  buy_order_id: 'ORD-001',
  sl_order_id: '—',
  entry_price: 100,
  exit_price: null,
  sl_price: 85,
  target_price: 135,
  lots: 1,
  lot_size: 65,
  quantity: 65,
  pnl: 650,
  brokerage: 5,
  exit_reason: null,
  paper_trade: true,
  created_at: '10:30 AM',
  created_date: '15 Sep 2026',
  closed_at: null,
  trigger_quote: null,
  max_favorable_ltp: 135.2,
  max_adverse_ltp: 82.5,
}

describe('PositionSheet', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    mockFetch.mockReset()
    mockClose.mockReset()
    mockFetch.mockResolvedValue(ANALYSE_DETAIL as never)
    mockClose.mockResolvedValue({} as never)
  })

  it('Analyse mode fetches and displays strategy, entry, SL, T1', async () => {
    renderWithProviders(<PositionSheet position={position()} mode="analyse" onClose={() => {}} onChanged={() => {}} />)
    await waitFor(() => {
      expect(screen.getByText('Manual')).toBeInTheDocument()
    })
    expect(screen.getByText('₹85')).toBeInTheDocument()
    expect(screen.getByText('₹135')).toBeInTheDocument()
  })

  it('Analyse shows max favourable / adverse', async () => {
    renderWithProviders(<PositionSheet position={position()} mode="analyse" onClose={() => {}} onChanged={() => {}} />)
    await waitFor(() => {
      expect(screen.getByText('₹135.2')).toBeInTheDocument()
    })
    expect(screen.getByText('₹82.5')).toBeInTheDocument()
  })

  it('Edit mode for paper shows SL and Target inputs', () => {
    renderWithProviders(
      <PositionSheet position={position({ paper_trade: true })} mode="edit" onClose={() => {}} onChanged={() => {}} />,
    )
    expect(screen.getByLabelText('Stop loss (₹)')).toBeInTheDocument()
    expect(screen.getByLabelText('Target 1 (₹)')).toBeInTheDocument()
  })

  it('Edit mode for live shows unavailable state', () => {
    renderWithProviders(
      <PositionSheet position={position({ paper_trade: false })} mode="edit" onClose={() => {}} onChanged={() => {}} />,
    )
    expect(screen.getByText(/Editing stop-loss \/ target or closing/)).toBeInTheDocument()
  })

  it('close button shows confirm step', () => {
    renderWithProviders(
      <PositionSheet position={position()} mode="edit" onClose={() => {}} onChanged={() => {}} />,
    )
    const closeBtn = screen.getByRole('button', { name: /close position/i })
    fireEvent.click(closeBtn)
    expect(screen.getByText('Confirm close')).toBeInTheDocument()
  })
})