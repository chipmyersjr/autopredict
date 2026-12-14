interface StrategyFields {
  id: string; name: string; description: string | null
  is_active: boolean
  created_at: string; updated_at: string
}
export type Strategy = StrategyFields & (
  { type: 'random'; config: Record<string, never> | null } |
  { type: 'agent'; config: { profile: 'FootballAnalysisExpert' | 'BasketballExpert' } }
)
export interface Decision {
  game_id: string; market_id: string; selection_id: string; side: string
  line: string; price: string
  quote_provenance: { observation_id: string; bookmaker: string; source_timestamp: string | null; fetched_at: string } | null
}
const base = (import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
async function read<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(`${base}/api${path}`, {
    signal,
  })
  if (!response.ok) {
    const messages: Record<number, string> = { 404: 'A strategy or game is no longer available. Reload the page.', 409: 'This strategy is inactive.', 422: 'The selected games could not be submitted. Reload the page.', 503: 'The database is unavailable. Try again.' }
    throw new Error(messages[response.status] ?? 'The request failed. Try again.')
  }
  return response.json()
}
export const getStrategies = (signal: AbortSignal) => read<Strategy[]>('/strategies', signal)

export const promptSections = ['role', 'research', 'evidence', 'prediction', 'confidence', 'reasoning'] as const
export interface AgentConfig {
  model: string; temperature: number; max_searches_per_game: number
  max_searches_per_run: number | null; min_confidence: number; max_iterations: number
  system_prompt: Record<typeof promptSections[number], string>
  prompt_assembly_revision: 'sections-v1'; probability_contract_revision: 'decisive-spread-v1'
  reflection_model: string; reflection_temperature: number; reflection_prompt: string
}
export interface StrategyVersion {
  id: string; strategy_id: string; version_number: number; description: string
  config: AgentConfig | Record<string, never>; parent_version_id: string | null
  reflection_id: string | null; created_at: string
  evaluation?: { coverage?: {value: number | null}; all_forecasts: { win_percentage?: {value: number | null}; forecast_count: number; probability_contracts: Record<string, { brier: { numerator: number; denominator: number; value: number | null }; scored_count: number }> } }
}
export const getConfigurations = (id: string, signal: AbortSignal) => read<StrategyVersion[]>(`/strategies/${encodeURIComponent(id)}/configurations`, signal)
export const getStrategyVersions = (id: string, signal: AbortSignal) => read<StrategyVersion[]>(`/strategies/${encodeURIComponent(id)}/versions`, signal)
export class VersionSaveError extends Error {
  constructor(public status: number) {
    super(status === 409 ? 'Latest version changed. Your draft is preserved; review the latest version before saving again.' : 'Version could not be saved. Check the configuration and try again.')
  }
}
export async function saveStrategyVersion(id: string, body: { description: string; config: StrategyVersion['config']; expected_latest_id: string; parent_version_id: string }, signal: AbortSignal): Promise<StrategyVersion> {
  const response = await fetch(`${base}/api/strategies/${encodeURIComponent(id)}/versions`, {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!response.ok) throw new VersionSaveError(response.status)
  return response.json()
}
