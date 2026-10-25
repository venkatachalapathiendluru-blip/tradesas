import { useOptionChain } from '../api/optionchain'
import { OptionChainTable } from '../components/trading/OptionChainTable'
import { SignalCard } from '../components/trading/SignalCard'
import { ThetaWarnBanner } from '../components/trading/ExpiryBadge'
import { ProDeskRail } from '../components/trading/ProDeskRail'
import { useStore } from '../store'
import { formatVix } from '../lib/vix'

export function OptionChainPage() {
  const { index } = useStore()
  const { data: chain, isLoading, isError } = useOptionChain(10)

  const meta = chain?.meta

  return (
    <div className="p-3 md:p-4 max-w-6xl mx-auto">
      <ThetaWarnBanner />

      <div className="mb-3 flex items-center justify-between flex-wrap gap-3">
        <div>
          <div className="text-label text-slate-500">Option Chain</div>
          <h1 className="text-page-title text-white">{index} Live Chain</h1>
        </div>
        {meta && (
          <div className="flex gap-3 flex-wrap">
            {[
              { l: 'Spot',   v: `₹${meta.spot.toLocaleString('en-IN',{maximumFractionDigits:1})}` },
              { l: 'VIX',   v: formatVix(meta) },
              { l: 'PCR',   v: meta.pcr.toFixed(2) },
              { l: 'Expiry',v: meta.expiry },
            ].map(({ l, v }) => (
              <div key={l} className="text-center">
                <div className="text-label text-slate-600">{l}</div>
                <div className="text-sm font-mono font-black text-white">{v}</div>
              </div>
            ))}
          </div>
        )}
      </div>

      {meta && (
        <div className="mb-3">
          <SignalCard index={index} spot={meta.spot} atm={meta.atm} signal={meta.signal} />
        </div>
      )}

      <div className="mb-3">
        <ProDeskRail />
      </div>

      <div className="card overflow-hidden">
        <div className="px-4 py-3 border-b border-white/5 flex items-center justify-between">
          <span className="text-label text-slate-500">Live Chain — ATM ±10</span>
          {meta && (
            <span className="text-xs text-slate-500">
              CE Wall <span className="text-[#FF4D6D] font-mono font-black">{meta.ce_wall.toLocaleString()}</span>
              &nbsp;·&nbsp;
              PE Wall <span className="text-[#00C896] font-mono font-black">{meta.pe_wall.toLocaleString()}</span>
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
        ) : isError ? (
          <div className="h-48 flex items-center justify-center text-red-400">
            Failed to load chain — check FastAPI (:8003) is running
          </div>
        ) : (
          <div className="h-48 flex items-center justify-center text-slate-500">Cache warming…</div>
        )}
      </div>
    </div>
  )
}
