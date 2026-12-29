import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

export default defineConfig({
  ...base,
  testMatch: ['rich-items.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  reporter: 'list',
  use: { ...base.use, baseURL: 'http://127.0.0.1:6147' },
  webServer: {
    command: 'npm run dev -- --config e2e/fixtures/rich-items/vite.config.ts --host 127.0.0.1 --port 6147 --strictPort',
    url: 'http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html',
    reuseExistingServer: false,
  },
  projects: [
    { name: 'chromium-390', use: { ...devices['Pixel 7'], viewport: { width: 390, height: 844 } } },
    { name: 'chromium-1440', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    { name: 'webkit-iphone', use: { ...devices['iPhone 13'] } },
    { name: 'webkit-1366', use: { ...devices['Desktop Safari'], viewport: { width: 1366, height: 900 } } },
  ],
});
