import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// One real instance, an agent made with the A2A SDK, and a scripted model
// (tests/e2e/external_agents_server.py). Run `npm run build` first.
const port = process.env.COGNIS_EXTERNAL_AGENTS_PORT ?? '8293';
export default defineConfig({
  ...base,
  testMatch: ['external-agents.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  timeout: 120_000,
  use: { ...base.use, ignoreHTTPSErrors: true, serviceWorkers: 'block', actionTimeout: 20_000 },
  webServer: {
    command: 'cd .. && uv run python -m tests.e2e.external_agents_server',
    url: `http://127.0.0.1:${port}/state`,
    reuseExistingServer: false,
    timeout: 180_000,
  },
  projects: [
    { name: 'chromium', use: { browserName: 'chromium', viewport: { width: 1440, height: 900 } } },
    { name: 'webkit', use: { browserName: 'webkit', viewport: { width: 1440, height: 900 } } },
    { name: 'chromium-phone', use: { ...devices['Pixel 7'], viewport: { width: 390, height: 844 } }, grep: /a person/ },
    { name: 'webkit-phone', use: { ...devices['iPhone 14'], viewport: { width: 390, height: 844 } }, grep: /a person/ },
  ],
});
