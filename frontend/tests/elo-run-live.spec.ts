import { expect, test } from '@playwright/test'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import type { RunResult } from '../src/api/runs'
import type { EloVersion, Strategy } from '../src/api/strategies'
import { completedRun, continueToFinalize } from './support/guided'

test('train Elo locally and execute the older pinned version through the durable worker', async ({ page, request, context }, info) => {
  test.skip(!process.env.LIVE_API, 'Requires the disposable PostgreSQL browser invocation')
  test.setTimeout(120000)
  const socket = createServer()
  await new Promise<void>(done => socket.listen(0, '127.0.0.1', done))
  const address = socket.address()
  if (!address || typeof address === 'string') throw new Error('No fixture port')
  const base = `http://127.0.0.1:${address.port}`
  const origin = new URL(info.project.use.baseURL!).origin
  const directory = mkdtempSync(join(tmpdir(), 'elo-browser-'))
  const metadata = join(directory, 'backend.json')
  await new Promise<void>(done => socket.close(() => done()))
  const child = spawn(resolve('../backend/.venv/bin/python'), [
    resolve('tests/support/live_backend.py'), '--metadata', metadata, '--port', String(address.port), '--origin', origin,
    '--agent-worker', '--league', 'ncaab', '--elo-history', '--saved-quotes',
  ], { env: { ...process.env, CBBD_API_KEY: '', CFBD_API_KEY: '', ODDS_API_KEY: '', BRAVE_SEARCH_API_KEY: '', OLLAMA_API_KEY: '' } })
  let logs = ''
  child.stdout.on('data', data => { logs += data })
  child.stderr.on('data', data => { logs += data })
  const closed = new Promise<void>(done => child.once('close', () => done()))
  child.on('error', error => { logs += String(error) })

  try {
    await expect.poll(async () => {
      if (child.exitCode !== null || !child.pid) throw new Error(logs)
      if (!existsSync(metadata)) return false
      try {
        return (await request.get(`${base}/api/ready`)).ok()
      } catch {
        return false
      }
    }, { timeout: 45000 }).toBe(true)
    // Forward to the basketball fixture without substituting API responses.
    await context.route(url => url.pathname.startsWith('/api/'), async route => {
      const incoming = route.request(), url = new URL(incoming.url())
      const headers = { ...incoming.headers(), origin }
      delete headers.host
      const response = await request.fetch(`${base}${url.pathname}${url.search}`, {
        method: incoming.method(), headers, data: incoming.postDataBuffer() ?? undefined,
      })
      await route.fulfill({ response })
    })
    await page.addInitScript(() => localStorage.setItem('autopredict.league', 'ncaab'))
    const catalog = await request.get(`${base}/api/strategies`)
    expect(catalog.ok()).toBe(true)
    const elo = (await catalog.json() as Strategy[]).find(strategy => strategy.type === 'elo')!
    const versions = async (): Promise<EloVersion[]> => {
      const response = await request.get(`${base}/api/strategies/${elo.id}/configurations`)
      expect(response.ok()).toBe(true)
      return response.json()
    }
    await page.goto('/#/strategies')
    await page.getByLabel('Strategy', { exact: true }).selectOption(elo.id)
    await page.getByRole('button', { name: 'Train Model', exact: true }).click()
    const retrain = page.getByRole('button', { name: 'Retrain Model', exact: true })
    await expect(retrain).toBeEnabled({ timeout: 30000 })
    const [older] = await versions()
    expect(older.version_number).toBe(1)
    await page.getByLabel('K-factor').fill('40')
    await retrain.click()
    await expect.poll(async () => (await versions()).length, { timeout: 30000 }).toBe(2)
    const [latest, pinned] = await versions()
    expect(latest.config.parameters.k).toBe(40)
    expect(pinned.id).toBe(older.id)
    expect(pinned.config).toEqual(older.config)

    await page.goto('/#/runs')
    await page.getByRole('link', { name: 'New simulated run' }).click()
    const picker = page.getByRole('region', { name: 'Choose a strategy' })
    await picker.getByRole('radio', { name: 'Elo Rating' }).check()
    const select = picker.getByLabel('Strategy version')
    await expect(select).toHaveValue(latest.id)
    await select.selectOption(pinned.id)
    const settings = picker.getByRole('region', { name: 'Selected version settings' })
    await expect(settings).toContainText('20 / 60 Elo points')
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 900 })
      const grid = picker.getByRole('radiogroup', { name: 'Strategy' })
      await expect(grid).toHaveCSS('grid-template-columns', width === 1280 ? /^\S+ \S+$/ : /^\S+$/)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      await page.screenshot({ path: info.outputPath(`elo-picker-${width}.png`), fullPage: true, animations: 'disabled' })
      await settings.screenshot({ path: info.outputPath(`elo-selected-version-${width}.png`), animations: 'disabled' })
    }

    await page.getByRole('button', { name: 'Continue to Games' }).click()
    // Elo eligibility depends on the pinned ratings arriving after the game list.
    // Establish a selection explicitly before testing the deselect action.
    await page.getByRole('button', { name: 'Select All eligible games', exact: true }).click({ timeout: 10000 })
    await page.getByRole('button', { name: 'Deselect All' }).click()
    await page.getByRole('checkbox', { name: 'Select UCLA at USC', exact: true }).check()
    await page.getByRole('button', { name: 'Back to Strategy' }).click()
    await expect(select).toHaveValue(pinned.id)
    await page.getByRole('button', { name: 'Continue to Games' }).click()
    await continueToFinalize(page)
    const final = page.getByRole('region', { name: 'Finalize Run' })
    await expect(final).toContainText('Elo Rating')
    await expect(final).toContainText(`v1 — ${pinned.description}`)
    const finalSettings = final.getByRole('region', { name: 'Selected version settings' })
    await expect(finalSettings.locator('time')).toHaveAttribute('datetime', pinned.config.cutoff)
    await expect(finalSettings).toContainText('Margin of victory')
    await expect(finalSettings).toContainText('20 / 60 Elo points')
    await expect(finalSettings).toContainText('75%')
    const posted = page.waitForResponse(response => new URL(response.url()).pathname === '/api/runs' && response.request().method() === 'POST')
    await final.getByRole('button', { name: 'Create Run', exact: true }).click()
    const response = await posted
    expect(response.status()).toBe(201)
    expect(response.request().postDataJSON()).toMatchObject({ strategy_id: elo.id, strategy_version_id: pinned.id })
    const accepted: RunResult = await response.json()
    await expect(page).toHaveURL(new RegExp(accepted.run.id))
    const result = await completedRun(request, base, accepted.run.id)
    expect(result.run.strategy_version_id).toBe(pinned.id)
    expect(result.run.strategy_version?.config).toEqual(pinned.config)
    expect(result.bets).toHaveLength(1)
    expect(result.bets[0].quote_provenance?.bookmaker).toBe('Fictional fixture bookmaker')
    expect(result.bets[0].reasoning).toContain('Elo projects a home margin')
    await page.reload()
    const saved = page.getByRole('region', { name: 'Run summary' })
    await expect(saved).toContainText('Elo Rating')
    const savedSettings = saved.getByRole('region', { name: 'Saved Elo version settings' })
    await expect(savedSettings).toContainText(`v1 — ${pinned.description}`)
    await expect(savedSettings.locator('time')).toHaveAttribute('datetime', pinned.config.cutoff)
    await expect(savedSettings).toContainText('Margin of victory')
    await expect(savedSettings).toContainText('20 / 60 Elo points')
    await expect(savedSettings).toContainText('75%')
    await expect(page.getByRole('region', { name: 'Execution progress' })).toContainText('1 saved Bets.')
    console.log(`Saved Elo artifact ${pinned.id} and run ${result.run.id}`)
  } finally {
    if (child.exitCode === null && child.pid) child.kill('SIGTERM')
    await closed
    expect(existsSync(metadata), logs).toBe(false)
    rmSync(directory, { recursive: true, force: true })
  }
})
