import { useQuery } from '@tanstack/react-query'
import { apiFetch } from './client'
import type { OptionChainResponse } from './types'
import { useStore } from '../store'

export function useOptionChain(width = 10) {
  const index = useStore((s) => s.index)
  return useQuery<OptionChainResponse>({
    queryKey: ['optionchain', index, width],
    queryFn: () => apiFetch<OptionChainResponse>(`/optionchain/${index}?width=${width}`),
    refetchInterval: 5000,
    staleTime: 4000,
  })
}
