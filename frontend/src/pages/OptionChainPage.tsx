import { useOptionChain } from '../api/optionchain'
import { OptionChainTable } from '../components/trading/OptionChainTable'
import { SignalCard } from '../components/trading/SignalCard'
import { ThetaWarnBanner } from '../components/trading/ExpiryBadge'
import { useStore } from '../store'

export function OptionChainPage() {
  const { index } = useStore()
  const { data: chain, isLoading } = useOptionChain(10)

  const meta = chain?.meta

  return (
    <div className="p-4 max-w-5xl mx-auto">
      <ThetaWarnBanner />

      <div className="mb-4 flex items-center justify-between flex-wrap gap-3">
        <div>
          <div className="text-[10px] font-bold tracking-widest text-blue-400 uppercase mb-1">📊 Option Chain</div>
          <h1 className="text-2xl font-black text-white">{index} Live Chain</h1>
        </div>
        {meta && (
          <div className="flex gap-3 flex-wrap">
            {[
              { l: 'Spot',   v: `₹${meta.spot.toLocaleString('en-IN',{maximumFractionDigits:1})}` },
              { l: 'VIX',   v: meta.vix.toFixed(2) },
              { l: 'PCR',   v: meta.pcr.toFixed(2) },
              { l: 'Expiry',v: meta.expiry },
            ].map(({ l, v }) => (
              <div key={l} className="text-center">
                <div className="text-[9px] text-slate-500 uppercase tracking-wider">{l}</div>
                <div className="text-sm font-mono font-bold text-white">{v}</div>
              </div>
            ))}
          </div>
        )}
      </div>

      {meta && (
        <div className="mb-4">
          <SignalCard index={index} spot={meta.spot} atm={meta.atm} signal={meta.signal} />
        </div>
      )}

      <div className="rounded-2xl bg-[var(--bg-panel)] border border-white/7 overflow-hidden">
        <div className="px-4 py-3 border-b border-white/5 flex items-center justify-between">
          <span className="text-[10px] font-bold tracking-widest text-slate-400 uppercase">Live Chain — ATM ±10</span>
          {meta && (
            <span className="text-xs text-slate-500">
              CE Wall <span className="text-red-400 font-mono font-bold">{meta.ce_wall.toLocaleString()}</span>
              &nbsp;·&nbsp;
              PE Wall <span className="text-green-400 font-mono font-bold">{meta.pe_wall.toLocaleString()}</span>
            </span>
          )}
        </div>
        {isLoading ? (
          <div className="h-96 flex items-center justify-center text-slate-500">Loading chain…</div>
        ) : chain ? (
          <OptionChainTable
            strikes={chain.strikes}
            atm={chain.meta.atm}
            ceWall={chain.meta.ce_wall}
            peWall={chain.meta.pe_wall}
          />
        ) : (
          <div className="h-48 flex items-center justify-center text-slate-500">Cache warming…</div>
        )}
      </div>
    </div>
  )
}
