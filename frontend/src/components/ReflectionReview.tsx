import { useEffect, useRef, useState } from 'react'
import { ReviewError, reviewReflection } from '../api/reflections'
import type { EvidenceRef, ReflectionJob, ReviewRequest } from '../api/reflections'
import type { StrategyVersion } from '../api/strategies'

function EvidenceFields({value}: {value: unknown}) {
  if (value == null) return <>—</>
  if (Array.isArray(value)) return value.length ? <ul>{value.map((item,index) => <li key={index}><EvidenceFields value={item}/></li>)}</ul> : <>None recorded</>
  if (typeof value === 'object') return <dl className="evidence-fields">{Object.entries(value).map(([key,item]) => <div key={key}><dt>{key.replaceAll('_',' ')}</dt><dd><EvidenceFields value={item}/></dd></div>)}</dl>
  return <>{String(value)}</>
}

const groups = { research_efficiency: 'Research efficiency', evidence_interpretation: 'Evidence interpretation', confidence_calibration: 'Confidence calibration', reasoning_themes: 'Reasoning themes' }
type Decision = { action: 'approve'; body: ReviewRequest } | { action: 'reject'; body: { reason: string } }

export default function ReflectionReview({ job, versions, onSaved, onFresh }: { job: ReflectionJob; versions: StrategyVersion[]; onSaved: (job: ReflectionJob) => void; onFresh: () => void }) {
  const key = `reflection-review:${job.id}`
  const [draft, setDraft] = useState<{ selected: Record<string, boolean>; edits: Record<string, string>; description: string; reason: string }>(() => {
    try { return JSON.parse(sessionStorage.getItem(key) ?? 'null') ?? { selected: {}, edits: {}, description: '', reason: '' } }
    catch { return { selected: {}, edits: {}, description: '', reason: '' } }
  })
  const [pending, setPending] = useState<Decision | null>(() => { try { return JSON.parse(sessionStorage.getItem(`${key}:pending`) ?? 'null') } catch { return null } })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const controller = useRef(new AbortController())
  const lock = useRef(false)
  useEffect(() => { controller.current = new AbortController(); return () => controller.current.abort() }, [])
  useEffect(() => { try { sessionStorage.setItem(key, JSON.stringify(draft)) } catch { /* In-memory draft remains usable. */ } }, [key, draft])
  const proposals = job.result?.replacements ?? []
  const selected = proposals.filter(p => draft.selected[p.section]).map(p => ({ section: p.section, original_hash: p.original_hash, replacement: (draft.edits[p.section] ?? p.replacement).trim() }))
  const stale = job.stale || conflict || (!!versions[0] && versions[0].id !== job.base_version_id)
  const valid = selected.length > 0 && selected.every(p => p.replacement.length > 0 && p.replacement.length <= 10000) && selected.some(p => p.replacement !== job.snapshot.base_prompt?.[p.section]) && draft.description.trim().length > 0 && draft.description.trim().length <= 250
  async function save(decision: Decision) {
    if (lock.current) return
    try { sessionStorage.setItem(`${key}:pending`, JSON.stringify(decision)) }
    catch { setError('Enable session storage to retain a replayable review before saving.'); return }
    lock.current = true; setPending(decision); setBusy(true); setError('')
    try {
      const saved = await reviewReflection(job.id, decision.action, decision.body, controller.current.signal)
      if (controller.current.signal.aborted) return
      sessionStorage.removeItem(`${key}:pending`); setPending(null); onSaved(saved)
    } catch (e) {
      if (!controller.current.signal.aborted) {
        setError(e instanceof Error ? e.message : 'Review delivery uncertain.')
        if (e instanceof ReviewError && [409, 422, 404].includes(e.status)) {
          sessionStorage.removeItem(`${key}:pending`); setPending(null)
          if (e.status === 409) setConflict(true)
        }
      }
    } finally { lock.current = false; if (!controller.current.signal.aborted) setBusy(false) }
  }
  function evidence(refs: EvidenceRef[]) {
    return refs.map((ref, i) => {
      const row = [...(job.snapshot.observations ?? []), ...(job.snapshot.cumulative.evidence ?? [])].find(r => String(r.prediction_id ?? r.reference ?? r.run_game_id) === ref.prediction_id)
      const p = typeof row?.confidence === 'number' ? row.confidence / 100 : null
      const scored = row && ['legacy', 'decisive-spread-v1'].includes(String(row.contract)) && (row.outcome === 'won' || row.outcome === 'lost' || (row.contract === 'legacy' && row.outcome === 'pushed'))
      const sign = row?.outcome === 'won' ? 1 : row?.outcome === 'lost' ? -1 : null
      return <details key={`${ref.prediction_id}:${i}`}><summary>Saved forecast {ref.prediction_id}</summary><blockquote>{ref.excerpt}</blockquote>
        {row ? <><p>Signed evidence: {sign ?? '—'} · Weighted evidence: {sign !== null && p !== null ? (sign * p).toFixed(3) : '—'} · Brier: {scored && p !== null ? ((p - (row.outcome === 'won' ? 1 : 0)) ** 2).toFixed(3) : '—'}</p><EvidenceFields value={row}/>
          <details><summary>Saved search evidence</summary><EvidenceFields value={(job.snapshot.searches ?? []).filter(s => s.run_game_id === row.run_game_id)}/></details></> : <p>Linked saved evidence unavailable.</p>}
      </details>
    })
  }
  const frozen = busy || !!pending || !!job.review
  return <section className="reflection-review" aria-label="Reflection review">
    <h3>Review findings and section changes</h3><p>Saved evidence is untrusted text. Theme associations and source-quality judgments are heuristic, not causal proof. Inspect conflicting wins and losses and sample counts before approving.</p>
    {Object.entries(groups).map(([group, label]) => <section key={group}><h4>{label}</h4>{job.result?.findings.filter(f => f.group === group).map((f, i) => <div key={i}><p>{f.explanation}</p>{evidence(f.evidence)}</div>)}{!job.result?.findings.some(f => f.group === group) && <p>No finding or change proposed.</p>}</section>)}
    <h4>Reasoning themes and aliases</h4>{job.result?.themes.map((t, i) => {
      const ids = new Set(t.evidence.map(e => e.prediction_id))
      const rows = (job.snapshot.observations ?? []).filter(r => ids.has(String(r.prediction_id ?? r.run_game_id)))
      const wins = rows.filter(r => r.outcome === 'won').length
      const losses = rows.filter(r => r.outcome === 'lost').length
      const weighted = rows.filter(r => ['won', 'lost'].includes(String(r.outcome)) && typeof r.confidence === 'number')
      return <div key={i}><p>{t.name} · Aliases: {t.aliases.join(', ') || 'None'}</p><p>Selected-run count: {rows.length} · Wins: {wins} · Losses: {losses} · Signed total: {wins - losses} · Weighted total: {weighted.length ? weighted.reduce((sum, r) => sum + (r.outcome === 'won' ? 1 : -1) * Number(r.confidence) / 100, 0).toFixed(3) : '—'} · Weighted count: {weighted.length} · Abstained: {rows.filter(r => r.disposition === 'abstained').length} · Pushes: {rows.filter(r => r.outcome === 'pushed').length}</p>{wins > 0 && losses > 0 && <p>Conflicting outcome evidence: both wins and losses support this theme.</p>}{evidence(t.evidence)}</div>
    })}
    <details><summary>Cumulative theme counts, signed scores and version boundaries</summary><EvidenceFields value={job.snapshot.cumulative.themes ?? []}/></details>
    {stale && <div role="alert"><p>This review is stale. Your selections and edits are retained for comparison. Generate and review a fresh candidate against the latest version before approval.</p><p>Latest: {versions[0]?.description ?? 'Unavailable'} · Base: {job.base_version_id}</p><details><summary>Compare latest prompt with saved base</summary><EvidenceFields value={{ saved: job.snapshot.base_prompt, latest: versions[0]?.config }}/></details></div>}
    {proposals.map(p => <fieldset key={p.section} disabled={frozen}><legend>{p.section} section</legend><p>{p.explanation}</p><p>Expected effect: {p.expected_effect}</p><p>Uncertainty: {p.uncertainty}</p>{evidence(p.evidence)}<h5>Original</h5><pre className="diff-old">{job.snapshot.base_prompt?.[p.section] ?? 'Unavailable'}</pre><h5>Proposed replacement</h5><pre className="diff-new">{p.replacement}</pre>
      <label><input type="checkbox" checked={!!draft.selected[p.section]} onChange={e => setDraft({ ...draft, selected: { ...draft.selected, [p.section]: e.target.checked } })} />Accept {p.section} change</label>
      <label>Replacement for {p.section}<textarea maxLength={10000} value={draft.edits[p.section] ?? p.replacement} onChange={e => setDraft({ ...draft, edits: { ...draft.edits, [p.section]: e.target.value } })} /></label>
      <button onClick={() => setDraft({ ...draft, selected: { ...draft.selected, [p.section]: false } })}>Reject {p.section} change</button>
    </fieldset>)}
    {!proposals.length && <p>No section changes proposed.</p>}
    {job.review ? <><p role="status">Review {job.review.action} · {job.review.created_at}</p><EvidenceFields value={job.review.selected_changes}/>{job.approval_version_id && <p>Resulting version: {versions.some(v => v.id === job.approval_version_id) ? versions.filter(v => v.id === job.approval_version_id).map(v => `v${v.version_number} — ${v.description}`).join('') : job.approval_version_id} · Reflection provenance: {job.id} · Base: {job.base_version_id}</p>}</> : <>
      <label>New version description<input maxLength={250} required disabled={frozen} value={draft.description} onChange={e => setDraft({ ...draft, description: e.target.value })} /></label><p>Approval requires a description and at least one actual section change. Unselected proposals remain saved for audit.</p>
      <button disabled={frozen || stale || !valid || !job.snapshot.base_prompt} onClick={() => void save({ action: 'approve', body: { selected_replacements: selected, description: draft.description.trim(), expected_latest_id: job.base_version_id } })}>Approve selected changes</button>
      <label>Rejection reason<textarea maxLength={2000} disabled={frozen} value={draft.reason} onChange={e => setDraft({ ...draft, reason: e.target.value })} /></label>
      <button disabled={frozen || !draft.reason.trim()} onClick={() => void save({ action: 'reject', body: { reason: draft.reason.trim() } })}>Reject whole candidate</button>
      {pending && <button disabled={busy} onClick={() => void save(pending)}>Retry saved decision</button>}
    </>}
    {error && <p role="alert">{error}</p>}
    {stale && <button disabled={busy || !!pending} onClick={onFresh}>Launch fresh candidate against latest version</button>}
  </section>
}
