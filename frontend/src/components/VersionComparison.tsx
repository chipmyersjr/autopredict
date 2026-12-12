import { useEffect, useState } from 'react'
import { getVersionComparison, type VersionComparison as Comparison } from '../api/dashboard'
import { getRuns, type Run } from '../api/runs'
import type { StrategyVersion } from '../api/strategies'
import type { League } from '../api/league'
import { EvaluationSummary } from './RunEvaluation'

export default function VersionComparison({ strategy, versions, league = 'ncaaf' }: { strategy: string; versions: StrategyVersion[]; league?: League }) {
  const [baseline, setBaseline] = useState(''), [candidate, setCandidate] = useState(''), [source, setSource] = useState('')
  const [runs, setRuns] = useState<Run[]>([]), [data, setData] = useState<Comparison | null>(null)
  const [error, setError] = useState(''), [runError, setRunError] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController(); setRunError(false)
    getRuns(controller.signal, league).then(items => { if (!controller.signal.aborted) setRuns(items.filter(run => run.strategy_id === strategy && run.execution_status === 'completed')) }).catch(() => { if (!controller.signal.aborted) setRunError(true) })
    return () => controller.abort()
  }, [strategy, attempt, league])
  const valid = !!baseline && !!candidate && !!source && baseline !== candidate
  useEffect(() => {
    const controller = new AbortController(); setData(null); setError('')
    if (valid) getVersionComparison(strategy, baseline, candidate, source, controller.signal).then(value => { if (!controller.signal.aborted) setData(value) }).catch(() => { if (!controller.signal.aborted) setError('Comparison unavailable. Check the selected versions and source Run, then retry.') })
    return () => controller.abort()
  }, [strategy, baseline, candidate, source, valid, attempt])
  const change = (setter: (value: string) => void, value: string) => { setData(null); setError(''); setter(value) }
  const label = (id: string) => { const version = versions.find(item => item.id === id); return version ? `v${version.version_number} — ${version.description}` : id }
  return <section className="state-panel" aria-label="Fresh version comparison"><h2>Fresh version comparison</h2>
    <p>Separate from overall version summaries. Compare paired saved spread observations on shared games, excluding every game in the reflected source Run. Results do not establish causal improvement.</p>
    <div className="form-grid">{(['Baseline', 'Candidate'] as const).map(name => <div key={name}><label htmlFor={`compare-${name}`}>{name} version</label><select id={`compare-${name}`} value={name === 'Baseline' ? baseline : candidate} onChange={event => change(name === 'Baseline' ? setBaseline : setCandidate, event.target.value)}><option value="">Choose version</option>{versions.map(version => <option key={version.id} value={version.id}>{label(version.id)}</option>)}</select></div>)}
      <div><label htmlFor="compare-source">Reflected source Run to exclude</label><select id="compare-source" value={source} onChange={event => change(setSource, event.target.value)}><option value="">Choose completed Run</option>{runs.map(run => <option key={run.id} value={run.id}>{run.name || run.id}</option>)}</select></div>
    </div>
    {runError && <p role="alert">Source Runs unavailable. <button onClick={() => setAttempt(n => n + 1)}>Retry source Runs</button></p>}
    {baseline && baseline === candidate && <p role="alert">Choose different baseline and candidate versions.</p>}
    {!valid ? <p>Choose two different versions and a reflected source Run to compare fresh outcomes.</p> : error ? <p role="alert">{error} <button onClick={() => setAttempt(n => n + 1)}>Retry comparison</button></p> : !data ? <p role="status">Loading comparison…</p> : !data.source_exclusion_applied ? <p role="alert">Held-out comparison unavailable: source exclusion was not applied.</p> : <>
      <p>Paired population: {data.population} · Shared games: {data.common_game_count} · Excluded reflected games: {data.excluded_game_count}</p>
      {!data.common_game_count && <p>No fresh comparable shared games yet.</p>}
      {data.versions.map((version, index) => <section key={version.strategy_version_id} aria-label={`${index === 0 ? 'Baseline' : 'Candidate'} paired results`}><h3>{index === 0 ? 'Baseline' : 'Candidate'}: {label(version.strategy_version_id)}</h3><p>Unmatched observations: {version.unmatched_count} · Source observations excluded: {version.source_excluded_count} · Repeated paired observations removed: {version.repeated_observation_count}</p><EvaluationSummary data={version} /></section>)}
      <p>Research budget utilization uses the source Runs’ budgets; paired forecast counts may differ from overall counts.</p>
    </>}
  </section>
}
