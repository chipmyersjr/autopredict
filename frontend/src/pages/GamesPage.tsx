import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { loadPending } from '../api/runs'
import { getGames, refreshGames } from '../api/games'
import type { League } from '../api/league'
import { getStrategies, getConfigurations } from '../api/strategies'
import type { Strategy, StrategyVersion } from '../api/strategies'
import type { Game } from '../api/games'
import DryRunForm from '../components/DryRunForm'
import VersionSettings, { versionLabel } from '../components/VersionSettings'

import { formatLine } from '../format'
export { formatLine } from '../format'

const kickoffFormat = new Intl.DateTimeFormat(undefined, {
  weekday: 'short', month: 'short', day: 'numeric', year: 'numeric',
  hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  timeZone: 'America/Los_Angeles',
})
function teamLabel(game: Game | undefined, side: string): string {
  if (side === 'home') return game?.home_team ?? side
  if (side === 'away') return game?.away_team ?? side
  return side
}
const tipoffFormat = new Intl.DateTimeFormat('en-US', {
  weekday: 'short', hour: 'numeric', timeZone: 'America/Los_Angeles',
})
function seasonLabel(game: Game) {
  return game.league === 'ncaab' ? `${game.season - 1}–${String(game.season).slice(-2)}` : `${game.season} · Week ${game.week ?? 'unknown'}`
}
function StatusPill({ children, warning = false }: { children: ReactNode; warning?: boolean }) {
  return <span className={`status-pill${warning ? ' warn' : ''}`}>{children}</span>
}
function StoredGameCard({ game, now, history }: { game: Game; now: number; history: boolean }) {
  const started = Number.isFinite(Date.parse(game.start_time)) && Date.parse(game.start_time) <= now
  const missingFinal = game.result_available !== true && (game.status === 'completed' || (started && game.status === 'scheduled')) && (game.home_score == null || game.away_score == null)
  const markets = game.markets.filter(m => m.type === 'spread' && m.status === 'active').map(m => ({
    ...m, selections: m.selections.filter(s => s.is_active && s.line !== null),
  })).filter(m => m.selections.length > 0)
  const label = game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'
  return <article className="stored-game" aria-label={`${game.away_team} at ${game.home_team}`}>
    <div className="stored-game-head"><span>{missingFinal && !history ? 'Stored game' : <>{history ? 'Stored game · ' : ''}{seasonLabel(game)} · {label} · <time dateTime={game.start_time}>{Number.isFinite(Date.parse(game.start_time)) ? tipoffFormat.format(new Date(game.start_time)).replace(',', '') : 'Time unknown'}</time></>}</span>
      <StatusPill warning={missingFinal || !markets.length}>{missingFinal ? 'Result unavailable' : !markets.length && game.status === 'scheduled' && !started ? 'Spread unavailable' : started && game.status === 'scheduled' ? 'Awaiting update' : game.status.replaceAll('_', ' ')}</StatusPill>
    </div>
    {missingFinal && <p className="stored-note">Final score missing · awaiting historical recovery</p>}
    {missingFinal && !history ? null : markets.length ? markets.map((market, index) => <section key={market.id} aria-label={`Spread market ${index + 1}`}>
      {market.selections.map(selection => <div className="team-row" key={selection.id}><span>{teamLabel(game, selection.side)}</span><b>{formatLine(selection.line!).replace('-', '−')}</b><span>{selection.price}</span></div>)}
    </section>) : <><div className="team-row"><span>{game.away_team}</span><b>{game.away_score ?? '—'}</b></div><div className="team-row"><span>{game.home_team}</span><b>{game.home_score ?? '—'}</b></div><p className="stored-note">Spread unavailable</p></>}
    {(game.home_score != null || game.away_score != null) && <p className="scores">Score: {game.away_team} {game.away_score ?? '—'} · {game.home_team} {game.home_score ?? '—'}</p>}
    {game.notes?.startsWith('Demo data:') && <p className="stored-note">Demo data · Fictional games and odds for the simulator.</p>}
    {game.venue && <p className="stored-note">{game.venue}</p>}
  </article>
}
export function unavailableReason(game: Game, now = Date.now()): string | null {
  const startLabel = game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'
  if (game.status !== 'scheduled') return 'Game is not scheduled'
  if (!Number.isFinite(Date.parse(game.start_time))) return `${startLabel} unknown`
  if (Date.parse(game.start_time) <= now) return `${startLabel} reached`
  const valid = game.markets.some(m => {
    const pair = m.selections.filter(s => s.is_active)
    const sides = new Set(pair.map(s => s.side))
    const completeSides = sides.size === 2 && (
      (sides.has('home') && sides.has('away')) ||
      (sides.has(game.home_team) && sides.has(game.away_team))
    )
    return m.type === 'spread' && m.status === 'active' && pair.length === 2 && game.home_team !== game.away_team &&
      completeSides && pair.every(s => s.line !== null && s.line.trim() !== '' && Number.isFinite(Number(s.line)) && Number.isFinite(Number(s.price)) && Number(s.price) > 1) && Number(pair[0].line) === -Number(pair[1].line)
  })
  return valid ? null : 'No eligible paired spread'
}
function GameCard({ game, selected, toggle, now }: { game: Game; selected: boolean; toggle: () => void; now: number }) {
  const markets = game.markets.filter(m => m.type === 'spread' && m.status === 'active')
    .map(m => ({ ...m, selections: m.selections.filter(s => s.is_active && s.line !== null) }))
    .filter(m => m.selections.length > 0)
  return (
    <article className="game-card" aria-labelledby={`game-${game.id}`}>
      <div className="matchup">
      <header className="game-header">
        <p className="eyebrow">{seasonLabel(game)} · {game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'}</p>
        <span className="badge">{game.status.replaceAll('_', ' ')}</span>
      </header>
      <h2 id={`game-${game.id}`}>{game.away_team} <span className="at">at</span> {game.home_team}</h2>
      {game.notes?.startsWith('Demo data:') && <p className="demo-note"><strong>Demo data</strong> · Fictional games and odds for the simulator. These are not current schedules or live prices.</p>}
      {game.status === 'scheduled' && Date.parse(game.start_time) <= now && <p>{game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'} reached · Awaiting provider status update</p>}
      <time dateTime={game.start_time}>{Number.isFinite(Date.parse(game.start_time)) ? kickoffFormat.format(new Date(game.start_time)) : `${game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'} unknown`}</time>
      {game.venue && <p className="venue">{game.venue}</p>}
      {(game.away_score !== null || game.home_score !== null) && (
        <p className="scores">Score: {game.away_team} {game.away_score ?? '—'} · {game.home_team} {game.home_score ?? '—'}</p>
      )}
      <label className="game-select"><input type="checkbox" checked={selected} disabled={Boolean(unavailableReason(game, now))} onChange={toggle} /> Select {game.away_team} at {game.home_team}</label>
      {unavailableReason(game, now) && <p className="unavailable">{unavailableReason(game, now)}</p>}
      </div>
      <div className="spreads">
        {markets.length === 0 ? <p className="unavailable">Spread unavailable</p> : markets.map((market, index) => (
          <section key={market.id} aria-label={`Spread market ${index + 1}`}>
            <h3>Spread{markets.length > 1 ? ` · Market ${index + 1}` : ''}</h3>
            <ul className="selections">{market.selections.map(selection => (
              <li key={selection.id}>
                <span className="selection-team">{teamLabel(game, selection.side)}</span>
                <strong className="line">{formatLine(selection.line!)}</strong>
                <span className="price">Decimal odds <strong>{selection.price}</strong></span>
                {selection.quote_provenance && <span>Bookmaker: {selection.quote_provenance.bookmaker} · Saved {kickoffFormat.format(new Date(selection.quote_provenance.fetched_at))}</span>}
              </li>
            ))}</ul>
          </section>
        ))}
      </div>
    </article>
  )
}
type State = { status: 'loading' } | { status: 'error' } | { status: 'success'; games: Game[] }
export default function GamesPage({ league, autoSelect }: { league: League; autoSelect: boolean }) {
  const [creating, setCreating] = useState(() => loadPending() !== null)
  const [history, setHistory] = useState(false)
  const [remainingRefreshes, setRemainingRefreshes] = useState<number | null>(null)
  const [state, setState] = useState<State>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const [strategies, setStrategies] = useState<Strategy[] | null>(null)
  const [strategyError, setStrategyError] = useState(false)
  const [strategyAttempt, setStrategyAttempt] = useState(0)
  const [selected, setSelected] = useState<string[]>([])
  const [strategyId, setStrategyId] = useState<string>()
  const [versions, setVersions] = useState<StrategyVersion[] | null>(null)
  const [versionId, setVersionId] = useState<string>()
  const [versionError, setVersionError] = useState(false)
  const [versionAttempt, setVersionAttempt] = useState(0)
  const version = versions?.find(item => item.id === versionId && item.strategy_id === strategyId)
  useEffect(() => {
    const controller = new AbortController()
    setVersions(null); setVersionId(undefined); setVersionError(false)
    if (strategyId) getConfigurations(strategyId, controller.signal).then(items => {
      if (controller.signal.aborted) return
      const compatible = items.filter(item => item.strategy_id === strategyId).sort((a, b) => b.version_number - a.version_number)
      setVersions(compatible); setVersionId(compatible[0]?.id)
    }).catch(() => { if (!controller.signal.aborted) setVersionError(true) })
    return () => controller.abort()
  }, [strategyId, versionAttempt])
  const [step, setStep] = useState<'strategy' | 'games' | 'finalize'>('strategy')
  const previousStep = useRef(step)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    if (previousStep.current !== step) heading.current?.focus()
    previousStep.current = step
  }, [step])
  const [pending, setPending] = useState(false)
  const initialized = useRef(!autoSelect)
  const [reviewChanged, setReviewChanged] = useState(false)
  const [now, setNow] = useState(Date.now())
  const refreshPending = useRef<AbortController | null>(null)
  const refreshButton = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [refreshMessage, setRefreshMessage] = useState<string | null>(null)
  useEffect(() => () => { refreshPending.current?.abort() }, [])
  useEffect(() => {
    if (refreshMessage !== null) dialog.current?.showModal()
  }, [refreshMessage])
  async function refresh() {
    if (refreshPending.current) return
    const controller = new AbortController()
    refreshPending.current = controller
    setRefreshing(true)
    try {
      const result = await refreshGames(controller.signal, league)
      if (controller.signal.aborted) return
      setRemainingRefreshes(result.remaining_refreshes)
      setRefreshMessage(result.message)
      if (result.data_changed) {
        setReviewChanged(true)
        setAttempt(n => n + 1)
      }
    } catch {
      if (!controller.signal.aborted) setRefreshMessage('Refresh failed. Unable to refresh games. Please try again.')
    } finally {
      if (refreshPending.current === controller) {
        refreshPending.current = null
        if (!controller.signal.aborted) setRefreshing(false)
      }
    }
  }
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => { clearInterval(timer) }
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    setStrategies(null); setStrategyError(false)
    getStrategies(controller.signal).then(items => { if (!controller.signal.aborted) setStrategies(items) }).catch(() => { if (!controller.signal.aborted) setStrategyError(true) })
    return () => controller.abort()
  }, [strategyAttempt])
  const strategy = strategies?.find(s => s.id === strategyId && s.is_active)
  function toggle(id: string) {
    setSelected(ids => ids.includes(id) ? ids.filter(item => item !== id) : [...ids, id])
  }
  useEffect(() => {
    const controller = new AbortController()
    setState({ status: 'loading' })
    getGames(controller.signal, history ? undefined : 'current', league).then(games => {
      if (!controller.signal.aborted) {
        if (!initialized.current) {
          // An empty week may later acquire games through explicit Refresh.
          if (games.length) {
            setSelected(games.filter(game => !unavailableReason(game)).map(game => game.id))
            initialized.current = true
          }
        } else setSelected(ids => ids.filter(id => games.some(game => game.id === id && !unavailableReason(game))))
        setState({ status: 'success', games })
      }
    }).catch(() => {
      if (!controller.signal.aborted) setState({ status: 'error' })
    })
    return () => controller.abort()
  }, [attempt, league, history])
  useEffect(() => {
    if (state.status !== 'success') return
    const eligible = new Set(state.games.filter(game => !unavailableReason(game, now)).map(game => game.id))
    if (selected.some(id => !eligible.has(id))) {
      setSelected(ids => ids.filter(id => eligible.has(id)))
      setReviewChanged(true)
    }
  }, [now, state, selected])
  const eligibleSelected = state.status === 'success' ? selected.filter(id => state.games.some(game => game.id === id && !unavailableReason(game, now))) : []
  return (
    <main className={`games-screen${creating ? ' run-wizard' : ''}`}>
      <header className="refresh-toolbar">
        <div><h1 ref={heading} tabIndex={-1}>{creating ? 'Create a Run' : league === 'ncaab' ? 'NCAA Basketball' : 'NCAA Football'}</h1>
        <small>{history ? 'Stored history' : 'Current week'} · Pacific time{remainingRefreshes !== null ? ` · ${remainingRefreshes} refreshes remaining (shared)` : ''}</small></div>
        <div className="page-actions">
          <button className="secondary" ref={refreshButton} aria-label={refreshing ? 'Refreshing…' : 'Refresh'} disabled={refreshing} onClick={refresh}>{refreshing ? 'Refreshing…' : 'Refresh games'}</button>
          {!creating && <button onClick={() => { setHistory(false); setCreating(true) }}>Create simulated run</button>}
        </div>
      </header>
      {!creating && <div className="games-actions"><button className="history-button" onClick={() => setHistory(value => !value)}>{history ? 'Current week' : 'History'}</button></div>}
      <dialog ref={dialog} aria-labelledby="refresh-title" aria-describedby="refresh-message"
        onKeyDown={event => {
          // The dialog has one focusable control. Keep both tab directions on it,
          // including in browsers that otherwise move focus to browser chrome.
          if (event.key === 'Tab') {
            event.preventDefault()
            event.currentTarget.querySelector('button')?.focus()
          }
        }}
        onClose={() => { setRefreshMessage(null); refreshButton.current?.focus() }}>
        <h2 id="refresh-title">Refresh result</h2>
        <p id="refresh-message">{refreshMessage}</p>
        <button autoFocus onClick={() => dialog.current?.close()}>Close</button>
      </dialog>
      <div role="status" aria-live="polite">
        {state.status === 'loading' && <p className="state-panel">Loading games…</p>}
        {state.status === 'success' && <p hidden={step !== 'games'} className="results-summary">{state.games.length} {state.games.length === 1 ? 'game' : 'games'} · {league === 'ncaab' ? 'Tipoff' : 'Kickoff'} times in Pacific time</p>}
      </div>
      {state.status === 'error' && <div className="state-panel error-panel" role="alert">
        <h2>Games couldn’t be loaded</h2>
        <p>Check that the backend is running, then try again.</p>
        <button onClick={() => { setState({ status: 'loading' }); setAttempt(n => n + 1) }}>Retry</button>
      </div>}
      {!creating && <>
        {state.status === 'success' && (state.games.length ? <div className="stored-games">{state.games.map(game => <StoredGameCard key={game.id} game={game} now={now} history={history} />)}</div> : <div className="state-panel"><h2>No games stored yet</h2><p>No games stored for this {history ? 'league' : 'week'}. Use Refresh to load this week’s {league === 'ncaab' ? 'NCAA basketball' : 'FBS'} games.</p></div>)}
      </>}
      {creating && <>
      <ol className="stepper" aria-label="Run creation steps">
        {(['strategy', 'games', 'finalize'] as const).map((item, i) => <li key={item} aria-current={step === item ? 'step' : undefined}><b>{i + 1}</b>{item}</li>)}
      </ol>
      <fieldset disabled={pending} className="creation-controls">
      {step === 'strategy' && <section className="state-panel strategy-panel" aria-label="Choose a strategy">
        <h2>1 · Choose a strategy</h2>
        {strategyError ? <><p role="alert">Strategies couldn’t be loaded.</p><button onClick={() => setStrategyAttempt(n => n + 1)}>Retry strategies</button></> : strategies === null ? <p>Loading strategies…</p> : <>
          {!strategies.some(s => s.is_active) && <p>No active strategies available.</p>}
          <div className="strategy-options" role="radiogroup" aria-label="Strategy">
            {strategies.map(item => <label className="strategy-option" key={item.id}>
              <input type="radio" name="strategy" value={item.id} checked={strategyId === item.id} disabled={!item.is_active} onChange={() => { setVersionId(undefined); setVersions(null); setStrategyId(item.id) }} />
              <span className="strategy-type"><b aria-hidden="true">{item.type === 'agent' ? '✦' : '⚄'}</b>{item.type === 'agent' ? 'Research agent' : 'Random baseline'}</span>
              <strong>{item.name}</strong><span>{item.description}</span>{!item.is_active && <span>Inactive</span>}
            </label>)}
          </div>
        </>}
        {strategy && (versionError ? <div role="alert"><p>Versions couldn’t be loaded.</p><button onClick={() => setVersionAttempt(n => n + 1)}>Retry versions</button></div> : versions === null ? <p role="status">Loading versions…</p> : !versions.length ? <p>No saved versions available.</p> : <>
          <label>Strategy version<select value={version?.id ?? ''} onChange={event => setVersionId(event.target.value)}>{versions.map((item, index) => <option key={item.id} value={item.id}>{versionLabel(item)}{index === 0 ? ' · Latest' : ''}</option>)}</select></label>
          {version && <VersionSettings version={version} gameCount={eligibleSelected.length} />}
        </>)}
        <button disabled={!strategy || !version} onClick={() => setStep('games')}>Continue to Games</button>
      </section>}
      {step === 'games' && <section className="state-panel" aria-label="Select games">
        <h2>2 · Select games</h2>
        <p>Odds are saved observations, not guaranteed live prices.</p>
        <div className="selection-toolbar"><p><strong>{eligibleSelected.length} games selected</strong><br />{strategy?.name}</p>
        <button disabled={state.status !== 'success'} onClick={() => {
          if (state.status === 'success') setSelected(state.games.filter(game => !unavailableReason(game, now)).map(game => game.id))
        }}>Select All eligible games</button>
        <button className="secondary" disabled={!eligibleSelected.length} onClick={() => setSelected([])}>Deselect All</button></div>
        {reviewChanged && <p role="status">Saved games or odds changed. Review your current selections before continuing.</p>}
        {state.status === 'success' && !eligibleSelected.length && <p>Select an upcoming game with an eligible paired spread to continue.</p>}
        <div className="wizard-actions"><button className="secondary" onClick={() => setStep('strategy')}>Back to Strategy</button>
        <button disabled={!strategy || !version || !eligibleSelected.length || state.status !== 'success' || refreshing} onClick={() => {
          setReviewChanged(false)
          setStep('finalize')
        }}>Continue to Finalize</button></div>
      {state.status === 'success' && (state.games.length === 0
        ? <div className="state-panel"><h2>No games stored yet</h2><p>No games stored for this week. Use Refresh to load this week’s {league === 'ncaab' ? 'NCAA basketball' : 'FBS'} games.</p></div>
        : <ul className="games-list">{state.games.map(game => <li key={game.id}><GameCard game={game} selected={eligibleSelected.includes(game.id)} toggle={() => toggle(game.id)} now={now} /></li>)}</ul>)}
      </section>}
      {reviewChanged && step === 'finalize' && <div className="state-panel" role="status"><p>Saved games or odds changed. Unavailable or missing games were removed from your selection. Review the current games before submitting.</p><button onClick={() => { setStep('games'); setReviewChanged(false) }}>Review updated games</button></div>}
      </fieldset>
      <DryRunForm selected={eligibleSelected} strategyId={strategy?.id} strategyVersionId={version?.id} enabled={Boolean(strategy && version) && state.status === 'success' && !refreshing && !reviewChanged}
        visible={step === 'finalize'} onPending={setPending} onBack={() => setStep('games')}
        review={<><p>Strategy: <strong>{strategy?.name ?? 'Unavailable'}</strong></p>{version && <VersionSettings version={version} gameCount={eligibleSelected.length} />}<details className="game-review"><summary>Review {eligibleSelected.length} selected games</summary><ul>{state.status === 'success' && state.games.filter(game => eligibleSelected.includes(game.id)).map(game => <li key={game.id}>{game.away_team} at {game.home_team} · {kickoffFormat.format(new Date(game.start_time))}</li>)}</ul></details></>} />

      <button className="secondary" disabled={pending} onClick={() => setCreating(false)}>Back to stored games</button>
      </>}
    </main>
  )
}
