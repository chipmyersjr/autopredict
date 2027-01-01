import { expect, test, type Page } from '@playwright/test'
import type { EloTrainingJob, EloVersion } from '../src/api/strategies'
import { basketballId, basketballStrategies, basketballVersion, footballId, footballVersion } from './support/basketball'

const elo = { id: 'elo', name: 'Elo Rating', type: 'elo', is_active: true, config: null }
const settings = { start_season: 2014, k: 20, home_advantage: 60, carry: 0.75 }
const coverage = { games: 3, teams: 2, line_games: 0, pregame_line_games: 0, priced_pregame_games: 0 }
const emptyScores = { games: 0, accuracy: null, brier: null, calibration: [] }
const split = (day: string) => ({ ...coverage, start_day: day, end_day: day })
function version(n: number, stale = false): EloVersion {
  const cutoff = `2026-12-0${n}T18:00:00Z`
  const lined = n === 1 ? emptyScores : { games: 2, accuracy: 0, brier: 0.25, calibration: [
    { lower: 0.5, upper: 0.6, games: 2, mean_probability: 0.5, observed_rate: 0 },
  ] }
  const testCoverage = { ...coverage, line_games: lined.games }
  const modelMetrics = {
    margin_mae: n,
    win: { games: 3, accuracy: 1, brier: 0.031, calibration: [
      { lower: 0.8, upper: 0.9, games: 3, mean_probability: 0.825, observed_rate: 1 },
    ] },
    ats: lined,
    market_comparison: { games: lined.games, margin_mae: n === 1 ? null : 1, win_accuracy: n === 1 ? null : 1 },
    roi: { bets: 0, realized_roi: null, expected_roi: null },
  }
  return {
    id: `v${n}`, version_number: n, strategy_id: elo.id, stale, description: 'Score-aware Elo training',
    parent_version_id: n > 1 ? `v${n - 1}` : null, reflection_id: null, created_at: cutoff,
    config: {
      league: 'ncaab', start_season: 2014, rating_adjustment: 'margin_of_victory',
      parameters: { k: n === 1 ? 20 : 25, home_advantage: 60, carry: 0.75 },
      cutoff, coverage: { ...testCoverage, games: 9, candidates: 14 },
      splits: { training: split('2026-11-01'), calibration: split('2026-11-09'), test: { ...split('2026-11-15'), ...testCoverage } },
      metrics: {
        mov: modelMetrics,
        win_loss: modelMetrics,
        market: {
          spread_implied_margin: { games: lined.games, margin_mae: n === 1 ? null : 2, favorite_win_accuracy: lined.accuracy },
          even_probability_ats: lined,
        },
      },
    },
  }
}

async function fixture(page: Page, options: { basketball?: boolean; versions?: EloVersion[] } = {}) {
  const server = { job: null as EloTrainingJob | null, versions: options.versions ?? [], posts: 0, polls: 0 }
  if (options.basketball !== false) await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  await page.route('**/api/strategies', route => route.fulfill({ json: [...basketballStrategies, elo] }))
  await page.route('**/api/strategies/elo', route => route.fulfill({
    json: { ...elo, latest_training_job_id: server.job?.job_id ?? null, latest_training_status: server.job?.status ?? null },
  }))
  await page.route('**/api/strategies/elo/configurations', route => route.fulfill({ json: server.versions }))
  await page.route('**/api/strategies/elo/training', async route => {
    expect(route.request().method()).toBe('POST')
    server.posts++
    const body = route.request().postDataJSON()
    expect(body).toMatchObject({ league: 'ncaab', request_id: expect.stringMatching(/^[\da-f-]{36}$/) })
    const { league: _league, request_id: _requestId, ...requested } = body
    server.job = { job_id: 'job', status: 'queued', settings: requested, version_id: null, error: null, message: null }
    await route.fulfill({ status: 202, json: server.job })
  })
  await page.route('**/api/strategies/elo/training/job', route => {
    server.polls++
    return route.fulfill({ json: server.job })
  })
  await page.goto('/#/strategies')
  await selectElo(page)
  return server
}

async function selectElo(page: Page) {
  await page.getByLabel('Strategy', { exact: true }).selectOption(elo.id)
}

test('untrained Elo reattaches to a queued job after reload and explains insufficient data', async ({ page }) => {
  const server = await fixture(page)
  await expect(page.getByRole('heading', { name: 'Not trained' })).toBeVisible()
  await expect(page.getByLabel('Training start season')).toHaveValue('2014')
  await expect(page.getByLabel('K-factor')).toHaveValue('20')
  await expect(page.getByLabel('Home advantage (Elo points)')).toHaveValue('60')
  await expect(page.getByLabel('Season carryover (0–1)')).toHaveValue('0.75')
  await page.getByLabel('Training start season').fill('2024')
  await page.getByLabel('Home advantage (Elo points)').fill('0')
  await page.getByRole('button', { name: 'Train Model', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Training…' })).toBeDisabled()
  expect(server.job?.settings).toEqual({ ...settings, start_season: 2024, home_advantage: 0 })
  await page.reload()
  await selectElo(page)
  await expect(page.getByText('Training queued.')).toBeVisible()
  await expect(page.getByLabel('Training start season')).toHaveValue('2024')
  server.job = { ...server.job!, status: 'running' }
  await expect(page.getByText('Training in progress.')).toBeVisible()
  server.job = { ...server.job, status: 'failed', error: 'insufficient_data',
    message: 'Import more varied eligible Division I finals across distinct game days and retry.' }
  await expect(page.getByRole('alert')).toContainText('Import more varied eligible Division I finals')
  await expect(page.getByRole('link', { name: 'Open Data Management' })).toHaveAttribute('href', '#/data-management')
  await expect(page.getByRole('button', { name: 'Train Model', exact: true })).toBeEnabled()
  await expect(page.getByRole('heading', { name: 'Not trained' })).toBeVisible()
  expect(server.posts).toBe(1)
})

test('failed retraining retains the stale artifact and publication refreshes immutable history', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const server = await fixture(page, { versions: [version(1, true)] })
  await expect(page.getByText('Stale. Eligible results have changed since training.', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Retrain Model' }).click()
  await expect(page.getByRole('button', { name: 'Training…' })).toBeDisabled()
  server.job = { ...server.job!, status: 'failed', error: 'publication_failed',
    message: 'The trained model could not be published. Check worker diagnostics and retry.' }
  await expect(page.getByRole('alert')).toContainText('v1 remains the latest model.')
  await expect(page.getByRole('heading', { name: 'v1 model report' })).toBeVisible()
  await page.getByLabel('K-factor').fill('25')
  await page.getByRole('button', { name: 'Retrain Model' }).click()
  await expect(page.getByRole('button', { name: 'Training…' })).toBeDisabled()
  server.versions = [version(2), version(1, true)]
  server.job = { ...server.job!, status: 'completed', version_id: 'v2' }
  await expect(page.getByRole('heading', { name: 'v2 model report' })).toBeVisible()
  await expect(page.getByText(/K-factor 25/)).toBeVisible()
  const report = page.getByRole('region', { name: 'v2 model report' })
  await expect(report.locator('dd').filter({ hasText: /^0\.0%$/ })).toBeVisible()
  await page.getByRole('button', { name: 'Version History' }).click()
  await expect(page.getByRole('button', { name: 'View v2' })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: 'View v1' }).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'v1 model report' })).toBeVisible()
  const older = page.getByRole('region', { name: 'v1 model report' })
  await expect(older.locator('dd').filter({ hasText: /^Unavailable$/ })).toHaveCount(2)
  await expect(older.getByText(/K-factor 20/)).toBeVisible()
  await older.getByText('Holdout test metrics', { exact: true }).click()
  await expect(older.getByRole('row', { name: 'Decisive spread games 0 0' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(server.posts).toBe(2)
})

test('unsupported league explains compatibility and the shared catalog still opens Random and both Agents', async ({ page }) => {
  const server = await fixture(page, { basketball: false })
  await expect(page.getByText(/Only NCAA Basketball supports Elo Rating/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Train Model' })).toHaveCount(0)
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await expect(page.getByRole('button', { name: 'Train Model' })).toBeEnabled()
  expect(server.posts).toBe(0)

  const random = basketballStrategies.find(strategy => strategy.type === 'random')!
  const randomVersion = { ...footballVersion, strategy_id: random.id, config: {} }
  await page.route('**/api/strategies/*/{configurations,versions}', route => {
    const url = route.request().url()
    if (url.includes('/elo/')) return route.fallback()
    return route.fulfill({ json: [url.includes(basketballId) ? basketballVersion() :
      url.includes(footballId) ? footballVersion : randomVersion] })
  })
  const picker = page.getByLabel('Strategy', { exact: true })
  await picker.selectOption(random.id)
  await expect(page.getByText('Random has no prediction or reflection settings.')).toBeVisible()
  for (const id of [footballId, basketballId]) {
    await picker.selectOption(id)
    await expect(page.getByLabel('Model', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Reflections' })).toBeVisible()
  }
})
