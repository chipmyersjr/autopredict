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

for (const width of [1440, 1280, 390]) test(`stored Games shell is independent of strategies at ${width}px`, async ({ page }) => {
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
  await expect(shell.getByRole('article').first()).toContainText('2026–27 · Tipoff · Sat, Dec 12, 2026, 4:00 PM PST')
  await expect(shell.locator('.team-row b')).toHaveText(['+4.5', '−4.5', '—', '—'])
  await expect(shell.getByRole('article').last()).toContainText('No spread available')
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
  await page.getByRole('button', { name: 'Back to schedule', exact: true }).click()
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

test.describe('responsive navigation', () => {
  test.use({ hasTouch: true })

  test('supports keyboard and touch at the mobile breakpoint and follows hash history', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.route(url => url.pathname.startsWith('/api/'), route => route.fulfill({ json: [] }))
    await page.goto('/#/games')
    const menu = page.getByRole('button', { name: 'Menu', exact: true })
    const sidebar = page.getByRole('complementary', { name: 'Workspace sidebar' })
    const navigation = page.getByRole('navigation', { name: 'Main navigation' })
    const drawer = page.getByRole('dialog', { name: 'Navigation menu' })
    const league = page.getByLabel('League', { exact: true })
    await expect(sidebar).toBeVisible()
    await page.setViewportSize({ width: 769, height: 844 })
    await expect(sidebar).toHaveCSS('width', '224px')
    await expect(menu).toHaveCount(0)
    await expect(sidebar.getByLabel('League', { exact: true })).toBeVisible()
    await expect(navigation.getByRole('link', { name: 'Games' })).toHaveAttribute('aria-current', 'page')

    await page.setViewportSize({ width: 768, height: 844 })
    await expect(sidebar).toHaveCount(0)
    await expect(league).toBeVisible()
    await page.keyboard.press('Tab')
    await expect(menu).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(drawer).toBeVisible()
    await expect(page.getByRole('button', { name: 'Menu', exact: true, includeHidden: true })).toHaveAttribute('aria-expanded', 'true')
    await expect(drawer.getByRole('button', { name: 'Close menu' })).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(drawer).toBeHidden()
    await expect(menu).toBeFocused()

    await page.setViewportSize({ width: 390, height: 844 })
    await league.selectOption('ncaab')
    await menu.tap()
    await page.touchscreen.tap(370, 150)
    await expect(drawer).toBeHidden()
    await expect(menu).toBeFocused()

    await menu.tap()
    await drawer.getByRole('link', { name: 'Runs' }).tap()
    await expect(page).toHaveURL(/#\/runs$/)
    await expect(drawer).toBeHidden()
    await expect(menu).toBeFocused()
    await expect(league).toHaveValue('ncaab')

    await menu.tap()
    await page.goBack()
    await expect(page).toHaveURL(/#\/games$/)
    await expect(drawer).toBeHidden()
    await expect(menu).toBeFocused()
    await page.goForward()
    await expect(page).toHaveURL(/#\/runs$/)
    await menu.tap()
    await expect(drawer.getByRole('link', { name: 'Runs' })).toHaveAttribute('aria-current', 'page')
    await drawer.getByRole('link', { name: 'Runs' }).tap()
    await expect(drawer).toBeHidden()
    await expect(menu).toBeFocused()
  })
})
