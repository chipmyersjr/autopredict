import { test, expect } from '@playwright/test'
import type { AgentConfig } from '../src/api/strategies'
import { basketballConfig, basketballId, basketballStrategies, basketballVersion, footballId, footballVersion } from './support/basketball'
const config: AgentConfig = {
  model: 'local-double', temperature: 0.2, max_searches_per_game: 3,
  max_searches_per_run: null, min_confidence: 0, max_iterations: 10,
  system_prompt: { role: 'Role text', research: 'Research text', evidence: 'Evidence text', prediction: 'Prediction text', confidence: 'Confidence text', reasoning: 'Reasoning text' },
  prompt_assembly_revision: 'sections-v1', probability_contract_revision: 'decisive-spread-v1',
  reflection_model: 'reflection-double', reflection_temperature: 0.2, reflection_prompt: 'Reflect on saved evidence',
}
const version = (n: number, random = false) => ({ id: `v${n}`, strategy_id: random ? 'random' : 'agent', version_number: n, description: `Baseline ${n}`, config: random ? {} : structuredClone(config), parent_version_id: null, reflection_id: null, created_at: '2026-11-29T00:00:00Z', evaluation: { all_forecasts: { forecast_count: 4, probability_contracts: { 'decisive-spread-v1': { brier: { numerator: 0.654, denominator: 3, value: 0.218 }, scored_count: 3 } } } } })
test.beforeEach(async ({ page }) => {
  await page.route('**/api/strategies', r => r.fulfill({ json: [
    { id: 'agent', name: 'Expert', type: 'agent', is_active: true },
    { id: 'random', name: 'Random', type: 'random', is_active: true },
  ] }))
  await page.route('**/api/strategies/*/versions', r => r.fulfill({ json: [version(2, r.request().url().includes('/random/')), version(1, r.request().url().includes('/random/'))] }))
  await page.route('**/api/strategies/*/configurations', r => r.fulfill({json: [version(2, r.request().url().includes('/random/')), version(1, r.request().url().includes('/random/'))]}))
  await page.goto('/#/strategies')
})
test('full snapshot save, historical copy, description validation and discard', async ({ page }) => {
  await page.getByLabel('Strategy', { exact: true }).selectOption('agent')
  for (const section of ['Role', 'Research', 'Evidence', 'Prediction', 'Confidence', 'Reasoning']) {
    await expect(page.getByRole('textbox', { name: section, exact: true })).toHaveValue(`${section} text`)
  }
  await expect(page.getByRole('textbox', { name: 'Reflection prompt', exact: true })).toHaveValue(config.reflection_prompt)
  await page.getByRole('button', {name:'Version History', exact:true}).click()
  await expect(page.getByText('Forecasts: 4').first()).toBeVisible()
  await expect(page.getByText(/Brier .*0.218/).first()).toBeVisible()
  await page.getByRole('button', {name:'Configuration', exact:true}).click()
  await page.getByLabel('Version description').fill('   ')
  await expect(page.getByRole('button', { name: 'Save new version' })).toBeDisabled()
  await expect(page.getByLabel('Version description')).toHaveAttribute('maxlength', '250')
  await page.getByLabel('Role', { exact: true }).fill('Typed edits')
  await page.getByRole('button', { name: 'Discard changes' }).click()
  await expect(page.getByLabel('Role', { exact: true })).toHaveValue('Role text')
  await page.getByRole('button', {name:'Version History', exact:true}).click()
  await page.getByRole('button', { name: 'Copy v1 into draft' }).click()
  await page.getByLabel('Version description').fill('  Historical experiment  ')
  await page.getByLabel('Max searches per run').fill('0')
  await page.getByLabel('Reflection model', { exact: true }).fill('separate-local-double')
  await page.route('**/api/strategies/agent/versions', async r => {
    if (r.request().method() === 'GET') return r.fallback()
    const body = r.request().postDataJSON()
    expect(body).toEqual({ description: 'Historical experiment', expected_latest_id: 'v2', parent_version_id: 'v1', config: { ...config, max_searches_per_run: 0, reflection_model: 'separate-local-double' } })
    await r.fulfill({ json: { ...version(3), ...body, id: 'v3' } })
  })
  await page.getByRole('button', { name: 'Save new version' }).click()
  await expect(page.getByRole('status')).toContainText('Saved v3')
})
test('409 preserves draft and requires review of latest before retry', async ({ page }) => {
  await page.getByLabel('Strategy', { exact: true }).selectOption('agent')
  await page.getByLabel('Version description').fill('My draft')
  await page.getByLabel('Max searches per run').fill('')
  await page.getByLabel('Research', { exact: true }).fill('Keep my research')
  await page.route('**/api/strategies/agent/configurations', r => r.fulfill({json:[version(3),version(2),version(1)]}))
  let posts = 0
  await page.route('**/api/strategies/agent/versions', async r => {
    if (r.request().method() === 'GET') return r.fulfill({ json: [version(3), version(2), version(1)] })
    posts++
    if (posts === 1) return r.fulfill({ status: 409, json: { detail: 'stale' } })
    expect(r.request().postDataJSON()).toMatchObject({ expected_latest_id: 'v3', config: { max_searches_per_run: null, system_prompt: { research: 'Keep my research' } } })
    return r.fulfill({ json: { ...version(4), description: 'My draft' } })
  })
  await page.getByRole('button', { name: 'Save new version' }).click()
  await expect(page.getByRole('alert')).toContainText('Your draft is preserved')
  await expect(page.getByLabel('Research', { exact: true })).toHaveValue('Keep my research')
  await expect(page.getByText('Latest: v3 — Baseline 3')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save new version' })).toBeDisabled()
  await page.getByRole('checkbox').check()
  await page.getByRole('button', { name: 'Save new version' }).click()
  await expect(page.getByRole('status')).toContainText('Saved v4')
})
test('Random exposes only applicable fields and supports keyboard save at narrow width', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 })
  await page.getByLabel('Strategy', { exact: true }).selectOption('random')
  await expect(page.getByLabel('Model', { exact: true })).toHaveCount(0)
  await expect(page.getByLabel('Reflection prompt')).toHaveCount(0)
  await page.route('**/api/strategies/random/versions', async r => {
    if (r.request().method() === 'GET') return r.fallback()
    expect(r.request().postDataJSON().config).toEqual({})
    await r.fulfill({ json: { ...version(3, true), description: 'Keyboard baseline' } })
  })
  await page.getByLabel('Version description').fill('Keyboard baseline')
  await page.getByRole('button', { name: 'Save new version' }).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('status')).toContainText('Saved v3')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
test('metric failure leaves the immutable editor and history available', async ({page}) => {
  await page.route('**/api/strategies/agent/versions', r => r.fulfill({status:503,json:{}}))
  await page.getByLabel('Strategy', {exact:true}).selectOption('agent')
  await expect(page.getByRole('alert')).toContainText('Version evaluation unavailable')
  await expect(page.getByLabel('Version description')).toHaveValue('Baseline 2')
  await page.getByRole('button', {name:'Version History', exact:true}).click()
  await expect(page.getByRole('button',{name:'Version History',exact:true})).toHaveAttribute('aria-pressed','true')
  await expect(page.getByRole('button', {name:'Copy v1 into draft'})).toBeVisible()
})

test('history failure is retryable', async ({ page }) => {
  await page.route('**/api/strategies/agent/configurations', r => r.fulfill({ status: 503, json: {} }))
  await page.getByLabel('Strategy', { exact: true }).selectOption('agent')
  await expect(page.getByRole('alert')).toContainText('Version history could not be loaded')
  await page.route('**/api/strategies/agent/configurations', r => r.fulfill({ json: [version(1)] }))
  await page.getByRole('button', { name: 'Retry version history' }).click()
  await expect(page.getByRole('heading', { name: 'Configuration draft from v1' })).toBeVisible()
})

test('unscored version metrics keep history and editor available', async ({ page }) => {
  const saved = version(1)
  await page.route('**/api/strategies/agent/versions', r => r.fulfill({ json: [{ ...saved, evaluation: {
    all_forecasts: { forecast_count: 4, probability_contracts: {
      'decisive-spread-v1': { brier: { numerator: 0, denominator: 0, value: null }, scored_count: 0 },
    } },
  } }] }))
  await page.getByLabel('Strategy', { exact: true }).selectOption('agent')
  await page.getByRole('button', {name:'Version History', exact:true}).click()
  await expect(page.getByText('Brier (decisive-spread-v1; all forecasts, scored n=0): —', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Copy v1 into draft', exact: true }).click()
  await expect(page.getByLabel('Version description')).toHaveValue('Baseline 1')
})

test('strategy loading failure retries without enabling an editor', async ({ page }) => {
  await page.route('**/api/strategies', r => r.fulfill({ status: 503, json: {} }))
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('Strategies could not be loaded')
  await expect(page.getByRole('button', { name: 'Save new version' })).toHaveCount(0)
  await page.route('**/api/strategies', r => r.fulfill({ json: [] }))
  await page.getByRole('button', { name: 'Retry strategies' }).click()
  await expect(page.getByText('No strategies available.')).toBeVisible()
})

test('failed save retains values and nonblank prompts are required', async ({ page }) => {
  await page.getByLabel('Strategy', { exact: true }).selectOption('agent')
  await page.getByLabel('Role', { exact: true }).fill('   ')
  await page.getByRole('button', { name: 'Save new version' }).click()
  await expect(page.getByRole('alert')).toContainText('must contain nonblank text')
  await page.getByLabel('Role', { exact: true }).fill('Preserved role')
  await page.route('**/api/strategies/agent/versions', r => r.fulfill({ status: 503, json: {} }))
  await page.getByRole('button', { name: 'Save new version' }).click()
  await expect(page.getByRole('alert')).toContainText('Version could not be saved')
  await expect(page.getByLabel('Role', { exact: true })).toHaveValue('Preserved role')
})

for (const width of [390, 1280]) test(`basketball V1, draft protection and isolated publication at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 })
  const original = basketballVersion()
  const originalJSON = JSON.stringify(original)
  const footballJSON = JSON.stringify(footballVersion)
  let history = [original]
  await page.route('**/api/strategies', r => r.fulfill({ json: basketballStrategies }))
  await page.route('**/api/strategies/*/{versions,configurations}', r => r.fulfill({
    json: r.request().url().includes(basketballId) ? history : [footballVersion],
  }))
  await page.reload()
  const picker = page.getByLabel('Strategy', { exact: true })
  await expect(picker.locator('option')).toHaveText(['Choose a strategy', 'FootballAnalysisExpert', 'Random Strategy', 'BasketballExpert'])
  await picker.selectOption(basketballId)
  await expect(page.getByText('College basketball spread analysis from the server', { exact: true })).toBeVisible()
  for (const [section, text] of Object.entries(basketballConfig.system_prompt)) {
    await expect(page.getByRole('textbox', { name: section[0].toUpperCase() + section.slice(1), exact: true })).toHaveValue(text)
  }
  for (const [label, value] of [
    ['Model', basketballConfig.model], ['Temperature', '0.2'], ['Max searches per game', '3'],
    ['Max searches per run', ''], ['Minimum confidence (%)', '0'], ['Maximum AI steps', '10'],
    ['Reflection model', basketballConfig.reflection_model], ['Reflection temperature', '0.2'],
    ['Reflection prompt', basketballConfig.reflection_prompt],
  ]) await expect(page.getByLabel(label, { exact: true })).toHaveValue(value)
  await page.getByLabel('Research', { exact: true }).fill('Unsaved basketball research')
  page.once('dialog', dialog => dialog.dismiss())
  await picker.selectOption(footballId)
  await expect(picker).toHaveValue(basketballId)
  await expect(page.getByLabel('Research', { exact: true })).toHaveValue('Unsaved basketball research')
  page.once('dialog', dialog => dialog.accept())
  await picker.selectOption(footballId)
  await expect(page.getByLabel('Research', { exact: true })).toHaveValue('Football injuries and matchups')
  await picker.selectOption(basketballId)
  await expect(page.getByLabel('Research', { exact: true })).toHaveValue(basketballConfig.system_prompt.research)
  await page.getByLabel('Version description').fill('Basketball revised research')
  await page.getByLabel('Research', { exact: true }).fill('Basketball rotation evidence')
  let posts = 0
  await page.route(`**/api/strategies/${basketballId}/versions`, async r => {
    if (r.request().method() === 'GET') return r.fulfill({ json: history })
    posts++
    const body = r.request().postDataJSON()
    if (posts === 1) {
      history = [basketballVersion(2), original]
      return r.fulfill({ status: 409, json: { detail: 'stale' } })
    }
    expect(body).toEqual({ description: 'Basketball revised research', expected_latest_id: basketballVersion(2).id,
      parent_version_id: original.id, config: { ...basketballConfig, system_prompt: { ...basketballConfig.system_prompt, research: 'Basketball rotation evidence' } } })
    const saved = { ...basketballVersion(3), ...body }
    history = [saved, ...history]
    return r.fulfill({ json: saved })
  })
  await page.getByRole('button', { name: 'Save new version' }).click()
  await expect(page.getByRole('alert')).toContainText('Your draft is preserved')
  await expect(page.getByLabel('Research', { exact: true })).toHaveValue('Basketball rotation evidence')
  await expect(page.getByRole('button', { name: 'Save new version' })).toBeDisabled()
  await page.getByRole('checkbox').check()
  await page.getByRole('button', { name: 'Save new version' }).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('status')).toContainText('Saved v3')
  await page.getByRole('button', { name: 'Version History', exact: true }).click()
  await expect(page.getByRole('button', { name: /Copy v\d into draft/ })).toHaveCount(3)
  await page.getByRole('button', { name: 'Copy v1 into draft' }).click()
  await expect(page.getByLabel('Research', { exact: true })).toHaveValue(basketballConfig.system_prompt.research)
  await picker.selectOption(footballId)
  await page.getByRole('button', { name: 'Version History', exact: true }).click()
  await expect(page.getByRole('button', { name: /Copy v\d into draft/ })).toHaveCount(1)
  expect(JSON.stringify(original)).toBe(originalJSON)
  expect(JSON.stringify(footballVersion)).toBe(footballJSON)
  expect(posts).toBe(2)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
