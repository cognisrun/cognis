import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// Fixture-backed: the follow-up flow runs in the resource-revisions viewer, the row cards in the
// rich-items list. Both mock /api/v1/work-items and drive realtime frames through the real client.
export default defineConfig({
  ...base,
  testMatch: ['work-item-cards.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  reporter: 'list',
  use: { ...base.use, baseURL: 'http://127.0.0.1:4198', serviceWorkers: 'block', colorScheme: 'dark' },
  webServer: [
    {
      command: 'npm run dev -- --config e2e/fixtures/resource-revisions/vite.config.ts --host 127.0.0.1 --port 4198 --strictPort',
      url: 'http://127.0.0.1:4198/e2e/fixtures/resource-revisions/index.html',
      reuseExistingServer: false,
    },
    {
      command: 'npm run dev -- --config e2e/fixtures/rich-items/vite.config.ts --host 127.0.0.1 --port 6147 --strictPort',
      url: 'http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html',
      reuseExistingServer: false,
    },
  ],
  projects: [
    { name: 'chromium-1440', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    // Safari's engine, for the captures and the iOS scroll rules the work result box relies on.
    { name: 'webkit', use: { ...devices['Desktop Safari'], viewport: { width: 1440, height: 900 } } },
  ],
});
