import type { Locator, Page, TestInfo } from '@playwright/test'
import { test, expect } from './support/version-fixture'
import { chooseGames, continueToFinalize, randomStrategy } from './support/guided'

test.use({ deviceScaleFactor: 1, timezoneId: 'America/Los_Angeles', locale: 'en-US', colorScheme: 'dark', reducedMotion: 'reduce' })

function games(league: string) {
  const basketball = league === 'ncaab'
  return (basketball ? [['Kentucky', 'Duke', '4.5'], ['UCLA', 'Gonzaga', '6.5']]
    : [['Texas', 'Georgia', '3.5'], ['Oregon', 'Ohio State', '2.5']]).map(([away, home, line], index) => ({
    id: `${league}-${index}`, league, season: basketball ? 2027 : 2026, week: basketball ? null : 15,
    away_team: away, home_team: home, start_time: `2026-12-${index ? '14' : '13'}T00:00:00Z`,
    status: 'scheduled', away_score: null, home_score: null, result_available: false,
    markets: [{ id: `${league}-market-${index}`, type: 'spread', status: 'active', selections: [
      { id: `${league}-away-${index}`, side: 'away', line, price: '1.91', is_active: true },
      { id: `${league}-home-${index}`, side: 'home', line: `-${line}`, price: '1.91', is_active: true },
    ] }],
  }))
}

async function capture(shell: Locator, info: TestInfo, name: string) {
  const page = shell.page()
  await page.evaluate(() => document.fonts.ready)
  await expect(shell.locator('main')).toBeVisible()
  await expect(page.locator('html')).toHaveCSS('background-color', 'rgb(16, 19, 24)')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(page.viewportSize()?.width)
  await info.attach(name, {
    body: await shell.screenshot({ path: info.outputPath(`${name}.png`), animations: 'disabled' }),
    contentType: 'image/png',
  })
}

async function prepare(page: Page) {
  await page.clock.setFixedTime(new Date('2026-12-12T12:00:00Z'))
  await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  // All API traffic must be explicitly mocked, including future requests added
  // to these views. Never fall through to a running backend or live provider.
  // Match the backend path, not Vite modules such as /src/api/league.ts.
  await page.route(url => url.pathname.startsWith('/api/'), route => {
    // The shared version fixture supplies deterministic configuration history.
    // Let its previously registered handler fulfill this request.
    if (/^\/api\/strategies\/[^/]+\/configurations$/.test(new URL(route.request().url()).pathname)) {
      return route.fallback()
    }
    throw new Error(`Unmocked visual fixture request: ${route.request().method()} ${new URL(route.request().url()).pathname}`)
  })
  await page.route('**/api/strategies', route => route.fulfill({ json: [randomStrategy] }))
  await page.route(url => url.pathname === '/api/runs', route => {
    expect(route.request().method()).toBe('GET')
    return route.fulfill({ json: [] })
  })
  await page.route('**/api/games/refresh', route => {
    expect(route.request().postDataJSON()).toEqual({ league: 'ncaab' })
    return route.fulfill({ json: {
      success: true, reason: 'refreshed', message: 'Refresh successful. 18 refreshes remaining this week.',
      remaining_refreshes: 18, reserved_for_sunday: 2, retry_at: null, data_changed: false, run_id: null,
    } })
  })
}

for (const [name, width, height] of [
  ['desktop', 1440, 900], ['mobile', 390, 844],
] as const) {
  test(`${name} dark Games, wizard and shared Strategies`, async ({ page }, info) => {
    await page.setViewportSize({ width, height })
    await prepare(page)
    await page.route(url => url.pathname === '/api/games', route => {
      const league = new URL(route.request().url()).searchParams.get('league') ?? 'ncaaf'
      const stored = { ...games(league)[0], id: `${league}-stored`, start_time: '2026-12-10T00:00:00Z', markets: [] }
      return route.fulfill({ json: [...games(league), stored] })
    })
    await page.goto('/')
    const shell = page.getByTestId('app-shell')
    await expect(shell.getByRole('article')).toHaveCount(3)
    await expect(shell.getByRole('article').first()).toHaveCSS('background-color', 'rgb(25, 30, 39)')
    if (name === 'desktop') {
      const sidebar = page.getByRole('complementary', { name: 'Workspace sidebar' })
      await expect(sidebar).toHaveCSS('width', '224px')
      await expect(sidebar).toHaveCSS('background-color', 'rgb(20, 25, 35)')
    } else {
      await expect(page.getByRole('button', { name: 'Menu', exact: true })).toBeVisible()
    }
    await page.getByRole('button', { name: 'Refresh', exact: true }).click()
    const refresh = page.getByRole('dialog')
    await expect(refresh).toHaveCSS('background-color', 'rgb(25, 30, 39)')
    await capture(shell, info, `${name}-refresh-dialog`)
    await page.getByRole('button', { name: 'Close', exact: true }).click()
    // Move pointer away from controls before comparing their normal state.
    await page.mouse.move(0, 0)
    await expect(shell.locator('.refresh-toolbar')).toContainText('18 refreshes remaining (shared)')
    await expect(shell.getByRole('region', { name: 'Spread market 1' }).locator('.team-row b')).toHaveText(['+4.5', '−4.5', '+6.5', '−6.5'])
    await expect(shell.locator('.team-row > span:last-child')).toHaveText(['1.91', '1.91', '1.91', '1.91'])
    await expect(shell.locator('time')).toHaveText([
      'Sat, Dec 12, 2026, 4:00 PM PST', 'Sun, Dec 13, 2026, 4:00 PM PST', 'Wed, Dec 9, 2026, 4:00 PM PST',
    ])
    await expect(shell).toContainText('Final score missing · awaiting historical recovery')
    await expect(shell).toHaveCSS('width', `${width}px`)
    expect(await page.evaluate(() => devicePixelRatio)).toBe(1)
    await capture(shell, info, `${name}-basketball-actual`)

    await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
    await expect(page.getByRole('radio', { name: 'Random Strategy' })).toBeVisible()
    await capture(shell, info, `${name}-run-strategy`)
    await chooseGames(page)
    await expect(page.getByRole('checkbox')).toHaveCount(3)
    await page.getByRole('checkbox').first().check()
    await capture(shell, info, `${name}-run-games`)
    await continueToFinalize(page)
    await expect(page.getByRole('heading', { name: '3 · Finalize Run', exact: true })).toBeVisible()
    await capture(shell, info, `${name}-run-finalize`)

    await page.getByLabel('League', { exact: true }).selectOption('ncaaf')
    await expect(shell.getByRole('heading', { name: 'NCAA Football' })).toBeVisible()
    await expect(shell).toContainText('2026 · Week 15 · Kickoff')
    await capture(shell, info, `${name}-football`)
    await shell.getByRole('button', { name: 'History', exact: true }).click()
    await expect(shell.getByRole('button', { name: 'Back to schedule', exact: true })).toBeVisible()
    await expect(shell.locator('.stored-game-head').first()).toContainText('Stored game')
    await capture(shell, info, `${name}-football-history`)
    if (name === 'mobile') await page.getByRole('button', { name: 'Menu', exact: true }).click()
    await page.getByRole('link', { name: 'Strategies', exact: true }).click()
    await expect(shell.getByRole('heading', { name: 'Strategy Manager', exact: true })).toBeVisible()
    await expect(shell.getByLabel('Strategy', { exact: true }).getByRole('option', { name: 'Random Strategy', exact: true })).toHaveCount(1)
    await page.route('**/api/strategies/*/versions', route => route.fulfill({ json: [] }))
    await shell.getByLabel('Strategy', { exact: true }).selectOption(randomStrategy.id)
    await expect(shell.getByLabel('Version description')).toHaveValue('Initial baseline')
    await capture(shell, info, `${name}-shared-strategies-football`)
    await shell.getByRole('button', { name: 'Version History', exact: true }).click()
    await expect(shell.getByRole('button', { name: 'Copy v1 into draft' })).toBeVisible()
    await capture(shell, info, `${name}-strategy-history`)
    await page.getByLabel('League', { exact: true }).selectOption('ncaab')
    await expect(shell.getByLabel('Strategy', { exact: true }).getByRole('option', { name: 'Random Strategy', exact: true })).toHaveCount(1)
    await capture(shell, info, `${name}-shared-strategies-basketball`)
  })

  test(`${name} dark Runs, detail and Dashboard`, async ({ page }, info) => {
    await page.setViewportSize({ width, height })
    await prepare(page)
    const game = games('ncaab')[0]
    const runId = '60000000-0000-4000-8000-000000000001'
    const time = '2026-12-11T19:00:00Z'
    const run = {
      id: runId, name: 'Weekend simulation', league: 'ncaab', strategy_id: randomStrategy.id,
      status: 'open', execution_status: 'completed', start_time: time, updated_at: time,
      starting_bankroll: '100.00', stake_per_bet: '10.00', committed_stake: '10.00',
      available_bankroll: '90.00', current_bankroll: '100.00', settled_stake: '0.00',
      total_profit: null, roi: null, bet_count: 1, open_bet_count: 1, settled_bet_count: 0,
      win_count: 0, loss_count: 0, push_count: 0, void_count: 0,
      game_ids: [game.id], skipped_games: [],
    }
    const bet = {
      id: 'saved-bet', run_id: runId, game_id: game.id, side: 'home',
      home_team: game.home_team, away_team: game.away_team, status: 'open',
      line: '-4.50', price: '1.91', stake: '10.00', confidence: 65,
      reasoning: 'Saved forecast evidence for the opening spread.',
      kickoff_at_placement: game.start_time, placed_at: time,
      quote_provenance: { bookmaker: 'Fixture Book', fetched_at: time, observation_id: 'saved-quote' },
    }
    await page.route(url => url.pathname === '/api/runs', route => route.fulfill({ json: [run] }))
    await page.route(`**/api/runs/${runId}`, route => route.fulfill({ json: run }))
    await page.route(`**/api/runs/${runId}/bets`, route => route.fulfill({ json: [bet] }))
    await page.route(`**/api/runs/${runId}/execution`, route => route.fulfill({ json: {
      run_id: runId, status: 'completed', total_games: 1, completed_games: 1,
      predicted_games: 1, skipped_games: 0, queued_games: 0, retrying_games: 0,
      games: [{ game_id: game.id, state: 'bet_created', attempts: 1 }],
    } }))
    await page.route(`**/api/runs/${runId}/evaluation?*`, route => route.fulfill({ status: 503, json: {} }))
    await page.route(`**/api/games/${game.id}`, route => route.fulfill({ json: game }))
    await page.route(url => url.pathname === '/api/dashboard', route => route.fulfill({ json: {
      win_percentage: '50.00', run_count: 1, active_run_count: 1, completed_run_count: 0,
      starting_bankroll_total: '100.00', current_bankroll_total: '99.10',
      available_bankroll_total: '89.10', committed_stake_total: '10.00', realized_profit: '-0.90', roi: '-0.009',
      bet_count: 3, open_bet_count: 1, win_count: 1, loss_count: 1, push_count: 0, void_count: 0,
      recent_results: [{ ...bet, status: 'won', profit: '9.10', settled_at: time }],
      performance: [
        { date: '2026-12-10', profit: '9.10', cumulative_profit: '9.10' },
        { date: '2026-12-11', profit: '-10.00', cumulative_profit: '-0.90' },
      ],
    } }))
    await page.goto('/#/runs')
    const shell = page.getByTestId('app-shell')
    const savedRun = shell.getByRole('link', { name: run.name, exact: true })
    await expect(savedRun).toBeVisible()
    await expect(shell.getByRole('region', { name: 'Run history' })).toHaveCSS('background-color', 'rgb(25, 30, 39)')
    await capture(shell, info, `${name}-runs`)
    await savedRun.click()
    await expect(shell.getByRole('progressbar', { name: 'Games completed' })).toHaveAttribute('value', '1')
    await expect(shell.getByRole('button', { name: 'Settle completed games' })).toBeEnabled()
    await expect(shell.getByRole('button', { name: 'Retry evaluation' })).toBeVisible()
    await shell.getByText('Agent reasoning for Kentucky at Duke', { exact: true }).click()
    await expect(shell.getByRole('region', { name: 'Saved Bets' })).toContainText('Saved price from Fixture Book')
    await capture(shell, info, `${name}-run-detail`)

    if (name === 'mobile') await page.getByRole('button', { name: 'Menu', exact: true }).click()
    await page.getByRole('link', { name: 'Dashboard', exact: true }).click()
    const chart = shell.getByRole('img', { name: 'Cumulative realized profit' })
    await expect(chart.locator('polyline')).toHaveCSS('stroke', 'rgb(124, 181, 255)')
    await expect(chart.locator('text').first()).toHaveCSS('fill', 'rgb(164, 176, 195)')
    await expect(shell.getByRole('region', { name: 'Recent results' })).toContainText('Kentucky at Duke')
    await capture(shell, info, `${name}-dashboard`)
  })

  test(`${name} retains loading, empty and error evidence`, async ({ page }, info) => {
    await page.setViewportSize({ width, height })
    await prepare(page)
    let release!: () => void
    const gate = new Promise<void>(resolve => { release = resolve })
    let fail = false
    await page.route(url => url.pathname === '/api/games', async route => {
      await gate
      await route.fulfill(fail ? { status: 503, json: {} } : { json: [] })
    })
    await page.goto('/')
    const shell = page.getByTestId('app-shell')
    try {
      await expect(shell.getByText('Loading games…')).toBeVisible()
      await capture(shell, info, `${name}-loading`)
    } finally { release() }
    await expect(shell.getByRole('heading', { name: 'No games stored yet' })).toBeVisible()
    await capture(shell, info, `${name}-empty`)
    fail = true
    await page.reload()
    await expect(shell.getByRole('alert')).toContainText('Games couldn’t be loaded')
    await capture(shell, info, `${name}-error`)
    fail = false
    await shell.getByRole('button', { name: 'Retry', exact: true }).click()
    await expect(shell.getByRole('heading', { name: 'No games stored yet' })).toBeVisible()
  })
}
