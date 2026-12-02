import { test, expect } from './support/version-fixture'

const id = '60000000-0000-4000-8000-000000000001'
const metric = (n: number, d: number) => ({ numerator: n, denominator: d, value: d ? n / d : null })
const population = { forecast_count: 2, win_percentage: metric(100, 2), probability_contracts: {
  'decisive-spread-v1': { forecast_count: 2, scored_count: 2, brier: metric(.82, 2), mean_confidence: .5, outcomes: { won: 1, lost: 1 }, calibration: Array.from({ length: 10 }, (_, i) => ({ lower: i * 10, upper: (i + 1) * 10, count: 0, mean_confidence: null, observed_rate: null, gap: null, sparse: true })) },
} }
const row = (index: number, disposition: string | null = 'accepted') => ({
  run_game_id: `row-${index}`, game_id: `game-${index}`, prediction_id: disposition ? `prediction-${index}` : null,
  state: disposition ? 'predicted' : 'skipped', skip_reason: disposition ? null : 'research_failed',
  disposition, executed: disposition === 'accepted', confidence: index === 3 ? null : 90, contract: index === 3 ? 'legacy' : 'decisive-spread-v1', outcome: index === 0 ? 'lost' : 'unresolved',
  reasoning: '<img src=x onerror=alert(1)> saved explanation', selection_id: 'selection', side: 'home', line: '-3.50', price: '1.91', home_team: `Home ${index}`, away_team: `Away ${index}`,
  settlement_revision: 1, settlement_evidence: { game_status: 'completed', home_score: 0, away_score: 21, recorded_at: '2026-11-29' }, quote_provenance: null,
})
const evaluation = { all_forecasts: population, executed_only: { ...population, forecast_count: 1 }, coverage: metric(1, 2), valid_yield: metric(2, 3), selected_games: 3, eligible_games: 3, failed_games: 1, abstained_count: 1,
  search_diagnostics: { reserved_calls: 3, source_run_reserved_calls: 3, trace_coverage: metric(2, 2), calls_per_forecast: metric(2, 2), failed_game_calls: 1, duplicate_query_rate: metric(0, 3), empty_rate: metric(1, 3), failed_rate: metric(1, 3), unknown_calls: 0, budget_utilization: metric(3, 9), heuristic_evidence_overlap: { label: 'Repeated URL heuristic', ...metric(0, 2) } },
  total: 21, offset: 0, limit: 20, rows: [row(0), row(1, 'abstained'), row(2, null), row(3)],
}
test.beforeEach(async ({ page }) => {
  await page.route('**/api/strategies', r => r.fulfill({ json: [] }))
  await page.route(`**/api/runs/${id}`, r => r.fulfill({ json: { id, strategy_id: 'strategy', name: 'Evidence Run', status: 'open', execution_status: 'completed', start_time: '2026-11-29', game_ids: [], skipped_games: [], starting_bankroll: '100', stake_per_bet: '10', total_profit: null } }))
  await page.route(`**/api/runs/${id}/bets`, r => r.fulfill({ json: [] }))
  await page.route(`**/api/runs/${id}/execution`, r => r.fulfill({ json: { status: 'completed', total_games: 3, completed_games: 3, games: [] } }))
  await page.route(`**/api/runs/${id}/evaluation?*`, r => r.fulfill({ json: r.request().url().includes('offset=20') ? { ...evaluation, offset: 20, rows: [row(20)] } : evaluation }))
})

test('saved populations, abstentions, failures, legacy confidence and pagination survive reopening', async ({ page }) => {
  await page.goto(`/#/runs/${id}`)
  const view = page.getByRole('region', { name: 'Forecast evaluation', exact: true })
  await expect(view).toContainText('Accepted / valid coverage: 50.00% (1 / 2)')
  await expect(view).toContainText('Failed-game calls: 1')
  await view.locator('summary').filter({ hasText: 'Away 1 at Home 1' }).click()
  await expect(view).toContainText('No · zero stake exposure')
  await expect(view.locator('img')).toHaveCount(0)
  await view.locator('summary').filter({ hasText: 'Away 3 at Home 3' }).click()
  await expect(view).toContainText('Missing confidence · excluded from Brier')
  await expect(view).toContainText('Legacy probability: push counts as non-cover')
  await view.getByText('Decisive spread probability: excludes pushes and voids · Brier: 0.410', { exact: false }).first().click()
  await expect(view.getByRole('table').first()).toContainText('90–100% inclusive')
  await view.getByRole('button', { name: 'Next forecasts' }).click()
  await expect(view).toContainText('Away 20 at Home 20')
  await page.reload()
  await expect(view).toContainText('Away 0 at Home 0')
})

test('failed-game search retry, previous attempts, incomplete evidence and independent pagination', async ({ page }) => {
  let fail = true
  await page.route('**/games/game-2/searches?*', r => {
    if (fail) return r.fulfill({ status: 503 })
    const next = r.request().url().includes('offset=20')
    return r.fulfill({ json: { total: 21, offset: next ? 20 : 0, limit: 20, rows: [{ id: 'trace', execution_attempt_id: next ? 'previous-attempt-2' : 'previous-attempt-1', search_number: 1, query: '<script>untrusted</script>', status: 'failed', evidence_complete: false, results: [{ title: 'Saved source', url: 'javascript:alert(1)' }] }] } })
  })
  await page.goto(`/#/runs/${id}`)
  await page.locator('summary').filter({ hasText: 'Away 2 at Home 2' }).click()
  await expect(page.getByRole('button', { name: 'Retry search history' })).toBeVisible()
  fail = false
  await page.getByRole('button', { name: 'Retry search history' }).click()
  await expect(page.getByText('Incomplete evidence', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Next search history' }).click()
  await expect(page.getByText('Attempt previous-attempt-2', { exact: false })).toBeVisible()
  await expect(page.getByRole('link', { name: 'javascript:alert(1)' })).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Saved Bets', exact: true })).toContainText('No Bets recorded')
})

test('all-abstained Run and missing legacy trace history remain inspectable', async ({ page }) => {
  await page.route('**/evaluation?*', r => r.fulfill({ json: { ...evaluation, coverage: metric(0, 1), abstained_count: 1, total: 1, rows: [row(1, 'abstained')], executed_only: { ...population, forecast_count: 0, win_percentage: metric(0, 0) } } }))
  await page.route('**/searches?*', r => r.fulfill({ json: { total: 0, offset: 0, limit: 20, rows: [] } }))
  await page.goto(`/#/runs/${id}`)
  await expect(page.getByText('Accepted / valid coverage:', { exact: false })).toContainText('0.00% (0 / 1)')
  await page.locator('summary').filter({ hasText: 'Away 1 at Home 1' }).click()
  await expect(page.getByText('No saved search history.', { exact: false })).toBeVisible()
})

test('inaccessible evaluation retries without hiding saved Run and Bets', async ({ page }) => {
  await page.route('**/evaluation?*', r => r.fulfill({ status: 404, json: { detail: 'private details' } }))
  await page.goto(`/#/runs/${id}`)
  await expect(page.getByRole('button', { name: 'Retry evaluation' })).toBeVisible()
  await expect(page.getByText('private details')).toHaveCount(0)
  await page.route('**/evaluation?*', r => r.fulfill({ json: evaluation }))
  await page.getByRole('button', { name: 'Retry evaluation' }).click()
  await expect(page.getByText('Saved game forecasts', { exact: true })).toBeVisible()
})

test('interrupted page read reopens saved evidence without starting execution', async ({ page }) => {
  let processing = true
  let writes = 0
  page.on('request', request => { if (request.method() === 'POST') writes++ })
  await page.route(`**/api/runs/${id}/execution`, r => r.fulfill({ json: { status: processing ? 'running' : 'completed', total_games: 3, completed_games: processing ? 1 : 3, games: [] } }))
  await page.goto(`/#/runs/${id}`)
  await expect(page.getByRole('region', { name: 'Execution progress' })).toContainText('Processing predictions')
  await expect(page.getByText('Saved game forecasts', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'All Runs' }).click()
  processing = false
  await page.goto(`/#/runs/${id}`)
  await expect(page.getByRole('region', { name: 'Execution progress' })).toContainText('Predictions completed')
  await expect(page.getByText('Saved game forecasts', { exact: true })).toBeVisible()
  expect(writes).toBe(0)
})
