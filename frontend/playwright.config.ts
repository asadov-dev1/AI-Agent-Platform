import { defineConfig, devices } from '@playwright/test';

// Host port is overridable so the suite never silently reuses another
// project's server on :3000 (reuseExistingServer). Default unchanged.
const PORT = process.env.PLAYWRIGHT_PORT ?? '3000';
const BASE_URL = `http://localhost:${PORT}`;
// PLAYWRIGHT_PROD=1 tests the production build instead of `next dev`.
const SERVER_CMD = process.env.PLAYWRIGHT_PROD
  ? `npx next start -p ${PORT}`
  : `npx next dev -p ${PORT}`;

export default defineConfig({
  testDir: './tests',
  // tests/ also holds Vitest files (*.test.ts[x]); only *.spec.ts are e2e.
  testMatch: '**/*.spec.ts',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: BASE_URL,
    trace: 'on-first-retry',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: {
    command: SERVER_CMD,
    url: BASE_URL,
    reuseExistingServer: !process.env.CI,
    timeout: 120000,
  },
});
