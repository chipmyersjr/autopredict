import { test, expect } from './support/version-fixture'
import { chooseGames, randomStrategy } from './support/guided'

const dashboard = {
  run_count: 0, active_run_count: 0, completed_run_count: 0,
  starting_bankroll_total: '0.00', current_bankroll_total: '0.00', available_bankroll_total: '0.00',
  committed_stake_total: '0.00', realized_profit: '0.00', roi: null, win_percentage: null,
  bet_count: 0, open_bet_count: 0, win_count: 0, loss_count: 0, push_count: 0, void_count: 0,
  recent_results: [], performance: [],
}
const game = (league: string) => ({
  id: `${league}-game`, league, season: 2027, week: league === 'ncaab' ? null : 5,
  home_team: `${league} Home`, away_team: `${league} Away`, start_time: '2027-01-02T20:00:00Z',
  status: 'scheduled', home_score: null, away_score: null, notes: null, venue: null,
  markets: [{ id: 'market', type: 'spread', status: 'active', selections: [
    { id: 'home', side: 'home', line: '-4.5', price: '1.91', is_active: true },
    { id: 'away', side: 'away', line: '4.5', price: '1.91', is_active: true },
  ] }],
})

test.beforeEach(async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-12T12:00:00Z') })
  await page.route('**/api/strategies', route => route.fulfill({ json: [randomStrategy] }))
})

test('persists global selection, scopes reads and metrics, and keeps strategies shared without ingress', async ({ page }) => {
  const requests: string[] = []
  await page.route(url => ['/api/games', '/api/runs', '/api/dashboard'].includes(url.pathname), route => {
    const url = new URL(route.request().url())
    requests.push(`${route.request().method()} ${url.pathname}${url.search}`)
    const basketball = url.searchParams.get('league') === 'ncaab'
    return route.fulfill({ json: url.pathname === '/api/dashboard'
      ? { ...dashboard, realized_profit: basketball ? '23.45' : '67.89' } : [] })
  })
  let posts = 0
  await page.route('**/api/games/refresh', route => { posts++; return route.abort() })
  await page.goto('/')
  await expect(page.getByLabel('League', { exact: true })).toHaveValue('ncaaf')
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await page.reload()
  await expect(page.getByLabel('League', { exact: true })).toHaveValue('ncaab')
  await page.getByRole('link', { name: 'Runs', exact: true }).click()
  await expect(page.getByText('No Runs yet')).toBeVisible()
  await page.getByRole('link', { name: 'Dashboard', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('23.45')
  await page.getByLabel('League', { exact: true }).selectOption('ncaaf')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('67.89')
  expect(requests).toContain('GET /api/games?window=current&league=ncaab')
  expect(requests).toContain('GET /api/runs?league=ncaab')
  expect(requests).toContain('GET /api/dashboard?league=ncaab')
  expect(posts).toBe(0)
  // Switching while viewing a saved detail must leave that league-bound view.
  await page.route('**/api/runs/60000000-0000-4000-8000-000000000001**', route => route.fulfill({ status: 404, json: {} }))
  await page.goto('/#/runs/60000000-0000-4000-8000-000000000001')
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await expect(page).toHaveURL(/#\/runs$/)

  const strategyReads: string[] = []
  await page.route(url => url.pathname === '/api/strategies', route => {
    strategyReads.push(new URL(route.request().url()).search)
    return route.fulfill({ json: [randomStrategy] })
  })
  await page.getByRole('link', { name: 'Strategies', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Strategy Manager' })).toBeVisible()
  await expect(page.getByLabel('Strategy', { exact: true }).locator('option').last()).toHaveText(randomStrategy.name)
  // Development Strict Mode may dispatch both the aborted and the completed mount read.
  const initialStrategyReads = strategyReads.length
  expect(initialStrategyReads).toBeGreaterThan(0)
  expect(strategyReads).toEqual(Array(initialStrategyReads).fill(''))
  await page.getByLabel('League', { exact: true }).selectOption('ncaaf')
  await expect(page.getByLabel('League', { exact: true })).toHaveValue('ncaaf')
  await expect(page).toHaveURL(/#\/strategies$/)
  await expect(page.getByLabel('Strategy', { exact: true }).locator('option').last()).toHaveText(randomStrategy.name)
  expect(strategyReads).toEqual(Array(initialStrategyReads).fill(''))
})

test('late dashboard totals cannot overwrite the newly selected league', async ({ page }) => {
  let started = false
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route(url => url.pathname === '/api/dashboard', async route => {
    const basketball = new URL(route.request().url()).searchParams.get('league') === 'ncaab'
    if (!basketball) { started = true; await gate }
    await route.fulfill({ json: { ...dashboard, realized_profit: basketball ? '23.45' : '67.89' } }).catch(() => {})
  })
  await page.goto('/#/dashboard')
  await expect.poll(() => started).toBe(true)
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await expect(page.getByRole('region', { name: 'Simulation totals' })).toContainText('23.45')
  release()
  await expect(page.getByRole('region', { name: 'Simulation totals' })).not.toContainText('67.89')
})

test('rapid switches ignore delayed reads and clear previous game selections', async ({ page }) => {
  let delay = false, started = false
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route(url => url.pathname === '/api/games', async route => {
    const league = new URL(route.request().url()).searchParams.get('league') ?? 'ncaaf'
    if (league === 'ncaab' && delay) { started = true; await gate }
    await route.fulfill({ json: [game(league)] }).catch(() => {})
  })
  await page.goto('/')
  await chooseGames(page)
  await expect(page.getByRole('checkbox')).toBeChecked()
  delay = true
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await expect.poll(() => started).toBe(true)
  await page.getByLabel('League', { exact: true }).selectOption('ncaaf')
  await chooseGames(page)
  await expect(page.getByRole('checkbox')).not.toBeChecked()
  release()
  await expect(page.getByRole('article')).toContainText('ncaaf Home')
  await expect(page.getByRole('article')).not.toContainText('ncaab Home')
  await expect(page.getByRole('checkbox')).not.toBeChecked()
})

test('explicit refresh targets selected league, reports shared failures and ignores old completion', async ({ page }) => {
  const bodies: unknown[] = []
  let reads = 0
  await page.route(url => url.pathname === '/api/games', route => { reads++; return route.fulfill({ json: [] }) })
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const message = 'Scores updated; spreads failed. 17 refreshes remaining this week, shared across leagues.'
  await page.route('**/api/games/refresh', async route => {
    bodies.push(route.request().postDataJSON())
    if (bodies.length === 1) await gate
    await route.fulfill({ json: {
      success: false, reason: 'partial_failure', message, remaining_refreshes: 17,
      reserved_for_sunday: 2, retry_at: null, data_changed: true, run_id: null,
      league: route.request().postDataJSON().league, stage_outcomes: {},
    } }).catch(() => {})
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect.poll(() => bodies.length).toBe(1)
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  await chooseGames(page)
  await expect(page.getByText('No games stored for this week.', { exact: false })).toBeVisible()
  const before = reads
  release()
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByRole('dialog')).toContainText(message)
  await expect.poll(() => reads).toBe(before + 1)
  expect(bodies).toEqual([{ league: 'ncaaf' }, { league: 'ncaab' }])
})
