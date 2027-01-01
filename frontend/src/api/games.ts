import type { League } from './league'
interface Timestamps { created_at: string; updated_at: string }
export interface Selection extends Timestamps {
  id: string; market_id: string; side: string; line: string | null
  price: string; is_active: boolean; notes: string | null
  quote_provenance?: { observation_id: string; bookmaker: string; source_timestamp: string | null; fetched_at: string } | null
}
export interface Market extends Timestamps {
  id: string; game_id: string; type: string; status: string
  description: string | null; selections: Selection[]
}
export interface Game extends Timestamps {
  result_available?: boolean
  id: string; league: League; season: number; week: number | null; home_team: string; away_team: string
  home_team_id?: string | null; away_team_id?: string | null
  start_time: string | null; game_date: string | null; date_precision: 'exact' | 'day'
  status: string; home_score: number | null; away_score: number | null
  venue: string | null; notes: string | null; markets: Market[]
}
const baseUrl = (import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
export async function getGame(id: string, signal: AbortSignal): Promise<Game> {
  const response = await fetch(`${baseUrl}/api/games/${encodeURIComponent(id)}`, { signal })
  if (!response.ok) throw new Error('Unable to load game')
  return response.json()
}
export type GamesWindow = 'current' | 'next_7_days'

export async function getGames(signal: AbortSignal, window?: GamesWindow, league: League = 'ncaaf'): Promise<Game[]> {
  const query = new URLSearchParams()
  if (window) query.set('window', window)
  if (league !== 'ncaaf') query.set('league', league)
  const response = await fetch(`${baseUrl}/api/games${query.size ? `?${query}` : ''}`, { signal })
  if (!response.ok) throw new Error('Unable to load games')
  return response.json()
}

export interface RefreshStage {
  provider: 'cbbd' | 'odds'
  outcome: 'updated' | 'empty' | 'unavailable' | 'partial' | 'paused' | 'failed'
  reason: string
  message: string
  required_env?: string
}

export interface RefreshResult {
  success: boolean; reason: string; message: string
  remaining_refreshes: number | null; reserved_for_sunday: number
  retry_at: string | null; data_changed: boolean; run_id: string | null
  stage_outcomes: { schedule_results?: RefreshStage; odds?: RefreshStage }
}

function readRefreshStage(value: unknown, provider: RefreshStage['provider']): RefreshStage | undefined {
  if (!value || typeof value !== 'object') return
  const stage = value as Record<string, unknown>
  const { outcome, reason, message, required_env } = stage
  if (stage.provider !== provider || typeof reason !== 'string' || typeof message !== 'string' || !message.trim()) return
  if (outcome !== 'updated' && outcome !== 'empty' && outcome !== 'unavailable' &&
      outcome !== 'partial' && outcome !== 'paused' && outcome !== 'failed') return
  return { provider, outcome, reason, message, required_env: typeof required_env === 'string' ? required_env : undefined }
}

export async function refreshGames(signal: AbortSignal, league: League = 'ncaaf'): Promise<RefreshResult> {
  const response = await fetch(`${baseUrl}/api/games/refresh`, {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ league }),
  })
  const value = await response.json()
  const nullableString = (v: unknown) => v === null || typeof v === 'string'
  const count = (v: unknown) => typeof v === 'number' && Number.isInteger(v) && v >= 0
  if (!value || typeof value.success !== 'boolean' || typeof value.reason !== 'string' || !value.reason ||
    typeof value.message !== 'string' || !value.message.trim() || typeof value.data_changed !== 'boolean' ||
    !(value.remaining_refreshes === null || count(value.remaining_refreshes)) || !count(value.reserved_for_sunday) ||
    !nullableString(value.retry_at) || !nullableString(value.run_id)) throw new Error('Invalid refresh response')
  // Football and admission responses can lack the structured basketball stages.
  return {
    ...value,
    stage_outcomes: {
      schedule_results: readRefreshStage(value.stage_outcomes?.schedule_results, 'cbbd'),
      odds: readRefreshStage(value.stage_outcomes?.odds, 'odds'),
    },
  }
}
