export type HistoricalStatus = 'queued' | 'running' | 'complete' | 'partial' | 'quota_paused' | 'failed' | 'canceled'

export interface HistoricalProblem {
  provider?: string
  reason: string
  message?: string
  required_env?: string
  retry_at?: string
}

interface Partition {
  source: string
  dataset: string
  season: number | null
  slice_key: string
}

export interface HistoricalJobRef {
  job_id: string
  status: HistoricalStatus
}

export interface HistoricalJob extends HistoricalJobRef {
  planned_partitions: number
  finished_partitions: number
  partition_counts: Record<string, number>
  counts: { rows: number; applied: number; unchanged: number }
  current_partition: (Partition & {
    status: string
    checkpoint: { row?: number; through?: string; offset?: number; finished?: boolean } | null
  }) | null
  error: HistoricalProblem | null
  error_count: number
  conflict_count: number
}

interface CoverageCounts {
  games: number
  expected_games: number | null
  final_scores: number
  games_with_linked_teams: number
  team_box_scores: number
  player_box_scores: number
  lines: number
}

interface SourceCoverage {
  pending_partitions: number
  partition_counts: Record<string, number>
  gaps: Record<string, number>
}

export interface SeasonCoverage extends CoverageCounts, SourceCoverage {
  season: number
  linked_teams: number
  sources: Record<string, SourceCoverage>
}

export interface HistoricalCoverage {
  active_job_id: string | null
  latest_job_id: string | null
  latest_status: HistoricalStatus | null
  last_success_at: string | null
  source_quota: {
    used: number
    reserved: number
    local_limit: number
    protected_for_refresh: number
    backfill_remaining: number
    resets_at: string | null
    retry_at: string | null
  }
  totals: CoverageCounts & { seasons: number }
  seasons: SeasonCoverage[]
}

interface HistoricalErrors {
  items: (HistoricalProblem & Partial<Partition> & {
    conflict_id?: string
    resolved_at?: string | null
  })[]
  offset: number
  total: number
  next_offset: number | null
}

const base = (import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
const jobPath = (id: string) => `/sync/${encodeURIComponent(id)}`
export const historicalErrorPageSize = 50

async function request<T>(path: string, signal: AbortSignal, options?: RequestInit): Promise<T> {
  const response = await fetch(`${base}/api/historical${path}`, {
    ...options,
    signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
  })
  if (!response.ok) throw new Error(`Historical request failed (${response.status}).`)
  return response.json()
}

export const getHistoricalCoverage = (signal: AbortSignal) =>
  request<HistoricalCoverage>('/coverage?league=ncaab', signal)
export const getSeasonEloCoverage = (season: number, signal: AbortSignal) =>
  request<{ eligible: number; excluded: Record<string, number> }>(`/coverage/${season}/elo`, signal)
export const getHistoricalJob = (id: string, signal: AbortSignal) =>
  request<HistoricalJob>(jobPath(id), signal)
export const getHistoricalErrors = (id: string, offset: number, signal: AbortSignal) =>
  request<HistoricalErrors>(`${jobPath(id)}/errors?offset=${offset}&limit=${historicalErrorPageSize}`, signal)
export const startHistoricalSync = (requestId: string, signal: AbortSignal) =>
  request<HistoricalJobRef>('/sync', signal, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ league: 'ncaab', request_id: requestId }),
  })
export const cancelHistoricalSync = (id: string, signal: AbortSignal) =>
  request<HistoricalJob>(`${jobPath(id)}/cancel`, signal, { method: 'POST' })
