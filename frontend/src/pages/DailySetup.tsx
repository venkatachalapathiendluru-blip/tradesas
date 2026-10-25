import { useRealtime } from '../api/realtime'
import { useStore } from '../store'
import { dailySetupVixHealth, formatVix, vixTitle } from '../lib/vix'
import { Shield, Target, AlertTriangle, Brain, Activity } from 'lucide-react'

const REGIME_COLORS: Record<string, string> = {
  panic: 'text-red-400 bg-red-950/30 border-red-500/30',
  high_volatility: 'text-orange-400 bg-orange-950/30 border-orange-500/30',
  elevated_volatility: 'text-yellow-400 bg-yellow-950/30 border-yellow-500/30',
  bullish: 'text-green-400 bg-green-950/30 border-green-500/30',
  bearish: 'text-red-400 bg-red-950/30 border-red-500/30',
  put_supported: 'text-green-400 bg-green-950/30 border-green-500/30',
  call_dominated: 'text-red-400 bg-red-950/30 border-red-500/30',
  range_bound: 'text-blue-400 bg-blue-950/30 border-blue-500/30',
  neutral: 'text-slate-400 bg-slate-950/30 border-slate-500/30',
}

export function DailySetup() {
  const { index } = useStore()
  const { data, isLoading } = useRealtime()
  const sig = data?.signal

  return (
    <div className="p-3 md:p-4 max-w-6xl mx-auto space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <div className="text-label text-slate-500">Unified Setup</div>
          <h1 className="text-page-title text-white">{index} Daily Setup</h1>
        </div>
        {sig && (
          <div className={`px-3 py-1.5 rounded-full text-[11px] font-bold border ${REGIME_COLORS[sig.market_regime] || 'text-slate-400 border-white/10'}`}>
            {sig.market_regime?.replace(/_/g, ' ') || 'Loading…'}
          </div>
        )}
      </div>

      {isLoading ? <SetupLoading /> : !data ? (
        <div className="text-center py-16 text-slate-500">Cache warming…</div>
      ) : (
        <>
          {/* ═══ Hero Decision Card ═══ */}
          <DecisionHero data={data} />

          {/* ═══ Signal Component Breakdown ═══ */}
          <SignalBreakdown sig={sig} />

          {/* ═══ Market Context Grid ═══ */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <MarketHealthCard data={data} />
            <RiskCard data={data} />
            <RegimeInfo sig={sig} />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
            <SafetyScoreCard data={data} />
            <PositionSummaryCard data={data} />
            <RecommendationsCard data={data} />
          </div>

          <RecentSignalsTable rows={data.recent_signals || []} />

          {/* ═══ AI Coach ═══ */}
          {sig?.explanation && (
            <div className="card p-4">
              <div className="absolute inset-0 bg-gradient-to-r from-[#8B5CF6]/5 to-transparent rounded-[inherit]" />
              <div className="relative z-10 flex items-center gap-2 mb-2">
                <Brain className="h-4 w-4 text-[#8B5CF6]" />
                <span className="text-label text-slate-500">AI Coach</span>
              </div>
              <p className="relative z-10 text-sm text-slate-300 leading-relaxed">{sig.explanation}</p>
            </div>
          )}
        </>
      )}
    </div>
  )
}

function DecisionHero({ data }: { data: any }) {
  const sig = data.signal
  const dir = sig?.direction === 'CE' ? 'BULLISH' : sig?.direction === 'PE' ? 'BEARISH' : 'NEUTRAL'
  const action = sig?.trade_permission
  const isTradeable = action === 'BUY_CE' || action === 'BUY_PE'

  return (
    <div className={`rounded-2xl border-2 p-5 bg-opacity-5 relative overflow-hidden ${
      dir === 'BULLISH' ? 'border-green-500/30 bg-green-950/10' :
      dir === 'BEARISH' ? 'border-red-500/30 bg-red-950/10' :
      'border-yellow-500/20 bg-yellow-950/5'
    }`}>
      <div className={`absolute -top-10 -right-10 w-48 h-48 rounded-full opacity-[0.04] ${
        dir === 'BULLISH' ? 'bg-green-500' : dir === 'BEARISH' ? 'bg-red-500' : 'bg-yellow-500'
      }`} />

      <div className="flex items-start justify-between flex-wrap gap-4">
        <div>
          <div className="flex items-center gap-3 mb-2">
            <span className={`text-3xl font-black font-mono tracking-tight ${
              dir === 'BULLISH' ? 'text-green-400' : dir === 'BEARISH' ? 'text-red-400' : 'text-yellow-400'
            }`}>
              {dir === 'BULLISH' ? 'BUY CALL' : dir === 'BEARISH' ? 'BUY PUT' : 'NEUTRAL'}
            </span>
            <span className={`px-2.5 py-1 rounded-full text-[11px] font-bold ${
              sig?.confidence_label === 'HIGH' ? 'bg-green-950/40 text-green-400 border border-green-500/20' :
              sig?.confidence_label === 'MEDIUM' ? 'bg-yellow-950/40 text-yellow-400 border border-yellow-500/20' :
              'bg-red-950/40 text-red-400 border border-red-500/20'
            }`}>
              {sig?.confidence_label || 'LOW'}
            </span>
          </div>
          <div className="text-sm text-slate-400">
            {isTradeable ? `${sig?.direction_bias || dir} bias · ${sig?.trend_strength?.toFixed(0) || 0}% trend conviction` : 'No actionable trade at this time'}
          </div>
        </div>

        <div className="text-right">
          {sig?.premium > 0 && (
            <div className="text-3xl font-black font-mono text-white">₹{sig.premium.toFixed(0)}</div>
          )}
          {sig?.straddle > 0 && (
            <div className="text-[11px] text-slate-500 font-mono">Straddle ₹{sig.straddle.toFixed(0)}</div>
          )}
        </div>
      </div>

      {isTradeable && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mt-4">
          {[
            { l: 'Entry', v: `₹${sig.entry_lo?.toFixed(0) || '—'}–${sig.entry_hi?.toFixed(0) || '—'}`, c: 'text-blue-300' },
            { l: 'Stop Loss', v: `₹${sig.sl?.toFixed(0) || '—'}`, c: 'text-red-400' },
            { l: 'Target 1', v: `₹${sig.t1?.toFixed(0) || '—'}`, c: 'text-green-400' },
            { l: 'Target 2', v: `₹${sig.t2?.toFixed(0) || '—'}`, c: 'text-green-300' },
          ].map(({ l, v, c }) => (
            <div key={l} className="rounded-lg bg-black/20 border border-white/5 p-3">
              <div className="text-[9px] font-bold tracking-widest text-slate-500 uppercase">{l}</div>
              <div className={`text-base font-black font-mono mt-1 ${c}`}>{v}</div>
            </div>
          ))}
        </div>
      )}

      {sig?.safety_blockers?.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {sig.safety_blockers.map((b: string, i: number) => (
            <span key={i} className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[10px] font-bold bg-red-950/30 text-red-400 border border-red-500/20">
              <AlertTriangle className="h-3 w-3" /> {b}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

function SignalBreakdown({ sig }: { sig: any }) {
  if (!sig) return null
  const components = [
    { name: 'Put-Call Ratio', bias: sig.scenario?.bullish_prob && sig.scenario?.bullish_prob > 50 ? 'BULLISH' : sig.scenario?.bearish_prob && sig.scenario?.bearish_prob > 50 ? 'BEARISH' : 'NEUTRAL', value: `PCR ${sig.pcr?.toFixed(2)}` },
    { name: 'Volatility', bias: sig.iv_state === 'high' ? 'BEARISH' : sig.iv_state === 'low' ? 'BULLISH' : 'NEUTRAL', value: `IV ${sig.iv?.toFixed(1)}` },
    { name: 'OI Structure', bias: sig.ce_wall && sig.pe_wall && sig.ce_wall > sig.pe_wall ? 'BEARISH' : 'BULLISH', value: `CE ${sig.ce_wall} / PE ${sig.pe_wall}` },
    { name: 'Momentum', bias: sig.trend_strength > 0 ? 'BULLISH' : sig.trend_strength < 0 ? 'BEARISH' : 'NEUTRAL', value: `${sig.trend_strength?.toFixed(0)}%` },
    { name: 'Smart Money', bias: sig.entry_state === 'triggered' ? 'BULLISH' : 'NEUTRAL', value: sig.entry_state || 'waiting' },
  ]

  return (
    <div className="card overflow-hidden">
      <div className="relative z-10 px-4 py-3 border-b border-white/5 flex items-center gap-2">
        <Activity className="h-4 w-4 text-[#8B5CF6]" />
        <span className="text-label text-slate-500">Component Analysis</span>
      </div>
      <div className="divide-y divide-white/5">
        {components.map((c, i) => (
          <div key={i} className="px-4 py-2.5 flex items-center justify-between text-sm">
            <div className="flex items-center gap-3">
              <span className={`text-[10px] font-bold px-2 py-0.5 rounded ${
                c.bias === 'BULLISH' ? 'bg-green-950/30 text-green-400' :
                c.bias === 'BEARISH' ? 'bg-red-950/30 text-red-400' :
                'bg-slate-950/30 text-slate-400'
              }`}>
                {c.bias === 'BULLISH' ? '▲' : c.bias === 'BEARISH' ? '▼' : '◆'} {c.bias}
              </span>
              <span className="text-slate-300 font-medium">{c.name}</span>
            </div>
            <span className="text-[11px] font-mono text-slate-500">{c.value}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

function MarketHealthCard({ data }: { data: any }) {
  return (
    <div className="card p-4">
      <div className="flex items-center gap-2 mb-3">
        <Activity className="h-4 w-4 text-[#00C896]" />
        <span className="text-label text-slate-500">Market Health</span>
      </div>
      <div className="space-y-3">
        <HealthRow label="VIX" value={formatVix(data)} status={dailySetupVixHealth(data)} title={vixTitle(data)} />
        <HealthRow label="PCR" value={data.pcr?.toFixed(2)} status={data.pcr > 1.2 ? 'good' : data.pcr < 0.8 ? 'danger' : 'normal'} />
        <HealthRow label="Change" value={`${data.change_pct > 0 ? '+' : ''}${data.change_pct?.toFixed(2)}%`} status={Math.abs(data.change_pct || 0) > 1 ? 'danger' : 'normal'} />
        <HealthRow label="Status" value={data.status} status={data.status === 'live' ? 'good' : 'normal'} />
      </div>
    </div>
  )
}

function HealthRow({ label, value, status, title }: { label: string; value: string; status: 'good' | 'normal' | 'danger' | 'unavailable'; title?: string }) {
  const dotColor = status === 'good' ? 'bg-green-400' : status === 'danger' ? 'bg-red-400' : status === 'unavailable' ? 'bg-slate-500' : 'bg-yellow-400'
  return (
    <div className="flex items-center justify-between text-sm" title={title}>
      <div className="flex items-center gap-2">
        <span className={`w-1.5 h-1.5 rounded-full ${dotColor}`} />
        <span className="text-slate-400">{label}</span>
      </div>
      <span className="font-mono font-bold text-white">{value}</span>
    </div>
  )
}

function RiskCard({ data }: { data: any }) {
  const sig = data.signal
  const riskLevel = sig?.risk_level || 'MODERATE'
  const riskColor = riskLevel === 'LOW' ? 'text-[#00C896]' : riskLevel === 'HIGH' ? 'text-[#FF4D6D]' : 'text-[#F59E0B]'
  const riskBg = riskLevel === 'LOW' ? 'bg-[#00C896]/10 border-[#00C896]/15' : riskLevel === 'HIGH' ? 'bg-[#FF4D6D]/10 border-[#FF4D6D]/15' : 'bg-[#F59E0B]/10 border-[#F59E0B]/15'

  return (
    <div className="card p-4">
      <div className="flex items-center gap-2 mb-3">
        <Shield className="h-4 w-4 text-[#F59E0B]" />
        <span className="text-label text-slate-500">Risk Assessment</span>
      </div>
      <div className={`rounded-lg border ${riskBg} p-3 mb-3`}>
        <div className={`text-lg font-black ${riskColor}`}>{riskLevel}</div>
        <div className="text-[11px] text-slate-500">Overall risk level</div>
      </div>
      <div className="space-y-2 text-sm">
        <div className="flex justify-between"><span className="text-slate-400">DTE</span><span className="font-mono font-bold text-white">{data.signal?.dte ?? data.dte ?? '—'}</span></div>
        <div className="flex justify-between"><span className="text-slate-400">IV</span><span className="font-mono font-bold text-white">{sig?.iv?.toFixed(1)}</span></div>
        <div className="flex justify-between"><span className="text-slate-400">Breakeven</span><span className="font-mono font-bold text-white">{sig?.breakeven ? `₹${sig.breakeven.toFixed(0)}` : '—'}</span></div>
      </div>
    </div>
  )
}

function RegimeInfo({ sig }: { sig: any }) {
  return (
    <div className="card p-4">
      <div className="flex items-center gap-2 mb-3">
        <Target className="h-4 w-4 text-[#8B5CF6]" />
        <span className="text-label text-slate-500">Regime Context</span>
      </div>
      <div className="space-y-3 text-sm">
        <div>
          <div className="text-slate-400 mb-1">Market Regime</div>
          <div className={`px-2.5 py-1 rounded-md text-xs font-bold inline-block border ${
            REGIME_COLORS[sig?.market_regime] || 'text-slate-400 border-white/10 bg-white/5'
          }`}>
            {sig?.market_regime?.replace(/_/g, ' ') || '—'}
          </div>
        </div>
        {sig?.scenario && (
          <>
            <div className="flex justify-between"><span className="text-slate-400">Bullish</span><span className="font-mono font-bold text-green-400">{sig.scenario.bullish_prob || 0}%</span></div>
            <div className="flex justify-between"><span className="text-slate-400">Bearish</span><span className="font-mono font-bold text-red-400">{sig.scenario.bearish_prob || 0}%</span></div>
            <div className="flex justify-between"><span className="text-slate-400">Sideways</span><span className="font-mono font-bold text-yellow-400">{sig.scenario.sideways_prob || 0}%</span></div>
          </>
        )}
      </div>
    </div>
  )
}

function SafetyScoreCard({ data }: { data: any }) {
  const safety = data.safety
  const score = safety?.overall_score ?? 0
  const scoreColor = score >= 65 ? 'text-[#00C896]' : score >= 50 ? 'text-[#F59E0B]' : 'text-[#FF4D6D]'

  return (
    <div className="card p-4">
      <div className="flex items-center gap-2 mb-3">
        <Shield className="h-4 w-4 text-[#00C896]" />
        <span className="text-label text-slate-500">FastAPI Safety</span>
      </div>
      <div className={`text-3xl font-black font-mono ${scoreColor}`}>{score}</div>
      <div className="text-xs text-slate-500 mt-1">{safety?.suggested_side || 'Waiting for live safety score'}</div>
      <div className="mt-3 space-y-1.5">
        {(safety?.positive_factors || []).slice(0, 2).map((f: string) => (
          <div key={f} className="text-[11px] text-green-300">+ {f}</div>
        ))}
        {(safety?.negative_factors || []).slice(0, 2).map((f: string) => (
          <div key={f} className="text-[11px] text-red-300">- {f}</div>
        ))}
      </div>
    </div>
  )
}

function PositionSummaryCard({ data }: { data: any }) {
  const p = data.position_summary || {}
  const pnl = Number(p.unrealized_pnl || 0)
  const pnlColor = pnl > 0 ? 'text-[#00C896]' : pnl < 0 ? 'text-[#FF4D6D]' : 'text-white'

  return (
    <div className="card p-4">
      <div className="flex items-center gap-2 mb-3">
        <Target className="h-4 w-4 text-[#8B5CF6]" />
        <span className="text-label text-slate-500">Open Risk</span>
      </div>
      <div className="grid grid-cols-2 gap-2">
        <MetricTile label="Open" value={String(p.open_count || 0)} />
        <MetricTile label="Risk" value={`₹${Number(p.risk_open || 0).toFixed(0)}`} />
        <MetricTile label="MTM" value={`₹${pnl.toFixed(0)}`} valueClass={pnlColor} />
        <MetricTile label="Day P&L" value={`₹${Number(p.day_pnl || 0).toFixed(0)}`} valueClass={pnlColor} />
      </div>
    </div>
  )
}

function MetricTile({ label, value, valueClass = 'text-white' }: { label: string; value: string; valueClass?: string }) {
  return (
    <div className="rounded-lg bg-black/20 border border-white/5 p-2">
      <div className="text-[9px] font-bold tracking-widest text-slate-500 uppercase">{label}</div>
      <div className={`text-sm font-black font-mono mt-1 ${valueClass}`}>{value}</div>
    </div>
  )
}

function RecommendationsCard({ data }: { data: any }) {
  const items = data.recommendations || []

  return (
    <div className="card p-4">
      <div className="flex items-center gap-2 mb-3">
        <Brain className="h-4 w-4 text-[#F59E0B]" />
        <span className="text-label text-slate-500">Trading Rules</span>
      </div>
      <div className="space-y-2">
        {items.slice(0, 4).map((item: string) => (
          <div key={item} className="text-xs leading-relaxed text-slate-300 border-l border-white/10 pl-3">
            {item}
          </div>
        ))}
      </div>
    </div>
  )
}

function RecentSignalsTable({ rows }: { rows: any[] }) {
  if (!rows.length) return null

  return (
    <div className="card overflow-hidden">
      <div className="px-4 py-3 border-b border-white/5 flex items-center gap-2">
        <Activity className="h-4 w-4 text-[#00C896]" />
        <span className="text-label text-slate-500">Recent Signals</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-black/20 text-slate-500">
            <tr>
              {['Time', 'Side', 'Strike', 'Entry', 'SL', 'T1', 'Outcome'].map(h => (
                <th key={h} className="px-3 py-2 text-left font-bold uppercase tracking-wider">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5">
            {rows.map((r) => (
              <tr key={r.id} className="text-slate-300">
                <td className="px-3 py-2 font-mono text-slate-500">{r.generated_at}</td>
                <td className={`px-3 py-2 font-bold ${r.direction === 'CE' ? 'text-green-400' : r.direction === 'PE' ? 'text-red-400' : 'text-slate-400'}`}>{r.direction}</td>
                <td className="px-3 py-2 font-mono">{r.strike || '—'}</td>
                <td className="px-3 py-2 font-mono">₹{Number(r.entry_lo || 0).toFixed(0)}-₹{Number(r.entry_hi || 0).toFixed(0)}</td>
                <td className="px-3 py-2 font-mono text-red-300">₹{Number(r.stop_loss || 0).toFixed(0)}</td>
                <td className="px-3 py-2 font-mono text-green-300">₹{Number(r.target1 || 0).toFixed(0)}</td>
                <td className="px-3 py-2">
                  <span className="rounded bg-white/5 px-2 py-1 text-[10px] font-bold text-slate-400">{r.outcome || 'PENDING'}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function SetupLoading() {
  return (
    <div className="space-y-3">
      <div className="h-44 animate-pulse rounded-2xl bg-white/5" />
      <div className="h-32 animate-pulse rounded-xl bg-white/5" />
      <div className="grid grid-cols-3 gap-3">
        {[0, 1, 2].map(i => <div key={i} className="h-36 animate-pulse rounded-xl bg-white/5" />)}
      </div>
    </div>
  )
}
