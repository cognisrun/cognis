import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// Two real instances and a hostile one (tests/e2e/shared_documents_server.py). Run `npm run build` first.
const port = process.env.COGNIS_SHARED_DOCUMENTS_PORT ?? '8291';
export default defineConfig({
  ...base,
  testMatch: ['shared-documents.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  timeout: 120_000,
  use: { ...base.use, ignoreHTTPSErrors: true, serviceWorkers: 'block', actionTimeout: 20_000 },
  webServer: {
    command: 'cd .. && uv run python -m tests.e2e.shared_documents_server',
    url: `http://127.0.0.1:${port}/state`,
    reuseExistingServer: false,
    timeout: 180_000,
  },
  projects: [
    { name: 'chromium', use: { browserName: 'chromium', viewport: { width: 1440, height: 900 } } },
    { name: 'webkit', use: { browserName: 'webkit', viewport: { width: 1440, height: 900 } } },
    { name: 'webkit-phone', use: { ...devices['iPhone 14'], viewport: { width: 390, height: 844 } }, grep: /reads, comments/ },
  ],
});
