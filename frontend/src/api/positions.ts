import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { usePositionStore, type PositionData } from '../store/positionStore'

export interface PositionSummary {
  open_count: number
  total_pnl_rs: number | null
  total_invested: number
  total_pnl_pct: number | null
  timestamp?: string
}

export interface PositionsResponse {
  positions: PositionData[]
  summary: PositionSummary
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
  const setPositions = usePositionStore((s) => s.setPositions)
  const setSummary = usePositionStore((s) => s.setSummary)

  useEffect(() => {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const host = window.location.host

    const connect = () => {
      const ws = new WebSocket(`${proto}//${host}/ws/positions/`)
      wsRef.current = ws

      ws.onmessage = (e) => {
        try {
          const data: PositionsResponse = JSON.parse(e.data)
          setPositions(data.positions)
          setSummary(data.summary)
          // Also sync React Query cache
          qc.setQueryData<PositionsResponse>(['live-positions'], data)
        } catch { /* ignore */ }
      }

      ws.onclose = () => {
        setTimeout(connect, 3000)
      }
    }

    connect()
    return () => { wsRef.current?.close() }
  }, [qc, setPositions, setSummary])
}
