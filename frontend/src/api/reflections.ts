export interface ReflectionJob {
  id: string; strategy_id: string; source_run_id: string; base_version_id: string
  status: 'queued' | 'running' | 'failed' | 'completed'; attempts: number; created_at: string
  error: string | null; stale: boolean
  snapshot: {
    selected_count: number; cumulative: { count: number }; historical_provenance: string
    reflection_model: string; reflection_temperature: number; reflection_prompt: string
  }
}
export interface ReflectionIntent { key: string; body: { source_run_id: string; review_base_version_id: string } }
const base = (import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
async function request<T>(path: string, signal: AbortSignal, intent?: ReflectionIntent): Promise<T> {
  const response = await fetch(`${base}/api${path}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    ...(intent ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': intent.key }, body: JSON.stringify(intent.body) } : {}),
  })
  if (!response.ok) throw new Error(response.status === 404 ? 'Saved reflection evidence is unavailable to this user.' : 'Reflection request failed. Check saved evidence and try again.')
  return response.json()
}
export const reflectionHistory = (id: string, offset: number, signal: AbortSignal) => request<ReflectionJob[]>(`/strategies/${encodeURIComponent(id)}/reflections?offset=${offset}&limit=50`, signal)
export const reflectionDetail = (id: string, signal: AbortSignal) => request<ReflectionJob>(`/reflections/${encodeURIComponent(id)}`, signal)
export const startReflection = (id: string, intent: ReflectionIntent, signal: AbortSignal) => request<ReflectionJob>(`/strategies/${encodeURIComponent(id)}/reflections`, signal, intent)
