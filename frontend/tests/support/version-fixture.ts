import { test as base } from '@playwright/test'
export { expect } from '@playwright/test'

export const baselineVersionId = '80000000-0000-4000-8000-000000000001'
export const test = base.extend({
  page: async ({ page }, use) => {
    await page.route('**/api/strategies/*/configurations', route => route.fulfill({ json: [{
      id: baselineVersionId, strategy_id: route.request().url().split('/').at(-2),
      version_number: 1, description: 'Initial baseline', config: {},
      parent_version_id: null, reflection_id: null, created_at: '2026-11-29T00:00:00Z',
    }] }))
    await use(page)
  },
})
