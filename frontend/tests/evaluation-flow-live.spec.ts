import { test, expect } from '@playwright/test'
import { execFileSync, spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { createServer } from 'node:net'
import { completedRun, continueToFinalize } from './support/guided'
import type { Game } from '../src/api/games'
import type { RunEvaluation } from '../src/api/runs'
import type { Strategy, StrategyVersion } from '../src/api/strategies'
import type { ReflectionJob } from '../src/api/reflections'

// Same migrated disposable database and injected transports as BE-10. All
// application writes come from the UI; the helper only supplies fictional
// provider responses and stored final scores. Each viewport owns its database.
for (const league of ['ncaaf', 'ncaab'] as const)
for (const width of [390, 1440]) test(`${league} version to reflection and fresh comparison at ${width}px`, async ({ page, request, context }) => {
  test.skip(!process.env.LIVE_API, 'Requires disposable PostgreSQL browser acceptance')
  test.setTimeout(180000)
  page.setDefaultTimeout(15000)
  const directory = mkdtempSync(join(tmpdir(), 'evaluation-browser-'))
  const metadata = join(directory, 'backend.json')
  const python = resolve('../backend/.venv/bin/python')
  const helper = resolve('tests/support/live_backend.py')
  const socket = createServer()
  await new Promise<void>(done => socket.listen(0, '127.0.0.1', done))
  const address = socket.address()
  if (!address || typeof address === 'string') throw new Error('No fixture port')
  const port = address.port
  await new Promise<void>(done => socket.close(() => done()))
  const base = `http://127.0.0.1:${port}`
  const origin = new URL(test.info().project.use.baseURL!).origin
  const env = { ...process.env, CFBD_API_KEY: '', ODDS_API_KEY: '', BRAVE_SEARCH_API_KEY: '', OLLAMA_API_KEY: '', OLLAMA_HOST: 'http://127.0.0.1:9', PYTHONDONTWRITEBYTECODE: '1' }
  const child = spawn(python, [helper, '--metadata', metadata, '--port', String(port), '--origin', origin, '--agent-worker', '--saved-quotes', '--league', league], { env })
  let logs = ''
  child.stdout.on('data', data => { logs += data }); child.stderr.on('data', data => { logs += data })
  const fixture = (...args: string[]) => execFileSync(python, [helper, '--metadata', metadata, ...args], { env, encoding: 'utf8', timeout: 15000 })
  const get = async <T,>(path: string): Promise<T> => {
    const response = await request.get(`${base}/api${path}`, { timeout: 10000 })
    expect(response.ok(), await response.text()).toBe(true)
    return response.json()
  }
  let failOnce = ''
  try {
    await expect.poll(async () => {
      if (child.exitCode !== null) throw new Error(logs)
      try { return existsSync(metadata) && (await request.get(`${base}/api/ready`)).ok() } catch { return false }
    }, { timeout: 45000 }).toBe(true)
    await context.route(url => url.pathname.startsWith('/api/'), async route => {
      const incoming = route.request(), url = new URL(incoming.url())
      if (failOnce && url.pathname.endsWith(failOnce)) {
        return route.abort('failed')
      }
      const headers = { ...incoming.headers(), origin }
      delete headers.host
      const response = await request.fetch(`${base}${url.pathname}${url.search}`, {
        timeout: 10000,
        method: incoming.method(), headers, data: incoming.postDataBuffer() ?? undefined,
      })
      await route.fulfill({ response })
    })
    await page.setViewportSize({ width, height: 1000 })
    const profile = league === 'ncaab' ? 'BasketballExpert' : 'FootballAnalysisExpert'
    const strategies = await get<Strategy[]>('/strategies')
    const agent = strategies.find(s => s.type === 'agent' && s.config.profile === profile && s.is_active)!
    expect(agent).toBeTruthy()
    if (league === 'ncaab') expect(agent.id).toBe('40000000-0000-4000-8000-000000000003')
    const other = strategies.find(s => s.type === 'agent' && s.id !== agent.id)!
    const otherVersions = await get<StrategyVersion[]>(`/strategies/${other.id}/versions`)
    const otherReflections = await get(`/strategies/${other.id}/reflections`)
    const versionsPath = `/strategies/${agent.id}/versions`
    const initial = (await get<StrategyVersion[]>(versionsPath))[0]
    expect(initial.version_number).toBe(1)
    if (league === 'ncaab') expect(JSON.stringify(initial.config)).toContain('basketball')
    await page.goto('/#/strategies')
    await page.getByRole('combobox', { name: 'League', exact: true }).selectOption(league)
    await page.getByLabel('Strategy', { exact: true }).selectOption(agent.id)
    await expect(page.getByRole('main')).toContainText(agent.description!)
    await page.getByRole('button', { name: 'Version History', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Copy v1 into draft', exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Configuration', exact: true }).click()
    await page.getByLabel('Version description').fill(`Browser baseline ${width}`)
    await page.getByLabel('Minimum confidence (%)', { exact: true }).fill('60')
    await page.getByLabel('Max searches per game', { exact: true }).fill('1')
    await page.getByRole('button', { name: 'Save new version', exact: true }).click()
    await expect(page.getByRole('status')).toContainText(`Browser baseline ${width}`)
    const baseline = (await get<StrategyVersion[]>(versionsPath))[0]
    expect(baseline.config).toEqual({ ...initial.config, min_confidence: 60, max_searches_per_game: 1 })
    const games = (await get<Game[]>(`/games?window=current&league=${league}`)).filter(g => g.status === 'scheduled' && g.markets.some(m => m.selections.length === 2))
    expect(games).toHaveLength(4)
    const sourceGames = games.slice(0, 2), freshGames = games.slice(2)
    fixture('--control', JSON.stringify(Object.fromEntries(games.map((g, i) => [g.id, {
      confidence: i % 2 === 0 ? 90 : 50, ...(i === 3 ? { mode: 'search_error' } : {}),
    }]))))
    const create = async (version: StrategyVersion, selected: Game[], name: string) => {
      await page.goto('/#/games')
      await page.getByRole('button', { name: 'Create simulated run', exact: true }).click()
      await page.getByRole('radio', { name: new RegExp(agent.name) }).check()
      await page.getByLabel('Strategy version').selectOption(version.id)
      await page.getByRole('button', { name: 'Continue to Games', exact: true }).click()
      for (const game of games) {
        const checkbox = page.getByRole('checkbox', { name: `Select ${game.away_team} at ${game.home_team}`, exact: true })
        if (await checkbox.isEnabled()) await checkbox.setChecked(selected.some(g => g.id === game.id))
      }
      await continueToFinalize(page)
      await page.getByLabel('Run name (optional)').fill(name)
      await page.getByLabel('Starting bankroll').fill('100.00')
      await page.getByLabel('Stake per Bet', { exact: false }).fill('10.00')
      const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/runs' && r.request().method() === 'POST')
      await page.getByRole('button', { name: 'Create Run', exact: true }).click()
      const created = await (await response).json()
      expect(created.run.strategy_version_id).toBe(version.id)
      expect(created.run.strategy_id).toBe(agent.id)
      expect([...created.run.game_ids].sort()).toEqual(selected.map(g => g.id).sort())
      await expect(page).toHaveURL(new RegExp(created.run.id))
      const saved = await completedRun(request, base, created.run.id)
      expect(saved.bets).toHaveLength(1)
      expect(saved.run.strategy_version?.config).toEqual(version.config)
      return saved.run.id
    }
    const evaluate = (id: string) => get<RunEvaluation>(`/runs/${id}/evaluation`)
    const settle = async (id: string) => {
      await page.goto('/#/runs')
      await page.goto(`/#/runs/${id}`)
      await expect(page.getByRole('button', { name: 'Settle completed games', exact: true })).toBeEnabled()
      const response = page.waitForResponse(r => r.url().endsWith(`/runs/${id}/settle`))
      await page.getByRole('button', { name: 'Settle completed games', exact: true }).click()
      expect((await response).ok()).toBe(true)
    }
    const supplyResults = (id: string, rows: RunEvaluation['rows']) => {
      const results = join(directory, 'results.json')
      writeFileSync(results, JSON.stringify(Object.fromEntries(rows.map(row => {
        const home = row.side === 'home' || row.side === row.home_team
        const win = row.disposition === 'accepted'
        return [row.game_id, { status: 'completed', home_score: home === win ? 21 : 14, away_score: home === win ? 14 : 21 }]
      }))))
      fixture('--finalize-run', id, '--results', results)
    }
    const sourceId = await create(baseline, sourceGames, `Reflection source ${width}`)
    const sourceRows = (await evaluate(sourceId)).rows
    expect(sourceRows.map(r => r.disposition).sort()).toEqual(['abstained', 'accepted'])
    // Settle once, then correct the abstention. Reflection must freeze the
    // current revision without changing the accepted Bet's financial result.
    supplyResults(sourceId, sourceRows.map(row => ({ ...row, disposition: 'accepted' })))
    await settle(sourceId)
    supplyResults(sourceId, sourceRows)
    await settle(sourceId)
    const original = await get(`/runs/${sourceId}`)
    const originalBets = await get(`/runs/${sourceId}/bets`)
    const originalEvaluation = await evaluate(sourceId)
    expect(originalEvaluation.rows.find(r => r.disposition === 'abstained')?.settlement_revision).toBe(2)
    const tracePaths = sourceRows.map(r => `/runs/${sourceId}/predictions/${r.prediction_id}/searches`)
    const originalTraces = await Promise.all(tracePaths.map(p => get(p)))
    const reopenSource = async () => {
      await page.goto('/#/runs')
      await page.getByRole('link', { name: `Reflection source ${width}`, exact: true }).click()
      await expect(page.getByRole('region', { name: 'Run summary' })).toContainText(baseline.description)
      const bets = page.getByRole('region', { name: 'Saved Bets', exact: true })
      await expect(bets.locator('summary')).toHaveCount(1)
      await bets.locator('summary').click()
      await expect(bets).toContainText('Controlled fictional research supports this saved spread selection.')
      await expect(bets).toContainText('Confidence Score: 90%')
      await expect(bets).toContainText('Stake 10.00')
      const evaluation = page.getByRole('region', { name: 'Forecast evaluation', exact: true })
      await expect(evaluation).toContainText('Abstained forecasts: 1')
      const accepted = evaluation.locator('details').filter({ has: page.locator('summary', { hasText: '· accepted ·' }) })
      await accepted.locator('summary').click()
      await expect(accepted).toContainText('Executed Bet: Yes')
      const history = accepted.getByRole('region', { name: 'Saved search history', exact: true })
      await expect(history).toContainText(`https://example.test/${league === 'ncaab' ? 'basketball' : 'football'}`)
      await expect(history).toContainText('Incomplete evidence')
      const abstention = evaluation.locator('summary').filter({ hasText: '· abstained ·' })
      await abstention.click()
      await expect(evaluation).toContainText('No · zero stake exposure')
      await expect(evaluation).toContainText('Controlled fictional research supports this saved spread selection.')
      await expect(evaluation).toContainText(`https://example.test/${league === 'ncaab' ? 'basketball' : 'football'}`)
      await expect(evaluation).toContainText('Fictional fixture bookmaker')
    }
    await reopenSource()
    await page.goto('/#/strategies')
    await page.getByLabel('Strategy', { exact: true }).selectOption(agent.id)
    await page.getByRole('button', { name: 'Reflections', exact: true }).click()
    await expect(page.getByText('No saved reflections.', { exact: true })).toBeVisible()
    await page.getByLabel('Completed Run').selectOption(sourceId)
    await expect(page.getByText('Selected-run eligible predictions: 2', { exact: true })).toBeVisible()
    await expect(page.getByRole('alert')).toContainText('Small sample warning')
    const launched = page.waitForResponse(r => new URL(r.url()).pathname === `/api/strategies/${agent.id}/reflections` && r.request().method() === 'POST')
    await page.getByRole('button', { name: 'Launch reflection', exact: true }).click()
    const job: ReflectionJob = await (await launched).json()
    expect(job).toMatchObject({ strategy_id: agent.id, source_run_id: sourceId, base_version_id: baseline.id })
    const reflection = page.getByRole('article', { name: 'Saved reflection' })
    await expect(reflection.getByRole('status')).toContainText('Status: completed', { timeout: 30000 })
    await expect(reflection).toContainText('Cumulative eligible predictions:')
    await expect(reflection.getByRole('button', { name: 'Approve selected changes' })).toBeDisabled()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    if (process.env.ACCEPTANCE_SCREENSHOTS) await page.screenshot({path: join(process.env.ACCEPTANCE_SCREENSHOTS, `${league}-review-${width}.png`), fullPage:true})
    await reflection.getByLabel('Accept confidence change', { exact: true }).check()
    await reflection.getByLabel('New version description', { exact: true }).fill(`Reviewed successor ${width}`)
    await reflection.getByRole('button', { name: 'Approve selected changes', exact: true }).click()
    await expect(reflection).toContainText('Review approve')
    const successor = (await get<StrategyVersion[]>(versionsPath))[0]
    expect(successor.parent_version_id).toBe(baseline.id)
    expect(successor.description).toBe(`Reviewed successor ${width}`)
    expect(successor.config).toEqual({ ...baseline.config, system_prompt: {
      ...(baseline.config as { system_prompt: Record<string, string> }).system_prompt,
      confidence: (baseline.config as { system_prompt: Record<string, string> }).system_prompt.confidence + ' Explicitly acknowledge evidence gaps.',
    } })
    const compare = async () => {
      await page.goto('/#/dashboard')
      await page.getByLabel('Strategy', { exact: true }).selectOption(agent.id)
      await page.getByLabel('Baseline version').selectOption(baseline.id)
      await page.getByLabel('Candidate version').selectOption(successor.id)
      await page.getByLabel('Reflected source Run to exclude').selectOption(sourceId)
      return page.getByRole('region', { name: 'Fresh version comparison', exact: true })
    }
    await expect(await compare()).toContainText('No fresh comparable shared games yet.')
    // Predict both versions before supplying any held-out outcome.
    const left = await create(baseline, freshGames, `Fresh baseline ${width}`)
    const right = await create(successor, freshGames, `Fresh successor ${width}`)
    const freshRows = (await evaluate(left)).rows
    expect(freshRows.every(r => !sourceRows.some(s => s.game_id === r.game_id))).toBe(true)
    supplyResults(left, freshRows)
    await settle(left); await settle(right)
    const freshEvaluation = await evaluate(right)
    expect(freshEvaluation.coverage).toEqual({ numerator: 1, denominator: 2, value: .5 })
    expect(freshEvaluation.all_forecasts.probability_contracts['decisive-spread-v1'].brier.value).toBeCloseTo(.13)
    // A transient read failure must preserve the real saved data and be retryable.
    failOnce = `/runs/${right}/evaluation`
    await page.reload()
    await expect(page.getByRole('button', { name: 'Retry evaluation', exact: true })).toBeVisible()
    failOnce = ''
    await page.getByRole('button', { name: 'Retry evaluation', exact: true }).click()
    const detail = page.getByRole('region', { name: 'Forecast evaluation', exact: true })
    await expect(detail).toContainText('Brier: 0.130')
    failOnce = '/searches'
    await detail.locator('summary').filter({ hasText: '· abstained ·' }).click()
    await expect(detail.getByRole('button', { name: 'Retry search history', exact: true })).toBeVisible()
    failOnce = ''
    await detail.getByRole('button', { name: 'Retry search history', exact: true }).click()
    await expect(detail.getByRole('region', { name: 'Saved search history', exact: true })).toContainText('· failed')
    const detailText = await detail.getByRole('region', { name: 'All valid forecasts (including abstentions)', exact: true }).textContent()
    failOnce = '/comparison'
    const comparison = await compare()
    await expect(comparison.getByRole('button', { name: 'Retry comparison', exact: true })).toBeVisible()
    failOnce = ''
    await comparison.getByRole('button', { name: 'Retry comparison', exact: true }).click()
    await expect(comparison).toContainText('Shared games: 2 · Excluded reflected games: 2')
    for (const name of ['Baseline paired results', 'Candidate paired results']) {
      const paired = comparison.getByRole('region', { name, exact: true })
      await expect(paired).toContainText('Unmatched observations: 0')
      await expect(paired).toContainText('Brier: 0.130')
      await expect(paired).toContainText('50.00% (1 / 2)')
      await expect(paired).toContainText('Failed rate: 50.00% (1 / 2)')
    }
    await page.getByLabel('Version', { exact: true }).selectOption(successor.id)
    const overall = page.getByRole('region', { name: 'Overall forecast evaluation', exact: true })
    await expect(overall.getByRole('region', { name: 'All valid forecasts (including abstentions)', exact: true })).toHaveText(detailText!)
    const dashboard = await get<{ evaluation: RunEvaluation }>(`/dashboard?league=${league}&strategy_id=${agent.id}&strategy_version_id=${successor.id}`)
    expect(dashboard.evaluation.all_forecasts).toEqual(freshEvaluation.all_forecasts)
    expect(dashboard.evaluation.executed_only).toEqual(freshEvaluation.executed_only)
    expect(dashboard.evaluation.coverage).toEqual(freshEvaluation.coverage)
    expect(dashboard.evaluation.search_diagnostics).toEqual(freshEvaluation.search_diagnostics)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await reopenSource()
    expect(await get(`/runs/${sourceId}`)).toEqual(original)
    expect(await get(`/runs/${sourceId}/bets`)).toEqual(originalBets)
    expect(await evaluate(sourceId)).toEqual(originalEvaluation)
    expect(await Promise.all(tracePaths.map(p => get(p)))).toEqual(originalTraces)
    expect((await get<StrategyVersion[]>(versionsPath)).find(v => v.id === baseline.id)?.config).toEqual(baseline.config)
    expect((await get<StrategyVersion[]>(versionsPath)).find(v => v.id === initial.id)?.config).toEqual(initial.config)
    const reflections = await get<ReflectionJob[]>(`/strategies/${agent.id}/reflections`)
    expect(reflections.map(r => r.id)).toContain(job.id)
    expect(reflections.every(r => r.strategy_id === agent.id)).toBe(true)
    expect(await get<StrategyVersion[]>(`/strategies/${other.id}/versions`)).toEqual(otherVersions)
    expect(await get(`/strategies/${other.id}/reflections`)).toEqual(otherReflections)
  } finally {
    if (child.exitCode === null) {
      const exited = new Promise<void>(done => child.once('exit', () => done()))
      child.kill('SIGTERM')
      const timer = setTimeout(() => child.kill('SIGKILL'), 15000)
      try { await exited } finally { clearTimeout(timer) }
    }
    expect(existsSync(metadata), logs).toBe(false)
    rmSync(directory, { recursive: true, force: true })
  }
})
