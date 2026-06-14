import { useState, useEffect, useCallback } from 'react'
import { Database, TrendingUp, TrendingDown, Minus, RefreshCw, ChevronUp, ChevronDown } from 'lucide-react'
import { useStore } from '../store'

interface HistoricalRecord {
  date: string
  day: string
  open: number
  high: number
  low: number
  close: number
  points: number
  pct: number
  vix: number | null
  pcr: number | null
  fii_net: number
  dii_net: number
  decision: 'Bullish' | 'Bearish' | 'Neutral'
  is_expiry_week: boolean
}

interface Summary {
  bullish: number
  bearish: number
  neutral: number
  bullish_pct: number
  bearish_pct: number
  neutral_pct: number
}

interface HistoricalResponse {
  index: string
  period: string
  total: number
  summary: Summary
  records: HistoricalRecord[]
}

const PERIODS = [
  { value: 'week',    label: '1 Week' },
  { value: 'month',   label: '1 Month' },
  { value: '3months', label: '3 Months' },
  { value: '6months', label: '6 Months' },
  { value: 'year',    label: '1 Year' },
  { value: 'all',     label: 'All Time' },
]

const fmt = (n: number, dec = 2) => n.toFixed(dec)
const fmtCr = (n: number) => {
  const abs = Math.abs(n)
  if (abs >= 1000) return `${(n / 1000).toFixed(1)}K`
  return fmt(n, 0)
}

export function HistoricalDataPage() {
  const { index, setIndex } = useStore()
  const [period, setPeriod] = useState('3months')
  const [data, setData] = useState<HistoricalResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [sort, setSort] = useState<{ col: keyof HistoricalRecord; dir: 'asc' | 'desc' }>({ col: 'date', dir: 'desc' })
  const [filter, setFilter] = useState<'all' | 'Bullish' | 'Bearish' | 'Neutral'>('all')

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await fetch(`/marketdata/api/historical/?index=${index}&period=${period}`)
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const json = await res.json()
      setData(json)
    } catch (e: any) {
      setError(e.message || 'Failed to load historical data')
    } finally {
      setLoading(false)
    }
  }, [index, period])

  useEffect(() => { load() }, [load])

  const toggleSort = (col: keyof HistoricalRecord) => {
    setSort(prev => prev.col === col
      ? { col, dir: prev.dir === 'asc' ? 'desc' : 'asc' }
      : { col, dir: 'desc' })
  }

  const sorted = data ? [...data.records]
    .filter(r => filter === 'all' || r.decision === filter)
    .sort((a, b) => {
      const av = a[sort.col] ?? 0
      const bv = b[sort.col] ?? 0
      const cmp = av < bv ? -1 : av > bv ? 1 : 0
      return sort.dir === 'asc' ? cmp : -cmp
    }) : []

  const decisionStyle = (d: string) =>
    d === 'Bullish' ? 'text-emerald-400 bg-emerald-950/40' :
    d === 'Bearish' ? 'text-red-400 bg-red-950/40' :
    'text-slate-400 bg-slate-800/40'

  const SortIcon = ({ col }: { col: keyof HistoricalRecord }) => {
    if (sort.col !== col) return <span className="opacity-20 text-[9px]">↕</span>
    return sort.dir === 'asc'
      ? <ChevronUp className="h-3 w-3 text-[#8B5CF6]" />
      : <ChevronDown className="h-3 w-3 text-[#8B5CF6]" />
  }

  const Th = ({ label, col }: { label: string; col: keyof HistoricalRecord }) => (
    <th
      className="px-3 py-2 text-left text-[10px] font-bold text-slate-500 uppercase tracking-wider cursor-pointer hover:text-slate-300 select-none whitespace-nowrap"
      onClick={() => toggleSort(col)}
    >
      <span className="flex items-center gap-1">{label} <SortIcon col={col} /></span>
    </th>
  )

  return (
    <div className="p-3 md:p-4 max-w-7xl mx-auto space-y-3">
      {/* Header */}
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <Database className="h-5 w-5 text-[#8B5CF6]" />
          <div>
            <div className="text-label text-slate-500">Market Records</div>
            <h1 className="text-page-title text-white">Historical Data</h1>
          </div>
        </div>
        <button
          onClick={load}
          disabled={loading}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-[6px] bg-white/5 hover:bg-white/10 text-slate-400 hover:text-white text-xs transition-all border border-white/10"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      </div>

      {/* Controls */}
      <div className="flex flex-wrap gap-2 items-center">
        {/* Index */}
        <div className="flex rounded-lg overflow-hidden border border-white/10">
          {(['NIFTY', 'SENSEX'] as const).map(idx => (
            <button
              key={idx}
              onClick={() => setIndex(idx)}
              className={`px-3 py-1.5 text-xs font-bold transition-all ${
                index === idx
                  ? 'bg-[#8B5CF6] text-white'
                  : 'text-slate-400 hover:text-white hover:bg-white/5'
              }`}
            >
              {idx}
            </button>
          ))}
        </div>

        {/* Period */}
        <div className="flex rounded-lg overflow-hidden border border-white/10">
          {PERIODS.map(p => (
            <button
              key={p.value}
              onClick={() => setPeriod(p.value)}
              className={`px-3 py-1.5 text-xs font-bold transition-all ${
                period === p.value
                  ? 'bg-[#8B5CF6]/20 text-[#8B5CF6]'
                  : 'text-slate-500 hover:text-slate-300 hover:bg-white/5'
              }`}
            >
              {p.label}
            </button>
          ))}
        </div>

        {/* Trend filter */}
        <div className="flex rounded-lg overflow-hidden border border-white/10 ml-auto">
          {(['all', 'Bullish', 'Bearish', 'Neutral'] as const).map(f => (
            <button
              key={f}
              onClick={() => setFilter(f)}
              className={`px-3 py-1.5 text-xs font-bold transition-all capitalize ${
                filter === f
                  ? f === 'Bullish' ? 'bg-emerald-950/60 text-emerald-400'
                  : f === 'Bearish' ? 'bg-red-950/60 text-red-400'
                  : f === 'Neutral' ? 'bg-slate-700/60 text-slate-300'
                  : 'bg-white/10 text-white'
                  : 'text-slate-500 hover:text-slate-300 hover:bg-white/5'
              }`}
            >
              {f === 'all' ? 'All' : f}
            </button>
          ))}
        </div>
      </div>

      {/* Summary Cards */}
      {data && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
          <div className="card p-3 text-center">
            <div className="text-[10px] text-slate-500 uppercase tracking-wider">Total Days</div>
            <div className="text-2xl font-black text-white mt-1">{data.total}</div>
          </div>
          <div className="card p-3 text-center border-emerald-500/20">
            <div className="text-[10px] text-emerald-500 uppercase tracking-wider flex items-center justify-center gap-1">
              <TrendingUp className="h-3 w-3" /> Bullish
            </div>
            <div className="text-2xl font-black text-emerald-400 mt-1">{data.summary.bullish}</div>
            <div className="text-[10px] text-slate-600">{data.summary.bullish_pct}%</div>
          </div>
          <div className="card p-3 text-center border-red-500/20">
            <div className="text-[10px] text-red-500 uppercase tracking-wider flex items-center justify-center gap-1">
              <TrendingDown className="h-3 w-3" /> Bearish
            </div>
            <div className="text-2xl font-black text-red-400 mt-1">{data.summary.bearish}</div>
            <div className="text-[10px] text-slate-600">{data.summary.bearish_pct}%</div>
          </div>
          <div className="card p-3 text-center">
            <div className="text-[10px] text-slate-500 uppercase tracking-wider flex items-center justify-center gap-1">
              <Minus className="h-3 w-3" /> Neutral
            </div>
            <div className="text-2xl font-black text-slate-300 mt-1">{data.summary.neutral}</div>
            <div className="text-[10px] text-slate-600">{data.summary.neutral_pct}%</div>
          </div>
        </div>
      )}

      {/* Bullish/Bearish bar */}
      {data && data.total > 0 && (
        <div className="card p-3 space-y-1.5">
          <div className="text-[10px] text-slate-500 font-bold uppercase">Market Bias Distribution</div>
          <div className="flex h-3 rounded-full overflow-hidden gap-0.5">
            <div className="bg-emerald-500 h-full transition-all" style={{ width: `${data.summary.bullish_pct}%` }} title={`Bullish ${data.summary.bullish_pct}%`} />
            <div className="bg-red-500 h-full transition-all" style={{ width: `${data.summary.bearish_pct}%` }} title={`Bearish ${data.summary.bearish_pct}%`} />
            <div className="bg-slate-600 h-full transition-all flex-1" title={`Neutral ${data.summary.neutral_pct}%`} />
          </div>
          <div className="flex gap-4 text-[10px]">
            <span className="text-emerald-400">● Bullish {data.summary.bullish_pct}%</span>
            <span className="text-red-400">● Bearish {data.summary.bearish_pct}%</span>
            <span className="text-slate-500">● Neutral {data.summary.neutral_pct}%</span>
          </div>
        </div>
      )}

      {/* Error */}
      {error && (
        <div className="card p-4 border-red-500/30 bg-red-950/20">
          <p className="text-red-400 text-sm">{error}</p>
        </div>
      )}

      {/* Loading */}
      {loading && (
        <div className="card p-8 text-center text-slate-500 animate-pulse">
          Loading historical data…
        </div>
      )}

      {/* Table */}
      {!loading && sorted.length === 0 && !error && (
        <div className="card p-8 text-center">
          <Database className="h-8 w-8 text-slate-700 mx-auto mb-3" />
          <p className="text-slate-500 text-sm">No records found.</p>
          <p className="text-slate-600 text-xs mt-1">Sync market data from the Daily Setup page first.</p>
        </div>
      )}

      {!loading && sorted.length > 0 && (
        <div className="card overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-[11px]">
              <thead className="bg-white/[0.03] border-b border-white/5">
                <tr>
                  <Th label="Date" col="date" />
                  <th className="px-3 py-2 text-left text-[10px] font-bold text-slate-500 uppercase tracking-wider">Day</th>
                  <Th label="Open" col="open" />
                  <Th label="High" col="high" />
                  <Th label="Low" col="low" />
                  <Th label="Close" col="close" />
                  <Th label="Points" col="points" />
                  <Th label="%" col="pct" />
                  <Th label="VIX" col="vix" />
                  <Th label="PCR" col="pcr" />
                  <Th label="FII Net (Cr)" col="fii_net" />
                  <Th label="DII Net (Cr)" col="dii_net" />
                  <th className="px-3 py-2 text-left text-[10px] font-bold text-slate-500 uppercase tracking-wider">Trend</th>
                </tr>
              </thead>
              <tbody>
                {sorted.map((r, i) => {
                  const isGreen = r.decision === 'Bullish'
                  const isRed = r.decision === 'Bearish'
                  const pctColor = r.pct > 0 ? 'text-emerald-400' : r.pct < 0 ? 'text-red-400' : 'text-slate-400'
                  const fiiColor = r.fii_net > 0 ? 'text-emerald-400' : r.fii_net < 0 ? 'text-red-400' : 'text-slate-400'
                  const diiColor = r.dii_net > 0 ? 'text-emerald-400' : r.dii_net < 0 ? 'text-red-400' : 'text-slate-400'

                  return (
                    <tr
                      key={r.date}
                      className={`border-b border-white/[0.03] transition-colors hover:bg-white/[0.03] ${
                        isGreen ? 'bg-emerald-950/10' : isRed ? 'bg-red-950/10' : ''
                      } ${i % 2 === 0 ? '' : 'bg-white/[0.01]'}`}
                    >
                      <td className="px-3 py-2 font-mono text-slate-300 whitespace-nowrap">
                        {r.date}
                        {r.is_expiry_week && (
                          <span className="ml-1 px-1 py-0.5 rounded text-[8px] bg-[#8B5CF6]/20 text-[#8B5CF6] font-bold">EXP</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-slate-500 font-medium">{r.day}</td>
                      <td className="px-3 py-2 font-mono text-slate-300">{fmt(r.open)}</td>
                      <td className="px-3 py-2 font-mono text-emerald-400">{fmt(r.high)}</td>
                      <td className="px-3 py-2 font-mono text-red-400">{fmt(r.low)}</td>
                      <td className="px-3 py-2 font-mono font-bold text-white">{fmt(r.close)}</td>
                      <td className={`px-3 py-2 font-mono font-bold ${pctColor}`}>
                        {r.points > 0 ? '+' : ''}{fmt(r.points)}
                      </td>
                      <td className={`px-3 py-2 font-mono font-bold ${pctColor}`}>
                        {r.pct > 0 ? '+' : ''}{fmt(r.pct)}%
                      </td>
                      <td className="px-3 py-2 font-mono text-amber-400">
                        {r.vix != null ? fmt(r.vix) : '—'}
                      </td>
                      <td className="px-3 py-2 font-mono text-blue-400">
                        {r.pcr != null ? fmt(r.pcr) : '—'}
                      </td>
                      <td className={`px-3 py-2 font-mono font-bold ${fiiColor}`}>
                        {r.fii_net > 0 ? '+' : ''}{fmtCr(r.fii_net)}
                      </td>
                      <td className={`px-3 py-2 font-mono font-bold ${diiColor}`}>
                        {r.dii_net > 0 ? '+' : ''}{fmtCr(r.dii_net)}
                      </td>
                      <td className="px-3 py-2">
                        <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${decisionStyle(r.decision)}`}>
                          {r.decision === 'Bullish' ? '▲ ' : r.decision === 'Bearish' ? '▼ ' : '— '}
                          {r.decision}
                        </span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div className="px-3 py-2 border-t border-white/5 text-[10px] text-slate-600">
            Showing {sorted.length} of {data?.total} records · Click column headers to sort
          </div>
        </div>
      )}
    </div>
  )
}
