import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// Sheet drag-to-dismiss and edge-swipe back at 390 with touch, on the compiled SPA (npm run build)
// with intercepted API responses. Touches are synthesised as TouchEvents: Playwright has no real
// drag for WebKit.
export default defineConfig({
  ...base,
  testMatch: ['ios-gestures.spec.ts', 'phone-dock.spec.ts', 'phone-dock-menu.spec.ts', 'phone-dashboard-return.spec.ts', 'phone-open-items.spec.ts', 'chat-header-back.spec.ts', 'phone-dock-live.spec.ts', 'phone-dock-shared.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  use: { ...base.use, baseURL: 'http://127.0.0.1:4261', serviceWorkers: 'block' },
  webServer: {
    command: 'npx vite preview --config vite.spa-preview.config.mjs --host 127.0.0.1 --port 4261 --strictPort',
    url: 'http://127.0.0.1:4261',
    reuseExistingServer: false,
  },
  projects: [
    { name: 'webkit-iphone-390', use: { ...devices['iPhone 13'] } },
    { name: 'chromium-390', use: { ...devices['Pixel 7'], viewport: { width: 390, height: 844 } } },
  ],
});
