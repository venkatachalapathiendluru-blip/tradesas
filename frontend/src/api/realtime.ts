import { useQuery, useQueryClient } from '@tanstack/react-query'
import { apiFetch } from './client'
import type { LiveTick, OptionChainResponse, WarRoomData } from './types'
import { useStore } from '../store'
import { useEffect, useRef } from 'react'

/** 2-second polling hook — same cadence as Django window.RT */
export function useRealtime() {
  const index = useStore((s) => s.index)
  return useQuery<WarRoomData>({
    queryKey: ['realtime', index],
    queryFn: () => apiFetch<WarRoomData>(`/war-room/${index}`),
    refetchInterval: 2000,
    staleTime: 1500,
    retry: 2,
  })
}

/**
 * Phase 3: WebSocket push hook.
 * Call once from App.tsx — replaces polling when WS is available.
 * Falls back gracefully if WS disconnects.
 */
export function useRealtimeStream() {
  const index = useStore((s) => s.index)
  const qc = useQueryClient()
  const wsRef = useRef<WebSocket | null>(null)

  useEffect(() => {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const host = window.location.host
    const connect = () => {
      const ws = new WebSocket(`${proto}//${host}/ws/stream/${index}`)
      wsRef.current = ws

      ws.onmessage = (e) => {
        try {
          const patch = JSON.parse(e.data) as LiveTick
          if (patch.type !== 'ltp' || patch.index !== index) return
          const side = patch.side

          qc.setQueryData<WarRoomData>(['realtime', index], (old) => {
            if (!old) return old
            if (patch.strike == null || !side) {
              return old.spot === patch.ltp ? old : { ...old, spot: patch.ltp }
            }
            let changed = false
            const chain = old.chain.map((row) => {
              if (row.strike !== patch.strike || row[side] === patch.ltp) return row
              changed = true
              return { ...row, [side]: patch.ltp }
            })
            return changed ? { ...old, chain } : old
          })

          qc.setQueryData<OptionChainResponse>(['optionchain', index, 10], (old) => {
            if (!old || patch.strike == null || !side) return old
            let changed = false
            const strikes = old.strikes.map((row) => {
              if (row.strike !== patch.strike || row[side] === patch.ltp) return row
              changed = true
              return { ...row, [side]: patch.ltp }
            })
            return changed ? { ...old, strikes } : old
          })
        } catch { /* ignore malformed frame */ }
      }

      ws.onclose = () => {
        // Reconnect after 3s — polling continues as safety net
        setTimeout(connect, 3000)
      }
    }

    connect()
    return () => { wsRef.current?.close() }
  }, [index, qc])
}
