import { test, expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { basketballConfig, basketballId, basketballStrategies, basketballVersion, footballId, footballVersion } from './support/basketball'

const snapshot = { selected_count: 29, cumulative: { count: 74 }, historical_provenance: 'pinned', reflection_model: 'local-review-double', reflection_temperature: 0.4, reflection_prompt: 'Review saved evidence only' }
const job = (status = 'queued', count = 29) => ({ id: 'job-1', strategy_id: 'agent', source_run_id: 'run-29', base_version_id: 'v1', status, attempts: 1, created_at: '2026-11-29T00:00:00Z', error: null, stale: false, snapshot: { ...snapshot, selected_count: count } })

async function open(page: Page) {
  await page.goto('/#/strategies')
  await page.getByLabel('Strategy', { exact: true }).selectOption('agent')
  await page.getByRole('button', { name: 'Reflections', exact: true }).click()
  await expect(page.getByLabel('Completed Run')).toBeVisible()
}

test.beforeEach(async ({ page }) => {
  await page.route('**/api/runs?league=ncaab', r => r.fulfill({ json: [] }))
  await page.route('**/api/strategies', r => r.fulfill({ json: [{ id: 'agent', name: 'Expert', type: 'agent', is_active: true }] }))
  await page.route('**/api/strategies/agent/{versions,configurations}', r => r.fulfill({ json: [{ id: 'v1', version_number: 1, description: 'Frozen baseline', config: {
    model: 'local-prediction-double', temperature: 0.2, max_searches_per_game: 0, max_searches_per_run: 0, min_confidence: 0, max_iterations: 10,
    system_prompt: { role: 'Role', research: 'Research', evidence: 'Evidence', prediction: 'Prediction', confidence: 'Confidence', reasoning: 'Reasoning' },
    reflection_model: snapshot.reflection_model, reflection_temperature: snapshot.reflection_temperature, reflection_prompt: snapshot.reflection_prompt,
  } }] }))
  await page.route('**/api/runs', r => r.fulfill({ json: [0, 29, 30].map(n => ({ id: `run-${n}`, name: `Sample ${n}`, strategy_id: 'agent', strategy_version_id: 'v1', execution_status: 'completed' })) }))
  await page.route('**/api/runs/*/evaluation?*', r => {
    const url = new URL(r.request().url())
    const count = Number(url.pathname.split('/').at(-2)?.split('-')[1])
    const offset = Number(url.searchParams.get('offset'))
    return r.fulfill({ json: { total: count, rows: Array.from({ length: Math.min(20, count - offset) }, () => ({ reasoning: 'Saved reasoning', outcome: 'won' })) } })
  })
  await page.route('**/api/strategies/agent/reflections?*', r => r.fulfill({ json: [] }))
  await page.route('**/api/reflections/job-1', r => r.fulfill({ json: job('completed') }))
})

test('failed completed Runs load preserves history and retries independently', async ({page}) => {
  await page.route('**/api/runs', route => route.fulfill({status:503,json:{}}))
  await open(page)
  await expect(page.getByText('No completed Runs available.')).toHaveCount(0)
  await expect(page.getByText('No saved reflections.')).toBeVisible()
  await page.route('**/api/runs', route => route.fulfill({json:[]}))
  await page.getByRole('button',{name:'Retry completed Runs'}).click()
  await expect(page.getByText('No completed Runs available.')).toBeVisible()
})

for (const count of [0, 29, 30]) test(`eligible sample ${count} has the correct warning and permits launch`, async ({ page }) => {
  await open(page)
  await page.getByLabel('Completed Run').selectOption(`run-${count}`)
  await expect(page.getByText(`Selected-run eligible predictions: ${count}`, { exact: true })).toBeVisible()
  await expect(page.getByText('Small sample warning:', { exact: true })).toHaveCount(count < 30 ? 1 : 0)
  await expect(page.getByText(/Model: local-review-double/)).toBeVisible()
  await expect(page.getByLabel('Completed Run').locator('option:checked')).toContainText('v1 — Frozen baseline')
  await page.route('**/api/strategies/agent/reflections', async r => {
    expect(r.request().postDataJSON()).toEqual({ source_run_id: `run-${count}`, review_base_version_id: 'v1' })
    expect(r.request().headers()['idempotency-key']).toBeTruthy()
    await r.fulfill({ status: 202, json: job('completed', count) })
  })
  await page.route('**/api/reflections/job-1', r => r.fulfill({ json: job('completed', count) }))
  await page.getByRole('button', { name: 'Launch reflection', exact: true }).click()
  const saved = page.getByRole('article', { name: 'Saved reflection' })
  await expect(saved.getByText('Cumulative eligible predictions: 74')).toBeVisible()
  await expect(saved.getByText(`Selected-run eligible predictions: ${count}`, { exact: true })).toBeVisible()
  if (!count) await expect(saved.getByText('No eligible saved evidence. No changes proposed.')).toBeVisible()
})

test('uncertain delivery survives navigation and replays the original key', async ({ page }) => {
  let keys: string[] = []
  await page.route('**/api/strategies/agent/reflections', async r => {
    keys.push(r.request().headers()['idempotency-key'])
    if (keys.length === 1) return r.abort()
    return r.fulfill({ status: 202, json: job() })
  })
  await open(page)
  await page.getByLabel('Completed Run').selectOption('run-29')
  await expect(page.getByRole('button', { name: 'Launch reflection', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: 'Launch reflection', exact: true }).dblclick()
  await expect(page.getByRole('button', { name: 'Retry saved submission' })).toBeEnabled()
  await page.getByRole('button', { name: 'Configuration' }).click()
  await page.getByRole('button', { name: 'Reflections', exact: true }).click()
  await page.getByRole('button', { name: 'Retry saved submission' }).click()
  await expect(page.getByRole('article')).toContainText('Status: completed')
  expect(keys).toHaveLength(2)
  expect(keys[1]).toBe(keys[0])
})

test('history reopening polls queued and running jobs without posting, then recovers a failed job', async ({ page }) => {
  let reads = 0, posts = 0
  await page.route('**/api/strategies/agent/reflections?*', r => r.fulfill({ json: [job()] }))
  await page.route('**/api/reflections/job-1', r => r.fulfill({ json: { ...job(++reads === 1 ? 'running' : 'failed'), error: 'Controlled model failure' } }))
  await page.route('**/api/strategies/agent/reflections', r => { posts++; return r.fulfill({ status: 202, json: job('completed') }) })
  await open(page)
  await page.getByRole('button', { name: 'Open reflection job-1' }).click()
  await expect(page.getByRole('article')).toContainText('Status: running')
  await page.getByRole('button', { name: 'Configuration' }).click()
  await page.getByRole('button', { name: 'Reflections', exact: true }).click()
  await page.getByRole('button', { name: 'Open reflection job-1' }).click()
  await expect(page.getByRole('article')).toContainText('Controlled model failure')
  expect(posts).toBe(0)
  await page.route('**/api/reflections/job-1', r => r.fulfill({ json: job('completed') }))
  await page.getByRole('button', { name: 'Retry failed reflection as new job' }).click()
  await expect(page.getByRole('article')).toContainText('Status: completed')
  expect(posts).toBe(1)
})

test('unavailable evidence and job status retry independently', async ({ page }) => {
  await page.route('**/api/runs/run-29/evaluation?*', r => r.fulfill({ status: 404, json: {} }))
  await page.route('**/api/strategies/agent/reflections?*', r => r.fulfill({ json: [job()] }))
  await page.route('**/api/reflections/job-1', r => r.fulfill({ status: 404, json: {} }))
  await open(page)
  await page.getByLabel('Completed Run').selectOption('run-29')
  await expect(page.getByText('Selected-run eligible predictions: Unavailable')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Launch reflection', exact: true })).toBeDisabled()
  await page.route('**/api/runs/run-29/evaluation?*', r => r.fulfill({ json: { total: 0, rows: [] } }))
  await page.getByRole('button', { name: 'Retry eligible evidence' }).click()
  await expect(page.getByText('Selected-run eligible predictions: 0', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Open reflection job-1' }).click()
  await expect(page.getByRole('article')).toContainText('Saved reflection evidence is unavailable')
  await page.route('**/api/reflections/job-1', r => r.fulfill({ json: job('completed') }))
  await page.getByRole('button', { name: 'Retry job status' }).click()
  await expect(page.getByRole('article')).toContainText('Status: completed')
})

test('late evidence from a previously selected Run cannot replace the current count', async ({ page }) => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let started!: () => void
  const requested = new Promise<void>(resolve => { started = resolve })
  await page.route('**/api/runs/run-29/evaluation?*', async r => {
    started()
    await gate
    await r.fulfill({ json: { total: 1, rows: [{ reasoning: 'Old evidence', outcome: 'won' }] } }).catch(() => {})
  })
  await open(page)
  await page.getByLabel('Completed Run').selectOption('run-29')
  await requested
  await page.getByLabel('Completed Run').selectOption('run-30')
  await expect(page.getByText('Selected-run eligible predictions: 30', { exact: true })).toBeVisible()
  release()
  await expect(page.getByText('Selected-run eligible predictions: 30', { exact: true })).toBeVisible()
  await expect(page.getByText('Small sample warning:', { exact: true })).toHaveCount(0)
})

const reviewJob = () => ({ ...job('completed'), result: {
  themes: [{ name: 'Availability', aliases: ['Injury status'], evidence: [{ prediction_id: 'p1', excerpt: 'Saved evidence' }] }],
  findings: [{ group: 'research_efficiency', explanation: 'Repeated queries are a heuristic finding.', evidence: [{ prediction_id: 'p1', excerpt: 'Saved evidence' }] }],
  replacements: ['research', 'confidence'].map(section => ({ section, original_hash: 'a'.repeat(64), replacement: `Revised ${section}`, explanation: 'Targeted guidance', expected_effect: 'Better evidence', uncertainty: 'Small sample', evidence: [{ prediction_id: 'p1', excerpt: 'Saved evidence' }] })),
}, snapshot: { ...snapshot, base_prompt: { research: 'Research', confidence: 'Confidence' }, observations: [{ prediction_id: 'p1', run_game_id: 'g1', reasoning: 'Saved evidence', confidence: 80, outcome: 'lost', contract: 'decisive-spread-v1' }], searches: [], cumulative: { count: 74, themes: [] } } })

async function openReview(page: Page) {
  await page.route('**/api/strategies/agent/reflections?*', r => r.fulfill({ json: [reviewJob()] }))
  await page.route('**/api/reflections/job-1', r => r.fulfill({ json: reviewJob() }))
  await open(page)
  await page.getByRole('button', { name: 'Open reflection job-1' }).click()
  await expect(page.getByLabel('Replacement for research')).toBeVisible()
}

test('partial approval requires real edits and description, and replays unchanged after uncertain delivery', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await openReview(page)
  const approve = page.getByRole('button', { name: 'Approve selected changes' })
  await expect(approve).toBeDisabled()
  await page.getByLabel('Accept research change').focus()
  await page.keyboard.press('Space')
  await expect(approve).toBeDisabled()
  await page.getByLabel('New version description').fill('Reviewed research')
  await page.getByLabel('Replacement for research').fill('Research')
  await expect(approve).toBeDisabled()
  await page.getByLabel('Replacement for research').fill('Edited targeted research')
  await expect(approve).toBeEnabled()
  const bodies: unknown[] = []
  await page.route('**/api/reflections/job-1/approve', r => {
    const body = r.request().postDataJSON()
    bodies.push(body)
    if (bodies.length === 1) return r.abort()
    return r.fulfill({ json: { ...reviewJob(), approval_version_id: 'v2', review: { action: 'approved', selected_changes: body, created_at: 'now' } } })
  })
  await approve.click()
  await page.getByRole('button', { name: 'Retry saved decision' }).click()
  await expect(page.getByText(/Resulting version: v2/)).toBeVisible()
  expect(bodies).toHaveLength(2)
  expect(bodies[0]).toEqual(bodies[1])
  expect(bodies[0]).toEqual({ description: 'Reviewed research', expected_latest_id: 'v1', selected_replacements: [{ section: 'research', original_hash: 'a'.repeat(64), replacement: 'Edited targeted research' }] })
  const confidenceSection = page.getByRole('group', { name: 'confidence section', exact: true })
  await expect(confidenceSection.locator('pre').filter({ hasText: /^Revised confidence$/ })).toBeVisible()
  await expect(confidenceSection.getByRole('textbox', { name: 'Replacement for confidence', exact: true })).toHaveValue('Revised confidence')
  await expect(confidenceSection.getByRole('checkbox', { name: 'Accept confidence change', exact: true })).not.toBeChecked()
})

test('stale evidence retains edits and explicitly generates a new candidate', async ({ page }) => {
  await openReview(page)
  await page.getByLabel('Accept research change').check()
  await page.getByLabel('Replacement for research').fill('Preserved custom guidance')
  await page.getByLabel('New version description').fill('Candidate')
  await page.route('**/api/reflections/job-1/approve', r => r.fulfill({ status: 409, json: {} }))
  await page.getByRole('button', { name: 'Approve selected changes' }).click()
  await expect(page.getByText(/This review is stale/)).toBeVisible()
  await expect(page.getByLabel('Replacement for research')).toHaveValue('Preserved custom guidance')
  await expect(page.getByRole('button', { name: 'Approve selected changes' })).toBeDisabled()
  await page.route('**/api/strategies/agent/reflections', r => {
    expect(r.request().postDataJSON()).toEqual({ source_run_id: 'run-29', review_base_version_id: 'v1' })
    return r.fulfill({ json: { ...job(), id: 'fresh' } })
  })
  await page.route('**/api/reflections/fresh', r => r.fulfill({ json: { ...job(), id: 'fresh' } }))
  await page.getByRole('button', { name: 'Launch fresh candidate against latest version' }).click()
  await expect(page.getByRole('article')).toContainText('Reflection fresh')
})

test('whole rejection and no-change findings remain visible when revisiting', async ({ page }) => {
  await openReview(page)
  await page.getByRole('button', { name: 'Reject research change', exact: true }).click()
  await page.getByLabel('Rejection reason').fill('Insufficient evidence')
  const rejected = { ...reviewJob(), review: { action: 'rejected', selected_changes: { reason: 'Insufficient evidence' }, created_at: 'now' } }
  await page.route('**/api/reflections/job-1/reject', r => {
    expect(r.request().postDataJSON()).toEqual({ reason: 'Insufficient evidence' })
    return r.fulfill({ json: rejected })
  })
  await page.getByRole('button', { name: 'Reject whole candidate' }).click()
  await expect(page.getByText('Review rejected · now')).toBeVisible()
  await page.route('**/api/reflections/job-1', r => r.fulfill({ json: rejected }))
  await page.getByRole('button', { name: 'Open reflection job-1' }).click()
  await expect(page.getByText('Review rejected · now')).toBeVisible()
  await expect(page.getByText('No finding or change proposed.').first()).toBeVisible()
  await page.getByText('Saved forecast p1', { exact: true }).first().click()
  await expect(page.getByText(/Brier: 0.640/).first()).toBeVisible()
})

for (const width of [390, 1280]) test(`basketball reflection review stays scoped when switching agents at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 })
  const saved = { ...reviewJob(), id: 'basketball-job', strategy_id: basketballId,
    source_run_id: 'basketball-run', base_version_id: basketballVersion().id,
    snapshot: { ...reviewJob().snapshot, reflection_model: basketballConfig.reflection_model,
      base_prompt: { research: basketballConfig.system_prompt.research, confidence: basketballConfig.system_prompt.confidence } },
  }
  await page.route('**/api/strategies', r => r.fulfill({ json: basketballStrategies }))
  await page.route('**/api/strategies/*/{versions,configurations}', r => r.fulfill({ json:
    r.request().url().includes(basketballId) ? [basketballVersion()] : [footballVersion],
  }))
  await page.route('**/api/runs', r => r.fulfill({ json: [
    { id: 'football-run', name: 'Football evidence', strategy_id: footballId, strategy_version_id: footballVersion.id, execution_status: 'completed' },
  ] }))
  await page.route('**/api/runs?league=ncaab', r => r.fulfill({ json: [
    { id: 'basketball-run', name: 'Basketball evidence', strategy_id: basketballId, strategy_version_id: basketballVersion().id, execution_status: 'completed' },
    { id: 'unfinished-basketball-run', strategy_id: basketballId, execution_status: 'running' },
  ] }))
  await page.route(`**/api/strategies/${basketballId}/reflections?*`, r => r.fulfill({ json: [saved] }))
  await page.route(`**/api/strategies/${footballId}/reflections?*`, r => r.fulfill({ json: [] }))
  await page.route('**/api/reflections/basketball-job', r => r.fulfill({ json: saved }))
  await page.goto('/#/strategies')
  const picker = page.getByLabel('Strategy', { exact: true })
  await picker.selectOption(basketballId)
  await page.getByRole('button', { name: 'Reflections', exact: true }).click()
  await expect(page.getByLabel('Completed Run').locator('option')).toHaveText(['Choose a completed Run', 'Basketball evidence · v1 — Basketball configuration 1'])
  await page.getByRole('button', { name: 'Open reflection basketball-job' }).click()
  await expect(page.getByRole('article', { name: 'Saved reflection' })).toContainText('controlled-reflection-model')
  await expect(page.getByRole('group', { name: 'research section', exact: true })).toContainText(basketballConfig.system_prompt.research)
  await page.getByLabel('Accept research change').focus()
  await page.keyboard.press('Space')
  await page.getByLabel('Replacement for research').fill('Review basketball rotation and pace evidence')
  await page.getByLabel('New version description').fill('Reviewed basketball research')
  let approvals = 0
  await page.route('**/api/reflections/basketball-job/approve', r => {
    approvals++
    expect(r.request().postDataJSON()).toEqual({ description: 'Reviewed basketball research', expected_latest_id: basketballVersion().id,
      selected_replacements: [{ section: 'research', original_hash: 'a'.repeat(64), replacement: 'Review basketball rotation and pace evidence' }] })
    return r.fulfill({ json: { ...saved, approval_version_id: basketballVersion(2).id,
      review: { action: 'approved', selected_changes: r.request().postDataJSON(), created_at: 'now' } } })
  })
  await page.getByRole('button', { name: 'Approve selected changes' }).click()
  await expect(page.getByText(`Resulting version: ${basketballVersion(2).id}`, { exact: false })).toBeVisible()
  await picker.selectOption(footballId)
  await page.getByRole('button', { name: 'Reflections', exact: true }).click()
  await expect(page.getByLabel('Completed Run').locator('option')).toHaveText(['Choose a completed Run', 'Football evidence · v1 — Football baseline'])
  await expect(page.getByText('No saved reflections.')).toBeVisible()
  await expect(page.getByRole('article', { name: 'Saved reflection' })).toHaveCount(0)
  expect(approvals).toBe(1)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
