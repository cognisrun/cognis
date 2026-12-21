import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// Fixture-backed: a Rich decision document rendered inline in the chat timeline, with the
// action-run records served by a mocked API.
export default defineConfig({
  ...base,
  testMatch: ['rich-action-run-state.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  reporter: 'list',
  use: { ...base.use, baseURL: 'http://127.0.0.1:4199', serviceWorkers: 'block', colorScheme: 'dark' },
  webServer: {
    command: 'npm run dev -- --config e2e/fixtures/resource-revisions/vite.config.ts --host 127.0.0.1 --port 4199 --strictPort',
    url: 'http://127.0.0.1:4199/e2e/fixtures/resource-revisions/index.html',
    reuseExistingServer: false,
  },
  projects: [
    { name: 'chromium-390', use: { ...devices['Pixel 7'], viewport: { width: 390, height: 844 } } },
    { name: 'webkit-iphone-390', use: { ...devices['iPhone 14'], viewport: { width: 390, height: 844 } } },
  ],
});
