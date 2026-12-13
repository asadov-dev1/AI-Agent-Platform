import { defineConfig, devices } from '@playwright/test';

import base from './playwright.config';

// Captures the marketing-site screenshots from the REAL application running
// against the isolated E2E stack (scripts/e2e_stack.sh). Same safety rules as
// the E2E suite: E2E_API_URL is validated by the base config.
export default defineConfig({
  ...base,
  testDir: './screenshots',
  testMatch: '**/*.capture.ts',
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 }, colorScheme: 'dark' } }],
});
