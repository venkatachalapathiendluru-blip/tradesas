import { describe, it, expect } from 'vitest'
import { fmtRs, fmtSigned, fmtRaw, pnlClass, hasLiveLtp, quoteBadge, contractLabel } from '../format'

describe('format helpers', () => {
  it('fmtRs: ₹0 returns zero amount', () => { expect(fmtRs(0)).toBe('₹0') })
  it('fmtRs: null returns dash', () => { expect(fmtRs(null)).toBe('—') })
  it('fmtRs: large number abbreviates with K/L', () => { expect(fmtRs(125000)).toBe('+₹1.25L') })
  it('fmtSigned: positive shows +', () => { expect(fmtSigned(5.23)).toBe('+5.23') })
  it('fmtSigned: negative shows no +', () => { expect(fmtSigned(-2.5)).toBe('-2.50') })
  it('fmtSigned: null returns dash', () => { expect(fmtSigned(null)).toBe('—') })
  it('fmtRaw: number without sign', () => { expect(fmtRaw(1234)).toBe('₹1,234') })
  it('pnlClass: positive -> green', () => { expect(pnlClass(10)).toContain('var(--green)') })
  it('pnlClass: negative -> red', () => { expect(pnlClass(-5)).toContain('var(--red)') })
  it('pnlClass: null -> neutral slate', () => { expect(pnlClass(null)).toContain('slate-400') })
  it('hasLiveLtp: true only when quote_status LIVE and ltp present', () => {
    expect(hasLiveLtp({ ltp: 100, quote_status: 'LIVE', is_stale: false })).toBe(true)
    expect(hasLiveLtp({ ltp: 100, quote_status: 'STALE', is_stale: true })).toBe(false)
    expect(hasLiveLtp({ ltp: null, quote_status: 'LIVE', is_stale: false })).toBe(false)
  })
  it('quoteBadge: LIVE returns emerald', () => {
    const b = quoteBadge({ ltp: 100, quote_status: 'LIVE', is_stale: false })
    expect(b.label).toBe('LIVE')
    expect(b.className).toContain('emerald')
  })
  it('quoteBadge: null ltp returns unavailable', () => {
    const b = quoteBadge({ ltp: null, quote_status: 'UNAVAILABLE', is_stale: false })
    expect(b.label).toBe('LTP UNAVAILABLE')
  })
  it('contractLabel joins index option_type strike', () => {
    expect(contractLabel({ index: 'NIFTY', option_type: 'CE', strike: 23400 })).toBe('NIFTY CE 23400')
  })
})