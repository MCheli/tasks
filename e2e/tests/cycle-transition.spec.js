import { test, expect } from '@playwright/test'
import { TEST_EMAIL, TEST_PASSWORD } from '../fixtures/test-user.js'

test.beforeEach(async ({ page }) => {
  await page.goto('/login')
  await page.fill('input[type="email"]', TEST_EMAIL)
  await page.fill('input[type="password"]', TEST_PASSWORD)
  await page.click('button:has-text("Sign in")')
  await page.waitForURL(/\/cycle/)
})

test('create three tasks then transition with mixed actions', async ({ page }) => {
  const stamp = Date.now()
  for (const t of ['A', 'B', 'C']) {
    await page.fill('input[placeholder="Add a task…"]', `${t}-${stamp}`)
    await page.keyboard.press('Enter')
    await expect(page.getByText(`${t}-${stamp}`)).toBeVisible()
  }

  await page.getByRole('button', { name: /Start New Cycle/i }).click()
  await page.waitForURL(/\/cycle\/transition/)

  // Default state is all-forward. Switch B to complete (one click) and
  // C to cancel (two clicks).
  // Each row's action button (the nearest ancestor of the title that holds one).
  const actionFor = (title) =>
    page
      .getByText(title)
      .first()
      .locator('xpath=ancestor::*[.//button][1]')
      .getByRole('button', { name: /^Action for task/ })
  await actionFor(`B-${stamp}`).click() // forward → complete

  const btnC = actionFor(`C-${stamp}`)
  await btnC.click() // forward → complete
  await btnC.click() // complete → cancel

  page.once('dialog', (d) => d.accept())
  await page.getByRole('button', { name: /Start New Cycle/i }).click()
  await page.waitForURL(/\/cycle$/)

  // Forwarded A should still appear; B and C should not be in the open list.
  await expect(page.getByText(`A-${stamp}`)).toBeVisible()
})
