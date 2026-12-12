import { test, expect } from '@playwright/test'

const game = {
  id: 'basketball', league: 'ncaab', season: 2027, week: null,
  away_team: 'Kentucky', home_team: 'Duke', start_time: '2026-12-13T00:00:00Z',
  status: 'scheduled', away_score: null, home_score: null, result_available: false,
  markets: [{ id: 'spread', type: 'spread', status: 'active', selections: [
    { id: 'away', side: 'away', line: '4.5', price: '1.91', is_active: true },
    { id: 'home', side: 'home', line: '-4.5', price: '1.91', is_active: true },
  ] }],
}

for (const width of [1280, 390]) test(`stored Games shell is independent of strategies at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: width === 390 ? 844 : 900 })
  await page.clock.install({ time: new Date('2026-12-12T12:00:00Z') })
  await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  // A failed strategy read must not hide stored games or block Refresh/History.
  await page.route('**/api/strategies', route => route.fulfill({ status: 503, json: {} }))
  const reads: string[] = []
  await page.route(url => url.pathname === '/api/games', route => {
    const url = new URL(route.request().url())
    reads.push(url.search)
    return route.fulfill({ json: url.searchParams.has('window') ? [game, {
      ...game, id: 'no-odds', away_team: 'UCLA', home_team: 'Gonzaga', markets: [],
    }] : [{ ...game, id: 'historical', status: 'completed', start_time: '2026-12-01T00:00:00Z', markets: [] }] })
  })
  let refreshes = 0
  await page.route('**/api/games/refresh', route => {
    refreshes++
    expect(route.request().postDataJSON()).toEqual({ league: 'ncaab' })
    return route.fulfill({ json: {
      success: true, reason: 'refreshed', message: 'Refresh successful. 18 refreshes remaining.',
      remaining_refreshes: 18, reserved_for_sunday: 2, retry_at: null, data_changed: false, run_id: null,
    } })
  })
  await page.goto('/')
  await page.getByLabel('League', { exact: true }).selectOption('ncaab')
  const shell = page.getByTestId('app-shell')
  await expect(shell.getByRole('heading', { name: 'NCAA Basketball' })).toBeVisible()
  await expect(shell.getByRole('article')).toHaveCount(2)
  await expect(shell.getByRole('article').first()).toContainText('2026–27 · Tipoff · Sat 4 PM')
  await expect(shell.locator('.team-row b')).toHaveText(['+4.5', '−4.5', '—', '—'])
  await expect(shell.getByRole('article').last()).toContainText('Spread unavailable')
  await expect(shell.getByRole('radio')).toHaveCount(0)
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('button', { name: 'Close', exact: true }).click()
  await expect(shell.locator('.refresh-toolbar')).toContainText('18 refreshes remaining (shared)')
  await page.screenshot({ path: `test-results/ncaa-games-shell-${width}.png`, fullPage: true })
  await page.getByRole('button', { name: 'History', exact: true }).click()
  await expect(shell.getByRole('article')).toHaveCount(1)
  await expect(shell.getByRole('article')).toContainText('Final score missing')
  expect(reads).toContain('?league=ncaab')
  expect(refreshes).toBe(1)
  await page.getByRole('button', { name: 'Current week', exact: true }).click()
  await expect(shell.getByRole('article')).toHaveCount(2)
  // History retains focus after returning to the current week. Use a real
  // keyboard transition to verify the :focus-visible treatment.
  await page.keyboard.press('Shift+Tab')
  await expect(page.getByRole('button', { name: 'Create simulated run', exact: true })).toBeFocused()
  expect(await page.getByRole('button', { name: 'Create simulated run', exact: true }).evaluate(el => getComputedStyle(el).outlineStyle)).toBe('solid')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Strategies couldn’t be loaded')
  await expect(page.getByRole('button', { name: 'Continue to Games' })).toBeDisabled()
})
