import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { loadPending } from '../api/runs'
import { getGames, refreshGames } from '../api/games'
import type { League } from '../api/league'
import { getStrategies, getConfigurations, isTrainedElo, isTrainedXGBoost } from '../api/strategies'
import type { Strategy, StrategyVersion } from '../api/strategies'
import type { Game, GamesWindow, Market, RefreshResult, RefreshStage } from '../api/games'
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
const scheduleDateFormat = new Intl.DateTimeFormat(undefined, {
  weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC',
})
const windowLabels = { current: 'This week', next_7_days: 'Next 7 days' }
function GameRange({ value, onChange }: { value: GamesWindow; onChange: (value: GamesWindow) => void }) {
  return <label className="game-range">Date range <select value={value} onChange={event => onChange(event.target.value as GamesWindow)}>
    <option value="current">{windowLabels.current}</option>
    <option value="next_7_days">{windowLabels.next_7_days}</option>
  </select></label>
}
function startTimestamp(game: Game) {
  return game.start_time && game.date_precision !== 'day' ? Date.parse(game.start_time) : NaN
}
function GameTime({ game }: { game: Game }) {
  const start = startTimestamp(game)
  const label = game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'
  if (Number.isFinite(start)) {
    return <time dateTime={game.start_time ?? undefined}>{kickoffFormat.format(start)}</time>
  }
  return <>{game.date_precision === 'day' && game.game_date && <>
    <time dateTime={game.game_date}>{scheduleDateFormat.format(new Date(`${game.game_date}T00:00:00Z`))}</time> · </>
  }{label} TBD</>
}
function seasonLabel(game: Game) {
  return game.league === 'ncaab' ? `${game.season - 1}–${String(game.season).slice(-2)}` : `${game.season} · Week ${game.week ?? 'unknown'}`
}
function StatusPill({ children, warning = false }: { children: ReactNode; warning?: boolean }) {
  return <span className={`status-pill${warning ? ' warn' : ''}`}>{children}</span>
}
function StoredGameCard({ game, now, history }: { game: Game; now: number; history: boolean }) {
  const started = startTimestamp(game) <= now
  const missingFinal = game.result_available !== true && (game.status === 'completed' || (started && game.status === 'scheduled')) && (game.home_score == null || game.away_score == null)
  const eligible = isEligible(game, now)
  const markets = displayedSpreads(game, eligible)
  const label = game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'
  return <article className="stored-game" aria-label={`${game.away_team} at ${game.home_team}`}>
    <div className="stored-game-head"><span>{history ? 'Stored game · ' : ''}{seasonLabel(game)} · {Number.isFinite(startTimestamp(game)) && `${label} · `}<GameTime game={game} /></span>
      <StatusPill warning={missingFinal || !eligible}>{missingFinal ? 'Result unavailable' : started && game.status === 'scheduled' ? 'Awaiting update' : game.status.replaceAll('_', ' ')}</StatusPill>
    </div>
    {missingFinal && <p className="stored-note">Final score missing · awaiting historical recovery</p>}
    {markets.length ? markets.map((market, index) => <section key={market.id} aria-label={`Spread market ${index + 1}`}>
      {market.selections.map(selection => <div className="team-row" key={selection.id}><span>{teamLabel(game, selection.side)}</span><b>{formatLine(selection.line!).replace('-', '−')}</b><span>{selection.price}</span></div>)}
    </section>) : <><div className="team-row"><span>{game.away_team}</span><b>{game.away_score ?? '—'}</b></div><div className="team-row"><span>{game.home_team}</span><b>{game.home_score ?? '—'}</b></div></>}
    {!eligible && <p className="stored-note">No spread available</p>}
    {(game.home_score != null || game.away_score != null) && <p className="scores">Score: {game.away_team} {game.away_score ?? '—'} · {game.home_team} {game.home_score ?? '—'}</p>}
    {game.notes?.startsWith('Demo data:') && <p className="stored-note">Demo data · Fictional games and odds for the simulator.</p>}
    {game.venue && <p className="stored-note">{game.venue}</p>}
  </article>
}
function isPairedSpread(game: Game, market: Market) {
  if (market.type !== 'spread' || market.status !== 'active') return false
  const pair = market.selections.filter(s => s.is_active)
  const sides = new Set(pair.map(s => s.side))
  const completeSides = sides.size === 2 && (
    (sides.has('home') && sides.has('away')) ||
    (sides.has(game.home_team) && sides.has(game.away_team))
  )
  return pair.length === 2 && game.home_team !== game.away_team &&
    completeSides && pair.every(s => s.line !== null && s.line.trim() !== '' && Number.isFinite(Number(s.line)) && Number.isFinite(Number(s.price)) && Number(s.price) > 1) && Number(pair[0].line) === -Number(pair[1].line)
}
function displayedSpreads(game: Game, eligible: boolean) {
  if (game.league === 'ncaab' && !eligible) return []
  return game.markets.filter(m => game.league === 'ncaab' ? isPairedSpread(game, m) : m.type === 'spread' && m.status === 'active')
    .map(m => ({ ...m, selections: m.selections.filter(s => s.is_active && s.line !== null) }))
    .filter(m => m.selections.length > 0)
}
function isEligible(game: Game, now: number) {
  // The server clears is_active when a basketball selection lacks a current eligible quote.
  return game.status === 'scheduled' && startTimestamp(game) > now && game.markets.some(m => isPairedSpread(game, m))
}
function GameCard({ game, selected, eligible, toggle, now }: { game: Game; selected: boolean; eligible: boolean; toggle: () => void; now: number }) {
  const spreadAvailable = isEligible(game, now)
  const markets = displayedSpreads(game, spreadAvailable)
  return (
    <article className="game-card" aria-labelledby={`game-${game.id}`}>
      <div className="matchup">
      <header className="game-header">
        <p className="eyebrow">{seasonLabel(game)} · {game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'}</p>
        <span className="badge">{game.status.replaceAll('_', ' ')}</span>
      </header>
      <h2 id={`game-${game.id}`}>{game.away_team} <span className="at">at</span> {game.home_team}</h2>
      {game.notes?.startsWith('Demo data:') && <p className="demo-note"><strong>Demo data</strong> · Fictional games and odds for the simulator. These are not current schedules or live prices.</p>}
      {game.status === 'scheduled' && startTimestamp(game) <= now && <p><span>{game.league === 'ncaab' ? 'Tipoff' : 'Kickoff'} reached</span> · Awaiting provider status update</p>}
      <GameTime game={game} />
      {game.venue && <p className="venue">{game.venue}</p>}
      {(game.away_score !== null || game.home_score !== null) && (
        <p className="scores">Score: {game.away_team} {game.away_score ?? '—'} · {game.home_team} {game.home_score ?? '—'}</p>
      )}
      <label className="game-select"><input type="checkbox" checked={selected} disabled={!eligible} onChange={toggle} /> Select {game.away_team} at {game.home_team}</label>
      </div>
      <div className="spreads">
        {!eligible && <p className="unavailable">{spreadAvailable ? 'Missing team rating in selected Elo version' : 'No spread available'}</p>}
        {markets.map((market, index) => (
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
type GamesResult = { status: 'error'; attempt: number } | { status: 'success'; attempt: number; games: Game[] }
const loading = { status: 'loading' } as const

const refreshStageLabels = { schedule_results: 'Schedule and results', odds: 'Spreads' }
const providerLabels = { cbbd: 'CollegeBasketballData', odds: 'The Odds API' }
const outcomeLabels = {
  updated: 'Updated', empty: 'Empty', unavailable: 'Unavailable',
  partial: 'Partial coverage', paused: 'Paused', failed: 'Failed',
}

function RefreshStageFeedback({ label, stage }: { label: string; stage: RefreshStage }) {
  return <section aria-label={label}>
    <h3>{label} · {providerLabels[stage.provider]}</h3>
    <p><strong>{outcomeLabels[stage.outcome]}</strong> · {stage.message}</p>
    {stage.required_env && !stage.message.includes(stage.required_env) &&
      <p>{stage.reason === 'rejected_credentials' ? 'Verify and update' : 'Add'} <code>{stage.required_env}</code> in your private runtime.env and recreate backend and worker.</p>}
  </section>
}

type RefreshFeedback = Pick<RefreshResult, 'message' | 'stage_outcomes'>

const strategyTypes = {
  random: { label: 'Random baseline', icon: '⚄' },
  agent: { label: 'Research agent', icon: '✦' },
  elo: { label: 'Statistical model', icon: '↗' },
  xgboost: { label: 'Statistical model', icon: '↗' },
}

export default function GamesPage({ league, autoSelect, startCreating }: { league: League; autoSelect: boolean; startCreating: boolean }) {
  const [creating, setCreating] = useState(() => startCreating || loadPending() !== null)
  const [history, setHistory] = useState(false)
  const [window, setWindow] = useState<GamesWindow>('current')
  const [remainingRefreshes, setRemainingRefreshes] = useState<number | null>(null)
  const [result, setResult] = useState<GamesResult | null>(null)
  const [attempt, setAttempt] = useState(0)
  const state = result?.attempt === attempt ? result : loading
  const reloadGames = () => setAttempt(n => n + 1)
  function changeWindow(value: GamesWindow) {
    if (value === window) return
    setWindow(value)
    reloadGames()
  }
  function changeHistory(value: boolean) {
    if (value === history) return
    setHistory(value)
    reloadGames()
  }
  const [strategies, setStrategies] = useState<Strategy[] | null>(null)
  const [strategyError, setStrategyError] = useState(false)
  const [strategyAttempt, setStrategyAttempt] = useState(0)
  const [selected, setSelected] = useState<string[]>([])
  const [strategyId, setStrategyId] = useState<string>()
  const [versions, setVersions] = useState<StrategyVersion[] | null>(null)
  const [versionId, setVersionId] = useState<string>()
  const [versionError, setVersionError] = useState(false)
  const [versionAttempt, setVersionAttempt] = useState(0)
  const strategy = strategies?.find(item => item.id === strategyId && item.is_active)
  const isElo = strategy?.type === 'elo'
  const isXGBoost = strategy?.type === 'xgboost'
  const statistical = isElo || isXGBoost
  const unsupported = statistical && league !== 'ncaab'
  const version = unsupported ? undefined : versions?.find(item => item.id === versionId && item.strategy_id === strategyId)
  useEffect(() => {
    const controller = new AbortController()
    setVersions(null); setVersionId(undefined); setVersionError(false)
    if (strategyId && !unsupported) getConfigurations(strategyId, controller.signal).then(items => {
      if (controller.signal.aborted) return
      const compatible = items.filter(item => item.strategy_id === strategyId &&
        (!isElo || isTrainedElo(item.config)) && (!isXGBoost || isTrainedXGBoost(item.config)))
        .sort((a, b) => b.version_number - a.version_number)
      setVersions(compatible); setVersionId(compatible[0]?.id)
    }).catch(() => { if (!controller.signal.aborted) setVersionError(true) })
    return () => controller.abort()
  }, [strategyId, isElo, isXGBoost, unsupported, versionAttempt])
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
  const [refreshFeedback, setRefreshFeedback] = useState<RefreshFeedback | null>(null)
  useEffect(() => () => { refreshPending.current?.abort() }, [])
  useEffect(() => {
    if (refreshFeedback !== null) dialog.current?.showModal()
  }, [refreshFeedback])
  async function refresh() {
    if (refreshPending.current) return
    const controller = new AbortController()
    refreshPending.current = controller
    setRefreshing(true)
    try {
      const result = await refreshGames(controller.signal, league)
      if (controller.signal.aborted) return
      setRemainingRefreshes(result.remaining_refreshes)
      const { schedule_results, odds } = result.stage_outcomes
      // Partial refresh summaries can repeat the two messages shown below.
      const details = schedule_results && odds ? ` ${schedule_results.message} ${odds.message}` : ''
      const message = details && result.message.endsWith(details) ? result.message.slice(0, -details.length) : result.message
      setRefreshFeedback({ message, stage_outcomes: result.stage_outcomes })
      if (result.data_changed) {
        setReviewChanged(true)
        reloadGames()
      }
    } catch {
      if (!controller.signal.aborted) setRefreshFeedback({
        message: 'Refresh failed. Unable to refresh games. Please try again.',
        stage_outcomes: {},
      })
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
    getStrategies(controller.signal).then(items => {
      if (!controller.signal.aborted) setStrategies(items)
    }).catch(() => { if (!controller.signal.aborted) setStrategyError(true) })
    return () => controller.abort()
  }, [strategyAttempt])
  function toggle(id: string) {
    setSelected(ids => ids.includes(id) ? ids.filter(item => item !== id) : [...ids, id])
  }
  useEffect(() => {
    const controller = new AbortController()
    getGames(controller.signal, history ? undefined : window, league).then(games => {
      if (!controller.signal.aborted) setResult({ status: 'success', games, attempt })
    }).catch(() => {
      if (!controller.signal.aborted) setResult({ status: 'error', attempt })
    })
    return () => controller.abort()
  }, [attempt, league, history, window])
  const eligible = useMemo(() => {
    const ratings = isElo && version && isTrainedElo(version.config) ? version.config.ratings : undefined
    return new Set(state.status === 'success' && !history ? state.games.filter(game =>
      isEligible(game, now) && (!isElo || (ratings && game.home_team_id && game.away_team_id &&
        game.home_team_id in ratings && game.away_team_id in ratings))).map(game => game.id) : [])
  }, [history, now, state, isElo, version])
  useEffect(() => {
    if (history || state.status !== 'success') return
    if (!initialized.current && state.games.length) {
      // An empty range may later acquire games through explicit Refresh.
      initialized.current = true
      setSelected([...eligible])
      return
    }
    if (selected.some(id => !eligible.has(id))) {
      setSelected(ids => ids.filter(id => eligible.has(id)))
      setReviewChanged(true)
    }
  }, [eligible, history, state, selected])
  const eligibleSelected = selected.filter(id => eligible.has(id))
  const emptySchedule = <div className="state-panel"><h2>No games stored yet</h2>
    <p>No games stored for this {history ? 'league' : window === 'current' ? 'week' : 'date range'}. Use Refresh to load {league === 'ncaab' ? 'NCAA basketball' : 'FBS'} games.</p>
  </div>
  return (
    <main className={`games-screen${creating ? ' run-wizard' : ''}`}>
      <header className="refresh-toolbar">
        <div><h1 ref={heading} tabIndex={-1}>{creating ? 'Create a Run' : league === 'ncaab' ? 'NCAA Basketball' : 'NCAA Football'}</h1>
        <small>{history ? 'Stored history' : windowLabels[window]} · Pacific time{remainingRefreshes !== null ? ` · ${remainingRefreshes} refreshes remaining (shared)` : ''}</small></div>
        <div className="page-actions">
          <button className="secondary" ref={refreshButton} aria-label={refreshing ? 'Refreshing…' : 'Refresh'} disabled={refreshing} onClick={refresh}>{refreshing ? 'Refreshing…' : 'Refresh games'}</button>
          {!creating && <button onClick={() => { changeHistory(false); setCreating(true) }}>Create simulated run</button>}
        </div>
      </header>
      {!creating && <div className="games-actions">
        <button className="history-button" onClick={() => changeHistory(!history)}>{history ? 'Back to schedule' : 'History'}</button>
        {!history && <GameRange value={window} onChange={changeWindow} />}
      </div>}
      <dialog ref={dialog} aria-labelledby="refresh-title" aria-describedby="refresh-message"
        onKeyDown={event => {
          // The dialog has one focusable control. Keep both tab directions on it,
          // including in browsers that otherwise move focus to browser chrome.
          if (event.key === 'Tab') {
            event.preventDefault()
            event.currentTarget.querySelector('button')?.focus()
          }
        }}
        onClose={() => { setRefreshFeedback(null); refreshButton.current?.focus() }}>
        <h2 id="refresh-title">Refresh result</h2>
        <p id="refresh-message">{refreshFeedback?.message}</p>
        {refreshFeedback && (['schedule_results', 'odds'] as const).map(key => {
          const stage = refreshFeedback.stage_outcomes[key]
          return stage && <RefreshStageFeedback key={key} label={refreshStageLabels[key]} stage={stage} />
        })}
        <button autoFocus onClick={() => dialog.current?.close()}>Close</button>
      </dialog>
      <div role="status" aria-live="polite">
        {state.status === 'loading' && <p className="state-panel">Loading games…</p>}
        {state.status === 'success' && <p hidden={step !== 'games'} className="results-summary">{state.games.length} {state.games.length === 1 ? 'game' : 'games'} · {league === 'ncaab' ? 'Tipoff' : 'Kickoff'} times in Pacific time</p>}
      </div>
      {state.status === 'error' && <div className="state-panel error-panel" role="alert">
        <h2>Games couldn’t be loaded</h2>
        <p>Check that the backend is running, then try again.</p>
        <button onClick={reloadGames}>Retry</button>
      </div>}
      {!creating && <>
        {state.status === 'success' && (state.games.length ? <div className="stored-games">{state.games.map(game => <StoredGameCard key={game.id} game={game} now={now} history={history} />)}</div> : emptySchedule)}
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
              <span className="strategy-type"><b aria-hidden="true">{strategyTypes[item.type].icon}</b>{strategyTypes[item.type].label}</span>
              <strong>{item.name}</strong><span>{item.description}</span>{!item.is_active && <span>Inactive</span>}
            </label>)}
          </div>
        </>}
        {strategy && (unsupported ? <p role="status">{strategy.name} is only available for NCAA Basketball. Select that league to use a trained model.</p> :
          versionError ? <div role="alert"><p>Versions couldn’t be loaded.</p><button onClick={() => setVersionAttempt(n => n + 1)}>Retry versions</button></div> :
          versions === null ? <p role="status">Loading versions…</p> :
          !versions.length ? (statistical ? <p role="status">Not trained — train a model in <a href="#/strategies">Strategy Manager</a>.</p> : <p>No saved versions available.</p>) : <>
          <label>Strategy version<select value={version?.id ?? ''} onChange={event => setVersionId(event.target.value)}>{versions.map((item, index) => <option key={item.id} value={item.id}>{versionLabel(item)}{index === 0 ? ' · Latest' : ''}</option>)}</select></label>
          {version && <VersionSettings version={version} gameCount={eligibleSelected.length} />}
        </>)}
        <button disabled={!strategy || !version} onClick={() => setStep('games')}>Continue to Games</button>
      </section>}
      {step === 'games' && <section className="state-panel" aria-label="Select games">
        <h2>2 · Select games</h2>
        <p>Odds are saved observations, not guaranteed live prices.</p>
        <GameRange value={window} onChange={changeWindow} />
        <div className="selection-toolbar"><p><strong>{eligibleSelected.length} games selected</strong><br />{strategy?.name}</p>
        <button disabled={!eligible.size || refreshing} onClick={() => setSelected([...eligible])}>Select All eligible games</button>
        <button className="secondary" disabled={!eligibleSelected.length} onClick={() => setSelected([])}>Deselect All</button></div>
        {reviewChanged && <p role="status">Saved games or odds changed. Review your current selections before continuing.</p>}
        {state.status === 'success' && !eligibleSelected.length && <p>Select an upcoming game with an eligible paired spread to continue.</p>}
        <div className="wizard-actions"><button className="secondary" onClick={() => setStep('strategy')}>Back to Strategy</button>
        <button disabled={!strategy || !version || !eligibleSelected.length || state.status !== 'success' || refreshing} onClick={() => {
          setReviewChanged(false)
          setStep('finalize')
        }}>Continue to Finalize</button></div>
      {state.status === 'success' && (state.games.length === 0
        ? emptySchedule
        : <ul className="games-list">{state.games.map(game => <li key={game.id}><GameCard game={game} selected={eligibleSelected.includes(game.id)} eligible={eligible.has(game.id)} toggle={() => toggle(game.id)} now={now} /></li>)}</ul>)}
      </section>}
      {reviewChanged && step === 'finalize' && <div className="state-panel" role="status"><p>Saved games or odds changed. Unavailable or missing games were removed from your selection. Review the current games before submitting.</p><button onClick={() => { setStep('games'); setReviewChanged(false) }}>Review updated games</button></div>}
      </fieldset>
      <DryRunForm selected={eligibleSelected} strategyId={strategy?.id} strategyVersionId={version?.id} enabled={Boolean(strategy && version) && state.status === 'success' && !refreshing && !reviewChanged}
        visible={step === 'finalize'} onPending={setPending} onBack={() => setStep('games')}
        review={<><p>Strategy: <strong>{strategy?.name ?? 'Unavailable'}</strong></p>{version && <VersionSettings version={version} gameCount={eligibleSelected.length} />}<details className="game-review"><summary>Review {eligibleSelected.length} selected games</summary><ul>{state.status === 'success' && state.games.filter(game => eligibleSelected.includes(game.id)).map(game => <li key={game.id}>{game.away_team} at {game.home_team} · <GameTime game={game} /></li>)}</ul></details></>} />

      <button className="secondary" disabled={pending} onClick={() => {
        if (startCreating) location.hash = '#/games'
        else setCreating(false)
      }}>Back to stored games</button>
      </>}
    </main>
  )
}
