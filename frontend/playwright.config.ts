import { defineConfig, devices } from '@playwright/test';

import { resolveE2eApiUrl } from './tests/e2e-target';

// The suite registers users and writes data, so it must only ever drive an
// isolated API (scripts/e2e_stack.sh). E2E_API_URL is mandatory and is
// validated before anything starts: loopback host only, never the live
// Compose API port, never a value inherited from frontend/.env.local.
const API_URL = resolveE2eApiUrl(process.env);

// Default 3100, not 3000: the frontend port is also the API's CORS origin,
// and 3000 is both in the live API's CORS list and commonly taken by other
// projects on this host.
const PORT = process.env.PLAYWRIGHT_PORT ?? '3100';
const BASE_URL = `http://localhost:${PORT}`;
// Separate build directory so a `.next` built for another API URL (or by
// another workflow) is never served to the suite. NEXT_PUBLIC_* values are
// inlined at compile time; the prod path always rebuilds first.
const DIST_DIR = '.next-e2e';
const SERVER_CMD = process.env.PLAYWRIGHT_PROD
  ? `npx next build && npx next start -p ${PORT}`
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
    // Never attach to a server that is already listening: it may belong to
    // another project or have been compiled against a different API URL.
    reuseExistingServer: false,
    timeout: 300000,
    env: {
      NEXT_PUBLIC_API_URL: API_URL,
      NEXT_DIST_DIR: DIST_DIR,
    },
  },
});
