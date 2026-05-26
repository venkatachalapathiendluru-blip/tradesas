import { useQuery } from '@tanstack/react-query'
import { apiFetch } from './client'
import type { SafetyResponse } from './types'

export function useSafety() {
  return useQuery<SafetyResponse>({
    queryKey: ['safety'],
    queryFn: () => apiFetch<SafetyResponse>('/safety'),
    refetchInterval: 30_000,   // every 30s — scores don't change every second
    staleTime: 25_000,
  })
}
