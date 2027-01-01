import { test, expect } from '@playwright/test'
import { finalize } from './support/guided'
import type { AgentConfig } from '../src/api/strategies'
import { basketballId, basketballStrategies, basketballVersion, footballId, footballVersion } from './support/basketball'

const strategyId = '40000000-0000-4000-8000-000000000001'
const otherId = '40000000-0000-4000-8000-000000000002'
const gameId = '10000000-0000-4000-8000-000000000001'
const runId = '60000000-0000-4000-8000-000000000001'
const config: AgentConfig = {
  model: 'local-double', temperature: 0.2, max_searches_per_game: 3, max_searches_per_run: null,
  min_confidence: 60, max_iterations: 10,
  system_prompt: { role: 'Role', research: 'Research', evidence: 'Evidence', prediction: 'Prediction', confidence: 'Confidence', reasoning: 'Reasoning' },
  prompt_assembly_revision: 'sections-v1', probability_contract_revision: 'decisive-spread-v1',
  reflection_model: 'local-double', reflection_temperature: 0.2, reflection_prompt: 'Review',
}
const version = (n: number, strategy = strategyId) => ({
  id: `80000000-0000-4000-8000-00000000000${n}`, strategy_id: strategy,
  version_number: n, description: `Configuration ${n}`, config, parent_version_id: null,
  reflection_id: null, created_at: '2026-11-29T00:00:00Z',
})
const game = { id: gameId, season: 2099, week: 5, home_team: 'USC', away_team: 'UCLA', start_time: '2099-10-02T19:00:00Z', status: 'scheduled', home_score: null, away_score: null,
  markets: [{ id: 'market', type: 'spread', status: 'active', selections: [
    { id: 'home', side: 'USC', line: '-3.5', price: '1.9', is_active: true },
    { id: 'away', side: 'UCLA', line: '3.5', price: '1.9', is_active: true },
  ] }] }
test.beforeEach(async ({ page }) => {
  await page.route('**/api/games?window=current', r => r.fulfill({ json: [game] }))
  await page.route('**/api/strategies', r => r.fulfill({ json: [
    { id: strategyId, name: 'Expert', type: 'agent', is_active: true },
    { id: otherId, name: 'Other', type: 'random', is_active: true },
  ] }))
  await page.route('**/api/strategies/*/configurations', r => r.fulfill({ json: r.request().url().includes(otherId) ? [{ ...version(3, otherId), config: {} }] : [version(1), version(2)] }))
})

test('latest defaults, historical selection stays pinned across new saves and uncertain replay', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await page.getByRole('radio', { name: 'Expert' }).check()
  await expect(page.getByLabel('Strategy version')).toHaveValue(version(2).id)
  await page.getByLabel('Strategy version').selectOption(version(1).id)
  await page.getByRole('button', { name: 'Continue to Games' }).click()
  await page.getByRole('button', { name: 'Continue to Finalize' }).click()
  const review = page.getByRole('region', { name: 'Finalize Run' })
  await expect(review).toContainText('v1 — Configuration 1')
  await expect(review).toContainText('3 (derived from 1 selected games)')
  await expect(review).toContainText('local-double')
  // A save elsewhere must never re-resolve the already reviewed selection.
  await page.route(`**/api/strategies/${strategyId}/configurations`, r => r.fulfill({ json: [version(4), version(2), version(1)] }))
  const sent: { key: string; body: unknown }[] = []
  await page.route('**/api/runs', async r => {
    sent.push({ key: r.request().headers()['idempotency-key'], body: r.request().postDataJSON() })
    await r.abort('failed')
  })
  await page.getByRole('button', { name: 'Create Run', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Creation may have succeeded')
  expect(sent[0].body).toMatchObject({ strategy_version_id: version(1).id })
  await page.reload()
  await expect(page.getByText('Saved strategy:', { exact: false })).toContainText(version(1).id)
  await page.getByRole('button', { name: 'Retry creation' }).click()
  await expect.poll(() => sent.length).toBe(2)
  expect(sent[1]).toEqual(sent[0])
})

test('switch clears incompatible pin and late responses cannot replace the new strategy', async ({ page }) => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let requested = false
  await page.route(`**/api/strategies/${strategyId}/configurations`, async r => {
    requested = true; await gate
    await r.fulfill({ json: [version(2)] }).catch(() => {})
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await page.getByRole('radio', { name: 'Expert' }).check()
  await expect.poll(() => requested).toBe(true)
  await expect(page.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
  await page.getByRole('radio', { name: 'Other' }).check()
  await expect(page.getByLabel('Strategy version')).toHaveValue(version(3).id)
  release()
  await expect(page.getByLabel('Strategy version')).toHaveValue(version(3).id)
  await page.getByRole('button', { name: 'Continue to Games' }).click()
  await page.getByRole('button', { name: 'Continue to Finalize' }).click()
  await expect(page.getByRole('region', { name: 'Finalize Run' })).toContainText('Random baseline')
})

test('version failures and empty histories block creation and retry', async ({ page }) => {
  await page.route(`**/api/strategies/${strategyId}/configurations`, r => r.fulfill({ status: 503 }))
  await page.goto('/')
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await page.getByRole('radio', { name: 'Expert' }).check()
  await expect(page.getByRole('alert')).toContainText('Versions couldn’t be loaded')
  await expect(page.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
  await page.route(`**/api/strategies/${strategyId}/configurations`, r => r.fulfill({ json: [] }))
  await page.getByRole('button', { name: 'Retry versions' }).click()
  await expect(page.getByText('No saved versions available.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
})

for (const legacy of [false, true]) test(`history and reopened detail use ${legacy ? 'legacy label' : 'saved provenance'}`, async ({ page }) => {
  const run = { id: runId, strategy_id: strategyId, strategy_version_id: legacy ? null : version(1).id,
    strategy_version: legacy ? null : version(1), name: 'Pinned simulation', status: 'open', execution_status: 'queued',
    start_time: '2026-11-29T00:00:00Z', game_ids: [gameId], skipped_games: [], bet_count: 0 }
  await page.route('**/api/runs', r => r.fulfill({ json: [run] }))
  await page.route(`**/api/runs/${runId}`, r => r.fulfill({ json: run }))
  await page.route(`**/api/runs/${runId}/bets`, r => r.fulfill({ json: [] }))
  await page.route(`**/api/runs/${runId}/execution`, r => r.fulfill({ status: 503 }))
  await page.goto('/#/runs')
  const label = legacy ? 'Legacy / unknown' : 'v1 — Configuration 1'
  const historyRow = page.getByRole('row', { name: /Pinned simulation/ })
  await expect(historyRow.getByRole('cell', { name: legacy ? /Legacy \/ unknown$/ : /v1$/ })).toBeVisible()
  await page.getByRole('link', { name: 'Pinned simulation' }).click()
  await expect(page.getByRole('region', { name: 'Run summary' })).toContainText(label)
  await page.reload()
  await expect(page.getByRole('region', { name: 'Run summary' })).toContainText(label)
})

test('default latest is submitted explicitly', async ({ page }) => {
  await page.route('**/api/runs', async r => {
    expect(r.request().postDataJSON().strategy_version_id).toBe(version(2).id)
    await r.fulfill({ status: 422, json: {} })
  })
  await page.goto('/')
  await finalize(page, 'Expert')
  await page.getByRole('button', { name: 'Create Run', exact: true }).click()
  await expect(page.getByRole('alert')).toBeVisible()
})

test('switching to basketball clears football content and ignores a late football version response', async ({ page }) => {
  await page.route('**/api/strategies', r => r.fulfill({ json: basketballStrategies }))
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let requested = false
  await page.route(`**/api/strategies/${footballId}/configurations`, async r => {
    requested = true
    await gate
    await r.fulfill({ json: [footballVersion] }).catch(() => {})
  })
  await page.route(`**/api/strategies/${basketballId}/configurations`, r => r.fulfill({ json: [basketballVersion(2), basketballVersion()] }))
  await page.goto('/')
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await page.getByRole('radio', { name: 'FootballAnalysisExpert' }).check()
  await expect.poll(() => requested).toBe(true)
  await expect(page.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
  await page.getByRole('radio', { name: 'BasketballExpert' }).check()
  await expect(page.getByLabel('Strategy version')).toHaveValue(basketballVersion(2).id)
  await page.getByLabel('Strategy version').selectOption(basketballVersion().id)
  release()
  await expect(page.getByLabel('Strategy version')).toHaveValue(basketballVersion().id)
  await page.getByRole('button', { name: 'Continue to Games' }).click()
  await page.getByRole('button', { name: 'Continue to Finalize' }).click()
  const review = page.getByRole('region', { name: 'Finalize Run' })
  await expect(review).toContainText('BasketballExpert')
  await expect(review).toContainText('v1 — Basketball configuration 1')
  await expect(review).toContainText('controlled-local-model')
  await expect(review).not.toContainText('Football baseline')
})
