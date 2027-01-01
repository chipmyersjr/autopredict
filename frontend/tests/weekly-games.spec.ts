import { test, expect } from './support/version-fixture'
import { chooseGames, randomStrategy } from './support/guided'

test.use({ locale: 'en-US' })
test.beforeEach(async ({ page }) => {
  // Monday in UTC, still Sunday in the Pacific week.
  await page.clock.setFixedTime(new Date('2026-12-07T04:00:00Z'))
  await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  await page.route('**/api/strategies', route => route.fulfill({ json: [randomStrategy] }))
})

const schedule = Array.from({ length: 7 }, (_, index) => {
  const day = index + 1
  return {
    id: `day-${day}`, league: 'ncaab', season: 2027, week: null,
    home_team: `Home ${day}`, away_team: `Away ${day}`,
    game_date: `2026-12-${String(6 + index).padStart(2, '0')}`,
    date_precision: day === 2 ? 'day' : 'exact',
    start_time: day === 2 ? null : `2026-12-${String(7 + index).padStart(2, '0')}T06:15:00Z`,
    status: day === 3 ? 'canceled' : 'scheduled', home_score: null, away_score: null,
    markets: [1, 4, 5, 7].includes(day) ? [{
      id: `spread-${day}`, type: 'spread', status: 'active', selections: [
        { id: `home-${day}`, side: 'home', line: '-4.5', price: '1.91', is_active: day !== 5 },
        { id: `away-${day}`, side: 'away', line: '4.5', price: '1.91', is_active: day !== 5 },
      ],
    }] : [],
  }
})
const priorFinal = {
  ...schedule[0], id: 'prior-final', away_team: 'Prior Away', home_team: 'Prior Home',
  start_time: '2026-12-06T06:15:00Z', game_date: '2026-12-05', status: 'completed',
  away_score: 71, home_score: 75, result_available: true, markets: [],
}

test('shows all seven Pacific dates and revalidates selections on window changes and refresh', async ({ page }) => {
  const reads: string[] = []
  let refreshed = false
  await page.route(url => url.pathname === '/api/games', route => {
    const query = new URL(route.request().url()).searchParams
    expect(query.get('league')).toBe('ncaab')
    const window = query.get('window')
    if (window !== 'current' && window !== 'next_7_days') throw new Error(`Unexpected window: ${window}`)
    reads.push(window)
    const games = window === 'current' ? [schedule[0], priorFinal] : schedule
    return route.fulfill({ json: games.map(game => refreshed && game.id === 'day-4' ? {
      ...game, markets: game.markets.map(market => ({
        ...market, selections: market.selections.map(selection => ({ ...selection, is_active: false })),
      })),
    } : game) })
  })
  await page.route('**/api/games/refresh', route => {
    expect(route.request().postDataJSON()).toEqual({ league: 'ncaab' })
    refreshed = true
    return route.fulfill({ json: {
      success: true, reason: 'refreshed', message: 'Refresh successful.',
      remaining_refreshes: 17, reserved_for_sunday: 2, retry_at: null, data_changed: true, run_id: null,
    } })
  })
  await page.goto('/')
  const range = page.getByLabel('Date range')
  const cards = page.getByRole('article')
  const card = (day: number) => page.getByRole('article', { name: `Away ${day} at Home ${day}`, exact: true })
  const box = (day: number) => card(day).getByRole('checkbox')
  const advance = page.getByRole('button', { name: 'Continue to Finalize' })
  const selectAll = page.getByRole('button', { name: 'Select All eligible games' })

  await expect(range).toHaveValue('current')
  await expect(cards).toHaveCount(2)
  await expect(card(1).locator('time')).toHaveText('Sun, Dec 6, 2026, 10:15 PM PST')
  await expect(page.getByRole('article', { name: 'Prior Away at Prior Home' })).toContainText('Score: Prior Away 71 · Prior Home 75')
  await range.selectOption({ label: 'Next 7 days' })
  await expect(cards).toHaveCount(7)
  for (const [index, game] of schedule.entries()) {
    await expect(card(index + 1).locator('time')).toHaveAttribute('datetime', game.start_time ?? game.game_date)
  }
  await expect(card(2)).toContainText('Mon, Dec 7, 2026 · Tipoff TBD')
  await expect(card(3)).toContainText('canceled')
  await expect(card(7).locator('time')).toHaveText('Sat, Dec 12, 2026, 10:15 PM PST')
  await expect(card(5)).toContainText('No spread available')
  await expect(card(5).locator('.team-row')).toHaveCount(2)

  await chooseGames(page)
  await expect(range).toHaveValue('next_7_days')
  await expect(cards).toHaveCount(7)
  await expect(card(2)).toContainText('Mon, Dec 7, 2026 · Tipoff TBD')
  for (const day of [2, 3, 5, 6]) {
    await expect(card(day)).toContainText('No spread available')
    await expect(box(day)).toBeDisabled()
  }
  await selectAll.click()
  await expect(page.getByText('3 games selected', { exact: true })).toBeVisible()
  await range.selectOption({ label: 'This week' })
  await expect(cards).toHaveCount(2)
  await expect(box(1)).toBeChecked()
  await range.selectOption('next_7_days')
  await expect(box(4)).not.toBeChecked()
  await expect(box(7)).not.toBeChecked()
  await expect(box(1)).toBeChecked()
  await box(4).check()
  await advance.click()
  const create = page.getByRole('button', { name: 'Create Run', exact: true })
  await expect(create).toBeEnabled()
  const readsBeforeRefresh = reads.length
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('button', { name: 'Close', exact: true }).click()
  await expect(create).toBeDisabled()
  await page.getByRole('button', { name: 'Review updated games' }).click()
  await expect(box(4)).toBeDisabled()
  await expect(box(4)).not.toBeChecked()
  await expect(box(1)).toBeChecked()
  await advance.click()
  await page.getByText('Review 1 selected games').click()
  const review = page.getByRole('region', { name: 'Finalize Run' })
  await expect(review).toContainText('Away 1 at Home 1')
  await expect(review).not.toContainText('Away 4 at Home 4')
  expect(reads.slice(readsBeforeRefresh)).toEqual(['next_7_days'])
  expect(reads.filter((value, index) => value !== reads[index - 1])).toEqual(['current', 'next_7_days', 'current', 'next_7_days'])
})

test('ignores a delayed range response across rapid window and league switches', async ({ page }) => {
  let rollingRequested = false
  let release!: () => void
  const slowRead = new Promise<void>(resolve => { release = resolve })
  let finish!: () => void
  const delayedResponse = new Promise<void>(resolve => { finish = resolve })
  await page.route(url => url.pathname === '/api/games', async route => {
    const query = new URL(route.request().url()).searchParams
    if (query.get('league') !== 'ncaab') {
      // Repeat the ID to prove a same-ID fixture cannot inherit the old selection.
      return route.fulfill({ json: [{ ...schedule[0], league: 'ncaaf', away_team: 'Football Away', home_team: 'Football Home' }] })
    }
    if (query.get('window') === 'next_7_days') {
      rollingRequested = true
      await slowRead
      await route.fulfill({ json: schedule }).catch(() => {})
      finish()
      return
    }
    return route.fulfill({ json: [schedule[0]] })
  })
  await page.goto('/')
  await chooseGames(page)
  await expect(page.getByRole('checkbox')).toBeChecked()
  const range = page.getByLabel('Date range')
  try {
    await range.selectOption('next_7_days')
    await expect.poll(() => rollingRequested).toBe(true)
    await expect(page.getByRole('article')).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Continue to Finalize' })).toBeDisabled()
    await range.selectOption('current')
    await page.getByLabel('League', { exact: true }).selectOption('ncaaf')
    await chooseGames(page)
    const football = page.getByRole('checkbox', { name: 'Select Football Away at Football Home' })
    await expect(football).toBeEnabled()
    await expect(football).not.toBeChecked()
  } finally {
    release()
  }
  await delayedResponse
  await expect(page.getByRole('article')).toHaveCount(1)
  await expect(page.getByRole('article')).toContainText('Football Home')
  await expect(page.getByRole('button', { name: 'Continue to Finalize' })).toBeDisabled()
})
