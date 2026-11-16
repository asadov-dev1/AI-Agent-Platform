import { defineConfig } from 'vitest/config';
import path from 'path';

export default defineConfig({
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: [],
    exclude: ['**/node_modules/**', '**/playwright.config.ts', '**/tests/browser-verification.spec.ts', '**/tests/register-test.spec.ts', '**/tests/hydration-check.spec.ts', '**/tests/e2e_sse_verify.spec.ts', '**/tests/e2e_execution_progress.spec.ts', '**/tests/platform-pages.spec.ts'],
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
});
