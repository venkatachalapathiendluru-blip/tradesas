import type { ChainStrike } from '../../api/types'

interface Props {
  strikes: ChainStrike[]
  atm: number
  ceWall: number
  peWall: number
}

const fmt = (n: number) => n > 0 ? n.toLocaleString('en-IN') : '—'
const fmtOI = (n: number) => n > 1_000_000 ? `${(n/1_000_000).toFixed(1)}M` : n > 1000 ? `${(n/1000).toFixed(0)}K` : n > 0 ? String(n) : '—'

export function OptionChainTable({ strikes, atm, ceWall, peWall }: Props) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[12px] font-mono">
        <thead>
          <tr className="text-[10px] text-slate-500 uppercase tracking-wider border-b border-white/5">
            <th className="text-right py-2 pr-3">CE Price</th>
            <th className="text-right py-2 pr-3">CE OI</th>
            <th className="text-right py-2 pr-3">CE IV</th>
            <th className="text-center py-2 px-3 text-[#8B5CF6]">STRIKE</th>
            <th className="text-left py-2 pl-3">PE IV</th>
            <th className="text-left py-2 pl-3">PE OI</th>
            <th className="text-left py-2 pl-3">PE Price</th>
          </tr>
        </thead>
        <tbody>
          {strikes.map((row) => {
            const isATM = row.strike === atm
            const isCEWall = row.strike === ceWall
            const isPEWall = row.strike === peWall
            return (
              <tr
                key={row.strike}
                className={`border-b border-white/[0.03] ${
                  isATM ? 'bg-[#8B5CF6]/8' : 'hover:bg-white/[0.02]'
                }`}
              >
                <td className={`text-right py-1.5 pr-3 font-bold ${isATM ? 'text-[#8B5CF6]' : 'text-slate-300'}`}>
                  {fmt(row.ce)}
                </td>
                <td className={`text-right py-1.5 pr-3 ${isCEWall ? 'text-[#FF4D6D] font-black' : 'text-slate-400'}`}>
                  {fmtOI(row.ce_oi)}
                </td>
                <td className="text-right py-1.5 pr-3 text-slate-500">
                  {row.ce_iv > 0 ? row.ce_iv.toFixed(1) + '%' : '—'}
                </td>
                <td className="text-center py-1.5 px-3">
                  <span className={`font-black ${isATM ? 'text-[#8B5CF6] text-sm' : 'text-slate-300'}`}>
                    {row.strike.toLocaleString()}
                    {isATM && <span className="text-[9px] text-[#8B5CF6] ml-1">ATM</span>}
                    {isCEWall && <span className="text-[9px] text-[#FF4D6D] ml-1">CE</span>}
                    {isPEWall && <span className="text-[9px] text-[#00C896] ml-1">PE</span>}
                  </span>
                </td>
                <td className="text-left py-1.5 pl-3 text-slate-500">
                  {row.pe_iv > 0 ? row.pe_iv.toFixed(1) + '%' : '—'}
                </td>
                <td className={`text-left py-1.5 pl-3 ${isPEWall ? 'text-[#00C896] font-black' : 'text-slate-400'}`}>
                  {fmtOI(row.pe_oi)}
                </td>
                <td className={`text-left py-1.5 pl-3 font-bold ${isATM ? 'text-[#8B5CF6]' : 'text-slate-300'}`}>
                  {fmt(row.pe)}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
