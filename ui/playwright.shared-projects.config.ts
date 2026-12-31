import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// Two real instances with a scripted model (tests/e2e/shared_projects_server.py). Run `npm run build` first.
const port = process.env.COGNIS_SHARED_PROJECTS_PORT ?? '8293';
export default defineConfig({
  ...base,
  testMatch: ['shared-projects.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  // All tests change the same project.
  workers: 1,
  fullyParallel: false,
  retries: 0,
  timeout: 150_000,
  use: { ...base.use, ignoreHTTPSErrors: true, serviceWorkers: 'block', actionTimeout: 20_000 },
  webServer: {
    command: 'cd .. && uv run python -m tests.e2e.shared_projects_server',
    url: `http://127.0.0.1:${port}/state`,
    reuseExistingServer: false,
    timeout: 240_000,
  },
  projects: [
    { name: 'chromium-1440', use: { browserName: 'chromium', viewport: { width: 1440, height: 900 } } },
    { name: 'webkit-1440', use: { browserName: 'webkit', viewport: { width: 1440, height: 900 } } },
    { name: 'chromium-390', use: { ...devices['Pixel 7'], viewport: { width: 390, height: 844 } }, grep: /looks like/ },
    { name: 'webkit-390', use: { ...devices['iPhone 14'], viewport: { width: 390, height: 844 } }, grep: /looks like/ },
  ],
});
