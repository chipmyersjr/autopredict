import { test, expect, type Page } from '@playwright/test'
import type { HistoricalCoverage, HistoricalJob } from '../src/api/historical'

const url = '/#/data-management'
const firstId = '211f158a-61c4-457f-b685-3ee2c0233a1a'
const resumedId = 'd1e758c7-b323-4f39-86f6-262b56fe11e8'
const timestamp = '2026-12-30T20:30:00Z'
const counts = {
  games: 8, expected_games: null, final_scores: 6, games_with_linked_teams: 7,
  team_box_scores: 5, player_box_scores: 2, lines: 4,
}
const source = {
  pending_partitions: 2, partition_counts: { partial: 1 }, gaps: { empty_source_slice: 1 },
}
const coverage: HistoricalCoverage = {
  active_job_id: null, latest_job_id: null, latest_status: null, last_success_at: null,
  source_quota: {
    used: 12, reserved: 2, local_limit: 900, protected_for_refresh: 150, backfill_remaining: 736,
    resets_at: '2027-01-01T00:00:00Z', retry_at: null,
  },
  totals: { ...counts, seasons: 1 },
  seasons: [{ ...counts, ...source, season: 2027, linked_teams: 10, sources: { cbbd: source } }],
}
const emptyCoverage: HistoricalCoverage = {
  ...coverage,
  totals: {
    games: 0, expected_games: null, final_scores: 0, games_with_linked_teams: 0,
    team_box_scores: 0, player_box_scores: 0, lines: 0, seasons: 0,
  },
  seasons: [],
}
const running: HistoricalJob = {
  job_id: firstId, status: 'running', planned_partitions: 3, finished_partitions: 1,
  partition_counts: { complete: 1, running: 1, pending: 1 },
  counts: { rows: 8, applied: 6, unchanged: 2 },
  current_partition: {
    source: 'hoopr', dataset: 'team_box', season: 2027, slice_key: 'season', status: 'running',
    checkpoint: { row: 100 },
  },
  error: null, error_count: 0, conflict_count: 0,
}
const missingKey = {
  provider: 'cbbd', reason: 'missing_credentials', required_env: 'CBBD_API_KEY',
  message: 'CBBD_API_KEY is missing. Add it to your private runtime.env and recreate backend and worker.',
}

async function openBasketballHistory(page: Page) {
  await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
  await page.goto(url)
}

test('starts once, reconnects on reload and navigation, cancels and resumes with a new request', async ({ page }) => {
  await page.clock.install()
  let job: HistoricalJob | null = null
  const requests: string[] = []
  let statusReads = 0
  let unblockStart!: () => void
  const startGate = new Promise<void>(resolve => { unblockStart = resolve })
  await page.route('**/api/historical/**', async route => {
    const { pathname, searchParams } = new URL(route.request().url())
    if (pathname.endsWith('/coverage')) {
      expect(searchParams.get('league')).toBe('ncaab')
      return route.fulfill({ json: {
        ...(job ? coverage : emptyCoverage),
        active_job_id: job?.status === 'running' ? job.job_id : null,
        latest_job_id: job?.job_id ?? null, latest_status: job?.status ?? null,
        last_success_at: job?.status === 'complete' ? timestamp : null,
      } })
    }
    if (pathname.endsWith('/sync')) {
      expect(route.request().method()).toBe('POST')
      const body = route.request().postDataJSON()
      expect(body).toEqual({ league: 'ncaab', request_id: expect.stringMatching(/^[\da-f-]{36}$/) })
      requests.push(body.request_id)
      await startGate
      job = requests.length === 1 ? running : {
        ...running, job_id: resumedId, status: 'complete', finished_partitions: 3,
        partition_counts: { complete: 3 },
      }
      return route.fulfill({ status: 202, json: { job_id: job.job_id, status: job.status } })
    }
    if (pathname.endsWith('/cancel')) {
      expect(pathname).toContain(firstId)
      expect(route.request().method()).toBe('POST')
      job = { ...running, status: 'canceled' }
      return route.fulfill({ json: job })
    }
    expect(pathname.endsWith(`/${job?.job_id}`)).toBe(true)
    statusReads++
    return route.fulfill({ json: job })
  })
  await page.route(request => ['/api/games', '/api/strategies'].includes(request.pathname), route => route.fulfill({ json: [] }))
  await openBasketballHistory(page)
  await expect(page.getByRole('link', { name: 'Data Management' })).toHaveAttribute('aria-current', 'page')
  await expect(page.getByText('No historical games stored yet.')).toBeVisible()
  await expect(page.getByText('Unavailable', { exact: true })).toBeVisible()
  const sync = page.getByRole('button', { name: 'Sync Historical Data' })
  await sync.evaluate(element => {
    const button = element as HTMLButtonElement
    button.click()
    button.click()
  })
  await expect(page.getByRole('button', { name: 'Syncing…' })).toBeDisabled()
  await expect.poll(() => requests.length).toBe(1)
  unblockStart()
  const progress = page.getByRole('progressbar', { name: 'Historical sync partitions' })
  await expect(progress).toHaveAttribute('value', '1')
  await page.reload()
  await expect(progress).toHaveAttribute('max', '3')
  expect(requests).toHaveLength(1)
  await page.getByRole('link', { name: 'Games', exact: true }).click()
  await expect(page).toHaveURL(/#\/games$/)
  await page.getByRole('link', { name: 'Data Management' }).click()
  await expect(progress).toBeVisible()

  const details = page.getByRole('button', { name: 'View sync details' })
  await details.focus()
  await page.keyboard.press('Enter')
  const drawer = page.getByRole('dialog', { name: 'Sync details' })
  await expect(drawer.getByRole('button', { name: 'Close' })).toBeFocused()
  await expect(drawer).toContainText('SportsDataverse hoopR')
  await expect(drawer).toContainText('Row 100')
  await expect(drawer).toContainText('736')
  await page.keyboard.press('Tab')
  await expect(drawer.getByRole('button', { name: 'Cancel sync' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(drawer.getByRole('status')).toHaveText('Canceled')
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await expect(details).toBeFocused()
  await expect(page.getByText('Saved progress is kept.', { exact: false })).toBeVisible()
  await sync.click()
  await expect(page.getByText('Complete', { exact: true })).toBeVisible()
  await expect(page.getByText('Last successful sync')).toContainText('Dec 30, 2026')
  expect(new Set(requests).size).toBe(2)

  const readsAfterCompletion = statusReads
  await page.clock.runFor(2500)
  expect(statusReads).toBe(readsAfterCompletion)
  await page.reload()
  await expect(progress).toHaveAttribute('value', '3')
  await expect(sync).toBeEnabled()
})

test('shows bulk-only access, key remediation, unknown coverage and paged errors on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const job: HistoricalJob = { ...running, status: 'partial', error: missingKey, error_count: 51, conflict_count: 1 }
  const offsets: number[] = []
  await page.route('**/api/historical/**', route => {
    const { pathname, searchParams } = new URL(route.request().url())
    if (pathname.endsWith('/coverage')) return route.fulfill({ json: { ...coverage, latest_job_id: firstId, latest_status: job.status } })
    if (pathname.endsWith('/errors')) {
      expect(searchParams.get('limit')).toBe('50')
      const offset = Number(searchParams.get('offset'))
      offsets.push(offset)
      const firstPage = [{ ...missingKey, dataset: 'games', season: 2027, slice_key: '2026-12-27' },
        ...Array.from({ length: 49 }, () => ({ source: 'hoopr', reason: 'unsupported_asset_format' }))]
      const secondPage = [{ provider: 'cbbd', reason: 'conflicting_final_score', conflict_id: 'fixture-conflict', resolved_at: null }]
      return route.fulfill({ json: { items: offset ? secondPage : firstPage, offset, limit: 50, total: 51, next_offset: offset ? null : 50 } })
    }
    return route.fulfill({ json: job })
  })
  await openBasketballHistory(page)
  await expect(page.getByText('Partial', { exact: true })).toBeVisible()
  await expect(page.getByText('Bulk-only access.')).toBeVisible()
  await expect(page.getByText(missingKey.message)).toBeVisible()
  await expect(page.getByRole('cell', { name: 'Unknown', exact: true })).toBeVisible()
  await expect(page.getByRole('cell', { name: '4 (50%)', exact: true })).toBeVisible()
  const metrics = page.getByRole('definition').first()
  await expect(metrics).toHaveText('8')
  const stacked = await page.locator('.historical-metrics > div').evaluateAll(cards => {
    const bounds = cards.map(card => card.getBoundingClientRect())
    return bounds.every((card, index) => index === 0 || card.x === bounds[0].x && card.y > bounds[index - 1].bottom)
  })
  expect(stacked).toBe(true)
  const tableRegion = page.getByRole('region', { name: 'Scrollable season coverage table', exact: true })
  await tableRegion.focus()
  await expect(tableRegion).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect.poll(() => tableRegion.evaluate(element => element.scrollLeft)).toBeGreaterThan(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)

  await page.getByRole('button', { name: 'View sync details' }).click()
  const drawer = page.getByRole('dialog', { name: 'Sync details' })
  await drawer.getByText('1 season with gaps or pending slices').click()
  await expect(drawer.getByText('CollegeBasketballData (CBBD) · 2 pending · 1 empty source slice')).toBeVisible()
  await expect(drawer.getByText('1–50 of 51')).toBeVisible()
  await expect(drawer.getByText('games · Season 2027 · 2026-12-27')).toBeVisible()
  const next = drawer.getByRole('button', { name: 'Next errors' })
  await next.click()
  await expect(drawer.getByText('51 of 51')).toBeVisible()
  await expect(drawer.getByText('Unresolved conflict')).toBeVisible()
  await expect(next).toBeDisabled()
  await drawer.getByRole('button', { name: 'Previous errors' }).click()
  await expect(drawer.getByText('1–50 of 51')).toBeVisible()
  expect(offsets).toEqual([0, 50, 0])
})

test('stops polling when switching to the unsupported league and recovers on return', async ({ page }) => {
  await page.clock.install()
  let requests = 0
  await page.route('**/api/historical/**', route => {
    requests++
    return route.fulfill({ json: new URL(route.request().url()).pathname.endsWith('/coverage') ?
      { ...coverage, active_job_id: firstId, latest_job_id: firstId, latest_status: 'running' } : running })
  })
  await openBasketballHistory(page)
  await expect(page.getByRole('progressbar')).toBeVisible()
  const league = page.getByRole('combobox', { name: 'League' })
  await league.selectOption('ncaaf')
  await expect(page.getByRole('heading', { name: 'Historical sync is unavailable for NCAA Football' })).toBeVisible()
  await expect(page.getByRole('button', { name: /Sync Historical Data|Syncing/ })).toHaveCount(0)
  const requestsBefore = requests
  await page.clock.runFor(2500)
  expect(requests).toBe(requestsBefore)
  await league.selectOption('ncaab')
  await expect(page.getByRole('progressbar')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Syncing…' })).toBeDisabled()
})

for (const scenario of [
  { status: 'quota_paused', text: 'Quota paused', reason: 'provider_rate_limit', message: 'CollegeBasketballData temporarily limited requests. Retry later.' },
  { status: 'failed', text: 'Failed', reason: 'provider_failure', message: 'CollegeBasketballData could not complete the request. Retry later.' },
] as const) {
  test(`distinguishes ${scenario.text} with saved coverage and a retry action`, async ({ page }) => {
    await page.route('**/api/historical/**', route => route.fulfill({
      json: new URL(route.request().url()).pathname.endsWith('/coverage')
        ? { ...coverage, latest_job_id: firstId, latest_status: scenario.status }
        : { ...running, status: scenario.status, error: {
          provider: 'cbbd', reason: scenario.reason, message: scenario.message,
          retry_at: scenario.status === 'quota_paused' ? '2027-01-01T00:00:00Z' : undefined,
        } },
    }))
    await openBasketballHistory(page)
    await expect(page.getByText(scenario.text, { exact: true })).toBeVisible()
    await expect(page.getByText(scenario.message)).toBeVisible()
    if (scenario.status === 'quota_paused') await expect(page.getByText('Retry after')).toContainText('Dec 31, 2026')
    await expect(page.getByRole('rowheader', { name: '2027' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Sync Historical Data' })).toBeEnabled()
  })
}
