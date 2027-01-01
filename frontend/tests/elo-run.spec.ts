import { expect, test, type Page } from '@playwright/test'
import { basketballStrategies } from './support/basketball'

const elo = { id: 'wizard-elo', name: 'Elo Rating', type: 'elo', is_active: true, config: null }
const cutoff = '2026-12-12T20:00:00Z'
const config = {
  league: 'ncaab', code_version: 'elo-v1', rating_adjustment: 'margin_of_victory', cutoff,
  parameters: { k: 20, home_advantage: 60, carry: 0.75 },
  calibration: { intercept: 0, slope: 0.1, residual_sd: 7 },
  ratings: { '10000000-0000-4000-8000-000000000001': 1510, '10000000-0000-4000-8000-000000000002': 1490 },
  splits: { test: { end_season: 2026 } },
}
const version = (number: number, artifact: object = config) => ({
  id: `elo-${number}`, strategy_id: elo.id, version_number: number, description: 'Score-aware Elo',
  config: artifact, created_at: cutoff,
})

async function fixture(page: Page, versions: ReturnType<typeof version>[]) {
  await page.route('**/api/strategies', route => route.fulfill({ json: [...basketballStrategies, elo] }))
  await page.route('**/api/strategies/wizard-elo/configurations', route => route.fulfill({ json: versions }))
  await page.route('**/api/games?**', route => route.fulfill({ json: [] }))
  await page.route(url => url.pathname === '/api/runs', route => route.fulfill({ json: [] }))
}

test('Games shows untrained Elo with a training link and blocks Continue', async ({ page }) => {
  await fixture(page, [])
  await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  await page.goto('/#/games')
  await page.getByRole('button', { name: 'Create simulated run' }).click()
  await page.getByRole('radio', { name: 'Elo Rating' }).check()
  await expect(page.getByText('Not trained — train a model in', { exact: false })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Strategy Manager' })).toHaveAttribute('href', '#/strategies')
  await expect(page.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
})

test('Runs opens the wizard directly and explains Elo league compatibility', async ({ page }) => {
  await fixture(page, [version(1)])
  await page.goto('/#/runs')
  await page.getByRole('link', { name: 'New simulated run' }).click()
  const picker = page.getByRole('region', { name: 'Choose a strategy' })
  for (const strategy of [...basketballStrategies, elo]) {
    await expect(picker.getByRole('radio', { name: strategy.name })).toBeVisible()
  }
  await picker.getByRole('radio', { name: 'Elo Rating' }).check()
  await expect(picker.getByText('Elo Rating is only available for NCAA Basketball.', { exact: false })).toBeVisible()
  await expect(picker.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
  await expect(picker.getByLabel('Strategy version')).toHaveCount(0)
})

test('picker selects the newest executable Elo version and excludes incompatible configurations', async ({ page }) => {
  await fixture(page, [
    version(1), version(4, { ...config, league: 'ncaaf' }),
    version(5, { ...config, code_version: 'future-model' }), version(2), version(3, {}),
  ])
  await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  await page.goto('/#/runs')
  await page.getByRole('link', { name: 'New simulated run' }).click()
  await page.getByRole('radio', { name: 'Elo Rating' }).check()
  const versions = page.getByLabel('Strategy version')
  await expect(versions).toHaveValue('elo-2')
  await expect(versions.getByRole('option')).toHaveText(['v2 — Score-aware Elo · Latest', 'v1 — Score-aware Elo'])
  await versions.selectOption('elo-1')
  const settings = page.getByRole('region', { name: 'Selected version settings' })
  await expect(settings).toContainText('v1 — Score-aware Elo')
  await expect(settings.locator('time')).toHaveAttribute('datetime', cutoff)
  await expect(settings).toContainText('Margin of victory')
  await expect(settings).toContainText('20 / 60 Elo points')
  await expect(settings).toContainText('75%')
  await expect(page.getByRole('button', { name: 'Continue to Games' })).toBeEnabled()
})
