import { test, expect, devices } from '@playwright/test'

// A Home Screen app coming back to the foreground after a deploy: the page's own fetch of / is
// answered with a newer build's index.html, then visibilitychange fires as it does on iOS.
// Needs a production build (BASE_URL), not the Vite dev server, which has no hashed entry.
// iPhone viewport in whichever browser the project runs (a file can't switch browser type).
const { defaultBrowserType: _browser, ...iPhone } = devices['iPhone 14']
test.use(iPhone)

const NEWER = '/assets/index-NEWERBUILD.js'

async function fakeNewerBuild(page) {
  await page.route(
    (url) => url.pathname === '/',
    async (route) => {
      if (route.request().resourceType() !== 'fetch') return route.continue()
      const html = await (await route.fetch()).text()
      const newer = html.replace(/\/assets\/index-[^"]+\.js/, NEWER)
      await route.fulfill({ status: 200, contentType: 'text/html', body: newer })
    },
  )
}

const becomeVisible = (page) =>
  page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))

test.beforeEach(async ({ page }) => {
  await page.goto('/login')
  await page.waitForLoadState('networkidle')
  // Mark this document so a reload shows as the marker disappearing.
  await page.evaluate(() => (window.__sameDocument = true))
})

test('reloads to the new build when the app comes back with nothing in progress', async ({ page }) => {
  await fakeNewerBuild(page)
  const reloaded = page.waitForEvent('load')
  await becomeVisible(page)
  await reloaded
  expect(await page.evaluate(() => window.__sameDocument)).toBeUndefined()
  await expect(page).toHaveURL(/\/login/)
})

test('shows the banner while a field is dirty, then reloads once it is safe', async ({ page }) => {
  // A half-typed field (as in an open task editor), not focused.
  await page.evaluate(() => {
    const input = Object.assign(document.createElement('input'), { type: 'text', id: 'draft' })
    document.body.prepend(input)
  })
  await page.fill('#draft', 'half-typed task')
  await page.evaluate(() => document.activeElement?.blur())
  await fakeNewerBuild(page)

  await becomeVisible(page)
  await expect(page.getByTestId('update-banner')).toContainText('New version available')
  expect(await page.evaluate(() => window.__sameDocument)).toBe(true)

  // Work saved (field cleared): the next return to the foreground reloads.
  await page.fill('#draft', '')
  await page.evaluate(() => document.activeElement?.blur())
  const reloaded = page.waitForEvent('load')
  await becomeVisible(page)
  await reloaded
  expect(await page.evaluate(() => window.__sameDocument)).toBeUndefined()
})
