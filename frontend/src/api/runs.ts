import type { Decision, StrategyVersion } from './strategies'
import { readResults } from './results'
import type { League } from './league'
export type SkipReason = 'game_not_scheduled' | 'kickoff_reached' | 'spread_unavailable' |
  'agent_unavailable' | 'research_failed' | 'invalid_agent_decision' | 'quote_changed' | 'elo_missing_rating'
export interface SkippedGame { game_id: string; reason: SkipReason }
export const skipReasonLabels: Record<SkipReason, string> = {
  game_not_scheduled: 'Game is not scheduled', kickoff_reached: 'Kickoff reached',
  spread_unavailable: 'Spread unavailable', agent_unavailable: 'Agent unavailable after retry',
  research_failed: 'Research failed after retry', invalid_agent_decision: 'Agent decision could not be validated',
  quote_changed: 'Saved quote changed',
  elo_missing_rating: 'A team has no rating in the saved Elo version',
}
export type ExecutionStatus = 'queued' | 'running' | 'completed' | 'failed'
export type GameExecutionState = 'queued' | 'analysing' | 'retrying' | 'predicted' | 'bet_created' | 'skipped'
export const executionStateLabels: Record<GameExecutionState, string> = {
  queued: 'Queued', analysing: 'Analysing', retrying: 'Retrying', predicted: 'Predicted',
  bet_created: 'Bet saved', skipped: 'Skipped',
}
export interface GameExecution {
  home_team?: string | null; away_team?: string | null
  game_id: string; state: GameExecutionState; attempts: number; skip_reason: SkipReason | null
}
export interface RunExecution {
  run_id: string; status: ExecutionStatus; total_games: number; completed_games: number
  predicted_games: number; skipped_games: number; retrying_games: number; queued_games: number
  games: GameExecution[]; message: string | null
}
export interface RunCreate {
  strategy_version_id?: string
  strategy_id: string; game_ids: string[]; starting_bankroll: string; stake_per_bet: string
  name?: string; notes?: string
}
export interface Run {
  league?: League
  strategy_version_id?: string | null; strategy_version?: StrategyVersion | null
  id: string; user_id: string; strategy_id: string; name: string | null; notes: string | null
  status: string; starting_bankroll: string; stake_per_bet: string; start_time: string
  execution_status: ExecutionStatus; execution_started_at: string | null; execution_finished_at: string | null
  end_time: string | null; final_bankroll: string | null; total_profit: string | null; roi: string | null
  created_at: string; updated_at: string; game_ids: string[]; bet_count: number
  committed_stake: string; available_bankroll: string; skipped_games: SkippedGame[]
  current_bankroll: string; settled_stake: string
  open_bet_count: number; settled_bet_count: number
  win_count: number; loss_count: number; push_count: number; void_count: number
}
export interface Bet extends Decision {
  reasoning: string | null
  confidence?: number | null
  id: string; run_id: string; home_team: string; away_team: string; kickoff_at_placement: string
  stake: string; status: string; result: string | null; profit: string | null
  placed_at: string; settled_at: string | null; created_at: string; updated_at: string
  settlement_home_score: number | null; settlement_away_score: number | null
  settlement_game_status: string | null
}
export interface RunResult { run: Run; bets: Bet[]; skipped_games: SkippedGame[] }
export interface SettlementResult {
  run: Run; bets: Bet[]; settled_bet_ids: string[]
  pending_games: { game_id: string; reason: 'game_not_final' | 'final_scores_missing' }[]
}
export const settleRun = (id: string, signal: AbortSignal) =>
  readResults<SettlementResult>(`/runs/${encodeURIComponent(id)}/settle`, signal, 'settlement')
export class RunApiError extends Error {
  constructor(message: string, public status: number) { super(message) }
  get definite() { return [404, 409, 422, 503].includes(this.status) }
}
const base = (import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
const safeDetails: Record<string, string> = {
  'Strategy inactive': 'This strategy is inactive. Choose an active strategy.',
  'Elo version is only compatible with NCAA Basketball': 'Elo Rating is only available for NCAA Basketball.',
  'Version is not a compatible trained Elo model': 'Choose a compatible trained Elo version in the Strategy step.',
  'No eligible games': 'No eligible games. Reload Games and select upcoming games with paired spreads.',
  'Insufficient starting bankroll for eligible games': 'Insufficient starting bankroll for eligible games. Increase the bankroll or reduce the stake.',
  'Idempotency-Key already used with different input': 'This request key was already used with different settings. Review Run history before starting a new request.',
  'Local simulation User is not configured; run python -m app.seed_user': 'The local simulator is not configured. Run the User bootstrap described in README, then retry.',
  'Database unavailable': 'The database is unavailable. Try again.',
}
async function read<T>(path: string, signal: AbortSignal, intent?: PendingRun, progress = false): Promise<T> {
  const response = await fetch(`${base}/api${path}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    ...(intent ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': intent.key }, body: JSON.stringify(intent.body) } : {}),
  })
  if (!response.ok) {
    let detail: unknown
    try { detail = (await response.json()).detail } catch { /* Fall back to safe status wording. */ }
    const fallback: Record<number, string> = { 404: 'The requested Run, Bet, strategy or game was not found.', 409: 'The request conflicts with saved data. Review your settings and Run history.', 422: 'Check the game selection and positive money values (at most two decimal places).', 503: 'The simulator is unavailable. Check local setup and try again.' }
    const progressFallback: Record<number, string> = {
      404: 'This Run was not found or is unavailable to this user.',
      422: 'The Run identifier is invalid.',
      503: 'Progress is temporarily unavailable. Retry to read the saved Run progress.',
    }
    throw new RunApiError(progress
      ? progressFallback[response.status] ?? 'Progress could not be loaded. Retry to read the saved Run progress.'
      : typeof detail === 'string' && safeDetails[detail] || fallback[response.status] || 'The request outcome is unknown. Retry with the saved request.', response.status)
  }
  return response.json()
}
export const getRuns = (signal: AbortSignal, league: League = 'ncaaf') => read<Run[]>(`/runs${league === 'ncaaf' ? '' : `?league=${league}`}`, signal)
export const getRun = (id: string, signal: AbortSignal) => read<Run>(`/runs/${encodeURIComponent(id)}`, signal)
export const getRunBets = (id: string, signal: AbortSignal) => read<Bet[]>(`/runs/${encodeURIComponent(id)}/bets`, signal)
export interface MetricRatio { numerator: number; denominator: number; value: number | null }
export interface CalibrationBin { lower: number; upper: number; count: number; mean_confidence: number | null; observed_rate: number | null; gap: number | null; sparse: boolean }
export interface ForecastPopulation {
  forecast_count: number; win_percentage: MetricRatio
  probability_contracts: Record<string, { forecast_count: number; scored_count: number; brier: MetricRatio; mean_confidence: number | null; outcomes: Record<string, number>; calibration: CalibrationBin[] }>
}
export interface ForecastRow {
  run_game_id: string; game_id: string; prediction_id: string | null; state: string; skip_reason: string | null
  disposition: string | null; executed: boolean; confidence: number | null; contract: string; outcome: string
  reasoning: string | null; selection_id: string | null; side: string | null; line: string | null; price: string | null
  home_team: string | null; away_team: string | null; settlement_revision: number | null
  settlement_evidence: { game_status: string | null; home_score: number | null; away_score: number | null; recorded_at: string | null } | null
  quote_provenance: { observation_id: string; bookmaker: string; fetched_at: string; source_timestamp: string | null } | null
}
export interface PageResult<T> { total: number; offset: number; limit: number; rows: T[] }
export interface RunEvaluation extends PageResult<ForecastRow> {
  all_forecasts: ForecastPopulation; executed_only: ForecastPopulation; coverage: MetricRatio; valid_yield: MetricRatio
  selected_games: number; eligible_games: number; failed_games: number; abstained_count: number
  search_diagnostics: {
    reserved_calls: number; source_run_reserved_calls: number; trace_coverage: MetricRatio; calls_per_forecast: MetricRatio
    failed_game_calls: number; duplicate_query_rate: MetricRatio; empty_rate: MetricRatio; failed_rate: MetricRatio
    unknown_calls: number; budget_utilization: MetricRatio; heuristic_evidence_overlap: MetricRatio & { label: string }
  }
}
export interface SearchTrace {
  id: string; execution_attempt_id: string; search_number: number; query: string; research_purpose: string | null
  reserved_at: string; executed_at: string | null; completed_at: string | null; status: string; evidence_complete: boolean
  results: { title?: string; url?: string; snippet?: string; description?: string }[]
}
export const getRunEvaluation = (id: string, offset: number, signal: AbortSignal) =>
  read<RunEvaluation>(`/runs/${encodeURIComponent(id)}/evaluation?offset=${offset}&limit=20`, signal)
export const getForecastSearches = (id: string, row: ForecastRow, offset: number, signal: AbortSignal) =>
  read<PageResult<SearchTrace>>(`/runs/${encodeURIComponent(id)}/${row.prediction_id ? `predictions/${encodeURIComponent(row.prediction_id)}` : `games/${encodeURIComponent(row.game_id)}`}/searches?offset=${offset}&limit=20`, signal)
// This is a read only. It never starts, retries or cancels backend execution.
export async function getRunExecution(id: string, signal: AbortSignal): Promise<RunExecution> {
  try {
    return await read<RunExecution>(`/runs/${encodeURIComponent(id)}/execution`, signal, undefined, true)
  } catch (error) {
    if (signal.aborted || error instanceof RunApiError) throw error
    throw new RunApiError('Progress could not be loaded. Retry to read the saved Run progress. The Run may still be processing.', 0)
  }
}
export const getBet = (id: string, signal: AbortSignal) => read<Bet>(`/bets/${encodeURIComponent(id)}`, signal)
export const createRun = (intent: PendingRun, signal: AbortSignal) => read<RunResult>('/runs', signal, intent)

export interface PendingRun { key: string; body: RunCreate }
export const pendingStorageKey = 'autopredict.pending-run.v1'
export const isUuid = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
export function moneyCents(value: string): bigint | null {
  if (!/^\d{1,10}(\.\d{1,2})?$/.test(value)) return null
  const [whole, fraction = ''] = value.split('.')
  const cents = BigInt(whole) * 100n + BigInt(fraction.padEnd(2, '0'))
  return cents > 0n && cents <= 999999999999n ? cents : null
}
export function loadPending(): PendingRun | null {
  try {
    const raw = sessionStorage.getItem(pendingStorageKey)
    if (!raw) return null
    const intent = JSON.parse(raw)
    const b = intent?.body
    if (b?.strategy_version_id !== undefined && !isUuid(b.strategy_version_id)) {
      sessionStorage.removeItem(pendingStorageKey); return null
    }
    if (!isUuid(intent?.key) || !b || !isUuid(b.strategy_id) || !Array.isArray(b.game_ids) || !b.game_ids.length || !b.game_ids.every(isUuid) || new Set(b.game_ids).size !== b.game_ids.length || typeof b.starting_bankroll !== 'string' || moneyCents(b.starting_bankroll) === null || typeof b.stake_per_bet !== 'string' || moneyCents(b.stake_per_bet) === null || (b.name !== undefined && (typeof b.name !== 'string' || !b.name.trim() || b.name.length > 255)) || (b.notes !== undefined && typeof b.notes !== 'string') || Object.keys(b).some(k => !['strategy_id','strategy_version_id','game_ids','starting_bankroll','stake_per_bet','name','notes'].includes(k)) || Object.keys(intent).some(k => !['key','body'].includes(k))) {
      sessionStorage.removeItem(pendingStorageKey); return null
    }
    return intent
  } catch {
    try { sessionStorage.removeItem(pendingStorageKey) } catch { /* Storage may be disabled. */ }
    return null
  }
}
export function savePending(intent: PendingRun) { sessionStorage.setItem(pendingStorageKey, JSON.stringify(intent)) }
export function clearPending(key: string) {
  if (loadPending()?.key === key) sessionStorage.removeItem(pendingStorageKey)
}
