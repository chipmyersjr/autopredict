import { useEffect, useRef, useState } from 'react'
import { getConfigurations, getStrategies, getStrategyVersions, promptSections, saveStrategyVersion, VersionSaveError } from '../api/strategies'
import type { AgentConfig, Strategy, StrategyVersion } from '../api/strategies'
import type { League } from '../api/league'
import VersionComparison from '../components/VersionComparison'
import Reflections from '../components/Reflections'
import EloManager from '../components/EloManager'
import XGBoostManager from '../components/XGBoostManager'

function QualityCards({ evaluation }: { evaluation?: StrategyVersion['evaluation'] }) {
  const forecasts = evaluation?.all_forecasts
  const current = forecasts?.probability_contracts['decisive-spread-v1']
  return <dl className="quality-cards">{Object.entries({
    'Win percentage': forecasts?.win_percentage?.value == null ? '—' : forecasts.win_percentage.value.toFixed(1) + '%',
    'Brier · decisive spread': current?.brier.value?.toFixed(3) ?? '—',
    Coverage: evaluation?.coverage?.value == null ? '—' : (100 * evaluation.coverage.value).toFixed(1) + '%',
    'Valid forecasts': forecasts?.forecast_count ?? '—'
  }).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

export default function StrategiesPage({ league }: { league: League }) {
  const [strategies, setStrategies] = useState<Strategy[]>([])
  const [selected, setSelected] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const dirty = useRef(false)
  const [publication, setPublication] = useState(0)
  const [view, setView] = useState('configuration')
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError('')
    getStrategies(controller.signal).then(setStrategies).catch(() => {
      if (!controller.signal.aborted) setError('Strategies could not be loaded.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [attempt])
  const strategy = strategies.find(s => s.id === selected)
  return <main className="strategy-manager"><header className="workspace-header"><h1>Strategy Manager</h1><p>Configure prediction strategies, compare published versions and review saved evidence.</p></header>
    {loading ? <p role="status">Loading strategies…</p> : error ? <div role="alert">{error}<button onClick={() => setAttempt(attempt + 1)}>Retry strategies</button></div> : strategies.length === 0 ? <p>No strategies available.</p> : <>
      <label htmlFor="managed-strategy">Strategy</label>
      <select id="managed-strategy" value={selected} onChange={e => { if (!dirty.current || window.confirm('Discard the unsaved configuration draft?')) { dirty.current = false; setSelected(e.target.value); setView('configuration') } }}><option value="">Choose a strategy</option>{strategies.map(s => <option key={s.id} value={s.id}>{s.name}{s.is_active ? '' : ' (inactive)'}</option>)}</select>
    </>}
    {strategy && <>{strategy.description && <p>{strategy.description}</p>}<nav className="workspace-tabs" aria-label="Strategy views">{['configuration', 'history', ...(strategy.type === 'agent' ? ['reflections'] : [])].map(tab => <button key={tab} aria-pressed={view === tab} onClick={() => setView(tab)}>{{configuration:'Configuration',history:'Version History',reflections:'Reflections'}[tab]}</button>)}</nav>
      {strategy.type === 'elo' ? <EloManager key={strategy.id} strategy={strategy} league={league} showHistory={view === 'history'} />
        : strategy.type === 'xgboost' ? <XGBoostManager key={strategy.id} strategy={strategy} league={league} showHistory={view === 'history'} />
        : <div hidden={view === 'reflections'}><VersionEditor key={strategy.id} strategy={strategy} publication={publication} view={view} openDraft={() => setView('configuration')} dirty={dirty} /></div>}
      {view === 'reflections' && <Reflections key={strategy.id} strategy={strategy} onPublished={() => setPublication(n => n + 1)} />}</>}
  </main>
}

function VersionEditor({ strategy, publication, view, openDraft, dirty }: { strategy: Strategy; publication: number; view: string; openDraft: () => void; dirty: { current: boolean } }) {
  const [versions, setVersions] = useState<StrategyVersion[]>([])
  const [snapshot, setSnapshot] = useState<StrategyVersion>()
  const [draft, setDraft] = useState<StrategyVersion['config']>({})
  const [description, setDescription] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [saving, setSaving] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [reviewed, setReviewed] = useState(false)
  const [latestLoaded, setLatestLoaded] = useState(true)
  const [attempt, setAttempt] = useState(0)
  const [metrics, setMetrics] = useState<StrategyVersion[]>([])
  const [metricState, setMetricState] = useState('loading')
  const [metricAttempt, retryMetrics] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setMetricState('loading')
    getStrategyVersions(strategy.id, controller.signal).then(rows => {
      if (!controller.signal.aborted) { setMetrics(rows); setMetricState('ready') }
    }).catch(() => { if (!controller.signal.aborted) setMetricState('error') })
    return () => controller.abort()
  }, [strategy.id, metricAttempt, publication])
  dirty.current = !!snapshot && (description !== snapshot.description || JSON.stringify(draft) !== JSON.stringify(snapshot.config))
  const requests = useRef(new AbortController())
  function select(version: StrategyVersion) {
    setSnapshot(version); setDraft(structuredClone(version.config)); setDescription(version.description)
    setNotice(''); setError('')
  }
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError('')
    getConfigurations(strategy.id, controller.signal).then(rows => {
      if (controller.signal.aborted) return
      setVersions(rows)
      if (rows[0] && !dirty.current) select(rows[0])
      else if (dirty.current) { setConflict(true); setReviewed(false); setLatestLoaded(true) }
    }).catch(() => { if (!controller.signal.aborted) setError('Version history could not be loaded.') })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [strategy.id, attempt, publication, dirty])
  useEffect(() => {
    requests.current = new AbortController()
    return () => requests.current.abort()
  }, [])
  useEffect(() => {
    function beforeUnload(event: BeforeUnloadEvent) { if (dirty.current) event.preventDefault() }
    function leaveWorkspace(event: MouseEvent) {
      const link = event.target instanceof Element && event.target.closest<HTMLAnchorElement>('a[href]')
      if (dirty.current && link && link.hash !== '#/strategies' && !window.confirm('Discard the unsaved configuration draft?')) event.preventDefault()
    }
    window.addEventListener('beforeunload', beforeUnload)
    document.addEventListener('click', leaveWorkspace, true)
    return () => { window.removeEventListener('beforeunload', beforeUnload); document.removeEventListener('click', leaveWorkspace, true) }
  }, [dirty])
  const latest = versions[0]
  const agent = strategy.type === 'agent' ? draft as AgentConfig : null
  const update = (key: keyof AgentConfig, value: unknown) => setDraft({ ...draft, [key]: value } as AgentConfig)
  async function save() {
    const controller = requests.current
    if (!latest || !snapshot || !description.trim() || description.trim().length > 250) return
    if (agent && [agent.model, agent.reflection_model, agent.reflection_prompt, ...Object.values(agent.system_prompt)].some(value => !value.trim())) {
      setError('Model identifiers and prompt sections must contain nonblank text.'); return
    }
    setSaving(true); setError(''); setNotice('')
    try {
      const saved = await saveStrategyVersion(strategy.id, { description: description.trim(), config: draft, expected_latest_id: latest.id, parent_version_id: snapshot.id }, controller.signal)
      setVersions([saved, ...versions]); select(saved); setConflict(false); setReviewed(false)
      retryMetrics(n => n + 1); setNotice(`Saved v${saved.version_number} — ${saved.description}`)
    } catch (e) {
      if (controller.signal.aborted) return
      setError(e instanceof Error ? e.message : 'Version could not be saved.')
      if (e instanceof VersionSaveError && e.status === 409) {
        setConflict(true); setReviewed(false); setLatestLoaded(false)
        try { setVersions(await getConfigurations(strategy.id, controller.signal)); setLatestLoaded(true) }
        catch { setError('Your draft is preserved. Latest version could not be loaded; retry latest before saving.') }
      }
    } finally { if (!controller.signal.aborted) setSaving(false) }
  }
  async function refreshLatest() {
    const controller = requests.current
    try { setVersions(await getConfigurations(strategy.id, controller.signal)); setLatestLoaded(true); setError(''); setReviewed(false) }
    catch { setError('Latest version could not be loaded. Your draft is preserved.') }
  }
  if (loading) return <p role="status">Loading version history…</p>
  if (!snapshot) return <section className="state-panel">{error ? <><p role="alert">{error}</p><button onClick={() => setAttempt(attempt + 1)}>Retry version history</button></> : <p>No saved versions available.</p>}</section>
  const evaluation = metrics.find(v => v.id === snapshot.id)?.evaluation
  return <>
    <header className="version-heading"><div><small>{strategy.type === 'agent' ? 'Agent strategy' : 'Random strategy'} · {strategy.is_active ? 'Active' : 'Inactive'}</small><h2>{strategy.name}</h2></div><p>Latest · v{latest.version_number} — {latest.description}</p></header>
    {metricState === 'error' ? <p role="alert">Version evaluation unavailable. <button onClick={() => retryMetrics(n => n + 1)}>Retry evaluation</button></p> : metricState === 'loading' ? <p>Loading version evaluation…</p> : <QualityCards evaluation={evaluation} />}
    {view === 'history' && <><section className="state-panel"><h2>Version history</h2><p>Saved snapshots are immutable. Copy any version into a draft to publish a new version.</p>
      <ul className="version-history">{versions.map(version => {
        const summary = metricState === 'ready' ? metrics.find(row => row.id === version.id)?.evaluation : undefined
        const v = {...version, evaluation:summary}
        return <li key={v.id}>
        <h3>v{v.version_number}{v.id === latest?.id ? ' · Latest' : ''} — {v.description}</h3>
        <button disabled={saving} aria-pressed={snapshot.id === v.id} onClick={() => { if (!dirty.current || window.confirm('Replace the unsaved draft?')) {select(v); openDraft()} }}>Copy v{v.version_number} into draft</button>
        <time className="published-at" dateTime={v.created_at}>{new Date(v.created_at).toLocaleString()}</time>
        {v.reflection_id && <p>Source reflection · {v.reflection_id}</p>}
        <details><summary>Inspect published settings</summary><dl>{Object.entries(v.config).map(([key, value]) => <div key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{typeof value === 'object' && value ? Object.entries(value).map(([section, body]) => <p key={section}><b>{section}</b> {String(body)}</p>) : String(value ?? 'Derived')}</dd></div>)}</dl></details>
        <QualityCards evaluation={v.evaluation} />
        <p>Forecasts: {v.evaluation?.all_forecasts.forecast_count ?? '—'}</p>
        {v.evaluation ? Object.entries(v.evaluation.all_forecasts.probability_contracts).map(([contract, metric]) => <p key={contract}>Brier ({contract === 'legacy' ? 'Legacy' : contract}; all forecasts, scored n={metric.scored_count}): {metric.brier.value == null ? '—' : metric.brier.value.toFixed(3)}</p>) : <p>Brier: —</p>}
      </li>})}</ul>
    </section><VersionComparison strategy={strategy.id} versions={versions} /></>}
    <section hidden={view !== 'configuration'} className="state-panel"><h2>Configuration draft from v{snapshot.version_number}</h2>
      <p>Published base · v{snapshot.version_number} — {snapshot.description}{dirty.current && ' · Unsaved changes'}</p>
      {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
      {conflict && <div className="conflict-review"><h3>Review latest version</h3><p>Latest: v{latest.version_number} — {latest.description}</p><pre>{JSON.stringify(latest.config, null, 2)}</pre><button type="button" onClick={refreshLatest}>Retry latest</button><label><input type="checkbox" checked={reviewed} onChange={e => setReviewed(e.target.checked)} />I reviewed the latest snapshot and want to save my preserved draft as its successor.</label></div>}
      <form onSubmit={e => { e.preventDefault(); void save() }}><fieldset disabled={saving}>
        <label>Version description<input required maxLength={250} value={description} onChange={e => setDescription(e.target.value)} /></label>
        <p>{description.trim().length}/250 characters; required after trimming.</p>
        {agent ? <>
          <h3>Prediction settings</h3><div className="form-grid">
            <label>Model<input required maxLength={200} value={agent.model} onChange={e => update('model', e.target.value)} /></label>
            <label>Temperature<input type="number" required min={0} max={2} step="any" value={agent.temperature} onChange={e => update('temperature', e.target.value === '' ? '' : Number(e.target.value))} /></label>
            <label>Max searches per game<input type="number" required min={0} max={10} step={1} value={agent.max_searches_per_game} onChange={e => update('max_searches_per_game', e.target.value === '' ? '' : Number(e.target.value))} /></label>
            <label>Max searches per run<input type="number" min={0} max={900} step={1} placeholder="Derived from game count" value={agent.max_searches_per_run ?? ''} onChange={e => update('max_searches_per_run', e.target.value === '' ? null : Number(e.target.value))} /></label>
            <label>Minimum confidence (%)<input type="number" required min={0} max={100} step={1} value={agent.min_confidence} onChange={e => update('min_confidence', e.target.value === '' ? '' : Number(e.target.value))} /></label>
            <label>Maximum AI steps<input type="number" required min={1} max={10} step={1} value={agent.max_iterations} onChange={e => update('max_iterations', e.target.value === '' ? '' : Number(e.target.value))} /></label>
          </div><p>Blank run budget derives game count × per-game limit. Zero disables searches. Lower temperatures give more consistent responses. AI steps include non-search model interactions.</p>
          <h3>System prompt sections</h3><div className="prompt-grid">{promptSections.map(section => <div key={section}>
            <label htmlFor={`prompt-${section}`}>{section[0].toUpperCase() + section.slice(1)}</label>
            <small>{{role:'Agent identity and analytical goals',research:'Research instructions and query priorities',evidence:'Evidence evaluation and source quality',prediction:'Prediction methodology for the supplied spread',confidence:'Confidence calibration and uncertainty',reasoning:'Reasoning instructions for concise explanations'}[section]}</small>
            <textarea id={`prompt-${section}`} required maxLength={10000} value={agent.system_prompt[section]} onChange={e => update('system_prompt', { ...agent.system_prompt, [section]: e.target.value })} />
          </div>)}</div>
          <p>Global provider quotas, safety limits and the fixed runtime contract remain enforced by the server.</p>
          <h3>Reflection settings</h3><p>Saved with this version, independently of prediction settings.</p>
          <label>Reflection model<input required maxLength={200} value={agent.reflection_model} onChange={e => update('reflection_model', e.target.value)} /></label>
          <label>Reflection temperature<input type="number" required min={0} max={2} step="any" value={agent.reflection_temperature} onChange={e => update('reflection_temperature', e.target.value === '' ? '' : Number(e.target.value))} /></label>
          <label htmlFor="reflection-prompt">Reflection prompt</label>
          <textarea id="reflection-prompt" required maxLength={10000} value={agent.reflection_prompt} onChange={e => update('reflection_prompt', e.target.value)} />
        </> : <p>Random has no prediction or reflection settings.</p>}
        <button disabled={!description.trim() || description.trim().length > 250 || (conflict && (!reviewed || !latestLoaded))} type="submit">{saving ? 'Saving…' : 'Save new version'}</button>
        <button type="button" onClick={() => select(snapshot)}>Discard changes</button>
      </fieldset></form>
    </section>
  </>
}
