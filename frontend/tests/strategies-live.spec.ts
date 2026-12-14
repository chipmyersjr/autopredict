import { test, expect } from '@playwright/test'
import type { Strategy } from '../src/api/strategies'
import type { StrategyVersion } from '../src/api/strategies'

test('live manager publishes a full snapshot and preserves historical configuration', async ({ page, request }) => {
  test.skip(!process.env.LIVE_API, 'Requires seeded PostgreSQL backend')
  const base = process.env.TEST_API_BASE_URL ?? 'http://127.0.0.1:8003'
  const identities = await request.get(`${base}/api/strategies`)
  const strategies: Strategy[] = await identities.json()
  const agent = strategies.find(s => s.type === 'agent' && s.config.profile === 'FootballAnalysisExpert' && s.is_active)!
  const historyUrl = `${base}/api/strategies/${agent.id}/versions`
  const before: StrategyVersion[] = await (await request.get(historyUrl)).json()
  const historical = before[before.length - 1]
  const description = `Browser snapshot ${Date.now()}`
  await page.goto('/#/strategies')
  await page.getByLabel('Strategy', { exact: true }).selectOption(agent.id)
  await page.getByRole('button', {name:'Version History', exact:true}).click()
  await page.getByRole('button', { name: `Copy v${historical.version_number} into draft`, exact: true }).click()
  await page.getByLabel('Version description').fill(description)
  await page.getByLabel('Max searches per run').fill('0')
  await page.getByRole('button', { name: 'Save new version' }).click()
  await expect(page.getByRole('status')).toContainText(description)
  const after: StrategyVersion[] = await (await request.get(historyUrl)).json()
  expect(after[0]).toMatchObject({ description, parent_version_id: historical.id, version_number: before[0].version_number + 1, config: { ...historical.config, max_searches_per_run: 0 } })
  expect(after.find(v => v.id === historical.id)).toEqual(historical)
})

for (const width of [375, 1280]) test(`live shared strategies and retired preview at ${width}px`, async ({ page, request }) => {
  test.skip(!process.env.LIVE_API, 'Requires seeded PostgreSQL backend')
  const base = process.env.TEST_API_BASE_URL ?? 'http://127.0.0.1:8003'
  const response = await request.get(`${base}/api/strategies`)
  expect(response.ok()).toBe(true)
  const strategies: Strategy[] = await response.json()
  expect(strategies.some(s => s.type === 'random' && s.is_active)).toBe(true)
  const agent = strategies.find(s => s.type === 'agent' && s.config.profile === 'FootballAnalysisExpert' && s.is_active)
  expect(agent?.config).toEqual({ profile: 'FootballAnalysisExpert' })
  const retired = await request.post(`${base}/api/strategies/${strategies[0].id}/decisions`, { data: { game_ids: [] } })
  expect(retired.status()).toBe(410)
  const predictions: string[] = []
  page.on('request', r => { if (r.url().includes('/decisions')) predictions.push(r.url()) })
  await page.setViewportSize({ width, height: 1000 })
  await page.goto('/')
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Create a Run', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Preview decisions' })).toHaveCount(0)
  expect(predictions).toEqual([])
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
