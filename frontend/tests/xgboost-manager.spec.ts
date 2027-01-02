import { expect, test, type Page } from '@playwright/test'
import type { XGBoostTrainingJob, XGBoostVersion } from '../src/api/strategies'

const strategy = { id: 'xgboost', name: 'XGBoost', type: 'xgboost', config: null, is_active: true }
const paths = '**/api/strategies/xgboost'

function version(n: number): XGBoostVersion {
  const cutoff = `2026-12-0${n}T18:00:00Z`
  return {
    id: `v${n}`, version_number: n, strategy_id: strategy.id, description: 'XGBoost margin model training',
    parent_version_id: n > 1 ? `v${n - 1}` : null, reflection_id: null, created_at: cutoff,
    config: {
      cutoff, splits: { training: { games: 42 + n }, validation: { games: 18 }, test: { games: 8 } },
      metrics: { validation_mae: 10 - n / 2, test_mae: 12 - n / 2 },
    },
  }
}

async function fixture(page: Page, versions: XGBoostVersion[] = []) {
  const server = { versions, job: null as XGBoostTrainingJob | null, posts: 0, cancels: 0 }
  await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  await page.route('**/api/strategies', route => route.fulfill({ json: [strategy] }))
  await page.route(paths, route => route.fulfill({
    json: { ...strategy, latest_training_job_id: server.job?.job_id ?? null },
  }))
  await page.route(`${paths}/configurations`, route => route.fulfill({ json: server.versions }))
  await page.route(`${paths}/training`, async route => {
    expect(route.request().method()).toBe('POST')
    expect(route.request().postDataJSON()).toEqual({
      league: 'ncaab', request_id: expect.stringMatching(/^[\da-f-]{36}$/),
    })
    server.job = { job_id: `job-${++server.posts}`, status: 'queued', version_id: null, error: null, message: null }
    await route.fulfill({ status: 202, json: server.job })
  })
  await page.route(`${paths}/training/job-*`, route => route.fulfill({ json: server.job }))
  await page.route(`${paths}/training/job-*/cancel`, async route => {
    expect(route.request().method()).toBe('POST')
    server.cancels++
    server.job = { ...server.job!, status: 'cancelled' }
    await route.fulfill({ json: server.job })
  })
  await page.goto('/#/strategies')
  await selectXGBoost(page)
  return server
}

function selectXGBoost(page: Page) {
  return page.getByLabel('Strategy', { exact: true }).selectOption(strategy.id)
}

test('untrained XGBoost restores a training job and cancels it from history', async ({ page }) => {
  const server = await fixture(page)
  await expect(page.getByRole('heading', { name: 'Not trained' })).toBeVisible()
  await expect(page.getByRole('link', { name: /Sync historical results/ })).toHaveAttribute('href', '#/data-management')
  await expect(page.getByRole('spinbutton')).toHaveCount(0)
  await expect(page.getByRole('textbox')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Reflections' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Train Model', exact: true }).click()
  await expect(page.getByText('Training queued.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Training…' })).toBeDisabled()
  await page.reload()
  await selectXGBoost(page)
  await expect(page.getByText('Training queued.')).toBeVisible()
  server.job = { ...server.job!, status: 'running' }
  await expect(page.getByText('Training in progress.')).toBeVisible()
  await page.getByRole('button', { name: 'Version History' }).click()
  await page.getByRole('button', { name: 'Cancel training' }).click()
  await expect(page.getByText('Training cancelled.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Not trained' })).toBeVisible()
  await page.getByRole('button', { name: 'Configuration' }).click()
  await expect(page.getByRole('button', { name: 'Train Model', exact: true })).toBeEnabled()
  expect(server.posts).toBe(1)
  expect(server.cancels).toBe(1)
})

test('failed retraining preserves latest and successful retraining refreshes responsive history', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const server = await fixture(page, [version(1)])
  const retrain = page.getByRole('button', { name: 'Retrain Model' })
  await retrain.click()
  await expect(page.getByText('Training queued.')).toBeVisible()
  server.job = { ...server.job!, status: 'failed', error: 'insufficient_data',
    message: 'Import more varied eligible Division I finals across distinct game days and retry.' }
  await expect(page.getByRole('alert')).toContainText('v1 remains the latest model.')
  await expect(page.getByRole('link', { name: 'Open Data Management' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'v1 model report' })).toBeVisible()

  await retrain.click()
  await expect(page.getByText('Training queued.')).toBeVisible()
  server.versions = [version(2), version(1)]
  server.job = { ...server.job!, status: 'completed', version_id: 'v2' }
  await expect(page.getByText('Training completed. Model published.')).toBeVisible()
  const report = page.getByRole('region', { name: 'v2 model report' })
  await expect(report.locator('time')).toHaveAttribute('datetime', version(2).config.cutoff)
  await expect(report.locator('dt')).toHaveText(['Validation MAE', 'Test MAE', 'Training games', 'Validation games', 'Test games'])
  await expect(report.locator('dd')).toHaveText(['9.00 pts', '11.00 pts', '44', '18', '8'])

  await page.getByRole('button', { name: 'Version History' }).click()
  const history = page.getByRole('region', { name: 'XGBoost version history' })
  const latest = history.getByRole('row', { name: /View v2/ })
  await expect(latest).toContainText('Latest')
  await expect(latest.getByRole('button')).toHaveAttribute('aria-pressed', 'true')
  const older = history.getByRole('row', { name: /View v1/ })
  await expect(older).toContainText('Available')
  await older.getByRole('button').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('region', { name: 'v1 model report' }).locator('dd')).toHaveText(['9.50 pts', '11.50 pts', '43', '18', '8'])
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(server.posts).toBe(2)
})
