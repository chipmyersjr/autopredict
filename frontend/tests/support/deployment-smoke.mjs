// Read-only acceptance against the retained development application.
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'

const directory = process.argv[2]
if (!directory) throw Error('Supply a screenshot directory')
await mkdir(directory, { recursive: true })
async function get(path) {
  const response = await fetch('http://127.0.0.1:8000/api/' + path)
  console.log(response.status, path)
  assert.equal(response.status, 200)
  return response.json()
}
await get('ready')
const strategies = await get('strategies')
const agent = strategies.find(s => s.name === 'FootballAnalysisExpert')
const runs = (await get('runs')).filter(r => r.strategy_id === agent.id && r.execution_status === 'completed')
assert.ok(runs.length)
for (const strategy of strategies) await get('strategies/' + strategy.id + '/versions')
for (const path of ['strategies/' + agent.id + '/reflections', 'dashboard', 'dashboard?strategy_id=' + agent.id,
  'runs/' + runs[0].id, 'runs/' + runs[0].id + '/evaluation']) await get(path)
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL ?? 'chrome' })
try {
  for (const width of [390, 1440]) {
    const page = await browser.newPage({viewport:{width,height:960}})
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
    page.on('response', r => { if (r.status() >= 400) errors.push(r.status() + ' ' + new URL(r.url()).pathname) })
    async function capture(screen, region) {
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), screen + ' overflow')
      const path = join(directory, screen + '-' + width + '.png')
      if (region) await region.screenshot({path})
      else await page.screenshot({path,fullPage:true})
    }
    const base = 'http://127.0.0.1:5173/#/'
    await page.goto(base + 'strategies')
    await page.getByLabel('Strategy',{exact:true}).selectOption(agent.id)
    await page.getByLabel('Version description').waitFor()
    await capture('configuration')
    await page.getByRole('button',{name:'Version History',exact:true}).click()
    await page.getByText('Inspect published settings').first().waitFor()
    await capture('history')
    await page.getByRole('button',{name:'Reflections',exact:true}).click()
    await page.getByLabel('Completed Run').selectOption(runs[0].id)
    assert.equal(await page.getByLabel('Completed Run').locator('option').count() - 1, runs.length)
    await page.getByText(/Selected-run eligible predictions: \d+/).waitFor()
    await capture('reflections')
    await page.goto(base + 'dashboard')
    await page.getByLabel('Strategy',{exact:true}).selectOption(agent.id)
    await page.getByText('Overall forecast evaluation',{exact:true}).waitFor()
    await page.locator('summary').filter({hasText:'Legacy probability'}).first().click()
    await capture('dashboard')
    await page.goto(base + 'runs/' + runs[0].id)
    await page.getByText('Saved game forecasts',{exact:true}).waitFor()
    const evaluation = page.getByRole('region',{name:'Forecast evaluation', exact:true})
    await evaluation.locator('summary').filter({hasText:'Legacy probability'}).first().click()
    await capture('run', evaluation)
    assert.deepEqual(errors, [])
    console.log(width, 'px verified;', runs.length, 'eligible completed Runs')
    await page.close()
  }
} finally { await browser.close() }
