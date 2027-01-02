import { expect, test } from '@playwright/test'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import type { RunResult } from '../src/api/runs'
import type { Strategy, XGBoostVersion } from '../src/api/strategies'
import { completedRun, continueToFinalize } from './support/guided'

test('XGBoost runs the older locally trained artifact through the durable worker', async ({ page, request, context }, info) => {
  test.skip(!process.env.LIVE_API, 'Requires the disposable PostgreSQL browser invocation')
  test.setTimeout(120000)
  const socket = createServer()
  await new Promise<void>(done => socket.listen(0, '127.0.0.1', done))
  const address = socket.address()
  if (!address || typeof address === 'string') throw new Error('No fixture port')
  const base = `http://127.0.0.1:${address.port}`
  const origin = new URL(info.project.use.baseURL!).origin
  const directory = mkdtempSync(join(tmpdir(), 'xgboost-browser-'))
  const metadata = join(directory, 'backend.json')
  await new Promise<void>(done => socket.close(() => done()))
  const child = spawn(resolve('../backend/.venv/bin/python'), [
    resolve('tests/support/live_backend.py'), '--metadata', metadata, '--port', String(address.port), '--origin', origin,
    '--agent-worker', '--league', 'ncaab', '--xgboost-history', '--saved-quotes',
  ], { env: { ...process.env, CBBD_API_KEY: '', CFBD_API_KEY: '', ODDS_API_KEY: '', BRAVE_SEARCH_API_KEY: '', OLLAMA_API_KEY: '' } })
  let logs = ''
  child.stdout.on('data', data => { logs += data })
  child.stderr.on('data', data => { logs += data })
  child.on('error', error => { logs += String(error) })
  const closed = new Promise<void>(done => child.once('close', () => done()))
  try {
    await expect.poll(async () => {
      if (child.exitCode !== null || !child.pid) throw new Error(logs)
      if (!existsSync(metadata)) return false
      return (await request.get(`${base}/api/ready`).catch(() => null))?.ok() ?? false
    }, { timeout: 45000 }).toBe(true)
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
    const strategy = (await catalog.json() as Strategy[]).find(item => item.type === 'xgboost')!
    const versions = async (): Promise<XGBoostVersion[]> => {
      const response = await request.get(`${base}/api/strategies/${strategy.id}/configurations`)
      expect(response.ok()).toBe(true)
      return response.json()
    }
    await page.goto('/#/strategies')
    await page.getByLabel('Strategy', { exact: true }).selectOption(strategy.id)
    await page.getByRole('button', { name: 'Train Model', exact: true }).click()
    const retrain = page.getByRole('button', { name: 'Retrain Model', exact: true })
    await expect(retrain).toBeEnabled({ timeout: 30000 })
    const [original] = await versions()
    expect(original.version_number).toBe(1)
    await retrain.click()
    await expect.poll(async () => (await versions()).length, { timeout: 30000 }).toBe(2)
    const [latest, pinned] = await versions()
    expect(latest.version_number).toBe(2)
    expect(pinned).toEqual(original)

    await page.goto('/#/runs')
    await page.getByRole('link', { name: 'New simulated run' }).click()
    await page.getByRole('radio', { name: 'XGBoost' }).check()
    const select = page.getByLabel('Strategy version')
    await expect(select).toHaveValue(latest.id)
    await select.selectOption(pinned.id)
    const continueToGames = page.getByRole('button', { name: 'Continue to Games' })
    await continueToGames.click()
    await page.getByRole('button', { name: 'Deselect All' }).click()
    await page.getByRole('checkbox', { name: 'Select UCLA at USC', exact: true }).check()
    await page.getByRole('button', { name: 'Back to Strategy' }).click()
    await expect(select).toHaveValue(pinned.id)
    await continueToGames.click()
    await continueToFinalize(page)
    const final = page.getByRole('region', { name: 'Finalize Run' })
    const label = `v1 — ${pinned.description}`
    await expect(final).toContainText('XGBoost')
    await expect(final).toContainText(label)
    await expect(final.getByRole('region', { name: 'Selected version settings' }).locator('time'))
      .toHaveAttribute('datetime', pinned.config.cutoff)
    const posted = page.waitForResponse(response => new URL(response.url()).pathname === '/api/runs' && response.request().method() === 'POST')
    await final.getByRole('button', { name: 'Create Run', exact: true }).click()
    const response = await posted
    expect(response.status()).toBe(201)
    expect(response.request().postDataJSON()).toMatchObject({ strategy_id: strategy.id, strategy_version_id: pinned.id })
    const accepted: RunResult = await response.json()
    await expect(page).toHaveURL(new RegExp(accepted.run.id))
    const result = await completedRun(request, base, accepted.run.id)
    expect(result.run.strategy_version_id).toBe(pinned.id)
    expect(result.run.strategy_version?.config).toEqual(pinned.config)
    expect(result.bets).toHaveLength(1)
    expect(result.bets[0].reasoning).toContain('XGBoost projects a home margin')
    expect(result.bets[0].quote_provenance?.bookmaker).toBe('Fictional fixture bookmaker')
    await page.reload()
    const saved = page.getByRole('region', { name: 'Run summary' })
    await expect(saved).toContainText('XGBoost')
    const settings = saved.getByRole('region', { name: 'Saved XGBoost version settings' })
    await expect(settings).toContainText(label)
    await expect(settings.locator('time')).toHaveAttribute('datetime', pinned.config.cutoff)
  } finally {
    if (child.exitCode === null && child.pid) child.kill('SIGTERM')
    await closed
    expect(existsSync(metadata), logs).toBe(false)
    rmSync(directory, { recursive: true, force: true })
  }
})
