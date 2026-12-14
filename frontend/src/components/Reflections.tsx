import { useEffect, useRef, useState } from 'react'
import { getRuns, getRunEvaluation } from '../api/runs'
import type { Run, RunEvaluation } from '../api/runs'
import { getConfigurations } from '../api/strategies'
import type { AgentConfig, Strategy, StrategyVersion } from '../api/strategies'
import { reflectionDetail, reflectionHistory, startReflection } from '../api/reflections'
import type { ReflectionIntent, ReflectionJob } from '../api/reflections'
import ReflectionReview from './ReflectionReview'

function useResource(load: (signal: AbortSignal) => Promise<void>, dependencies: readonly unknown[]) {
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [attempt, retry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setState('loading')
    load(controller.signal).then(() => {
      if (!controller.signal.aborted) setState('ready')
    }).catch(() => { if (!controller.signal.aborted) setState('error') })
    return () => controller.abort()
  }, [...dependencies, attempt])
  return { state, retry: () => retry(n => n + 1) }
}

export default function Reflections({ strategy, onPublished }: { strategy: Strategy; onPublished: () => void }) {
  const [runs, setRuns] = useState<Run[]>([])
  const [versions, setVersions] = useState<StrategyVersion[]>([])
  const [history, setHistory] = useState<ReflectionJob[]>([])
  const [runId, setRunId] = useState('')
  const [baseId, setBaseId] = useState('')
  const [evaluation, setEvaluation] = useState<RunEvaluation>()
  const [count, setCount] = useState<number>()
  const [job, setJob] = useState<ReflectionJob>()
  const [error, setError] = useState('')
  const [checkingStatus, setCheckingStatus] = useState(false)
  const [pollError, setPollError] = useState('')
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [pollAttempt, setPollAttempt] = useState(0)
  const [evidenceAttempt, setEvidenceAttempt] = useState(0)
  const [evidenceError, setEvidenceError] = useState('')
  const storageKey = `reflection-intent:${strategy.id}`
  const [intent, setIntent] = useState<ReflectionIntent | undefined>(() => {
    try { return JSON.parse(sessionStorage.getItem(storageKey) ?? 'null') ?? undefined } catch { return undefined }
  })
  const active = useRef(new AbortController())
  const submitting = useRef(false)
  useEffect(() => { active.current = new AbortController(); return () => active.current.abort() }, [])
  const runList = useResource(async signal => {
    // Strategies are shared across leagues; the API's omitted league defaults
    // to football, so load both populations before filtering by strategy.
    const rows = (await Promise.all([
      getRuns(signal, 'ncaaf'), getRuns(signal, 'ncaab'),
    ])).flat()
    if (!signal.aborted) setRuns(rows.filter(r => r.strategy_id === strategy.id && r.execution_status === 'completed'))
  }, [strategy.id])
  const versionList = useResource(async signal => {
    const rows = await getConfigurations(strategy.id, signal)
    if (!signal.aborted) setVersions(rows)
  }, [strategy.id, attempt])
  const jobList = useResource(async signal => {
    const rows = await reflectionHistory(strategy.id, 0, signal)
    if (!signal.aborted) setHistory(rows)
  }, [strategy.id, attempt])
  useEffect(() => {
    const controller = new AbortController()
    setCount(undefined); setEvaluation(undefined); setEvidenceError('')
    if (runId) void (async () => {
      let offset = 0, eligible = 0
      do {
        const page = await getRunEvaluation(runId, offset, controller.signal)
        if (controller.signal.aborted) return
        if (!offset) setEvaluation(page)
        eligible += page.rows.filter(r => r.reasoning?.trim() && ['won', 'lost', 'pushed'].includes(r.outcome)).length
        offset += page.rows.length
        if (offset >= page.total) break
        if (!page.rows.length) throw new Error('Incomplete evidence')
      } while (true)
      setCount(eligible)
    })().catch(() => { if (!controller.signal.aborted) setEvidenceError('Eligible evidence could not be loaded.') })
    return () => controller.abort()
  }, [runId, evidenceAttempt])
  useEffect(() => {
    if (!job) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    setPollError('')
    async function poll() {
      setCheckingStatus(true)
      try {
        const updated = await reflectionDetail(job!.id, controller.signal)
        if (controller.signal.aborted) return
        setJob(updated); setPollError('')
        setHistory(rows => [updated, ...rows.filter(r => r.id !== updated.id)])
        if (updated.status === 'queued' || updated.status === 'running') timer = setTimeout(poll, 1500)
      } catch (e) { if (!controller.signal.aborted) setPollError(e instanceof Error ? e.message : 'Job status unavailable.') }
      finally { if (!controller.signal.aborted) setCheckingStatus(false) }
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [job?.id, pollAttempt])
  async function submit(retry?: ReflectionIntent) {
    if (submitting.current) return
    const next = retry ?? { key: crypto.randomUUID(), body: { source_run_id: runId, review_base_version_id: baseId } }
    if (!next.body.source_run_id || !next.body.review_base_version_id) return
    // Save before delivery so navigation or a lost response cannot duplicate a job.
    try { sessionStorage.setItem(storageKey, JSON.stringify(next)) }
    catch { setError('Request could not be saved locally. Enable session storage before launching a reflection.'); return }
    setIntent(next); submitting.current = true; setBusy(true); setError('')
    try {
      const saved = await startReflection(strategy.id, next, active.current.signal)
      if (active.current.signal.aborted) return
      sessionStorage.removeItem(storageKey); setIntent(undefined); setJob(saved)
      setHistory(rows => [saved, ...rows.filter(r => r.id !== saved.id)])
    } catch (e) { if (!active.current.signal.aborted) setError(e instanceof Error ? e.message : 'Delivery uncertain. Retry the saved request.') }
    finally { submitting.current = false; if (!active.current.signal.aborted) setBusy(false) }
  }
  const base = versions.find(v => v.id === baseId)
  const settings = base?.config as AgentConfig | undefined
  return <section className="state-panel"><h2>Reflections</h2>
    <p>Analyze saved simulated evidence; no historical searches or automatic strategy changes.</p>
    {([[runList, 'completed Runs'], [versionList, 'strategy versions'], [jobList, 'reflection history']] as const).map(([resource, label]) =>
      resource.state === 'loading' ? <p key={label} role="status">Loading {label}…</p> :
      resource.state === 'error' ? <p key={label} role="alert">Could not load {label}. <button onClick={resource.retry}>Retry {label}</button></p> : null)}
    {error && <p role="alert">{error}</p>}
    <button disabled={jobList.state === 'loading' || busy} onClick={() => setAttempt(a => a + 1)}>Reload reflection history</button>
    {<>
      <label>Completed Run<select value={runId} disabled={busy || !!intent} onChange={e => {
        setCount(undefined); setEvidenceError(''); setRunId(e.target.value); setBaseId(runs.find(r => r.id === e.target.value)?.strategy_version_id ?? ''); setJob(undefined)
      }}><option value="">Choose a completed Run</option>{runs.map(r => {
        const v = versions.find(v => v.id === r.strategy_version_id)
        return <option key={r.id} value={r.id}>{r.name ?? r.id} · {v ? `v${v.version_number} — ${v.description}` : r.strategy_version_id ? 'Version details unavailable' : 'Legacy / unknown'}</option>
      })}</select></label>
      {runList.state === 'ready' && !runs.length && <p>No completed Runs available.</p>}
      {versionList.state === 'ready' && versions.length === 0 && <p>No published review base available.</p>}
      {runId && <><label>Review base<select value={baseId} disabled={busy || !!intent} onChange={e => setBaseId(e.target.value)}><option value="">Choose an explicit review base</option>{versions.filter(v => !runs.find(r => r.id === runId)?.strategy_version_id || v.id === runs.find(r => r.id === runId)?.strategy_version_id || v.id === versions[0]?.id).map(v => <option key={v.id} value={v.id}>v{v.version_number} — {v.description}</option>)}</select></label>
        {!runs.find(r => r.id === runId)?.strategy_version_id && <p>Historical provenance unknown. The review base does not reconstruct the historical configuration.</p>}
        {evaluation?.all_forecasts && <p>Valid forecasts: {evaluation.all_forecasts.forecast_count} · Decisive outcomes: {evaluation.all_forecasts.win_percentage.denominator} · Abstained: {evaluation.abstained_count}</p>}
        <p>Selected-run eligible predictions: {count ?? (evidenceError ? 'Unavailable' : 'Loading…')}</p>
        {evidenceError && <p role="alert">{evidenceError}<button onClick={() => setEvidenceAttempt(a => a + 1)}>Retry eligible evidence</button></p>}
        {count !== undefined && count < 30 && <p role="alert"><strong>Small sample warning:</strong> Fewer than 30 eligible predictions may produce unreliable conclusions. You may proceed.</p>}
        {count === 0 && <p>No resolved predictions with saved reasoning are eligible. Reflection will return an empty, insufficient-evidence finding.</p>}
        {settings && <><h3>Review base reflection settings</h3><p>Independent of prediction settings; saved with the job.</p><p>Model: {settings.reflection_model} · Temperature: {settings.reflection_temperature}</p><pre>{settings.reflection_prompt}</pre></>}
      </>}
      <button disabled={busy || !!intent || count === undefined || !base} onClick={() => void submit()}>Launch reflection</button>
      {intent && <><p>Saved submission pending. Retry uses the same request key and settings.</p><button disabled={busy} onClick={() => void submit(intent)}>Retry saved submission</button></>}
      <h3>Reflection history</h3>
      {jobList.state === 'ready' && !history.length && <p>No saved reflections.</p>}
      <ul>{history.map(j => <li key={j.id}><button onClick={() => { setJob(j); setPollError(''); setPollAttempt(a => a + 1) }}>Open reflection {j.id}</button> · {j.status} · Run {j.source_run_id} · {j.created_at}</li>)}</ul>
      {history.length >= 50 && <button onClick={async () => {
        try { const rows = await reflectionHistory(strategy.id, history.length, active.current.signal); if (!active.current.signal.aborted) setHistory([...history, ...rows]) }
        catch { if (!active.current.signal.aborted) setError('More reflection history could not be loaded.') }
      }}>Load older reflections</button>}
    </>}
    {job && <article aria-label="Saved reflection"><h3>Reflection {job.id}</h3><p role="status">Status: {job.status} · Attempts: {job.attempts}{checkingStatus && ' · Checking status…'}</p>
      <p>Source Run: {job.source_run_id} · Review base: {versions.find(v => v.id === job.base_version_id)?.description ?? job.base_version_id}</p>
      <p>Selected-run eligible predictions: {job.snapshot.selected_count}</p><p>Cumulative eligible predictions: {job.snapshot.cumulative.count}</p>
      <p>Cumulative evidence is deduplicated saved theme evidence across Runs and versions, captured when this job started.</p>
      {job.snapshot.selected_count < 30 && <p role="alert"><strong>Small sample warning:</strong> Fewer than 30 eligible predictions; conclusions may be unreliable.</p>}
      <p>Historical provenance: {job.snapshot.historical_provenance}</p>
      <h4>Saved reflection settings</h4><p>Model: {job.snapshot.reflection_model} · Temperature: {job.snapshot.reflection_temperature}</p><pre>{job.snapshot.reflection_prompt}</pre>
      {job.stale && <p role="alert">Saved settlement evidence has changed. A fresh reflection is required.</p>}
      {pollError && <p role="alert">{pollError}<button onClick={() => setPollAttempt(a => a + 1)}>Retry job status</button></p>}
      {job.status === 'completed' && <p>{job.snapshot.selected_count === 0 ? 'No eligible saved evidence. No changes proposed.' : 'Reflection completed. Saved results are available for review.'}</p>}
      {job.status === 'completed' && <ReflectionReview key={job.id} job={job} versions={versions} onSaved={saved => { if (saved.approval_version_id) onPublished(); setJob(saved); setHistory(rows => [saved, ...rows.filter(r => r.id !== saved.id)]); setAttempt(a => a + 1) }} onFresh={() => {
        void (async () => {
          try {
            const current = await getConfigurations(strategy.id, active.current.signal)
            if (active.current.signal.aborted) return
            setVersions(current)
            if (!current[0]) { setError('Latest version unavailable. Reload history.'); return }
            await submit({ key: crypto.randomUUID(), body: { source_run_id: job.source_run_id, review_base_version_id: current[0].id } })
          } catch { if (!active.current.signal.aborted) setError('Latest version could not be loaded. Review preserved.') }
        })()
      }} />}
      {job.status === 'failed' && <><p role="alert">Reflection failed: {job.error ?? 'Model or evidence unavailable'}. The failed job remains in history.</p><button disabled={busy || !!intent} onClick={() => void submit({ key: crypto.randomUUID(), body: { source_run_id: job.source_run_id, review_base_version_id: job.base_version_id } })}>Retry failed reflection as new job</button></>}
    </article>}
  </section>
}
