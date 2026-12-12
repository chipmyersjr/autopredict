import { readFile } from 'node:fs/promises'
import { expect, test } from '@playwright/test'

// Setup checks only. FE-05 compares the actual application shell to these
// owner-approved images in ncaa-games-visual.spec.ts.
for (const [name, width, height, viewport] of [
  ['desktop', 912, 667, { width: 1280, height: 900 }],
  ['mobile', 366, 682, { width: 390, height: 844 }],
] as const) {
  test(`approved NCAA ${name} reference is usable and mismatch evidence is retained`, async ({ page }, testInfo) => {
    const reference = await readFile(new URL(`./ncaa-baselines/${name}.png`, import.meta.url))
    expect(reference.subarray(0, 8).toString('hex')).toBe('89504e470d0a1a0a')
    expect(reference.readUInt32BE(16)).toBe(width)
    expect(reference.readUInt32BE(20)).toBe(height)
    await page.setViewportSize(viewport)
    // No application or provider requests: decode the committed reference in
    // Chromium and exercise evidence capture in the runner's mounted outputDir.
    await page.setContent(`<style>body{margin:0}img{display:block}</style><img alt="Approved NCAA reference" src="data:image/png;base64,${reference.toString('base64')}">`)
    const crop = page.getByRole('img', { name: 'Approved NCAA reference' })
    await crop.evaluate(async (image: HTMLImageElement) => image.decode())
    await testInfo.attach(`${name}-expected`, { body: reference, contentType: 'image/png' })
    await testInfo.attach(`${name}-actual`, {
      body: await crop.screenshot({ path: testInfo.outputPath(`${name}-actual.png`) }),
      contentType: 'image/png',
    })
    // A fully opaque change exceeds the 2% visual budget. Retain it separately
    // from approved expectations; never update a baseline from app output.
    await crop.evaluate((image: HTMLImageElement) => {
      image.style.filter = 'brightness(0)'
    })
    const mismatch = await crop.screenshot({ path: testInfo.outputPath(`${name}-deliberate-mismatch.png`) })
    expect(mismatch.equals(reference)).toBe(false)
    const changedRatio = await crop.evaluate((image: HTMLImageElement) => {
      const canvas = document.createElement('canvas')
      canvas.width = image.naturalWidth
      canvas.height = image.naturalHeight
      const context = canvas.getContext('2d')!
      context.drawImage(image, 0, 0)
      const { data } = context.getImageData(0, 0, canvas.width, canvas.height)
      let changed = 0
      for (let i = 0; i < data.length; i += 4) {
        // Compare the original pixels to the opaque black mismatch.
        if (Math.max(data[i], data[i + 1], data[i + 2]) > 128) changed++
      }
      return changed / (canvas.width * canvas.height)
    })
    expect(changedRatio).toBeGreaterThan(0.02)
    await testInfo.attach(`${name}-deliberate-mismatch`, { body: mismatch, contentType: 'image/png' })
  })
}
