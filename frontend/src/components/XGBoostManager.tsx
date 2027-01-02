import { useEffect, useRef, useState } from 'react'
import type { League } from '../api/league'
import {
  cancelXGBoostTraining, getTrainingDetail, getXGBoostTraining, getXGBoostVersions, startXGBoostTraining,
  type Strategy, type XGBoostTrainingJob, type XGBoostVersion,
} from '../api/strategies'

const cutoffFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' })
const mae = (value: number) => `${value.toFixed(2)} pts`
const jobStatus = {
  queued: 'Training queued.',
  running: 'Training in progress.',
  completed: 'Training completed. Model published.',
  cancelled: 'Training cancelled.',
}

function Cutoff({ version }: { version: XGBoostVersion }) {
  const cutoff = version.config.cutoff
  return <time dateTime={cutoff}>{cutoffFormat.format(new Date(cutoff))} UTC</time>
}

export default function XGBoostManager({ strategy, league, showHistory }: {
  strategy: Strategy; league: League; showHistory: boolean
}) {
  const { id } = strategy
  const [versions, setVersions] = useState<XGBoostVersion[] | null>(null)
  const [versionError, setVersionError] = useState(false)
  const [versionAttempt, retryVersions] = useState(0)
  const [selectedId, setSelectedId] = useState<string>()
  const [job, setJob] = useState<XGBoostTrainingJob | null>(null)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const [statusAttempt, retryStatus] = useState(0)
  const [pollError, setPollError] = useState(false)
  const [action, setAction] = useState<'start' | 'cancel' | null>(null)
  const [actionError, setActionError] = useState('')
  const actionRequest = useRef<AbortController | null>(null)
  const requestId = useRef<string | null>(null)
  const activeJobId = job?.status === 'queued' || job?.status === 'running' ? job.job_id : undefined
  const publishedId = job?.status === 'completed' ? job.version_id : null
  const awaitingVersion = !!publishedId && !versions?.some(version => version.id === publishedId)
  const canTrain = league === 'ncaab' && strategy.is_active && status === 'ready' && !!versions &&
    !activeJobId && !awaitingVersion && !action

  useEffect(() => () => actionRequest.current?.abort(), [])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    async function restore() {
      try {
        const detail = await getTrainingDetail(id, signal)
        const restored = detail.latest_training_job_id
          ? await getXGBoostTraining(id, detail.latest_training_job_id, signal)
          : null
        if (signal.aborted) return
        setJob(restored)
        setStatus('ready')
      } catch {
        if (!signal.aborted) setStatus('error')
      }
    }
    void restore()
    return () => controller.abort()
  }, [id, statusAttempt])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    getXGBoostVersions(id, signal).then(rows => {
      if (signal.aborted) return
      if (publishedId && !rows.some(version => version.id === publishedId)) {
        setVersionError(true)
        return
      }
      setVersions(rows)
      setVersionError(false)
    }).catch(() => {
      if (!signal.aborted) setVersionError(true)
    })
    return () => controller.abort()
  }, [id, publishedId, versionAttempt])

  useEffect(() => {
    if (!activeJobId || action === 'cancel') return
    const jobId = activeJobId
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function poll() {
      try {
        const next = await getXGBoostTraining(id, jobId, signal)
        if (signal.aborted || actionRequest.current) return
        setPollError(false)
        setJob(next)
        if (next.status !== 'queued' && next.status !== 'running') return
      } catch {
        if (signal.aborted) return
        setPollError(true)
      }
      timer = window.setTimeout(poll, 1500)
    }
    timer = window.setTimeout(poll, 1500)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [id, activeJobId, action])

  async function updateTraining(kind: 'start' | 'cancel') {
    if (actionRequest.current || (kind === 'start' ? !canTrain : !activeJobId)) return
    const controller = new AbortController()
    const { signal } = controller
    actionRequest.current = controller
    setAction(kind)
    setActionError('')
    try {
      const next = kind === 'start'
        ? await startXGBoostTraining(id, requestId.current ??= crypto.randomUUID(), signal)
        : await cancelXGBoostTraining(id, activeJobId!, signal)
      if (signal.aborted) return
      requestId.current = null
      setPollError(false)
      setJob(next)
      if (kind === 'start') setSelectedId(undefined)
    } catch {
      if (!signal.aborted) setActionError(kind === 'start'
        ? 'Training start could not be confirmed. Retry to check the same training request.'
        : 'Cancellation could not be confirmed. The job status will update automatically.')
    } finally {
      actionRequest.current = null
      if (!signal.aborted) setAction(null)
    }
  }

  const latest = versions?.[0]
  const selected = (showHistory && versions?.find(version => version.id === selectedId)) || latest
  return <>
    <header className="version-heading">
      <div><small>Statistical · local · versioned</small><h2>{strategy.name}</h2></div>
      {latest && <p>Latest model · v{latest.version_number}</p>}
    </header>
    {league !== 'ncaab' && <p>Switch the league to NCAA Basketball to train XGBoost.</p>}
    {!strategy.is_active && <p>This strategy is inactive. Training is unavailable.</p>}
    {status === 'loading' && <p role="status">Loading training status…</p>}
    {status === 'error' && <p role="alert">Training status could not be loaded. <button onClick={() => {
      setStatus('loading')
      retryStatus(n => n + 1)
    }}>Retry training status</button></p>}
    {job && job.status !== 'failed' && <p role="status">{jobStatus[job.status]}</p>}
    {pollError && activeJobId && <p role="alert">Training status is temporarily unavailable. Checking again…</p>}
    {job?.status === 'failed' && <p role="alert">
      Training failed. {job.message ?? 'Check worker diagnostics and retry.'}
      {job.error === 'insufficient_data' && <> <a href="#/data-management">Open Data Management</a> to sync historical results.</>}
      {latest && <> v{latest.version_number} remains the latest model.</>}
    </p>}
    {actionError && <p role="alert">{actionError}</p>}
    {versionError ? <p role="alert">XGBoost version history could not be loaded. <button onClick={() => retryVersions(n => n + 1)}>Retry version history</button></p>
      : (!versions || awaitingVersion) && <p role="status">{awaitingVersion ? 'Loading published version…' : 'Loading XGBoost versions…'}</p>}
    {versions?.length === 0 && !awaitingVersion && <section className="state-panel">
      <h2>Not trained</h2>
      <p>Train a model using stored NCAA Division I results. <a href="#/data-management">Sync historical results in Data Management</a> if more games are needed.</p>
    </section>}
    {(!showHistory || activeJobId) && <section className="state-panel">
      <h2>Model training</h2>
      <p>XGBoost trains locally to predict the final point differential.</p>
      {league === 'ncaab' && strategy.is_active && !showHistory && <button disabled={!canTrain} onClick={() => void updateTraining('start')}>
        {action === 'start' ? 'Starting…' : activeJobId ? 'Training…' : latest ? 'Retrain Model' : 'Train Model'}
      </button>}
      {activeJobId && <button className="secondary" disabled={action !== null} onClick={() => void updateTraining('cancel')}>
        {action === 'cancel' ? 'Cancelling…' : 'Cancel training'}
      </button>}
    </section>}
    {showHistory && latest && <section className="state-panel">
      <h2>Version history</h2>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="XGBoost version history">
        <table>
          <thead><tr><th scope="col">Version</th><th scope="col">Data cutoff</th><th scope="col">Test MAE</th><th scope="col">Status</th></tr></thead>
          <tbody>{versions?.map(version => <tr key={version.id}>
            <th scope="row"><button aria-pressed={selected?.id === version.id}
              onClick={() => setSelectedId(version.id === latest.id ? undefined : version.id)}>View v{version.version_number}</button></th>
            <td><Cutoff version={version} /></td>
            <td>{mae(version.config.metrics.test_mae)}</td>
            <td>{version.id === latest.id ? 'Latest' : 'Available'}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </section>}
    {selected && <section className="state-panel" aria-labelledby="xgboost-report-title">
      <h2 id="xgboost-report-title">v{selected.version_number} model report</h2>
      <p>Data cutoff <Cutoff version={selected} /></p>
      <dl className="quality-cards">
        <div><dt>Validation MAE</dt><dd>{mae(selected.config.metrics.validation_mae)}</dd></div>
        <div><dt>Test MAE</dt><dd>{mae(selected.config.metrics.test_mae)}</dd></div>
        <div><dt>Training games</dt><dd>{selected.config.splits.training.games.toLocaleString()}</dd></div>
        <div><dt>Validation games</dt><dd>{selected.config.splits.validation.games.toLocaleString()}</dd></div>
        <div><dt>Test games</dt><dd>{selected.config.splits.test.games.toLocaleString()}</dd></div>
      </dl>
    </section>}
  </>
}
