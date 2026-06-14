import { useState, useEffect } from 'react'
import { Brain, RefreshCw, Search, TrendingUp, TrendingDown, Minus } from 'lucide-react'

interface PatternRecord {
  id: number
  date: string
  open: number
  high: number
  low: number
  close: number
  points: number
  decision: string
  has_warning: boolean
  patterns: PatternInfo[]
}

interface PatternInfo {
  id: number
  name: string
  interval: string
  reliability: number
  bias: string
  warning: boolean
  description?: string
}

const INTERVALS = ['1d', '1h', '30m']
const LIMITS = [20, 50, 100]

function decisionColor(d: string) {
  return d === 'Bullish' ? 'text-emerald-400' : d === 'Bearish' ? 'text-red-400' : 'text-slate-400'
}

function biasIcon(b: string) {
  if (!b) return <Minus className="h-3 w-3 text-slate-500" />
  const u = b.toUpperCase()
  return u.includes('BULL') ? <TrendingUp className="h-3 w-3 text-emerald-400" /> :
         u.includes('BEAR') ? <TrendingDown className="h-3 w-3 text-red-400" /> :
         <Minus className="h-3 w-3 text-slate-400" />
}

export function PatternAIPage() {
  const [interval, setInterval] = useState('1d')
  const [limit, setLimit] = useState(20)
  const [records, setRecords] = useState<PatternRecord[]>([])
  const [loading, setLoading] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [scanMsg, setScanMsg] = useState('')
  const [expanded, setExpanded] = useState<number | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      const r = await fetch(`/marketdata/api/pattern-search/?interval=${interval}&limit=${limit}`)
      const d = await r.json()
      setRecords(d.records ?? [])
    } catch { /* ignore */ }
    finally { setLoading(false) }
  }

  useEffect(() => { load() }, [interval, limit])

  const scan = async () => {
    setScanning(true)
    setScanMsg('')
    try {
      const r = await fetch(`/marketdata/api/scan-patterns/?index=NIFTY&interval=${interval}&limit=${limit}`)
      const d = await r.json()
      setScanMsg(`Scanned ${d.total_scanned ?? 0} records · ${d.new_patterns ?? 0} new patterns found`)
      await load()
    } catch {
      setScanMsg('Scan failed')
    } finally { setScanning(false) }
  }

  const withPatterns = records.filter(r => r.patterns.length > 0)
  const withWarnings = records.filter(r => r.has_warning)

  return (
    <div className="p-3 md:p-4 max-w-5xl mx-auto space-y-3">
      {/* Header */}
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <Brain className="h-5 w-5 text-[#8B5CF6]" />
          <div>
            <div className="text-label text-slate-500">Machine Learning</div>
            <h1 className="text-page-title text-white">Pattern AI</h1>
          </div>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <div className="flex gap-1 bg-black/30 p-0.5 rounded-lg">
            {INTERVALS.map(iv => (
              <button key={iv} onClick={() => setInterval(iv)}
                className={`px-2.5 py-1 rounded-md text-[11px] font-bold transition-all ${interval === iv ? 'bg-[#8B5CF6] text-white' : 'text-slate-400 hover:text-white'}`}>
                {iv}
              </button>
            ))}
          </div>
          <div className="flex gap-1 bg-black/30 p-0.5 rounded-lg">
            {LIMITS.map(l => (
              <button key={l} onClick={() => setLimit(l)}
                className={`px-2.5 py-1 rounded-md text-[11px] font-bold transition-all ${limit === l ? 'bg-[#8B5CF6] text-white' : 'text-slate-400 hover:text-white'}`}>
                {l}
              </button>
            ))}
          </div>
          <button onClick={scan} disabled={scanning}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#8B5CF6] text-white text-[11px] font-bold hover:bg-[#7C3AED] transition-colors disabled:opacity-50">
            {scanning ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />}
            {scanning ? 'Scanning…' : 'Scan Patterns'}
          </button>
          <button onClick={load} disabled={loading}
            className="p-1.5 rounded-md bg-white/5 hover:bg-white/10 transition-colors">
            <RefreshCw className={`h-3.5 w-3.5 text-slate-400 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {scanMsg && (
        <div className="card border border-[#8B5CF6]/30 p-3 text-[#A78BFA] text-xs">{scanMsg}</div>
      )}

      {/* Summary cards */}
      <div className="grid grid-cols-3 gap-3">
        {[
          { label: 'Records Loaded', value: records.length, sub: `${interval} interval` },
          { label: 'With Patterns', value: withPatterns.length, sub: 'detected', color: 'text-[#8B5CF6]' },
          { label: 'Warnings', value: withWarnings.length, sub: 'flagged', color: withWarnings.length > 0 ? 'text-amber-400' : 'text-slate-400' },
        ].map(({ label, value, sub, color }) => (
          <div key={label} className="card p-3">
            <div className="text-[9px] uppercase tracking-widest text-slate-500">{label}</div>
            <div className={`text-2xl font-black font-mono ${color ?? 'text-white'}`}>{value}</div>
            <div className="text-[10px] text-slate-600 mt-0.5">{sub}</div>
          </div>
        ))}
      </div>

      {/* Records table */}
      <div className="card p-0 overflow-hidden">
        <div className="px-4 py-2.5 border-b border-white/[0.05]">
          <div className="text-label text-slate-500">Market Records with Pattern Detection</div>
        </div>
        {loading ? (
          <div className="p-8 text-center text-slate-500 text-sm">Loading…</div>
        ) : records.length === 0 ? (
          <div className="p-8 text-center">
            <Brain className="h-8 w-8 text-slate-700 mx-auto mb-2" />
            <div className="text-sm text-slate-400">No records found</div>
            <div className="text-xs text-slate-600 mt-1">Click Scan Patterns to detect candlestick patterns in historical data.</div>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-white/[0.05]">
                  {['Date', 'O', 'H', 'L', 'C', 'Pts', 'Trend', 'Patterns', 'Bias'].map(h => (
                    <th key={h} className="px-3 py-2 text-left text-[9px] font-bold uppercase tracking-widest text-slate-600 whitespace-nowrap">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {records.map((r) => (
                  <>
                    <tr
                      key={r.id}
                      onClick={() => setExpanded(expanded === r.id ? null : r.id)}
                      className={`border-b border-white/[0.03] cursor-pointer transition-colors hover:bg-white/[0.02] ${r.has_warning ? 'bg-amber-950/10' : ''}`}
                    >
                      <td className="px-3 py-1.5 text-slate-300 whitespace-nowrap">{r.date}</td>
                      <td className="px-3 py-1.5 font-mono text-slate-400">{r.open.toFixed(0)}</td>
                      <td className="px-3 py-1.5 font-mono text-emerald-400">{r.high.toFixed(0)}</td>
                      <td className="px-3 py-1.5 font-mono text-red-400">{r.low.toFixed(0)}</td>
                      <td className="px-3 py-1.5 font-mono text-white font-bold">{r.close.toFixed(0)}</td>
                      <td className={`px-3 py-1.5 font-mono font-bold ${r.points >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                        {r.points >= 0 ? '+' : ''}{r.points.toFixed(1)}
                      </td>
                      <td className={`px-3 py-1.5 font-bold ${decisionColor(r.decision)}`}>{r.decision}</td>
                      <td className="px-3 py-1.5">
                        {r.patterns.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {r.patterns.slice(0, 2).map((p, i) => (
                              <span key={i} className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${p.warning ? 'bg-amber-950/60 text-amber-400' : 'bg-[#8B5CF6]/20 text-[#A78BFA]'}`}>
                                {p.name}
                              </span>
                            ))}
                            {r.patterns.length > 2 && <span className="text-slate-600 text-[9px]">+{r.patterns.length - 2}</span>}
                          </div>
                        ) : (
                          <span className="text-slate-700">—</span>
                        )}
                      </td>
                      <td className="px-3 py-1.5">
                        <div className="flex items-center gap-1">
                          {r.patterns.length > 0 ? biasIcon(r.patterns[0]?.bias ?? '') : <Minus className="h-3 w-3 text-slate-700" />}
                        </div>
                      </td>
                    </tr>
                    {expanded === r.id && r.patterns.length > 0 && (
                      <tr key={`exp-${r.id}`} className="bg-black/20">
                        <td colSpan={9} className="px-4 py-3">
                          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                            {r.patterns.map((p, i) => (
                              <div key={i} className="bg-black/30 rounded-lg p-3">
                                <div className="flex items-center justify-between mb-1">
                                  <span className="text-xs font-bold text-white">{p.name}</span>
                                  <div className="flex items-center gap-1.5">
                                    <span className={`text-[10px] px-1.5 py-0.5 rounded font-bold ${p.bias?.toUpperCase().includes('BULL') ? 'bg-emerald-950/50 text-emerald-400' : p.bias?.toUpperCase().includes('BEAR') ? 'bg-red-950/50 text-red-400' : 'bg-slate-800 text-slate-400'}`}>
                                      {p.bias || 'NEUTRAL'}
                                    </span>
                                    <span className="text-[10px] text-slate-500">{p.reliability}% reliable</span>
                                  </div>
                                </div>
                                {p.description && <div className="text-[10px] text-slate-500">{p.description}</div>}
                              </div>
                            ))}
                          </div>
                        </td>
                      </tr>
                    )}
                  </>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
