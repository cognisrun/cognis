import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// The installed iPhone app coming back to the foreground, on the compiled SPA (make build-ui)
// with intercepted API responses.
export default defineConfig({
  ...base,
  testMatch: ['pwa-resume-recovery.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  use: { ...base.use, baseURL: 'http://127.0.0.1:4255', serviceWorkers: 'block' },
  webServer: {
    command: 'npx vite preview --config vite.spa-preview.config.mjs --host 127.0.0.1 --port 4255 --strictPort',
    url: 'http://127.0.0.1:4255',
    reuseExistingServer: false,
  },
  projects: [{ name: 'webkit-iphone', use: { ...devices['iPhone 13'] } }],
});
