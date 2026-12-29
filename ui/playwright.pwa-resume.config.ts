import { defineConfig, devices } from '@playwright/test';
import base from './playwright.config';

// The installed iPhone and iPad app coming back to the foreground or starting again after the system
// discarded it, on the compiled SPA (make build-ui) with intercepted API responses.
export default defineConfig({
  ...base,
  testMatch: ['pwa-resume-recovery.spec.ts', 'pwa-update-boundary.spec.ts', 'pwa-cold-start.spec.ts', 'pwa-update-offer.spec.ts'],
  testIgnore: [],
  grepInvert: undefined,
  retries: 0,
  use: { ...base.use, baseURL: 'http://127.0.0.1:4255', serviceWorkers: 'block' },
  webServer: {
    command: 'npx vite preview --config vite.spa-preview.config.mjs --host 127.0.0.1 --port 4255 --strictPort',
    url: 'http://127.0.0.1:4255',
    reuseExistingServer: false,
  },
  projects: [
    { name: 'webkit-iphone', testMatch: ['pwa-resume-recovery.spec.ts', 'pwa-update-boundary.spec.ts'], use: { ...devices['iPhone 13'] } },
    { name: 'webkit-ipad', testMatch: 'pwa-cold-start.spec.ts',
      // iPad size with windows over the dashboard (touch emulation turns the windows into sheets).
      use: { ...devices['Desktop Safari'], viewport: { width: 1366, height: 1024 } } },
    // The update offer with the real worker, in both engines, on a phone and in a small desktop window.
    { name: 'webkit-offer-phone', testMatch: 'pwa-update-offer.spec.ts', use: { ...devices['iPhone 13'], colorScheme: 'dark' } },
    { name: 'chromium-offer-phone', testMatch: 'pwa-update-offer.spec.ts', use: { ...devices['Pixel 7'], colorScheme: 'dark' } },
    { name: 'webkit-offer-desktop', testMatch: 'pwa-update-offer.spec.ts', use: { ...devices['Desktop Safari'], viewport: { width: 1000, height: 650 }, colorScheme: 'dark' } },
    { name: 'chromium-offer-desktop', testMatch: 'pwa-update-offer.spec.ts', use: { ...devices['Desktop Chrome'], viewport: { width: 1000, height: 650 }, colorScheme: 'dark' } },
  ],
});
