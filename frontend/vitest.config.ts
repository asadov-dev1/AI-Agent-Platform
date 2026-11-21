import { defineConfig } from 'vitest/config';
import path from 'path';

export default defineConfig({
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: [],
    // Every *.spec.ts is a Playwright e2e spec (playwright.config.ts testMatch).
    exclude: ['**/node_modules/**', '**/playwright.config.ts', '**/*.spec.ts'],
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
});
