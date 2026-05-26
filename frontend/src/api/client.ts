/** Base fetch wrapper for FastAPI v2 endpoints. */
const BASE = '/api/v2'

export async function apiFetch<T>(path: string, opts?: RequestInit): Promise<T> {
  const r = await fetch(`${BASE}${path}`, { ...opts, headers: { 'Content-Type': 'application/json', ...(opts?.headers ?? {}) } })
  if (!r.ok) throw new Error(`API ${path} → ${r.status}`)
  return r.json() as Promise<T>
}
