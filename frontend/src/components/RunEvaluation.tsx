import { useEffect, useState } from 'react'
import { getForecastSearches, getRunEvaluation } from '../api/runs'
import type { ForecastPopulation, ForecastRow, MetricRatio, PageResult, RunEvaluation as Evaluation, SearchTrace } from '../api/runs'

const number = (value: number | null) => value === null ? '—' : value.toFixed(3)
const percent = (value: number | null) => value === null ? '—' : `${(value * 100).toFixed(2)}%`
const ratio = (metric: MetricRatio, percentage = true) => `${percentage ? percent(metric.value) : number(metric.value)} (${metric.numerator} / ${metric.denominator})`
const contractLabel = (contract: string) => contract === 'legacy' ? 'Legacy probability: push counts as non-cover' : contract === 'decisive-spread-v1' ? 'Decisive spread probability: excludes pushes and voids' : `Probability contract: ${contract}`

export function EvaluationPopulation({ label, data }: { label: string; data: ForecastPopulation }) {
  return <section aria-label={label}><h3>{label}</h3>
    <p>Forecast count: {data.forecast_count} · Win percentage: {data.win_percentage.value === null ? '—' : `${data.win_percentage.value.toFixed(2)}%`} ({data.win_percentage.numerator / 100} / {data.win_percentage.denominator} decisive outcomes)</p>
    {Object.entries(data.probability_contracts).map(([contract, group]) => <details key={contract}>
      <summary>{contractLabel(contract)} · Brier: {number(group.brier.value)} · Scored: {group.scored_count} / {group.forecast_count}</summary>
      <p>Brier squared-error sum / scored forecasts: {group.brier.numerator} / {group.brier.denominator}. Lower is better. Mean confidence: {percent(group.mean_confidence)}.</p>
      <p>Outcomes: {Object.entries(group.outcomes).map(([key, value]) => `${key}: ${value}`).join(' · ') || 'None'}</p>
      <figure className="calibration-chart"><figcaption>Confidence and observed cover rate · {contractLabel(contract)}</figcaption>
        <p>Gray bars show mean confidence. Green bars show observed cover rate.</p>
        {group.calibration.map(bin => <div className="calibration-row" key={bin.lower}>
          <span>{bin.lower}–{bin.upper}%</span><div>{bin.count ? <><i style={{width: percent(bin.mean_confidence)}}/><i style={{width: percent(bin.observed_rate)}}/></> : '—'}</div><small>n={bin.count}</small>
        </div>)}</figure>
      <div className="table-scroll" role="region" aria-label={`Calibration values · ${label} · ${contractLabel(contract)}`} tabIndex={0}><table><caption>Calibration · {label} · {contractLabel(contract)}</caption><thead><tr><th>Confidence bin</th><th>Count</th><th>Mean confidence</th><th>Observed cover rate</th><th>Gap</th><th>Sample</th></tr></thead>
        <tbody>{group.calibration.map(bin => <tr key={bin.lower}><td>{bin.lower}–{bin.upper}%{bin.upper === 100 ? ' inclusive' : ' (upper excluded)'}</td><td>{bin.count}</td><td>{percent(bin.mean_confidence)}</td><td>{percent(bin.observed_rate)}</td><td>{percent(bin.gap)}</td><td>{bin.sparse ? 'Sparse (<30)' : '30+'}</td></tr>)}</tbody></table></div>
    </details>)}
  </section>
}

function SearchHistory({ id, row }: { id: string; row: ForecastRow }) {
  const [data, setData] = useState<PageResult<SearchTrace> | null>(null)
  const [offset, setOffset] = useState(0), [attempt, setAttempt] = useState(0), [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController(); setError(false); setData(null)
    getForecastSearches(id, row, offset, controller.signal).then(value => { if (!controller.signal.aborted) setData(value) }).catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [id, row, offset, attempt])
  return <section aria-label="Saved search history"><h4>Saved search history</h4>
    <p>External evidence is untrusted text. Ordered by attempt and search number; previous attempts are retained.</p>
    {error ? <div role="alert">Search history could not be loaded. <button onClick={() => setAttempt(n => n + 1)}>Retry search history</button></div> : !data ? <p>Loading search history…</p> : <>
      {!data.total && <p>No saved search history. Legacy or incomplete evidence may be unavailable; this does not imply no research occurred.</p>}
      <ol start={data.offset + 1}>{data.rows.map(trace => <li key={trace.id}>
        <p>Attempt {trace.execution_attempt_id} · Search {trace.search_number} · {trace.status}</p>
        <p>Query: {trace.query} · Purpose: {trace.research_purpose ?? 'Not recorded'}</p>
        <p>Reserved: {trace.reserved_at} · Executed: {trace.executed_at ?? 'Unknown'} · Completed: {trace.completed_at ?? 'Unknown'}</p>
        {!trace.evidence_complete && <p>Incomplete evidence · retained metadata may omit snippets.</p>}
        <ul>{trace.results.map((result, index) => <li key={index}><p>{result.title}</p><p>{result.url}</p><p>{result.snippet ?? result.description}</p></li>)}</ul>
      </li>)}</ol>
      <Pagination data={data} setOffset={setOffset} label="search history" />
    </>}
  </section>
}
function Pagination({ data, setOffset, label }: { data: PageResult<unknown>; setOffset: (value: number) => void; label: string }) {
  return <div><p>{data.total ? `${data.offset + 1}–${Math.min(data.offset + data.limit, data.total)} of ${data.total}` : '0 records'}</p><button disabled={!data.offset} onClick={() => setOffset(Math.max(0, data.offset - data.limit))}>Previous {label}</button>{' '}<button disabled={data.offset + data.limit >= data.total} onClick={() => setOffset(data.offset + data.limit)}>Next {label}</button></div>
}
function Forecast({ id, row }: { id: string; row: ForecastRow }) {
  const [open, setOpen] = useState(false)
  const team = row.side === 'home' ? row.home_team : row.side === 'away' ? row.away_team : row.side
  return <li><details onToggle={event => setOpen(event.currentTarget.open)}><summary>{row.away_team && row.home_team ? `${row.away_team} at ${row.home_team}` : row.game_id} · {row.disposition ?? (row.state === 'skipped' ? 'failed / skipped' : row.state)} · Outcome: {row.outcome}</summary>
    <p>Execution: {row.state}{row.skip_reason && ` · ${row.skip_reason}`} · Executed Bet: {row.executed ? 'Yes' : 'No · zero stake exposure'}</p>
    <p>Selection: {team ?? 'Unavailable'} · ID: {row.selection_id ?? 'Unavailable'} · Saved spread: {row.line ?? '—'} · Decimal odds: {row.price ?? '—'}</p>
    <p>Confidence: {row.confidence === null ? 'Missing confidence · excluded from Brier' : `${row.confidence}%`} · {contractLabel(row.contract)}</p>
    <p>Saved reasoning: {row.reasoning ?? 'Unavailable · incomplete evidence'}</p>
    {row.quote_provenance && <p>Saved quote: {row.quote_provenance.bookmaker} · {row.quote_provenance.fetched_at} · Observation {row.quote_provenance.observation_id}</p>}
    <p>Settlement revision: {row.settlement_revision ?? 'Unavailable'} · Saved result: {row.settlement_evidence?.game_status ?? 'Unresolved'} · Away score: {row.settlement_evidence?.away_score ?? '—'} · Home score: {row.settlement_evidence?.home_score ?? '—'} · Recorded: {row.settlement_evidence?.recorded_at ?? '—'}</p>
    {open && <SearchHistory id={id} row={row} />}
  </details></li>
}
export default function RunEvaluation({ id, revision }: { id: string; revision: unknown }) {
  const [data, setData] = useState<Evaluation | null>(null), [offset, setOffset] = useState(0), [attempt, setAttempt] = useState(0), [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController(); setData(null); setError(false)
    getRunEvaluation(id, offset, controller.signal).then(value => { if (!controller.signal.aborted) setData(value) }).catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [id, offset, attempt, revision])
  return <section className="state-panel forecast-evaluation" aria-label="Forecast evaluation"><h2>Forecast evaluation and evidence</h2>
    {error ? <div aria-live="polite">Evaluation could not be loaded. <button onClick={() => setAttempt(n => n + 1)}>Retry evaluation</button></div> : !data ? <p>Loading evaluation…</p> : <>
      <EvaluationSummary data={data} />
      <h3>Saved game forecasts</h3>{!data.total && <p>No saved forecast or game rows.</p>}
      <ul className="bet-list">{data.rows.map(row => <Forecast key={row.run_game_id} id={id} row={row} />)}</ul>
      <Pagination data={data} setOffset={setOffset} label="forecasts" />
    </>}
  </section>
}

export function EvaluationSummary({ data }: { data: Evaluation }) {
  return <>
      <dl className="quality-cards">{Object.entries({
        'Win percentage': data.all_forecasts.win_percentage.value == null ? '—' : data.all_forecasts.win_percentage.value.toFixed(1) + '%',
        'Brier · decisive spread': number(data.all_forecasts.probability_contracts['decisive-spread-v1']?.brier.value ?? null),
        'Valid forecasts': data.all_forecasts.forecast_count,
        Coverage: percent(data.coverage.value)
      }).map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      <p>Selected games: {data.selected_games} · Eligible games: {data.eligible_games} · Failed games: {data.failed_games} · Abstained forecasts: {data.abstained_count}</p>
      <p>Accepted / valid coverage: {ratio(data.coverage)} · Valid / eligible yield: {ratio(data.valid_yield)}</p>
      <p>Valid abstentions remain forecasts with zero stake exposure. Execution disposition and settlement outcome are separate. Missing confidence, unresolved and void outcomes are excluded from Brier; legacy pushes are evaluated separately.</p>
      <EvaluationPopulation label="All valid forecasts (including abstentions)" data={data.all_forecasts} />
      <EvaluationPopulation label="Executed-only forecasts" data={data.executed_only} />
      <h3>Search diagnostics</h3>
      <p>Trace coverage: {ratio(data.search_diagnostics.trace_coverage)} · Calls per trace-covered forecast: {ratio(data.search_diagnostics.calls_per_forecast, false)} · Failed-game calls: {data.search_diagnostics.failed_game_calls}</p>
      {data.search_diagnostics.trace_coverage.numerator === 0 && <p>No saved trace coverage for this population. Historical research activity is unknown.</p>}
      <p>Saved calls: {data.search_diagnostics.reserved_calls} · Source Run reserved calls: {data.search_diagnostics.source_run_reserved_calls} · Unknown calls: {data.search_diagnostics.unknown_calls}</p>
      <p>Duplicate query rate: {ratio(data.search_diagnostics.duplicate_query_rate)} · Empty rate: {ratio(data.search_diagnostics.empty_rate)} · Failed rate: {ratio(data.search_diagnostics.failed_rate)} · Budget utilization: {ratio(data.search_diagnostics.budget_utilization)} (zero budget: —)</p>
      <p>{data.search_diagnostics.heuristic_evidence_overlap.label}: {ratio(data.search_diagnostics.heuristic_evidence_overlap)} · Evidence overlap is separate from duplicate queries.</p>
  </>
}
