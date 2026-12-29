import { test, expect } from '@playwright/test'

const empty = {
  win_percentage: null,
  run_count: 0, active_run_count: 0, completed_run_count: 0,
  starting_bankroll_total: '0.00', current_bankroll_total: '0.00',
  available_bankroll_total: '0.00', committed_stake_total: '0.00', realized_profit: '0.00', roi: null,
  bet_count: 0, open_bet_count: 0, win_count: 0, loss_count: 0, push_count: 0, void_count: 0,
  recent_results: [], performance: [],
}
const runId = '60000000-0000-4000-8000-000000000001'
const mixed = {
  ...empty, win_percentage: '50.00', run_count: 3, active_run_count: 1, completed_run_count: 2,
  starting_bankroll_total: '300.00', current_bankroll_total: '299.50',
  available_bankroll_total: '289.50', committed_stake_total: '10.00', realized_profit: '-0.50', roi: '-0.0017',
  bet_count: 11, open_bet_count: 1, win_count: 3, loss_count: 3, push_count: 2, void_count: 2,
  recent_results: Array.from({ length: 10 }, (_, index) => ({
    id: `bet-${index}`, run_id: runId, home_team: `Home ${index}`, away_team: `Away ${index}`,
    side: `Home ${index}`, line: '0.00', price: '1.9500', stake: '10.00',
    status: ['won', 'lost', 'pushed', 'void'][index % 4], profit: ['9.50', '-10.00', '0.00', '0.00'][index % 4],
    settled_at: '2026-10-03T00:00:00Z',
  })),
  performance: [
    { date: '2026-10-01', profit: '9.50', cumulative_profit: '9.50' },
    { date: '2026-10-02', profit: '-10.00', cumulative_profit: '-0.50' },
    { date: '2026-10-03', profit: '0.00', cumulative_profit: '-0.50' },
  ],
}

test('version filters apply to all dashboard data and clear when strategy changes', async ({ page }) => {
  const strategy = 'expert', other = 'random'
  await page.route('**/api/strategies', route => route.fulfill({ json: [{ id: strategy, name: 'Expert' }, { id: other, name: 'Random' }] }))
  await page.route('**/api/strategies/*/configurations', route => route.fulfill({ json: [{ id: 'v1', strategy_id: strategy, version_number: 1, description: 'Baseline' }, { id: 'v2', strategy_id: strategy, version_number: 2, description: 'Candidate' }] }))
  await page.route('**/api/runs', route => route.fulfill({ json: [{ id: 'source', strategy_id: strategy, name: 'Reflected Run', execution_status: 'completed' }] }))
  await page.route(url => url.pathname === '/api/dashboard', route => {
    const query = new URL(route.request().url()).searchParams
    expect(!query.has('strategy_version_id') || query.get('strategy_id') === strategy).toBe(true)
    return route.fulfill({ json: query.has('strategy_version_id') ? empty : mixed })
  })
  await page.goto('/#/dashboard')
  await page.getByLabel('Strategy', { exact: true }).selectOption(strategy)
  await page.getByLabel('Version', { exact: true }).selectOption('v1')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('Simulations0')
  await expect(page.getByRole('region', { name: 'Recent results' }).getByRole('listitem')).toHaveCount(0)
  await expect(page.getByRole('img')).toHaveCount(0)
  await page.getByLabel('Version', { exact: true }).selectOption('legacy')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('Simulations0')
  await page.getByLabel('Version', { exact: true }).selectOption('')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('299.50')
  await page.getByLabel('Baseline version').selectOption('v1')
  await page.getByLabel('Candidate version').selectOption('v1')
  await expect(page.getByRole('alert')).toContainText('Choose different')
  await page.route('**/api/strategies/expert/comparison?*', route => {
    expect(new URL(route.request().url()).searchParams.get('source_run_id')).toBe('source')
    return route.fulfill({ json: { population: 'paired saved spread observations', common_game_count: 0, source_exclusion_applied: true, excluded_game_count: 3, versions: [] } })
  })
  await page.getByLabel('Candidate version').selectOption('v2')
  await page.getByLabel('Reflected source Run to exclude').selectOption('source')
  await expect(page.getByRole('region', { name: 'Fresh version comparison' })).toContainText('Excluded reflected games: 3')
  await expect(page.getByText('No fresh comparable shared games yet.')).toBeVisible()
  await page.getByLabel('Strategy', { exact: true }).selectOption(other)
  await expect(page.getByLabel('Version', { exact: true })).toHaveValue('')
  await expect(page.getByLabel('Version', { exact: true }).getByRole('option', { name: 'v1 — Baseline' })).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('299.50')
})

test('dashboard calibration preserves contracts, empty bins and resource denominators', async ({ page }) => {
  const metric = (n: number, d: number) => ({ numerator: n, denominator: d, value: d ? n / d : null })
  const group = { forecast_count: 2, scored_count: 1, brier: metric(1, 1), mean_confidence: 1, outcomes: { lost: 1, unresolved: 1 }, calibration: [
    { lower: 0, upper: 10, count: 0, mean_confidence: null, observed_rate: null, gap: null, sparse: true },
    { lower: 90, upper: 100, count: 1, mean_confidence: 1, observed_rate: 0, gap: 1, sparse: true },
  ] }
  const population = { forecast_count: 2, win_percentage: metric(0, 1), probability_contracts: { legacy: group, 'decisive-spread-v1': group } }
  const evaluation = { selected_games: 4, eligible_games: 3, failed_games: 1, abstained_count: 1, coverage: metric(1, 2), valid_yield: metric(2, 3), all_forecasts: population, executed_only: { ...population, forecast_count: 1 }, search_diagnostics: {
    trace_coverage: metric(1, 2), calls_per_forecast: metric(2, 1), failed_game_calls: 3, reserved_calls: 5, source_run_reserved_calls: 5, unknown_calls: 1,
    duplicate_query_rate: metric(1, 5), empty_rate: metric(0, 5), failed_rate: metric(3, 5), budget_utilization: metric(0, 0), heuristic_evidence_overlap: { label: 'Repeated URL heuristic', ...metric(0, 0) },
  } }
  await page.route('**/api/strategies', route => route.fulfill({ json: [] }))
  await page.route(url => url.pathname === '/api/dashboard', route => route.fulfill({ json: { ...mixed, evaluation } }))
  await page.goto('/#/dashboard')
  const view = page.getByRole('region', { name: 'Overall forecast evaluation' })
  await expect(view).toContainText('Accepted / valid coverage: 50.00% (1 / 2)')
  await expect(view).toContainText('Trace coverage: 50.00% (1 / 2)')
  await expect(view).toContainText('Failed-game calls: 3')
  await expect(view).toContainText('Budget utilization: — (0 / 0)')
  await view.locator('summary').first().click()
  const table = view.getByRole('table').first()
  await expect(table).toContainText('0–10% (upper excluded)0———Sparse (<30)')
  await expect(table).toContainText('90–100% inclusive1100.00%0.00%100.00%Sparse (<30)')
  await expect(view).toContainText('Legacy probability: push counts as non-cover')
  await expect(view).toContainText('Decisive spread probability: excludes pushes and voids')
  await page.setViewportSize({ width: 390, height: 844 })
  const calibration = table.locator('..')
  await calibration.focus()
  await expect(calibration).toBeFocused()
  expect(await calibration.evaluate(element => element.scrollWidth > element.clientWidth)).toBe(true)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
})

test('late dashboard responses cannot overwrite a newer filter', async ({ page }) => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/strategies', route => route.fulfill({ json: [{ id: 'expert', name: 'Expert' }] }))
  await page.route('**/api/strategies/*/configurations', route => route.fulfill({ json: [] }))
  await page.route('**/api/runs', route => route.fulfill({ json: [] }))
  await page.route(url => url.pathname === '/api/dashboard', async route => {
    if (!new URL(route.request().url()).searchParams.has('strategy_id')) {
      await gate
      await route.fulfill({ json: mixed }).catch(() => {})
    } else await route.fulfill({ json: empty })
  })
  await page.goto('/#/dashboard')
  await page.getByLabel('Strategy', { exact: true }).selectOption('expert')
  const totals = page.getByRole('region', { name: 'Simulation totals' })
  await expect(totals).toContainText('Simulations0')
  release()
  await expect(totals).toContainText('Current bankroll total0.00')
})

test('strategy filter updates totals and chart and restores all strategies', async ({ page }) => {
  const id = '40000000-0000-4000-8000-000000000002'
  await page.route('**/api/strategies', route => route.fulfill({ json: [
    { id, name: 'FootballAnalysisExpert', type: 'agent', is_active: true },
  ] }))
  await page.route(url => url.pathname === '/api/dashboard', route => {
    const strategy = new URL(route.request().url()).searchParams.get('strategy_id')
    expect(strategy === null || strategy === id).toBe(true)
    return route.fulfill({ json: strategy ? empty : mixed })
  })
  await page.goto('/#/dashboard')
  const totals = page.getByRole('region', { name: 'Simulation totals' })
  await expect(totals).toContainText('299.50')
  await expect(totals).toContainText('Win Percentage50.00%')
  await page.getByLabel('Strategy', { exact: true }).selectOption({ label: 'FootballAnalysisExpert' })
  await expect(totals).toContainText('Simulations0')
  await expect(totals).toContainText('Win Percentage—')
  await expect(page.getByRole('img', { name: 'Cumulative realized profit' })).toHaveCount(0)
  await page.getByLabel('Strategy', { exact: true }).selectOption('')
  await expect(totals).toContainText('299.50')
  await expect(page.getByRole('img', { name: 'Cumulative realized profit' })).toBeVisible()
})

test('dashboard loading, bounded error, retry and empty states', async ({ page }) => {
  let calls = 0, release!: () => void
  let retry = false
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/dashboard', async route => {
    expect(route.request().method()).toBe('GET')
    calls++
    // Strict Mode can replay the initial read. Keep every initial request gated
    // so replay cannot bypass the loading/error states under test.
    if (!retry) { await gate; await route.fulfill({ status: 503, json: { detail: 'private exception' } }) }
    else await route.fulfill({ json: empty })
  })
  await page.goto('/#/dashboard')
  await expect(page.getByRole('status')).toHaveText('Loading dashboard…')
  release()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(page.getByRole('alert')).not.toContainText('private exception')
  const initialCalls = calls
  retry = true
  await page.getByRole('button', { name: 'Retry dashboard' }).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('main')).toContainText('No simulations yet.')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('Realized ROI—')
  await expect(page.getByRole('region', { name: 'Cumulative realized profit' })).toContainText('No settled results yet.')
  await expect(page.getByRole('region', { name: 'Recent results' })).toContainText('No settled results yet.')
  expect(calls).toBe(initialCalls + 1)
})

for (const width of [375, 1280]) test(`multiple simulations, exact results, navigation and chart at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 })
  await page.route('**/api/dashboard', route => route.fulfill({ json: mixed }))
  await page.route(`**/api/runs/${runId}`, route => route.fulfill({ status: 404, json: {} }))
  await page.route(`**/api/runs/${runId}/bets`, route => route.fulfill({ json: [] }))
  await page.goto('/#/dashboard')
  const totals = page.getByRole('region', { name: 'Simulation totals' })
  for (const text of ['independent simulations', 'Simulations3', 'Active Runs1', 'Completed Runs2', 'Starting bankroll total300.00', 'Current bankroll total299.50', 'Available bankroll total289.50', 'Committed open stake10.00', 'Realized profit-0.50', 'Realized ROI-0.17%', 'Bets11', 'Open Bets1', 'Wins3', 'Losses3', 'Pushes2', 'Voids2']) await expect(totals).toContainText(text)
  await expect(page.getByRole('img', { name: 'Cumulative realized profit' })).toBeVisible()
  const table = page.getByRole('table')
  await expect(table).toHaveAccessibleName('Realized profit by UTC settlement date')
  await expect(table.getByRole('row')).toHaveCount(4)
  await expect(table.getByRole('row').nth(1)).toHaveText('2026-10-019.509.50')
  await expect(table.getByRole('row').nth(2)).toHaveText('2026-10-02-10.00-0.50')
  await expect(table.getByRole('row').nth(3)).toHaveText('2026-10-030.00-0.50')
  await page.getByRole('region', { name: 'Performance values' }).focus()
  await expect(page.getByRole('region', { name: 'Performance values' })).toBeFocused()
  const recent = page.getByRole('region', { name: 'Recent results' })
  await expect(recent.getByRole('listitem')).toHaveCount(10)
  for (const text of ['won', 'lost', 'pushed', 'void', 'Profit: 0.00', 'Pick’em', '1.9500', '2026-10-03T00:00:00Z']) await expect(recent).toContainText(text)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: `test-results/dashboard-${width}.png`, fullPage: true })
  await recent.getByRole('link').first().click()
  await expect(page).toHaveURL(new RegExp(`#/runs/${runId}$`))
  await page.goBack(); await expect(totals).toBeVisible()
  await page.goForward(); await expect(page).toHaveURL(new RegExp(`#/runs/${runId}$`))
  if (width <= 768) await page.getByRole('button', { name: 'Menu', exact: true }).click()
  await page.getByRole('link', { name: 'Dashboard', exact: true }).click()
  await page.reload(); await expect(totals).toContainText('Realized profit-0.50')
  if (width <= 768) await page.getByRole('button', { name: 'Menu', exact: true }).click()
  await expect(page.getByRole('link', { name: 'Dashboard', exact: true })).toHaveAttribute('aria-current', 'page')
})

for (const profit of ['0.00', '-10.00', '9.50']) test(`single completed performance point ${profit}`, async ({ page }) => {
  await page.route('**/api/dashboard', route => route.fulfill({ json: {
    ...empty, run_count: 1, completed_run_count: 1, starting_bankroll_total: '100.00',
    realized_profit: profit, roi: profit === '0.00' ? '0.0000' : profit === '-10.00' ? '-0.1000' : '0.0950',
    performance: [{ date: '2026-10-03', profit, cumulative_profit: profit }],
  } }))
  await page.goto('/#/dashboard')
  await expect(page.getByRole('img')).toBeVisible()
  await expect(page.getByRole('table').getByRole('row').nth(1)).toHaveText(`2026-10-03${profit}${profit}`)
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText(`Realized ROI${profit === '0.00' ? '0%' : profit === '-10.00' ? '-10%' : '9.5%'}`)
  expect(await page.locator('svg circle').getAttribute('cx')).toBe('300')
})

test('pending simulation has zero realized profit and ROI but no performance', async ({ page }) => {
  await page.route('**/api/dashboard', route => route.fulfill({ json: {
    ...empty, run_count: 1, active_run_count: 1, starting_bankroll_total: '100.00', current_bankroll_total: '100.00',
    available_bankroll_total: '90.00', committed_stake_total: '10.00', roi: '0.0000', bet_count: 1, open_bet_count: 1,
  } }))
  await page.goto('/#/dashboard')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('Realized profit0.00')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('Realized ROI0%')
  await expect(page.getByRole('img')).toHaveCount(0)
})
