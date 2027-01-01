import { useEffect, useRef, useState } from 'react'
import type { League } from '../api/league'
import {
  cancelHistoricalSync, getHistoricalCoverage, getHistoricalErrors, getHistoricalJob,
  historicalErrorPageSize, startHistoricalSync, getSeasonEloCoverage,
  type HistoricalCoverage, type HistoricalJob, type HistoricalJobRef, type HistoricalProblem,
  type HistoricalStatus, type SeasonCoverage,
} from '../api/historical'

const statusLabels: Record<HistoricalStatus, string> = {
  queued: 'Queued', running: 'Running', complete: 'Complete', partial: 'Partial',
  quota_paused: 'Quota paused', failed: 'Failed', canceled: 'Canceled',
}
const isActive = (status: HistoricalStatus | null | undefined) => status === 'queued' || status === 'running'
const count = (value: number) => value.toLocaleString('en-US')
const label = (value: string) => value.replaceAll('_', ' ')
const sourceName = (source: string) => ({ cbbd: 'CollegeBasketballData (CBBD)', hoopr: 'SportsDataverse hoopR', worker: 'Sync worker' }[source] ?? source)
const dateFormat = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/Los_Angeles', year: 'numeric', month: 'short', day: 'numeric',
  hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
})
const percentFormat = new Intl.NumberFormat('en-US', { style: 'percent', maximumFractionDigits: 1 })
const coverageRatio = (lines: number, games: number) => games > 0 ? percentFormat.format(lines / games) : 'Unavailable'
const formatCounts = (values: Record<string, number>) =>
  Object.entries(values).map(([name, value]) => `${count(value)} ${label(name)}`).join(' · ')

function Timestamp({ value }: { value: string }) {
  return <time dateTime={value}>{dateFormat.format(new Date(value))}</time>
}

function Problem({ problem }: { problem: HistoricalProblem }) {
  return <div className="historical-problem">
    <p>{problem.provider && <strong>{sourceName(problem.provider)} · </strong>}
      {problem.message ?? label(problem.reason)}</p>
    {problem.required_env && !problem.message?.includes(problem.required_env) &&
      <p>Check <code>{problem.required_env}</code> in your private runtime.env and recreate backend and worker.</p>}
    {problem.retry_at && <p>Retry after <Timestamp value={problem.retry_at} />.</p>}
  </div>
}

function JobErrors({ jobId, errorCount, open }: { jobId: string; errorCount: number; open: boolean }) {
  const [offset, setOffset] = useState(0)
  const [retry, setRetry] = useState(0)
  const [page, setPage] = useState<Awaited<ReturnType<typeof getHistoricalErrors>> | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    if (!open || !errorCount) return
    const controller = new AbortController()
    setFailed(false)
    getHistoricalErrors(jobId, offset, controller.signal).then(result => {
      if (!controller.signal.aborted) setPage(result)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [jobId, offset, errorCount, open, retry])

  if (!open) return null
  const current = page?.offset === offset ? page : null
  return <section aria-labelledby="historical-errors">
    <h3 id="historical-errors">Errors and conflicts</h3>
    {errorCount === 0 ? <p>No errors or conflicts recorded for this job.</p> : <>
      {failed ? <p role="alert">Couldn’t load sync errors. <button type="button" className="secondary" onClick={() => setRetry(value => value + 1)}>Retry errors</button></p>
        : !current && <p role="status">Loading sync errors…</p>}
      {current && <>
        <p role="status">{count(current.offset + 1)}
          {current.items.length > 1 && `–${count(current.offset + current.items.length)}`} of {count(current.total)}</p>
        <ul className="historical-errors">
          {current.items.map((item, index) => <li key={item.conflict_id ?? current.offset + index}>
            {item.dataset && <p>{label(item.dataset)}{item.season !== null && item.season !== undefined && ` · Season ${item.season}`}{item.slice_key && ` · ${item.slice_key}`}</p>}
            <Problem problem={{ ...item, provider: item.provider ?? item.source }} />
            {item.conflict_id && <p>{item.resolved_at ? <>Resolved <Timestamp value={item.resolved_at} /></> : 'Unresolved conflict'}</p>}
          </li>)}
        </ul>
      </>}
      <div className="page-actions">
        <button type="button" className="secondary" disabled={offset === 0}
          onClick={() => setOffset(Math.max(0, offset - historicalErrorPageSize))}>Previous errors</button>
        <button type="button" className="secondary" disabled={current?.next_offset == null}
          onClick={() => { if (current?.next_offset != null) setOffset(current.next_offset) }}>Next errors</button>
      </div>
    </>}
  </section>
}

function SourceGaps({ seasons }: { seasons: SeasonCoverage[] }) {
  const affected = seasons.filter(season => season.pending_partitions || Object.keys(season.gaps).length > 0)
  return <section aria-labelledby="historical-gaps">
    <h3 id="historical-gaps">Coverage gaps and pending work</h3>
    {affected.length === 0 ? <p>No gaps or pending slices reported.</p> :
      <details className="historical-gaps">
        <summary>{count(affected.length)} {affected.length === 1 ? 'season' : 'seasons'} with gaps or pending slices</summary>
        <ul>
          {affected.map(season => <li key={season.season}><strong>Season {season.season}</strong>
            <ul>{Object.entries(season.sources).filter(([, source]) => source.pending_partitions || Object.keys(source.gaps).length > 0)
              .map(([name, source]) => <li key={name}>{sourceName(name)}
                {source.pending_partitions > 0 && ` · ${count(source.pending_partitions)} pending`}
                {Object.keys(source.gaps).length > 0 && ` · ${formatCounts(source.gaps)}`}
              </li>)}</ul>
          </li>)}
        </ul>
      </details>}
  </section>
}

function EloCoverage({ season }: { season: number }) {
  const [result, setResult] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  async function check() {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setResult('Loading…')
    try {
      const data = await getSeasonEloCoverage(season, controller.signal)
      if (!controller.signal.aborted) setResult([`${count(data.eligible)} eligible`,
        ...Object.entries(data.excluded).map(([reason, n]) => `${count(n)} ${label(reason)}`)].join(' · '))
    } catch {
      if (!controller.signal.aborted) setResult('Couldn’t load eligibility.')
    }
  }
  return <><button type="button" onClick={() => void check()}>Check Elo eligibility</button> <span role="status">{result}</span></>
}

function CoverageTable({ seasons }: { seasons: SeasonCoverage[] }) {
  return <section className="state-panel historical-coverage" aria-labelledby="historical-seasons">
    <h2 id="historical-seasons">Coverage by season</h2>
    <p>Seasons use the ending year. Line coverage is the share of stored games with a historical spread line.</p>
    {seasons.length > 0 && <div className="table-scroll" role="region" aria-label="Scrollable season coverage table" tabIndex={0}>
      <table aria-labelledby="historical-seasons">
        <thead><tr>{['Season', 'Games', 'Expected games', 'Final scores', 'Linked teams', 'Games with both teams linked',
          'Team box scores', 'Player box scores', 'Games with lines', 'Partition status', 'Elo training'].map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
        <tbody>{seasons.map(season => <tr key={season.season}>
          <th scope="row">{season.season}</th>
          <td>{count(season.games)}</td>
          <td>{season.expected_games === null ? 'Unknown' : count(season.expected_games)}</td>
          <td>{count(season.final_scores)}</td>
          <td>{count(season.linked_teams)}</td>
          <td>{count(season.games_with_linked_teams)}</td>
          <td>{count(season.team_box_scores)}</td>
          <td>{count(season.player_box_scores)}</td>
          <td>{count(season.lines)}{season.games > 0 && ` (${coverageRatio(season.lines, season.games)})`}</td>
          <td>{[formatCounts(season.partition_counts), season.pending_partitions > 0 && `${count(season.pending_partitions)} pending`,
            Object.keys(season.gaps).length > 0 && 'Gaps or issues reported'].filter(Boolean).join(' · ') || 'No sync records'}</td>
          <td>{season.final_scores > 0 ? <EloCoverage season={season.season} /> : 'No finals'}</td>
        </tr>)}</tbody>
      </table>
    </div>}
  </section>
}

export default function DataManagementPage({ league }: { league: League }) {
  return <main className="data-management">
    <h1>Data Management</h1>
    <p className="intro">Historical coverage and synchronization</p>
    {league === 'ncaab' ? <BasketballHistory /> : <section className="state-panel">
      <h2>Historical sync is unavailable for NCAA Football</h2>
      <p>Select NCAA Basketball in the league menu to view coverage and sync historical data.</p>
    </section>}
  </main>
}

function BasketballHistory() {
  const [coverage, setCoverage] = useState<HistoricalCoverage | null>(null)
  const [coverageError, setCoverageError] = useState(false)
  const [coverageRevision, refreshCoverage] = useState(0)
  const [selected, setSelected] = useState<HistoricalJobRef | null>(null)
  const [loaded, setLoaded] = useState<HistoricalJob | null>(null)
  const [jobError, setJobError] = useState(false)
  const [statusRetry, setStatusRetry] = useState(0)
  const [action, setAction] = useState<'start' | 'cancel' | null>(null)
  const [actionError, setActionError] = useState('')
  const [detailsOpen, setDetailsOpen] = useState(false)
  const mutation = useRef<AbortController | null>(null)
  const requestId = useRef<string | null>(null)
  const drawer = useRef<HTMLDialogElement>(null)
  const detailsButton = useRef<HTMLButtonElement>(null)

  const jobId = selected?.job_id ?? coverage?.active_job_id ?? coverage?.latest_job_id
  const job = loaded?.job_id === jobId ? loaded : null
  const status = job?.status ?? selected?.status ?? (coverage?.active_job_id ? 'running' : coverage?.latest_status)
  const active = isActive(status)
  const readJob = !!jobId && (!job || active) && action !== 'cancel'

  useEffect(() => () => mutation.current?.abort(), [])
  useEffect(() => {
    const controller = new AbortController()
    getHistoricalCoverage(controller.signal).then(result => {
      if (controller.signal.aborted) return
      setCoverage(result)
      setCoverageError(false)
      // Keep following the recovered job even if a later coverage read has no active job.
      const id = result.active_job_id ?? result.latest_job_id
      const status = result.active_job_id ? (result.latest_job_id === id && isActive(result.latest_status) ? result.latest_status : 'running') : result.latest_status
      if (id && status) setSelected(previous => previous ?? { job_id: id, status })
    }).catch(() => {
      if (!controller.signal.aborted) setCoverageError(true)
    })
    return () => controller.abort()
  }, [coverageRevision])

  useEffect(() => {
    if (!jobId || !readJob) return
    const id = jobId
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    let lastCoverageCheck = Date.now()

    async function poll() {
      try {
        const result = await getHistoricalJob(id, controller.signal)
        if (controller.signal.aborted) return
        setLoaded(result)
        setJobError(false)
        if (!isActive(result.status) || Date.now() - lastCoverageCheck >= 10_000) {
          refreshCoverage(value => value + 1)
          lastCoverageCheck = Date.now()
        }
        if (!isActive(result.status)) return
      } catch {
        if (controller.signal.aborted) return
        setJobError(true)
        if (!active) return
      }
      timer = setTimeout(poll, 1000)
    }

    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [jobId, readJob, active, statusRetry])

  async function sync() {
    if (!coverage || active || mutation.current) return
    const controller = new AbortController()
    mutation.current = controller
    setAction('start')
    setActionError('')
    try {
      requestId.current ??= crypto.randomUUID()
      const next = await startHistoricalSync(requestId.current, controller.signal)
      if (controller.signal.aborted) return
      requestId.current = null
      setLoaded(null)
      setJobError(false)
      setSelected(next)
    } catch {
      if (!controller.signal.aborted) setActionError('Couldn’t confirm the sync start. Try Sync Historical Data again to reconnect the same request.')
    } finally {
      mutation.current = null
      if (!controller.signal.aborted) setAction(null)
    }
  }

  async function cancel() {
    if (!jobId || !active || mutation.current) return
    const controller = new AbortController()
    mutation.current = controller
    setAction('cancel')
    setActionError('')
    try {
      const result = await cancelHistoricalSync(jobId, controller.signal)
      if (controller.signal.aborted) return
      setLoaded(result)
      setJobError(false)
      refreshCoverage(value => value + 1)
    } catch {
      if (!controller.signal.aborted) setActionError('Couldn’t confirm cancellation. Check the job status before trying again.')
    } finally {
      mutation.current = null
      if (!controller.signal.aborted) setAction(null)
    }
  }

  function closeDetails() {
    drawer.current?.close()
    setDetailsOpen(false)
    detailsButton.current?.focus()
  }

  const quota = coverage?.source_quota
  const totals = coverage?.totals
  const partition = job?.current_partition
  const checkpoint = partition?.checkpoint
  const busy = active || action === 'start'
  const bulkOnly = job?.error?.required_env === 'CBBD_API_KEY'
  const shownError = actionError || (jobError ? 'Couldn’t load sync progress.' : '')

  return <>
    {coverageError && <p className="request-error" role="alert">Couldn’t load historical coverage. <button type="button" className="secondary"
      onClick={() => refreshCoverage(value => value + 1)}>Retry coverage</button></p>}
    {!coverage && !coverageError && <p className="state-panel" role="status">Loading historical coverage…</p>}
    {totals && quota && <dl className="metrics historical-metrics" aria-label="Historical coverage summary">
      <div><dt>Stored games</dt><dd>{count(totals.games)}</dd></div>
      <div><dt>Seasons with games</dt><dd>{count(totals.seasons)}</dd></div>
      <div><dt>Stored games with lines</dt><dd>{coverageRatio(totals.lines, totals.games)}</dd></div>
      <div><dt>Shared CBBD / CFBD calls</dt><dd>{count(quota.used)} / {count(quota.local_limit)}</dd></div>
    </dl>}
    <section className="state-panel historical-sync" aria-labelledby="historical-sync">
      <div className="historical-toolbar">
        <h2 id="historical-sync">Historical sync</h2>
        <button type="button" disabled={!coverage || busy || action !== null} onClick={() => void sync()}>
          {busy ? 'Syncing…' : 'Sync Historical Data'}
        </button>
      </div>
      <div role="status">
        {status && <p><strong className={`status-pill${status === 'complete' ? '' : ' warn'}`}>{statusLabels[status]}</strong>
          {partition && active && ` · ${label(partition.dataset)}${partition.season === null ? '' : ` · Season ${partition.season}`}`}</p>}
        {totals?.games === 0 && <p>No historical games stored yet.</p>}
        {active && !job?.planned_partitions && <p>{status === 'queued' ? 'Waiting for the worker.' : 'Discovering and planning slices…'}</p>}
        {job && <>
          {job.planned_partitions > 0 && <>
            <progress aria-label="Historical sync partitions" max={job.planned_partitions} value={job.finished_partitions} />
            <p>{count(job.finished_partitions)} / {count(job.planned_partitions)} planned partitions processed</p>
          </>}
          <p>{count(job.counts.rows)} rows read · {count(job.counts.applied)} applied · {count(job.counts.unchanged)} unchanged · {count(job.error_count)} errors and conflicts</p>
        </>}
      </div>
      {bulkOnly && <p><strong>Bulk-only access.</strong> Public imports remain available while CollegeBasketballData access is blocked.</p>}
      {job?.error && <Problem problem={job.error} />}
      {status === 'canceled' && <p>Saved progress is kept. Start another sync to resume remaining work.</p>}
      {coverage && <p>Last successful sync · {coverage.last_success_at ? <Timestamp value={coverage.last_success_at} /> : 'None yet'}</p>}
      {shownError && !detailsOpen && <p className="request-error" role="alert">{shownError}
        {jobError && !active && <button type="button" className="secondary" onClick={() => setStatusRetry(value => value + 1)}>Retry status</button>}</p>}
      {jobId && <button ref={detailsButton} type="button" className="secondary" aria-haspopup="dialog"
        aria-controls="historical-details" aria-expanded={detailsOpen}
        onClick={() => { drawer.current?.showModal(); setDetailsOpen(true) }}>View sync details</button>}
    </section>
    {coverage && <CoverageTable seasons={coverage.seasons} />}
    <dialog ref={drawer} className="historical-drawer" id="historical-details" aria-labelledby="historical-details-title"
      onCancel={event => { event.preventDefault(); closeDetails() }}>
      <div className="historical-toolbar">
        <h2 id="historical-details-title">Sync details</h2>
        <button type="button" className="secondary" onClick={closeDetails}>Close</button>
      </div>
      {detailsOpen && <>
        {shownError && <p className="request-error" role="alert">{shownError}
          {jobError && !active && <button type="button" className="secondary" onClick={() => setStatusRetry(value => value + 1)}>Retry status</button>}</p>}
        {active && <button type="button" className="secondary" disabled={action !== null} onClick={() => void cancel()}>
          {action === 'cancel' ? 'Canceling…' : 'Cancel sync'}
        </button>}
        {status && <p role="status">{statusLabels[status]}</p>}
        <section aria-labelledby="historical-checkpoint">
          <h3 id="historical-checkpoint">Latest partition and checkpoint</h3>
          {partition ? <dl className="historical-fields">
            <dt>Source</dt><dd>{sourceName(partition.source)}</dd>
            <dt>Dataset</dt><dd>{label(partition.dataset)}</dd>
            {partition.season !== null && <><dt>Season</dt><dd>{partition.season}</dd></>}
            <dt>Slice</dt><dd>{partition.slice_key} · {label(partition.status)}</dd>
            <dt>Checkpoint</dt><dd>{[
              checkpoint?.row != null && `Row ${count(checkpoint.row)}`,
              checkpoint?.through && `Through ${checkpoint.through}`,
              checkpoint?.offset != null && `Offset ${count(checkpoint.offset)}`,
              checkpoint?.finished && 'Finished',
            ].filter(Boolean).join(' · ') || 'None recorded'}</dd>
          </dl> : <p>{job ? 'No partition recorded yet.' : 'Waiting for sync status…'}</p>}
          {job && <p>{formatCounts(job.partition_counts)}</p>}
        </section>
        {quota && <section aria-labelledby="historical-quota">
          <h3 id="historical-quota">Shared CBBD / CFBD quota</h3>
          <dl className="historical-fields">
            <dt>Calls used / local limit</dt><dd>{count(quota.used)} / {count(quota.local_limit)}</dd>
            <dt>Calls reserved</dt><dd>{count(quota.reserved)}</dd>
            <dt>Protected for weekly refresh</dt><dd>{count(quota.protected_for_refresh)}</dd>
            <dt>Available for backfill</dt><dd>{count(quota.backfill_remaining)}</dd>
            <dt>Quota resets</dt><dd>{quota.resets_at ? <Timestamp value={quota.resets_at} /> : 'Unknown'}</dd>
            {quota.retry_at && <><dt>Retry after</dt><dd><Timestamp value={quota.retry_at} /></dd></>}
          </dl>
        </section>}
        {coverage && <SourceGaps seasons={coverage.seasons} />}
      </>}
      {job && <JobErrors key={job.job_id} jobId={job.job_id} errorCount={job.error_count} open={detailsOpen} />}
    </dialog>
  </>
}
