import { useEffect, useRef, useState, type FormEvent } from 'react'
import type { League } from '../api/league'
import { getTrainingDetail, getEloTraining, getEloVersions, startEloTraining } from '../api/strategies'
import type { EloTrainingJob, EloTrainingSettings, EloVersion, Strategy } from '../api/strategies'

const defaultSettings = { start_season: 2014, k: 20, home_advantage: 60, carry: 0.75 }
const inputs = [
  { key: 'start_season', label: 'Training start season', min: 1, max: 9999, step: 1 },
  { key: 'k', label: 'K-factor', min: 0, step: 'any' },
  { key: 'home_advantage', label: 'Home advantage (Elo points)', min: 0, step: 'any' },
  { key: 'carry', label: 'Season carryover (0–1)', min: 0, max: 1, step: 'any' },
] as const

const count = (value: number) => value.toLocaleString()
const fixed = (value: number | null, digits: number) => value == null ? 'Unavailable' : value.toFixed(digits)
const percent = (value: number | null) => value == null ? 'Unavailable' : `${(100 * value).toFixed(1)}%`
const cutoffFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' })
const cutoffLabel = (value: string) => `${cutoffFormat.format(new Date(value))} UTC`
const period = ({ start_day, end_day }: { start_day: string; end_day: string }) =>
  start_day === end_day ? start_day : `${start_day} – ${end_day}`

function EloReport({ version }: { version: EloVersion }) {
  const { coverage, cutoff, metrics, parameters, splits, start_season } = version.config
  const { mov, win_loss: winLoss, market } = metrics
  const comparison = market.spread_implied_margin
  const marketAts = market.even_probability_ats
  const modelMetrics = [
    ['Margin MAE (points)', fixed(mov.margin_mae, 2), fixed(winLoss.margin_mae, 2)],
    ['Win accuracy', percent(mov.win.accuracy), percent(winLoss.win.accuracy)],
    ['Win Brier score', fixed(mov.win.brier, 3), fixed(winLoss.win.brier, 3)],
    ['Decisive spread games', count(mov.ats.games), count(winLoss.ats.games)],
    ['ATS accuracy', percent(mov.ats.accuracy), percent(winLoss.ats.accuracy)],
    ['ATS Brier score', fixed(mov.ats.brier, 3), fixed(winLoss.ats.brier, 3)],
  ]
  const marketMetrics = [
    ['Margin MAE (points)', fixed(mov.market_comparison.margin_mae, 2),
      fixed(winLoss.market_comparison.margin_mae, 2), fixed(comparison.margin_mae, 2)],
    ['Win accuracy', percent(mov.market_comparison.win_accuracy),
      percent(winLoss.market_comparison.win_accuracy), percent(comparison.favorite_win_accuracy)],
    ['ATS accuracy', percent(mov.ats.accuracy), percent(winLoss.ats.accuracy), percent(marketAts.accuracy)],
    ['ATS Brier score', fixed(mov.ats.brier, 3), fixed(winLoss.ats.brier, 3), fixed(marketAts.brier, 3)],
  ]
  return <section className="state-panel" aria-labelledby="elo-report-title">
    <h2 id="elo-report-title">v{version.version_number} model report</h2>
    <p>Data cutoff <time dateTime={cutoff}>{cutoffLabel(cutoff)}</time> · {
      version.stale === true ? 'Stale. Eligible results have changed since training.' :
        version.stale === false ? 'Up to date' : 'Staleness unavailable'
    }</p>
    <p>Margin of victory · Start season {start_season} · K-factor {parameters.k} · Home advantage {parameters.home_advantage} Elo points · Carryover {percent(parameters.carry)}</p>
    <dl className="quality-cards">
      <div><dt>Teams</dt><dd>{count(coverage.teams)}</dd></div>
      <div><dt>Eligible finals</dt><dd>{count(coverage.games)} / {count(coverage.candidates)}</dd></div>
      <div><dt>Test ATS accuracy</dt><dd>{percent(mov.ats.accuracy)}</dd></div>
      <div><dt>Test ATS Brier score</dt><dd>{fixed(mov.ats.brier, 3)}</dd></div>
    </dl>
    <h3>Data coverage</h3>
    <p>{count(coverage.line_games)} games with spreads · {count(coverage.pregame_line_games)} timed before tip · {count(coverage.priced_pregame_games)} with pregame prices</p>
    <ul>
      <li>Training: {period(splits.training)} · {count(splits.training.games)} games</li>
      <li>Calibration: {period(splits.calibration)} · {count(splits.calibration.games)} games</li>
      <li>Test: {period(splits.test)} · {count(splits.test.games)} games</li>
    </ul>
    <details>
      <summary>Holdout test metrics</summary>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Elo holdout test metrics">
        <table className="elo-table">
          <caption>{count(mov.win.games)} test games scored for wins</caption>
          <thead><tr><th scope="col">Metric</th><th scope="col">Score-aware Elo</th><th scope="col">Win/loss Elo</th></tr></thead>
          <tbody>{modelMetrics.map(([label, ...values]) => <tr key={label}><th scope="row">{label}</th>
            {values.map((value, index) => <td key={index}>{value}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Elo market comparison">
        <table className="elo-table">
          <caption>Market comparison on {count(comparison.games)} test games with spreads, including {count(marketAts.games)} decisive ATS results</caption>
          <thead><tr><th scope="col">Metric</th><th scope="col">Score-aware Elo</th><th scope="col">Win/loss Elo</th><th scope="col">Market baseline</th></tr></thead>
          <tbody>{marketMetrics.map(([label, ...values]) => <tr key={label}><th scope="row">{label}</th>
            {values.map((value, index) => <td key={index}>{value}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
      <p>Market baseline uses the spread-implied margin, the favorite to win and 50% cover probability. Historical spreads may lack pregame timestamps.</p>
      <p>Score-aware Elo test ROI on {count(mov.roi.bets)} games with paired pregame prices. Realized {percent(mov.roi.realized_roi)} · Expected {percent(mov.roi.expected_roi)}.</p>
      <h3>Score-aware Elo probability calibration</h3>
      {([['Wins', mov.win], ['Against the spread', mov.ats]] as const).map(([label, scores]) => <div key={label}>
        <h4>{label}</h4>
        {scores.games === 0 ? <p>No qualifying results.</p> : <ul>{scores.calibration.filter(bin => bin.games > 0).map(bin =>
          <li key={bin.lower}>{percent(bin.lower)}–{percent(bin.upper)} bracket · {count(bin.games)} games · Predicted {percent(bin.mean_probability)} · Observed {percent(bin.observed_rate)}</li>
        )}</ul>}
      </div>)}
    </details>
  </section>
}

export default function EloManager({ strategy, league, showHistory }: {
  strategy: Strategy; league: League; showHistory: boolean
}) {
  const [versions, setVersions] = useState<EloVersion[] | null>(null)
  const [versionError, setVersionError] = useState(false)
  const [versionAttempt, reloadVersions] = useState(0)
  const [selectedId, setSelectedId] = useState<string>()
  const [job, setJob] = useState<EloTrainingJob | null>(null)
  const [trainingState, setTrainingState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [trainingAttempt, reloadTraining] = useState(0)
  const [pollError, setPollError] = useState(false)
  const [startError, setStartError] = useState('')
  const [starting, setStarting] = useState(false)
  const startRequest = useRef<AbortController | null>(null)
  const lastIntent = useRef<{ settings: string; requestId: string; previousJobId: string | undefined }>(null)
  const id = strategy.id
  const activeJobId = job?.status === 'queued' || job?.status === 'running' ? job.job_id : undefined
  const trainingKnown = trainingState !== 'loading'
  const awaitingVersion = job?.status === 'completed' && !versions?.some(version => version.id === job.version_id)
  const canTrain = league === 'ncaab' && strategy.is_active && trainingState === 'ready' && !activeJobId && !awaitingVersion

  useEffect(() => () => startRequest.current?.abort(), [])

  useEffect(() => {
    const controller = new AbortController()
    const signal = controller.signal
    async function restoreJob() {
      try {
        const detail = await getTrainingDetail(id, signal)
        const restored = detail.latest_training_job_id
          ? await getEloTraining(id, detail.latest_training_job_id, signal)
          : null
        if (signal.aborted) return
        if (restored && restored.job_id !== lastIntent.current?.previousJobId) lastIntent.current = null
        setJob(restored)
        setTrainingState('ready')
      } catch {
        if (!signal.aborted) setTrainingState('error')
      }
    }
    void restoreJob()
    return () => controller.abort()
  }, [id, trainingAttempt])

  useEffect(() => {
    if (!trainingKnown) return
    const controller = new AbortController()
    getEloVersions(id, controller.signal).then(rows => {
      if (!controller.signal.aborted) {
        setVersions(rows)
        setVersionError(false)
      }
    }).catch(() => {
      if (!controller.signal.aborted) setVersionError(true)
    })
    return () => controller.abort()
  }, [id, trainingKnown, versionAttempt])

  useEffect(() => {
    if (!activeJobId) return
    const jobId = activeJobId
    const controller = new AbortController()
    let timer: number
    async function poll() {
      try {
        const next = await getEloTraining(id, jobId, controller.signal)
        if (controller.signal.aborted) return
        setPollError(false)
        setJob(next)
        if (next.status === 'completed') reloadVersions(n => n + 1)
        if (next.status === 'completed' || next.status === 'failed') return
      } catch {
        if (controller.signal.aborted) return
        setPollError(true)
      }
      timer = window.setTimeout(poll, 1500)
    }
    timer = window.setTimeout(poll, 1500)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [id, activeJobId])

  async function train(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (startRequest.current || !canTrain) return
    const fields = new FormData(event.currentTarget)
    const settings = {
      start_season: Number(fields.get('start_season')), k: Number(fields.get('k')),
      home_advantage: Number(fields.get('home_advantage')), carry: Number(fields.get('carry')),
    }
    if (settings.k <= 0) {
      setStartError('K-factor must be greater than zero.')
      return
    }
    const settingsKey = JSON.stringify(settings)
    if (lastIntent.current?.settings !== settingsKey) {
      lastIntent.current = { settings: settingsKey, requestId: crypto.randomUUID(), previousJobId: job?.job_id }
    }
    const controller = new AbortController()
    startRequest.current = controller
    setStarting(true)
    setStartError('')
    try {
      const started = await startEloTraining(id, settings, lastIntent.current.requestId, controller.signal)
      if (controller.signal.aborted) return
      lastIntent.current = null
      setJob(started)
      if (started.status === 'completed') reloadVersions(n => n + 1)
    } catch (error) {
      if (!controller.signal.aborted) setStartError(error instanceof Error ? error.message : 'Training could not start.')
    } finally {
      startRequest.current = null
      if (!controller.signal.aborted) setStarting(false)
    }
  }

  const latest = versions?.[0]
  const selected = versions?.find(version => version.id === selectedId) ?? latest
  const settings: EloTrainingSettings = job?.settings ?? (latest ? {
    ...latest.config.parameters, start_season: latest.config.start_season,
  } : defaultSettings)
  const state = job?.status === 'queued' ? 'Training queued.' :
    job?.status === 'running' ? 'Training in progress.' :
      job?.status === 'completed' ? 'Training completed. Model published.' : ''
  function refreshTraining() {
    setStartError('')
    setTrainingState('loading')
    reloadTraining(n => n + 1)
  }

  return <>
    <header className="version-heading"><div><small>Score-aware · local · versioned</small><h2>{strategy.name}</h2></div>
      {latest && <p>Latest model · v{latest.version_number}</p>}
    </header>
    {league !== 'ncaab' && <p>Only NCAA Basketball supports Elo Rating. Switch the league to NCAA Basketball to train a model.</p>}
    {!strategy.is_active && <p>This strategy is inactive. Training is unavailable.</p>}
    {trainingState === 'loading' && <p role="status">Loading training status…</p>}
    {trainingState === 'error' && <p role="alert">Training status could not be loaded. <button onClick={refreshTraining}>Retry training status</button></p>}
    {state && <p role="status">{state}</p>}
    {pollError && activeJobId && <p role="alert">Training status is temporarily unavailable. Checking again…</p>}
    {job?.status === 'failed' && <p role="alert">Training failed. {job.message ?? 'Check worker diagnostics and retry.'}
      {job.error === 'insufficient_data' && <> <a href="#/data-management">Open Data Management</a> to sync history, or choose an earlier start season if those results are already stored.</>}
      {latest && <> v{latest.version_number} remains the latest model.</>}
    </p>}
    {versionError ? <p role="alert">Elo version history could not be loaded. <button onClick={() => reloadVersions(n => n + 1)}>Retry version history</button></p>
      : !versions && <p role="status">Loading Elo versions…</p>}
    {versions?.length === 0 && !awaitingVersion && <section className="state-panel">
      <h2>Not trained</h2><p>Train a model using stored NCAA Division I final scores.</p>
    </section>}
    {!showHistory && league === 'ncaab' && strategy.is_active && versions && <section className="state-panel">
      <h2>Training settings</h2><p>Use the season’s ending year. Training runs locally on stored results.</p>
      {startError && <p role="alert">{startError} <button onClick={refreshTraining}>Refresh training status</button></p>}
      <form key={job?.job_id ?? latest?.id ?? 'untrained'} onSubmit={train}>
        <fieldset disabled={starting || !canTrain}>
          <div className="form-grid">{inputs.map(input => <label key={input.key}>{input.label}
            <input name={input.key} type="number" required min={input.min} max={'max' in input ? input.max : undefined}
              step={input.step} defaultValue={settings[input.key]} />
          </label>)}</div>
          <button className="elo-train" type="submit">{starting ? 'Starting…' : activeJobId ? 'Training…' :
            awaitingVersion ? 'Loading published version…' : latest ? 'Retrain Model' : 'Train Model'}</button>
        </fieldset>
      </form>
    </section>}
    {showHistory && latest && <section className="state-panel">
      <h2>Version history</h2>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Elo version history">
        <table className="elo-table">
          <thead><tr><th scope="col">Version</th><th scope="col">Data cutoff</th><th scope="col">Test period</th><th scope="col">Status</th></tr></thead>
          <tbody>{versions?.map(version => <tr key={version.id}>
            <th scope="row"><button type="button" aria-pressed={selected?.id === version.id}
              onClick={() => setSelectedId(version.id === latest.id ? undefined : version.id)}>View v{version.version_number}</button></th>
            <td><time dateTime={version.config.cutoff}>{cutoffLabel(version.config.cutoff)}</time></td>
            <td>{period(version.config.splits.test)}</td>
            <td>{version.id === latest.id ? 'Latest' : 'Available'}{version.stale && ' · Stale'}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </section>}
    {selected && <EloReport key={selected.id} version={selected} />}
  </>
}
