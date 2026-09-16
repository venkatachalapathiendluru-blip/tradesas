import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { usePositionStore, type PositionData, type PortfolioSnapshot, type PositionSummary } from '../store/positionStore'

export interface PositionSummaryContract {
  open_count: number
  total_pnl_rs: number | null
  total_invested: number
  total_pnl_pct: number | null
  timestamp?: string
  today_pnl?: number
  paper_count?: number
  live_count?: number
}

export interface PositionsResponse {
  positions: PositionData[]
  summary: PositionSummaryContract
  portfolio?: PortfolioSnapshot
}

export interface TradeDetail {
  id: number
  instrument: string
  index: string
  strike: number
  option_type: string
  strategy_name: string
  status: string
  status_label: string
  order_type: string
  product: string
  contract: string
  exchange: string
  buy_order_id: string
  sl_order_id: string
  entry_price: number
  exit_price: number | null
  sl_price: number
  target_price: number
  lots: number
  lot_size: number
  quantity: number
  pnl: number
  brokerage: number
  exit_reason: string | null
  paper_trade: boolean
  created_at: string
  created_date: string
  closed_at: string | null
  trigger_quote: {
    ltp: number
    bid: number | null
    ask: number | null
    mid: number | null
    source: string | null
    data_source: string | null
    instrument_key: string | null
    received_at: string | null
    age_s: number
    provenance: string | null
  } | null
  max_favorable_ltp: number | null
  max_adverse_ltp: number | null
}

export interface TradeOrderRow {
  id: number
  index: string
  strike: number
  type: string
  lots: number
  entry: number
  sl: number
  target: number
  exit: number | null
  pnl: number
  status: string
  exit_reason: string | null
  paper: boolean
  created: string
}

let _csrfPromise: Promise<string> | null = null

function readCsrfToken(): string {
  return document.cookie.split('; ').find((c) => c.startsWith('csrftoken='))?.split('=')[1] ?? ''
}

/** Ensure a csrftoken cookie exists for authenticated POST endpoints.
 *  Seeded once via the existing Django positions page (ensure_csrf_cookie).
 */
function ensureCsrfToken(): Promise<string> {
  const existing = readCsrfToken()
  if (existing) return Promise.resolve(existing)
  if (!_csrfPromise) {
    _csrfPromise = fetch('/autotrade/open-trades/', { credentials: 'same-origin', cache: 'no-store' })
      .catch(() => undefined)
      .then(() => readCsrfToken())
      .finally(() => { _csrfPromise = null })
  }
  return _csrfPromise
}

async function postAutotrade<T>(url: string, body: Record<string, unknown>): Promise<T> {
  const csrf = await ensureCsrfToken()
  const r = await fetch(url, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(csrf ? { 'X-CSRFToken': csrf } : {}) },
    body: JSON.stringify(body),
  })
  const json = (await r.json().catch(() => ({}))) as { ok?: boolean; error?: string } & T
  if (!r.ok || (json.ok === false)) {
    throw new Error(json.error || `POST ${url} → ${r.status}`)
  }
  return json as T
}

/** Fetch live positions via HTTP — used for initial load.
 *  Fetched from Django directly (not /api/v2/FastAPI): the endpoint is
 *  user-scoped via the session cookie and no FastAPI route exists for it.
 */
export function usePositions() {
  return useQuery<PositionsResponse>({
    queryKey: ['live-positions'],
    queryFn: async () => {
      const r = await fetch('/autotrade/api/live-positions/')
      if (!r.ok) throw new Error(`live-positions → ${r.status}`)
      return r.json() as Promise<PositionsResponse>
    },
    refetchInterval: 3000,
    staleTime: 2000,
    retry: 2,
    meta: { persist: false },
  })
}

/** WebSocket push consumer — merges live data into Zustand store */
export function usePositionStream() {
  const qc = useQueryClient()
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimer = useRef<number | null>(null)
  const setPositions = usePositionStore((s) => s.setPositions)
  const setSummary = usePositionStore((s) => s.setSummary)
  const setPortfolio = usePositionStore((s) => s.setPortfolio)
  const setConnState = usePositionStore((s) => s.setConnState)

  useEffect(() => {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const host = window.location.host
    let disposed = false

    const connect = () => {
      if (disposed) return
      setConnState('connecting')
      const ws = new WebSocket(`${proto}//${host}/ws/positions/`)
      wsRef.current = ws

      ws.onopen = () => { if (!disposed) setConnState('open') }

      ws.onmessage = (e) => {
        try {
          const data: PositionsResponse = JSON.parse(e.data)
          setPositions(data.positions)
          setSummary(data.summary)
          if (data.portfolio) setPortfolio(data.portfolio)
          // Also sync React Query cache
          qc.setQueryData<PositionsResponse>(['live-positions'], data)
        } catch { /* ignore */ }
      }

      ws.onclose = () => {
        if (disposed) return
        setConnState('closed')
        // Reconnect with backoff — single timer, never a second socket.
        if (reconnectTimer.current == null) {
          reconnectTimer.current = window.setTimeout(() => {
            reconnectTimer.current = null
            connect()
          }, 3000)
        }
      }
    }

    connect()
    return () => {
      disposed = true
      if (reconnectTimer.current != null) window.clearTimeout(reconnectTimer.current)
      wsRef.current?.close()
      wsRef.current = null
    }
  }, [qc, setPositions, setSummary, setPortfolio, setConnState])
}

/** Modify SL on an open position (existing backend endpoint). */
export function updateSl(id: number, sl: number): Promise<{ new_sl: number; old_sl: number }> {
  return postAutotrade<{ new_sl: number; old_sl: number }>(`/autotrade/api/position/${id}/update-sl/`, { sl })
}

/** Modify T1 target on an open position (existing backend endpoint). */
export function updateTarget(id: number, target: number): Promise<{ new_target: number; old_target: number }> {
  return postAutotrade<{ new_target: number; old_target: number }>(`/autotrade/api/position/${id}/update-target/`, { target })
}

/** Manual close of an open position (existing backend endpoint). */
export function closePosition(id: number): Promise<{ pnl: number; exit_price: number }> {
  return postAutotrade<{ pnl: number; exit_price: number }>(`/autotrade/exit/${id}/`, {})
}

/** Trade detail for the Analyse sheet (existing backend endpoint). */
export async function fetchTradeDetail(id: number): Promise<TradeDetail> {
  const r = await fetch(`/autotrade/api/trade/${id}/detail/`)
  if (!r.ok) throw new Error(`trade detail → ${r.status}`)
  return r.json() as Promise<TradeDetail>
}

/** Recent trades / order log (existing backend endpoint). */
export function useOrders() {
  return useQuery<TradeOrderRow[]>({
    queryKey: ['autotrade-orders'],
    queryFn: async () => {
      const r = await fetch('/autotrade/api/trades/')
      if (!r.ok) throw new Error(`trades → ${r.status}`)
      const json = (await r.json()) as { trades?: TradeOrderRow[] }
      return json.trades ?? []
    },
    refetchInterval: 15000,
    staleTime: 10000,
    retry: 2,
  })
}

export type { PositionSummary }