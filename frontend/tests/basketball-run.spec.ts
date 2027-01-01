import { test, expect } from '@playwright/test'
import { basketballConfig, basketballId, basketballStrategies, basketballVersion } from './support/basketball'

const id = '60000000-0000-4000-8000-000000000093'
const time = '2026-12-12T12:00:00Z'
const version = { ...basketballVersion(), config: { ...basketballConfig, min_confidence: 60 } }
const reason = 'Pregame rotation evidence supports Duke against the saved spread; availability remains uncertain.'
const quote = { bookmaker: 'Saved Book', observation_id: 'basketball-original', fetched_at: time, source_timestamp: time }
const games = ['Duke', 'Gonzaga', 'Kansas'].map((home_team, i) => ({
  id: `10000000-0000-4000-8000-00000000009${i}`, league: 'ncaab', season: 2099, week: null,
  home_team, away_team: ['Kentucky', 'UCLA', 'Baylor'][i], start_time: '2099-12-13T20:00:00Z',
  status: 'scheduled', home_score: null, away_score: null,
  markets: [{ id: `market-${i}`, type: 'spread', status: 'active', selections: [
    { id: `home-${i}`, side: 'home', line: '-4.5', price: '1.9500', is_active: true, quote_provenance: quote },
    { id: `away-${i}`, side: 'away', line: '4.5', price: '1.9100', is_active: true, quote_provenance: quote },
  ] }],
}))
const metric = (numerator: number, denominator: number) => ({ numerator, denominator, value: denominator ? numerator / denominator : null })
const population = (count: number) => ({ forecast_count: count, win_percentage: metric(0, 0), probability_contracts: {
  'decisive-spread-v1': { forecast_count: count, scored_count: 0, brier: metric(0, 0), mean_confidence: count === 2 ? .60 : .65, outcomes: { unresolved: count }, calibration: [] },
} })

// API-controlled UI acceptance. Real worker/provider integration belongs to FE-04.
for (const width of [375, 1280]) test(`basketball execution reopens immutable results and scoped history at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 })
  await page.clock.setFixedTime(new Date(time))
  let completed = false, latest = 2, writes = 0
  const publishedVersion = () => {
    const published = basketballVersion(latest)
    if (published.config.model !== undefined) {
      published.config.model = 'later-controlled-model'
      published.config.min_confidence = 90
    }
    return published
  }
  const listLeagues: string[] = []
  page.on('request', request => {
    if (request.url().includes('/api/') && request.method() !== 'GET') {
      expect(new URL(request.url()).pathname).toBe('/api/runs')
      expect(request.method()).toBe('POST')
    }
  })
  const savedRun = () => ({
    id, strategy_id: basketballId, strategy_version_id: version.id, strategy_version: version,
    league: 'ncaab', name: 'Basketball saved Run', status: 'open', execution_status: completed ? 'completed' : 'running',
    start_time: time, updated_at: completed ? '2026-12-12T12:01:00Z' : time,
    starting_bankroll: '1000.00', stake_per_bet: '10.00', committed_stake: completed ? '10.00' : '0.00',
    available_bankroll: completed ? '990.00' : '1000.00', current_bankroll: '1000.00', settled_stake: '0.00',
    total_profit: null, roi: null, bet_count: completed ? 1 : 0, open_bet_count: completed ? 1 : 0,
    settled_bet_count: 0, win_count: 0, loss_count: 0, push_count: 0, void_count: 0,
    game_ids: games.map(g => g.id), skipped_games: completed ? [{ game_id: games[2].id, reason: 'research_failed' }] : [],
  })
  const bets = () => completed ? [{
    id: 'saved-basketball-bet', run_id: id, game_id: games[0].id, selection_id: 'home-0',
    home_team: 'Duke', away_team: 'Kentucky', side: 'home', line: '-4.50', price: '1.9500', stake: '10.00',
    status: 'open', result: null, profit: null, reasoning: reason, confidence: 65, placed_at: time,
    kickoff_at_placement: games[0].start_time, settled_at: null, quote_provenance: quote,
    settlement_home_score: null, settlement_away_score: null, settlement_game_status: null,
  }] : []
  // Match backend paths only; Vite also serves source modules under /src/api/.
  await page.route(url => url.pathname.startsWith('/api/'), route => route.fulfill({ status: 404, json: {} }))
  await page.route('**/api/strategies', r => r.fulfill({ json: basketballStrategies }))
  await page.route(`**/api/strategies/${basketballId}/configurations`, r => r.fulfill({ json: [publishedVersion(), version] }))
  await page.route(url => url.pathname === '/api/games', r => r.fulfill({ json: new URL(r.request().url()).searchParams.get('league') === 'ncaab' ? games.map(game => ({
    ...game,
    markets: game.markets.map(market => ({ ...market, selections: market.selections.map(selection => completed ? {
      ...selection, line: selection.side === 'home' ? '-8.5' : '8.5', price: '1.8000',
      quote_provenance: { ...quote, observation_id: 'basketball-replacement', bookmaker: 'Updated Book' },
    } : selection) })),
  })) : [] }))
  await page.route(url => url.pathname === '/api/runs', async r => {
    if (r.request().method() === 'POST') {
      writes++
      expect(r.request().postDataJSON()).toEqual({ strategy_id: basketballId, strategy_version_id: version.id, game_ids: games.map(g => g.id), starting_bankroll: '1000.00', stake_per_bet: '10.00' })
      expect(r.request().headers()['idempotency-key']).toBeTruthy()
      return r.fulfill({ status: 201, json: { run: savedRun(), bets: [], skipped_games: [] } })
    }
    const league = new URL(r.request().url()).searchParams.get('league') ?? 'ncaaf'
    listLeagues.push(league)
    return r.fulfill({ json: league === 'ncaab' ? [savedRun()] : [] })
  })
  await page.route(`**/api/runs/${id}`, r => r.fulfill({ json: savedRun() }))
  await page.route(`**/api/runs/${id}/bets`, r => r.fulfill({ json: bets() }))
  await page.route(`**/api/runs/${id}/execution`, r => r.fulfill({ json: {
    run_id: id, status: completed ? 'completed' : 'running', total_games: 3, completed_games: completed ? 3 : 1,
    predicted_games: completed ? 2 : 1, skipped_games: completed ? 1 : 0, queued_games: completed ? 0 : 1,
    retrying_games: completed ? 0 : 1, message: null,
    games: games.map((g, i) => ({ game_id: g.id, home_team: g.home_team, away_team: g.away_team,
      state: completed ? i === 0 ? 'bet_created' : i === 1 ? 'predicted' : 'skipped' : i === 0 ? 'predicted' : i === 1 ? 'retrying' : 'queued',
      attempts: i === 2 ? 2 : 1, skip_reason: completed && i === 2 ? 'research_failed' : null })),
  } }))
  await page.route(`**/api/runs/${id}/evaluation?*`, r => r.fulfill({ json: {
    all_forecasts: population(2), executed_only: population(1), coverage: metric(1, 2), valid_yield: metric(2, 3),
    selected_games: 3, eligible_games: 3, failed_games: 1, abstained_count: 1,
    search_diagnostics: { reserved_calls: 3, source_run_reserved_calls: 3, trace_coverage: metric(2, 2), calls_per_forecast: metric(2, 2),
      failed_game_calls: 1, duplicate_query_rate: metric(0, 3), empty_rate: metric(0, 3), failed_rate: metric(1, 3),
      unknown_calls: 0, budget_utilization: metric(3, 9), heuristic_evidence_overlap: { label: 'Repeated URL heuristic', ...metric(0, 2) } },
    total: 3, offset: 0, limit: 20, rows: games.map((g, i) => ({
      run_game_id: `row-${i}`, game_id: g.id, prediction_id: i < 2 ? `prediction-${i}` : null,
      state: i < 2 ? 'predicted' : 'skipped', skip_reason: i === 2 ? 'research_failed' : null,
      disposition: i === 0 ? 'accepted' : i === 1 ? 'abstained' : null, executed: i === 0,
      confidence: i === 0 ? 65 : i === 1 ? 55 : null, contract: 'decisive-spread-v1', outcome: 'unresolved',
      reasoning: i < 2 ? reason : null, selection_id: i < 2 ? `home-${i}` : null,
      side: 'home', line: '-4.50', price: '1.9500', home_team: g.home_team, away_team: g.away_team,
      settlement_revision: null, settlement_evidence: null, quote_provenance: quote,
    })),
  } }))
  await page.route('**/searches?*', r => r.fulfill({ json: { total: 0, offset: 0, limit: 20, rows: [] } }))

  await page.goto('/')
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await page.getByRole('radio', { name: 'BasketballExpert' }).check()
  await page.getByLabel('Strategy version').selectOption(version.id)
  await page.getByRole('button', { name: 'Continue to Games' }).click()
  await expect(page.getByRole('checkbox')).toHaveCount(3)
  for (const checkbox of await page.getByRole('checkbox').all()) await expect(checkbox).not.toBeChecked()
  await page.getByRole('button', { name: 'Select All eligible games', exact: true }).click()
  for (const checkbox of await page.getByRole('checkbox').all()) await expect(checkbox).toBeChecked()
  await page.getByRole('button', { name: 'Continue to Finalize' }).click()
  await expect(page.getByRole('region', { name: 'Finalize Run' })).toContainText('v1 — Basketball configuration 1')
  await page.getByRole('button', { name: 'Create Run', exact: true }).click()
  const progress = page.getByRole('region', { name: 'Execution progress' })
  await expect(progress).toContainText('1 / 3 games completed')
  await expect(page.getByRole('button', { name: 'Settle completed games' })).toBeDisabled()
  await page.getByRole('link', { name: 'All Runs' }).click()
  const historyRow = page.getByRole('row', { name: /Basketball saved Run/ })
  await expect(historyRow.getByRole('cell', { name: 'running', exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Basketball saved Run', exact: true }).click()
  await expect(progress).toContainText('1 / 3 games completed')
  await page.reload()
  await expect(progress).toContainText('Retrying: 1')
  completed = true
  await page.reload()
  await expect(progress).toContainText('1 saved Bets')
  await expect(progress).toContainText('Research failed after retry')
  const saved = page.getByRole('region', { name: 'Saved Bets', exact: true })
  for (const text of ['Duke -4.5', '1.9500', 'Confidence Score: 65%', 'Saved tipoff', 'Saved Book', 'basketball-original']) await expect(saved).toContainText(text)
  await saved.locator('summary').focus()
  await page.keyboard.press('Enter')
  await expect(saved).toContainText(reason)
  const evaluation = page.getByRole('region', { name: 'Forecast evaluation', exact: true })
  await expect(evaluation).toContainText('Accepted / valid coverage: 50.00% (1 / 2)')
  await expect(evaluation.getByRole('region', { name: 'All valid forecasts (including abstentions)', exact: true })).toContainText('Forecast count: 2')
  await expect(evaluation.getByRole('region', { name: 'Executed-only forecasts', exact: true })).toContainText('Forecast count: 1')
  await expect(evaluation).toContainText('Abstained forecasts: 1')
  await expect(evaluation).toContainText('Brier: — · Scored: 0 / 2')
  const abstention = evaluation.locator('details').filter({ has: page.locator('summary', { hasText: 'UCLA at Gonzaga' }) })
  await abstention.locator('summary').click()
  for (const text of ['abstained', 'No · zero stake exposure', 'Confidence: 55%', 'Saved spread: -4.50', 'Decimal odds: 1.9500', reason, 'basketball-original']) await expect(abstention).toContainText(text)
  const skipped = evaluation.locator('details').filter({ has: page.locator('summary', { hasText: 'Baylor at Kansas' }) })
  await skipped.locator('summary').click()
  await expect(skipped).toContainText('failed / skipped')
  await expect(skipped).toContainText('research_failed')
  await expect(skipped).toContainText('Missing confidence · excluded from Brier')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)

  // Simulate a later publication elsewhere; reopening must use the saved snapshot.
  latest = 3
  await page.getByRole('link', { name: 'All Runs' }).click()
  await expect(historyRow.getByRole('cell', { name: /BasketballExpert v1$/ })).toBeVisible()
  await page.getByRole('link', { name: 'Basketball saved Run', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Run summary' })).toContainText('v1 — Basketball configuration 1')
  await expect(saved).toContainText('basketball-original')
  await saved.locator('summary').click()
  await expect(saved).toContainText(reason)
  await expect(saved).not.toContainText('basketball-replacement')
  await page.getByLabel('League', { exact: true }).selectOption('ncaaf')
  await expect(page).toHaveURL(/#\/runs$/)
  await expect(page.getByText('No Runs yet')).toBeVisible()
  await expect(saved).toHaveCount(0)
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await expect(page.getByRole('link', { name: 'Basketball saved Run', exact: true })).toBeVisible()
  expect(listLeagues).toContain('ncaaf')
  expect(listLeagues).toContain('ncaab')
  if (width <= 768) await page.getByRole('button', { name: 'Menu', exact: true }).click()
  await page.getByRole('link', { name: 'Games', exact: true }).click()
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await expect(page.getByRole('radio', { name: 'BasketballExpert' })).not.toBeChecked()
  await page.getByRole('radio', { name: 'BasketballExpert' }).check()
  await expect(page.getByLabel('Strategy version')).toHaveValue(basketballVersion(3).id)
  await expect(page.getByRole('region', { name: 'Selected version settings', exact: true })).toContainText('later-controlled-model')
  await page.getByRole('button', { name: 'Continue to Games' }).click()
  await expect(page.getByText('Bookmaker: Updated Book', { exact: false }).first()).toBeVisible()
  await page.getByLabel('League', { exact: true }).selectOption('ncaaf')
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await expect(page.getByRole('radio', { name: 'BasketballExpert' })).not.toBeChecked()
  expect(writes).toBe(1)
})
