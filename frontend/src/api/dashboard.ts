import type { Bet } from './runs'
import type { League } from './league'
import { readResults } from './results'
import type { RunEvaluation } from './runs'

export interface PerformancePoint { date: string; profit: string; cumulative_profit: string }
export interface Dashboard {
  evaluation?: RunEvaluation
  win_percentage: string | null
  run_count: number; active_run_count: number; completed_run_count: number
  starting_bankroll_total: string; current_bankroll_total: string
  available_bankroll_total: string; committed_stake_total: string
  realized_profit: string; roi: string | null
  bet_count: number; open_bet_count: number
  win_count: number; loss_count: number; push_count: number; void_count: number
  recent_results: Bet[]; performance: PerformancePoint[]
}
export const getDashboard = (signal: AbortSignal, strategyId = '', versionId = '', league: League = 'ncaaf') => {
  const query = new URLSearchParams()
  if (league !== 'ncaaf') query.set('league', league)
  if (strategyId) query.set('strategy_id', strategyId)
  if (versionId) query.set('strategy_version_id', versionId)
  return readResults<Dashboard>(`/dashboard${query.size ? `?${query}` : ''}`, signal, 'dashboard')
}
export interface VersionComparison {
  population: string; common_game_count: number; source_exclusion_applied: boolean
  excluded_game_count: number; source_run_id: string
  versions: (RunEvaluation & { strategy_version_id: string; source_excluded_count: number; unmatched_count: number; repeated_observation_count: number })[]
}
export const getVersionComparison = (strategy: string, baseline: string, candidate: string, source: string, signal: AbortSignal) =>
  readResults<VersionComparison>(`/strategies/${encodeURIComponent(strategy)}/comparison?${new URLSearchParams({ baseline_version_id: baseline, candidate_version_id: candidate, source_run_id: source })}`, signal, 'dashboard')
