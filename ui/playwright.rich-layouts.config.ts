import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

export default defineConfig({
  ...base,
  testMatch: ['rich-layouts.spec.ts', 'rich-tap-targets.spec.ts', 'rich-quiz.spec.ts', 'rich-math.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  reporter: 'list',
  use: { ...base.use, baseURL: 'http://127.0.0.1:6141', colorScheme: 'dark' },
  webServer: {
    command: 'npm run dev -- --config e2e/fixtures/rich-layouts/vite.config.ts --host 127.0.0.1 --port 6141 --strictPort',
    url: 'http://127.0.0.1:6141/e2e/fixtures/rich-layouts/index.html',
    reuseExistingServer: false,
  },
  projects: [
    { name: 'chromium-390', use: { ...devices['Desktop Chrome'], viewport: { width: 390, height: 844 } } },
    { name: 'chromium-1440', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    { name: 'webkit-iphone', use: { ...devices['iPhone 13'] } },
  ],
});
