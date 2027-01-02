import { expect, test, type Page } from '@playwright/test'
import { basketballStrategies } from './support/basketball'

const xgboost = { id: 'wizard-xgboost', name: 'XGBoost', type: 'xgboost', is_active: true, config: null }
const cutoff = '2026-12-12T20:00:00Z'
const config = {
  league: 'ncaab', artifact_format: 'ubj', cutoff,
  splits: { training: { games: 42 }, validation: { games: 18 }, test: { games: 8 } },
  metrics: { validation_mae: 10.5, test_mae: 11.5 },
}
const version = (number: number, model: object = config) => ({
  id: `xgb-${number}`, strategy_id: xgboost.id, version_number: number,
  description: 'XGBoost margin model training', config: model, created_at: cutoff,
})

async function openPicker(page: Page, league: 'ncaab' | 'ncaaf', versions: ReturnType<typeof version>[]) {
  await page.addInitScript(value => localStorage.setItem('autopredict.league', value), league)
  await page.route('**/api/strategies', route => route.fulfill({ json: [...basketballStrategies, xgboost] }))
  await page.route('**/api/strategies/wizard-xgboost/configurations', route => route.fulfill({ json: versions }))
  await page.route(url => ['/api/games', '/api/runs'].includes(url.pathname), route => route.fulfill({ json: [] }))
  await page.goto('/#/runs')
  await page.getByRole('link', { name: 'New simulated run' }).click()
  await page.getByRole('radio', { name: 'XGBoost' }).check()
  return page.getByRole('region', { name: 'Choose a strategy' })
}

test('untrained XGBoost links to Strategy Manager and blocks the wizard', async ({ page }) => {
  const picker = await openPicker(page, 'ncaab', [])
  await expect(picker.getByText(/Not trained/)).toBeVisible()
  await expect(picker.getByRole('link', { name: 'Strategy Manager' })).toHaveAttribute('href', '#/strategies')
  await expect(picker.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
})

test('XGBoost blocks NCAA Football even when a trained version exists', async ({ page }) => {
  const picker = await openPicker(page, 'ncaaf', [version(1)])
  await expect(picker.getByText(/XGBoost is only available for NCAA Basketball/)).toBeVisible()
  await expect(picker.getByLabel('Strategy version')).toHaveCount(0)
  await expect(picker.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
})

test('XGBoost defaults to the newest compatible pin and permits an older version', async ({ page }) => {
  const picker = await openPicker(page, 'ncaab', [
    version(1), version(5, { ...config, league: 'ncaaf' }),
    version(4, { ...config, artifact_format: 'unsupported' }), version(2), version(3, {}),
  ])
  const versions = picker.getByLabel('Strategy version')
  await expect(versions).toHaveValue('xgb-2')
  await expect(versions.getByRole('option')).toHaveText([
    'v2 — XGBoost margin model training · Latest', 'v1 — XGBoost margin model training',
  ])
  await versions.selectOption('xgb-1')
  const settings = picker.getByRole('region', { name: 'Selected version settings' })
  await expect(settings).toContainText('v1 — XGBoost margin model training')
  await expect(settings.locator('time')).toHaveAttribute('datetime', cutoff)
  await expect(settings).toContainText('11.50 pts')
  await expect(settings.getByText(/temperature|random baseline|max searches/i)).toHaveCount(0)
  await expect(picker.getByRole('button', { name: 'Continue to Games' })).toBeEnabled()
})
