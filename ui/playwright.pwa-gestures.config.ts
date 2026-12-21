import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// Page zoom lock of the installed app and contained canvas gestures, on the compiled SPA
// (make build-ui) with intercepted API responses, plus the controller's real custom view shell
// served through routed requests.
export default defineConfig({
  ...base,
  testMatch: ['pwa-gestures.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  use: { ...base.use, baseURL: 'http://127.0.0.1:4252', serviceWorkers: 'block' },
  webServer: {
    command: 'npx vite preview --config vite.spa-preview.config.mjs --host 127.0.0.1 --port 4252 --strictPort',
    url: 'http://127.0.0.1:4252',
    reuseExistingServer: false,
  },
  projects: [
    { name: 'chromium-pixel', use: { ...devices['Pixel 7'] } },
    { name: 'webkit-iphone', use: { ...devices['iPhone 13'] } },
  ],
});
