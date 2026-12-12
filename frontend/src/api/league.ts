export type League = 'ncaaf' | 'ncaab'
export const leagueStorageKey = 'autopredict.league'

export function loadLeague(): League {
  try { return localStorage.getItem(leagueStorageKey) === 'ncaab' ? 'ncaab' : 'ncaaf' }
  catch { return 'ncaaf' }
}
