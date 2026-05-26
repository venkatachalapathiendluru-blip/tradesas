/**
 * Holiday-aware expiry date calculator.
 * Ported from base_trading.html getNextExpiry() + prevTradingDay().
 * NSE 2025/2026 official holiday calendar.
 */

const NSE_HOLIDAYS_2025 = [
  '2025-02-26','2025-03-14','2025-03-31','2025-04-10',
  '2025-04-14','2025-04-18','2025-05-01','2025-08-15',
  '2025-08-27','2025-10-02','2025-10-24','2025-10-25',
  '2025-11-05','2025-12-25',
]

const NSE_HOLIDAYS_2026 = [
  '2026-01-15','2026-01-26','2026-03-03','2026-03-26',
  '2026-03-31','2026-04-03','2026-04-14','2026-05-01',
  '2026-05-28','2026-06-26','2026-09-14','2026-10-02',
  '2026-10-20','2026-11-08','2026-11-10','2026-11-24',
  '2026-12-25',
]

const HOLIDAY_SET = new Set([...NSE_HOLIDAYS_2025, ...NSE_HOLIDAYS_2026])

function toISO(d: Date): string {
  return d.toISOString().slice(0, 10)
}

function isHoliday(d: Date): boolean {
  const dow = d.getDay()
  if (dow === 0 || dow === 6) return true   // weekend
  return HOLIDAY_SET.has(toISO(d))
}

function prevTradingDay(d: Date): Date {
  const dt = new Date(d)
  for (let i = 0; i < 5; i++) {
    if (!isHoliday(dt)) return dt
    dt.setDate(dt.getDate() - 1)
  }
  return dt
}

function getNextExpiry(jsWeekday: number): { date: Date; dte: number } {
  const today = new Date(); today.setHours(0,0,0,0)
  const diff = (jsWeekday - today.getDay() + 7) % 7
  const raw = new Date(today); raw.setDate(today.getDate() + diff)
  const exp = prevTradingDay(raw)
  const dte = Math.round((exp.getTime() - today.getTime()) / 86_400_000)
  return { date: exp, dte }
}

function getLastTuesdayOfMonth(monthOffset: number): Date {
  const today = new Date()
  let yr = today.getFullYear(), mo = today.getMonth() + monthOffset
  while (mo > 11) { mo -= 12; yr++ }
  const lastDay = new Date(yr, mo + 1, 0)
  const offset = (lastDay.getDay() - 2 + 7) % 7
  return new Date(yr, mo, lastDay.getDate() - offset)
}

function getNextBNExpiry(): { date: Date; dte: number } {
  const today = new Date(); today.setHours(0,0,0,0)
  for (let m = 0; m < 4; m++) {
    const raw = getLastTuesdayOfMonth(m); raw.setHours(0,0,0,0)
    const d = prevTradingDay(raw); d.setHours(0,0,0,0)
    if (d >= today) {
      const dte = Math.round((d.getTime() - today.getTime()) / 86_400_000)
      return { date: d, dte }
    }
  }
  const raw = getLastTuesdayOfMonth(1)
  const d = prevTradingDay(raw)
  const dte = Math.round((d.getTime() - today.getTime()) / 86_400_000)
  return { date: d, dte }
}

function fmtDate(d: Date): string {
  const m = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']
  return `${d.getDate()} ${m[d.getMonth()]}`
}

function DteBadge({ dte }: { dte: number }) {
  const label = dte === 0 ? 'TODAY' : `${dte}d`
  const cls = dte <= 0 ? 'text-red-400 bg-red-900/30'
    : dte <= 2 ? 'text-red-400 bg-red-900/20'
    : dte <= 4 ? 'text-yellow-400 bg-yellow-900/20'
    : 'text-blue-400 bg-blue-900/10'
  return (
    <span className={`font-mono text-[10px] font-bold px-1.5 py-0.5 rounded ${cls}`}>
      {label}
    </span>
  )
}

export function ExpiryStrip() {
  const nifty = getNextExpiry(2)        // Tuesday
  const sensex = getNextExpiry(4)       // Thursday
  const bnifty = getNextBNExpiry()      // monthly last Tuesday

  return (
    <div className="border-t border-white/5 pt-2 mt-2 space-y-1.5 px-1">
      {[
        { label: 'NIFTY', info: nifty },
        { label: 'BNIFTY', info: bnifty },
        { label: 'SENSEX', info: sensex },
      ].map(({ label, info }) => (
        <div key={label} className="flex items-center justify-between text-[11px]">
          <span className="font-mono font-semibold text-t2">{label}</span>
          <span className="text-t3 font-mono text-[10px]">{fmtDate(info.date)}</span>
          <DteBadge dte={info.dte} />
        </div>
      ))}
    </div>
  )
}

/** 1-DTE theta crush warning banner — shows on expiry day / day before */
export function ThetaWarnBanner() {
  const nifty = getNextExpiry(2)
  const sensex = getNextExpiry(4)
  const bnifty = getNextBNExpiry()

  const cases: string[] = []
  if (nifty.dte <= 1)  cases.push(`NIFTY expires ${nifty.dte === 0 ? 'TODAY' : 'tomorrow'}`)
  if (sensex.dte <= 1) cases.push(`SENSEX expires ${sensex.dte === 0 ? 'TODAY' : 'tomorrow'}`)
  if (bnifty.dte <= 1) cases.push(`BANKNIFTY expires ${bnifty.dte === 0 ? 'TODAY' : 'tomorrow'}`)

  if (cases.length === 0) return null

  return (
    <div className="mx-4 mb-3 rounded-xl border border-red-500/60 bg-red-950/60 p-3">
      <div className="text-sm font-black text-red-400">⚠️ EXPIRY DAY — THETA CRUSH RISK</div>
      <div className="text-xs text-red-300 mt-1">{cases.join(' · ')}</div>
      <div className="text-[11px] text-red-400/70 mt-1">
        Premiums decay rapidly. Use 30–40% SL. Exit before 2:30 PM.
      </div>
    </div>
  )
}
