export interface EvidenceRef { prediction_id: string; excerpt: string }
export interface Proposal { section: string; original_hash: string; replacement: string; explanation: string; expected_effect: string; uncertainty: string; evidence: EvidenceRef[] }
export interface ReviewRequest { selected_replacements: { section: string; original_hash: string; replacement: string }[]; description: string; expected_latest_id: string }
export interface ReflectionJob {
  id: string; strategy_id: string; source_run_id: string; base_version_id: string
  status: 'queued' | 'running' | 'failed' | 'completed'; attempts: number; created_at: string
  error: string | null; stale: boolean
  result?: { findings: { group: string; explanation: string; evidence: EvidenceRef[] }[]; themes: { name: string; aliases: string[]; evidence: EvidenceRef[] }[]; replacements: Proposal[] } | null
  approval_version_id?: string | null
  review?: { action: string; selected_changes: ReviewRequest | { reason: string }; created_at: string } | null
  snapshot: {
    base_prompt?: Record<string, string>; observations?: Record<string, unknown>[]; searches?: Record<string, unknown>[]
    selected_count: number; cumulative: { count: number; evidence?: Record<string, unknown>[]; themes?: unknown }; historical_provenance: string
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
export class ReviewError extends Error {
  constructor(public status: number) { super(status === 409 ? 'Review is stale or already decided. Compare saved review with current evidence and launch a fresh candidate.' : 'Review could not be saved. Retry the same saved decision if delivery was uncertain.') }
}
export async function reviewReflection(id: string, action: 'approve' | 'reject', body: ReviewRequest | { reason: string }, signal: AbortSignal): Promise<ReflectionJob> {
  const response = await fetch(`${base}/api/reflections/${encodeURIComponent(id)}/${action}`, {
    method: 'POST', signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]), headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!response.ok) throw new ReviewError(response.status)
  return response.json()
}
