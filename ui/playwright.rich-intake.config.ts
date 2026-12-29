import { defineConfig } from '@playwright/test';
import base from './playwright.config';

// The Rich intake action input on a fixture page with routed action and speech-to-text calls (dev server, no controller).
export default defineConfig({
  ...base,
  testMatch: ['rich-intake.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  // The first page load compiles the dev bundle.
  timeout: 120_000,
  reporter: [['list']],
  use: {
    ...base.use, baseURL: 'http://127.0.0.1:6138', serviceWorkers: 'block',
    launchOptions: { args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'] },
  },
  webServer: {
    command: 'npm run dev -- --config e2e/fixtures/rich-intake/vite.config.ts --host 127.0.0.1 --port 6138 --strictPort',
    url: 'http://127.0.0.1:6138/e2e/fixtures/rich-intake/index.html',
    reuseExistingServer: false,
    timeout: 120_000,
  },
  projects: [{ name: 'chromium', use: { browserName: 'chromium' } }],
});
