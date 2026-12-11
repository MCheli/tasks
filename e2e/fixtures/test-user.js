// Test user credentials sourced from env at test time. The e2e workflow
// (.github/workflows/e2e.yml) sets test-only values for both the backend's
// seed and these; locally they come from the project's .env.
export const TEST_EMAIL = process.env.TASKS_TEST_USER_EMAIL || 'admin@tallied.dev'
export const TEST_PASSWORD =
  process.env.TASKS_TEST_USER_PASSWORD || 'tallied-admin-change-me'
