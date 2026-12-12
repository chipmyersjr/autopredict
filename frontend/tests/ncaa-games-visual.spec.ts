import { readFile } from 'node:fs/promises'
import type { Locator, Page, TestInfo } from '@playwright/test'
import { test, expect } from './support/version-fixture'
import { chooseGames, continueToFinalize, randomStrategy } from './support/guided'

// Use the same Linux Chromium/system fonts as the approved reference captures.
// No injected layout, masking, or screenshots of the reference in place of UI.
test.use({ channel: 'chromium', deviceScaleFactor: 1, timezoneId: 'America/Los_Angeles', locale: 'en-US', colorScheme: 'light', reducedMotion: 'reduce' })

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
  await shell.page().evaluate(() => document.fonts.ready)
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
  await page.route('**/api/games/refresh', route => {
    expect(route.request().postDataJSON()).toEqual({ league: 'ncaab' })
    return route.fulfill({ json: {
      success: true, reason: 'refreshed', message: 'Refresh successful. 18 refreshes remaining this week.',
      remaining_refreshes: 18, reserved_for_sunday: 2, retry_at: null, data_changed: false, run_id: null,
    } })
  })
}

for (const [name, width, height, cropWidth, cropHeight] of [
  ['desktop', 1280, 900, 912, 667], ['mobile', 390, 844, 366, 682],
] as const) {
  test(`${name} basketball matches approved shell and preserves league/run views`, async ({ page }, info) => {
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
    await page.getByRole('button', { name: 'Refresh', exact: true }).click()
    await page.getByRole('button', { name: 'Close', exact: true }).click()
    // Move pointer away from controls before comparing their normal state.
    await page.mouse.move(0, 0)
    await expect(shell.locator('.refresh-toolbar')).toContainText('18 refreshes remaining (shared)')
    await expect(shell.locator('.team-row b')).toHaveText(['+4.5', '−4.5', '+6.5', '−6.5'])
    await expect(shell.locator('.team-row > span:last-child')).toHaveText(['1.91', '1.91', '1.91', '1.91'])
    await expect(shell.locator('time')).toHaveText(['Sat 4 PM', 'Sun 4 PM'])
    await expect(shell).toContainText('Final score missing · awaiting historical recovery')
    await page.evaluate(() => document.fonts.ready)
    // Assert the equivalent reference crop rather than resizing or clipping
    // away unexpected content to make a different layout fit the baseline.
    const bounds = await shell.boundingBox()
    expect(bounds?.width).toBe(cropWidth)
    // Chromium expands a fractional CSS crop to whole device pixels at DPR 1.
    expect(Math.ceil(bounds!.y + bounds!.height) - Math.floor(bounds!.y)).toBe(cropHeight)
    expect(await page.evaluate(() => devicePixelRatio)).toBe(1)
    const baseline = new URL(`./ncaa-baselines/${name}.png`, import.meta.url)
    info.snapshotSuffix = ''
    const snapshotName = `${name}.png`
    expect(['none', 'missing']).toContain(info.config.updateSnapshots)
    const expected = await readFile(baseline)
    expect(await readFile(info.snapshotPath(snapshotName, { kind: 'screenshot' }))).toEqual(expected)
    expect(expected.readUInt32BE(16)).toBe(cropWidth)
    expect(expected.readUInt32BE(20)).toBe(cropHeight)
    await info.attach(`${name}-expected`, { body: expected, contentType: 'image/png' })
    await capture(shell, info, `${name}-basketball-actual`)
    // Soft assertion retains the other requested views even on visual failure.
    // It still fails the test and blocks acceptance; never update expectations.
    await expect.soft(shell).toHaveScreenshot(snapshotName, { maxDiffPixelRatio: 0.02, animations: 'disabled' })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)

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
    await page.getByRole('link', { name: 'Strategies', exact: true }).click()
    await expect(shell.getByRole('heading', { name: 'Strategy Manager', exact: true })).toBeVisible()
    await expect(shell.getByLabel('Strategy', { exact: true }).getByRole('option', { name: 'Random Strategy', exact: true })).toHaveCount(1)
    await capture(shell, info, `${name}-shared-strategies-football`)
    await page.getByLabel('League', { exact: true }).selectOption('ncaab')
    await expect(shell.getByLabel('Strategy', { exact: true }).getByRole('option', { name: 'Random Strategy', exact: true })).toHaveCount(1)
    await capture(shell, info, `${name}-shared-strategies-basketball`)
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
