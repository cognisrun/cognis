import { defineConfig } from '@playwright/test';
import base from './playwright.config';

// Complete instances that federate. Start them first: tests/qualification/federation/stack.sh up
export default defineConfig({
  ...base,
  testDir: './e2e/federation-stack',
  testMatch: ['*.stack.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  timeout: 360_000,
  expect: { timeout: 30_000 },
  reporter: [['list']],
  use: { ...base.use, baseURL: undefined, trace: 'off', video: 'off', actionTimeout: 20_000 },
  projects: [
    { name: 'chromium', use: { browserName: 'chromium', viewport: { width: 1440, height: 900 } } },
    { name: 'webkit', use: { browserName: 'webkit', viewport: { width: 1440, height: 900 } } },
    // The instance without a federation key: tests/qualification/federation/stack.sh no-key
    { name: 'no-key', testMatch: ['no-key.ts'], use: { browserName: 'chromium', viewport: { width: 1440, height: 900 } } },
  ],
});
