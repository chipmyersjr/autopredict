import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import GamesPage from './pages/GamesPage'
import DashboardPage from './pages/DashboardPage'
import StrategiesPage from './pages/StrategiesPage'
import DataManagementPage from './pages/DataManagementPage'
import { RunDetail, RunsPage } from './pages/RunsPage'
import { loadLeague, leagueStorageKey, type League } from './api/league'

const mobileLayout = window.matchMedia('(max-width: 768px)')
const isMobileLayout = () => mobileLayout.matches
function subscribeToLayout(onChange: () => void) {
  mobileLayout.addEventListener('change', onChange)
  return () => mobileLayout.removeEventListener('change', onChange)
}

const destinations = [
  ['#/games', 'Games'],
  ['#/runs', 'Runs'],
  ['#/dashboard', 'Dashboard'],
  ['#/strategies', 'Strategies'],
  ['#/data-management', 'Data Management'],
] as const

export default function App() {
  const [league, setLeague] = useState<League>(loadLeague)
  const [leagueChanged, setLeagueChanged] = useState(false)
  const [route, setRoute] = useState(location.hash || '#/games')
  const mobile = useSyncExternalStore(subscribeToLayout, isMobileLayout)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const drawer = useRef<HTMLDialogElement>(null)
  const menuButton = useRef<HTMLButtonElement>(null)

  function closeDrawer() {
    if (!drawer.current?.open) return
    drawer.current.close()
    setDrawerOpen(false)
    menuButton.current?.focus()
  }

  useEffect(() => {
    const changed = () => {
      closeDrawer()
      setRoute(location.hash || '#/games')
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', changed)
    return () => window.removeEventListener('hashchange', changed)
  }, [])
  useEffect(() => {
    if (!mobile) setDrawerOpen(false)
  }, [mobile])
  const startCreating = route === '#/games/new'
  const isGames = startCreating || route === '#/games' || route === '#/' || route === '#'
  const activeRoute = isGames ? '#/games' : route.startsWith('#/runs/') ? '#/runs' : route
  const leagueSelector = <label className="league-control"><span className="league-label">League</span><select aria-label="League" value={league} onChange={event => {
    const next = event.target.value as League
    try { localStorage.setItem(leagueStorageKey, next) } catch { /* Selection still works without storage. */ }
    if (route.startsWith('#/runs/')) { location.hash = '#/runs'; setRoute('#/runs') }
    setLeagueChanged(true)
    setLeague(next)
  }}><option value="ncaaf">NCAA Football</option><option value="ncaab">NCAA Basketball</option></select></label>
  const navigation = <nav className="main-nav" aria-label="Main navigation">
    {destinations.map(([href, name]) => <a key={href} href={href}
      aria-current={activeRoute === href ? 'page' : undefined} onClick={event => {
        if (!event.defaultPrevented) closeDrawer()
      }}>{name}</a>)}
  </nav>

  return <div className="app-shell" data-testid="app-shell">
    {mobile ? <>
      <header className="mobile-bar">
        <button ref={menuButton} type="button" className="secondary menu-button" aria-controls="navigation-drawer"
          aria-expanded={drawerOpen} aria-haspopup="dialog" onClick={() => {
            drawer.current?.showModal()
            setDrawerOpen(true)
          }}>Menu</button>
        <strong className="app-title">AutoPredict</strong>
        {leagueSelector}
      </header>
      <dialog ref={drawer} id="navigation-drawer" className="navigation-drawer" aria-label="Navigation menu"
        onCancel={event => { event.preventDefault(); closeDrawer() }} onClick={event => {
          if (event.target === event.currentTarget) closeDrawer()
        }}>
        <div className="sidebar-content">
          <strong className="app-title">AutoPredict</strong>
          <button type="button" className="secondary drawer-close" onClick={closeDrawer}>Close menu</button>
          {navigation}
        </div>
      </dialog>
    </> : <aside className="desktop-sidebar" aria-label="Workspace sidebar">
      <div className="sidebar-content">
        <strong className="app-title">AutoPredict</strong>
        {leagueSelector}
        {navigation}
      </div>
    </aside>}
    <div className="app-workspace">
    {route === '#/strategies' ? <StrategiesPage league={league} /> : route === '#/data-management' ? <DataManagementPage key={league} league={league} /> : isGames ? <GamesPage key={`${league}:${startCreating}`} league={league} autoSelect={!leagueChanged} startCreating={startCreating} /> : route === '#/dashboard' ? <DashboardPage key={league} league={league} /> : route === '#/runs' ? <RunsPage key={league} league={league} /> : route.startsWith('#/runs/') ? <RunDetail key={`${league}:${route}`} id={route.slice(7)} /> : <main><h1>Page not found</h1><a href="#/games">Choose games</a></main>}
    </div>
  </div>
}
