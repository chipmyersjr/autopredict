import { useEffect, useState } from 'react'
import GamesPage from './pages/GamesPage'
import DashboardPage from './pages/DashboardPage'
import StrategiesPage from './pages/StrategiesPage'
import { RunDetail, RunsPage } from './pages/RunsPage'
import { loadLeague, leagueStorageKey, type League } from './api/league'
export default function App() {
  const [league, setLeague] = useState<League>(loadLeague)
  const [leagueChanged, setLeagueChanged] = useState(false)
  const [route, setRoute] = useState(location.hash || '#/games')
  useEffect(() => {
    const changed = () => { setRoute(location.hash || '#/games'); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', changed)
    return () => window.removeEventListener('hashchange', changed)
  }, [])
  const isGames = route === '#/games' || route === '#/' || route === '#'
  return <div className="app-frame"><div className="app-shell" data-testid="app-shell"><header className="appbar"><strong>AutoPredict</strong><label><span className="league-label">League</span> <select aria-label="League" value={league} onChange={event => {
    const next = event.target.value as League
    try { localStorage.setItem(leagueStorageKey, next) } catch { /* Selection still works without storage. */ }
    if (route.startsWith('#/runs/')) { location.hash = '#/runs'; setRoute('#/runs') }
    setLeagueChanged(true)
    setLeague(next)
  }}><option value="ncaaf">NCAA Football</option><option value="ncaab">NCAA Basketball</option></select></label></header><nav className="main-nav" aria-label="Main navigation"><a href="#/games" aria-current={isGames ? 'page' : undefined}>Games</a><a href="#/runs" aria-current={route.startsWith('#/runs') ? 'page' : undefined}>Runs</a><a href="#/dashboard" aria-current={route === '#/dashboard' ? 'page' : undefined}>Dashboard</a><a href="#/strategies" aria-current={route === '#/strategies' ? 'page' : undefined}>Strategies</a></nav>
    {route === '#/strategies' ? <StrategiesPage /> : isGames ? <GamesPage key={league} league={league} autoSelect={!leagueChanged} /> : route === '#/dashboard' ? <DashboardPage key={league} league={league} /> : route === '#/runs' ? <RunsPage key={league} league={league} /> : route.startsWith('#/runs/') ? <RunDetail key={`${league}:${route}`} id={route.slice(7)} /> : <main><h1>Page not found</h1><a href="#/games">Choose games</a></main>}
  </div></div>
}
