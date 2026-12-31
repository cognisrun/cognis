import { defineConfig } from '@playwright/test';
import base from './playwright.config';

// Two real instances (tests/e2e/home_login_server.py). Run `npm run build` first.
const port = process.env.COGNIS_HOME_LOGIN_PORT ?? '8292';
export default defineConfig({
  ...base,
  testMatch: ['home-login.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  timeout: 120_000,
  use: { ...base.use, ignoreHTTPSErrors: true, actionTimeout: 20_000 },
  webServer: {
    command: 'cd .. && uv run python -m tests.e2e.home_login_server',
    url: `http://127.0.0.1:${port}/state`,
    reuseExistingServer: false,
    timeout: 180_000,
  },
  projects: [
    {
      name: 'chromium',
      use: {
        browserName: 'chromium',
        viewport: { width: 1440, height: 900 },
        // Without it Chromium refuses the service worker, whatever ignoreHTTPSErrors says.
        launchOptions: { ...base.use?.launchOptions, args: ['--ignore-certificate-errors'] },
      },
    },
    { name: 'webkit', use: { browserName: 'webkit', viewport: { width: 1440, height: 900 } } },
  ],
});
