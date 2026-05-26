import { useQuery, useQueryClient } from '@tanstack/react-query'
import { apiFetch } from './client'
import type { RealtimeData } from './types'
import { useStore } from '../store'
import { useEffect, useRef } from 'react'

/** 2-second polling hook — same cadence as Django window.RT */
export function useRealtime() {
  const index = useStore((s) => s.index)
  return useQuery<RealtimeData>({
    queryKey: ['realtime', index],
    queryFn: () => apiFetch<RealtimeData>(`/realtime/${index}`),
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
          const patch = JSON.parse(e.data)
          qc.setQueryData<RealtimeData>(['realtime', index], (old) =>
            old ? { ...old, ...patch, signal: { ...old.signal, ...(patch.signal ?? {}) } } : old
          )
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
