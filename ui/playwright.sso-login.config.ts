import { defineConfig } from '@playwright/test';
import base from './playwright.config';

// Cognis and a scripted identity provider (tests/e2e/sso_login_server.py). Run `npm run build` first.
const port = process.env.COGNIS_SSO_E2E_PORT ?? '8293';
export default defineConfig({
  ...base,
  testMatch: ['sso-login.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  // The stories share the accounts of one server.
  workers: 1,
  fullyParallel: false,
  timeout: 120_000,
  use: { ...base.use, actionTimeout: 20_000 },
  webServer: {
    command: 'cd .. && uv run python -m tests.e2e.sso_login_server',
    url: `http://127.0.0.1:${port}/state`,
    reuseExistingServer: false,
    timeout: 180_000,
  },
  projects: [
    { name: 'chromium', use: { browserName: 'chromium', viewport: { width: 1440, height: 900 } } },
    { name: 'webkit', use: { browserName: 'webkit', viewport: { width: 1440, height: 900 } } },
  ],
});
