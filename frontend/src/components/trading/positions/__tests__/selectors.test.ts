import { describe, it, expect } from 'vitest'
import { filterPositions, DEFAULT_FILTERS, type PositionFiltersState } from '../selectors'
import type { PositionData } from '../../../../store/positionStore'

function base(overrides: Partial<PositionData> = {}): PositionData {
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

describe('filterPositions', () => {
  const items = [
    base({ id: 1, index: 'NIFTY', pnl_rs: 650, paper_trade: true }),
    base({ id: 2, index: 'SENSEX', strike: 76000, pnl_rs: -100, paper_trade: false }),
    base({ id: 3, index: 'NIFTY', strike: 23500, pnl_rs: 0, paper_trade: true }),
  ]

  it('returns all when no filters active', () => {
    expect(filterPositions(items, DEFAULT_FILTERS)).toHaveLength(3)
  })

  it('filters by index', () => {
    const f: PositionFiltersState = { ...DEFAULT_FILTERS, index: 'SENSEX' }
    const result = filterPositions(items, f)
    expect(result).toHaveLength(1)
    expect(result[0].index).toBe('SENSEX')
  })

  it('filters by mode PAPER', () => {
    const f: PositionFiltersState = { ...DEFAULT_FILTERS, mode: 'PAPER' }
    const result = filterPositions(items, f)
    expect(result.every((p) => p.paper_trade)).toBe(true)
    expect(result.length).toBe(2)
  })

  it('filters by mode LIVE', () => {
    const f: PositionFiltersState = { ...DEFAULT_FILTERS, mode: 'LIVE' }
    const result = filterPositions(items, f)
    expect(result).toHaveLength(1)
    expect(result[0].paper_trade).toBe(false)
  })

  it('sorts by P&L descending', () => {
    const f: PositionFiltersState = { ...DEFAULT_FILTERS, sort: 'pnl_desc' }
    const result = filterPositions(items, f)
    expect(result.map((r) => r.pnl_rs)).toEqual([650, 0, -100])
  })

  it('handles null pnl_rs in sort', () => {
    const itemsWithNull = [
      base({ id: 1, pnl_rs: null }),
      base({ id: 2, pnl_rs: 50 }),
      base({ id: 3, pnl_rs: null }),
    ]
    const f: PositionFiltersState = { ...DEFAULT_FILTERS, sort: 'pnl_desc' }
    expect(filterPositions(itemsWithNull, f).map((r) => r.pnl_rs)).toEqual([50, null, null])
  })
})