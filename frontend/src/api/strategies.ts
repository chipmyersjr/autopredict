interface StrategyFields {
  id: string; name: string; description: string | null
  is_active: boolean
  created_at: string; updated_at: string
}
export type Strategy = StrategyFields & (
  { type: 'random'; config: Record<string, never> | null } |
  { type: 'agent'; config: { profile: 'FootballAnalysisExpert' | 'BasketballExpert' } } |
  { type: 'elo'; config: null } |
  { type: 'xgboost'; config: null }
)
export interface Decision {
  game_id: string; market_id: string; selection_id: string; side: string
  line: string; price: string
  quote_provenance: { observation_id: string; bookmaker: string; source_timestamp: string | null; fetched_at: string } | null
}
const base = (import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
async function read<T>(path: string, signal: AbortSignal, options?: RequestInit): Promise<T> {
  const response = await fetch(`${base}/api${path}`, {
    ...options,
    signal,
  })
  if (!response.ok) {
    const messages: Record<number, string> = { 404: 'A strategy or game is no longer available. Reload the page.', 409: 'This strategy is inactive.', 422: 'The selected games could not be submitted. Reload the page.', 503: 'The database is unavailable. Try again.' }
    throw new Error(messages[response.status] ?? 'The request failed. Try again.')
  }
  return response.json()
}
export const getStrategies = (signal: AbortSignal) => read<Strategy[]>('/strategies', signal)

export interface EloParameters {
  k: number
  home_advantage: number
  carry: number
}
export interface EloTrainingSettings extends EloParameters {
  start_season: number
}
export interface EloTrainingJob {
  job_id: string
  status: 'queued' | 'running' | 'completed' | 'failed'
  settings: EloTrainingSettings
  version_id: string | null
  error: string | null
  message: string | null
}
interface EloCoverage {
  games: number
  teams: number
  line_games: number
  pregame_line_games: number
  priced_pregame_games: number
}
interface EloSplit extends EloCoverage {
  start_day: string
  end_day: string
}
interface EloBinaryMetrics {
  games: number
  accuracy: number | null
  brier: number | null
  calibration: {
    lower: number; upper: number; games: number
    mean_probability: number | null; observed_rate: number | null
  }[]
}
interface EloMarginMetrics {
  games: number
  margin_mae: number | null
  favorite_win_accuracy: number | null
}
interface EloModelMetrics {
  margin_mae: number | null
  win: EloBinaryMetrics
  ats: EloBinaryMetrics
  market_comparison: { games: number; margin_mae: number | null; win_accuracy: number | null }
  roi: { bets: number; realized_roi: number | null; expected_roi: number | null }
}
export interface EloArtifact {
  league: 'ncaab'
  start_season: number
  rating_adjustment: 'margin_of_victory'
  parameters: EloParameters
  cutoff: string
  coverage: EloCoverage & { candidates: number }
  splits: Record<'training' | 'calibration' | 'test', EloSplit>
  metrics: {
    mov: EloModelMetrics
    win_loss: EloModelMetrics
    market: { spread_implied_margin: EloMarginMetrics; even_probability_ats: EloBinaryMetrics }
  }
}
export interface EloVersion extends Omit<StrategyVersion, 'config' | 'evaluation'> {
  config: EloArtifact
  stale: boolean | null
}
const strategyPath = (id: string) => `/strategies/${encodeURIComponent(id)}`
const trainingPath = (id: string) => `${strategyPath(id)}/training`
const trainingSignal = (signal: AbortSignal) => AbortSignal.any([signal, AbortSignal.timeout(15_000)])
export const getTrainingDetail = (id: string, signal: AbortSignal) =>
  read<{ latest_training_job_id: string | null }>(strategyPath(id), trainingSignal(signal))
export const getEloVersions = (id: string, signal: AbortSignal) =>
  read<EloVersion[]>(`${strategyPath(id)}/configurations`, trainingSignal(signal))
export const getEloTraining = (id: string, jobId: string, signal: AbortSignal) =>
  read<EloTrainingJob>(`${trainingPath(id)}/${encodeURIComponent(jobId)}`, trainingSignal(signal))
export async function startEloTraining(id: string, settings: EloTrainingSettings, requestId: string, signal: AbortSignal): Promise<EloTrainingJob> {
  const unconfirmed = 'Training start could not be confirmed. Retry with the same settings or refresh training status.'
  const response = await fetch(`${base}/api${trainingPath(id)}`, {
    method: 'POST', signal: trainingSignal(signal), headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ league: 'ncaab', request_id: requestId, ...settings }),
  }).catch(() => {
    throw new Error(unconfirmed)
  })
  if (response.status === 409) throw new Error('Training could not start. Refresh training status to check for an active job.')
  if (response.status === 422) throw new Error('Check the Elo training settings and try again.')
  if (!response.ok) throw new Error(unconfirmed)
  return response.json().catch(() => { throw new Error(unconfirmed) })
}

export interface XGBoostTrainingJob extends Omit<EloTrainingJob, 'settings' | 'status'> {
  status: EloTrainingJob['status'] | 'cancelled'
}

interface XGBoostConfig {
  cutoff: string
  splits: Record<'training' | 'validation' | 'test', { games: number }>
  metrics: { validation_mae: number; test_mae: number }
}

type XGBoostRunConfig = XGBoostConfig & { league: 'ncaab'; artifact_format: 'ubj' }

export function isTrainedXGBoost(config: StrategyVersion['config']): config is XGBoostRunConfig {
  const artifact = config as Partial<XGBoostRunConfig>
  return artifact.league === 'ncaab' && artifact.artifact_format === 'ubj' &&
    typeof artifact.cutoff === 'string' && Number.isFinite(Date.parse(artifact.cutoff)) &&
    Number.isFinite(artifact.metrics?.test_mae)
}

export interface XGBoostVersion extends Omit<StrategyVersion, 'config'> {
  config: XGBoostConfig
}

const trainingJobPath = (id: string, jobId: string) => `${trainingPath(id)}/${encodeURIComponent(jobId)}`
export const getXGBoostVersions = (id: string, signal: AbortSignal) =>
  read<XGBoostVersion[]>(`${strategyPath(id)}/configurations`, trainingSignal(signal))
export const getXGBoostTraining = (id: string, jobId: string, signal: AbortSignal) =>
  read<XGBoostTrainingJob>(trainingJobPath(id, jobId), trainingSignal(signal))
export const startXGBoostTraining = (id: string, requestId: string, signal: AbortSignal) =>
  read<XGBoostTrainingJob>(trainingPath(id), trainingSignal(signal), {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ league: 'ncaab', request_id: requestId }),
  })
export const cancelXGBoostTraining = (id: string, jobId: string, signal: AbortSignal) =>
  read<XGBoostTrainingJob>(`${trainingJobPath(id, jobId)}/cancel`, trainingSignal(signal), { method: 'POST' })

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
  config: AgentConfig | EloArtifact | EloRunConfig | XGBoostRunConfig | Record<string, never>; parent_version_id: string | null
  reflection_id: string | null; created_at: string
  evaluation?: { coverage?: {value: number | null}; all_forecasts: { win_percentage?: {value: number | null}; forecast_count: number; probability_contracts: Record<string, { brier: { numerator: number; denominator: number; value: number | null }; scored_count: number }> } }
}
type EloRunConfig = Pick<EloArtifact, 'league' | 'rating_adjustment' | 'cutoff' | 'parameters'> & {
  code_version: 'elo-v1'
  calibration: { intercept: number; slope: number; residual_sd: number }
  ratings: Record<string, number>
  splits: { test: { end_season: number } }
}

export function isTrainedElo(config: StrategyVersion['config']): config is EloRunConfig {
  const artifact = config as Partial<EloRunConfig>
  const { parameters, calibration, ratings, cutoff } = artifact
  const season = artifact.splits?.test?.end_season
  return artifact.league === 'ncaab' && artifact.code_version === 'elo-v1' &&
    artifact.rating_adjustment === 'margin_of_victory' &&
    typeof cutoff === 'string' && /(?:Z|[+-]\d{2}:\d{2})$/.test(cutoff) && Number.isFinite(Date.parse(cutoff)) &&
    !!parameters && [parameters.k, parameters.home_advantage, parameters.carry].every(Number.isFinite) &&
    parameters.k > 0 && parameters.home_advantage >= 0 && parameters.carry >= 0 && parameters.carry <= 1 &&
    !!calibration && [calibration.intercept, calibration.slope, calibration.residual_sd].every(Number.isFinite) &&
    calibration.residual_sd > 0 && typeof season === 'number' && Number.isInteger(season) && season >= 1 && season <= 9999 &&
    !!ratings && Object.keys(ratings).length >= 2 &&
    Object.entries(ratings).every(([team, rating]) => /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(team) && Number.isFinite(rating))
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
