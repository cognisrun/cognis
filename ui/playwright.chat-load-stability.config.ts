import { defineConfig, devices } from '@playwright/test';

const port = Number(process.env.CHAT_LOAD_STABILITY_PORT ?? 4198);
/** Another build to measure, e.g. a baseline copy; defaults to `build/`. */
const outDir = process.env.CHAT_LOAD_STABILITY_BUILD ?? 'build';

export default defineConfig({
  testDir: './e2e',
  testMatch: ['chat-load-stability.spec.ts'],
  workers: 1,
  retries: 0,
  timeout: 60_000,
  use: { baseURL: `http://127.0.0.1:${port}`, trace: 'retain-on-failure' },
  webServer: {
    // CHAT_LOAD_STABILITY_DEV=1 serves the sources instead, for readable component traces.
    command: process.env.CHAT_LOAD_STABILITY_DEV
      ? `npx vite dev --host 127.0.0.1 --port ${port} --strictPort`
      : `npx vite preview --config vite.spa-preview.config.mjs --host 127.0.0.1 --port ${port} --strictPort --outDir ${outDir}`,
    url: `http://127.0.0.1:${port}`,
    reuseExistingServer: false,
  },
  projects: [
    { name: 'chromium-390', use: { ...devices['Desktop Chrome'], viewport: { width: 390, height: 844 }, hasTouch: true } },
    { name: 'chromium-1440', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    { name: 'webkit-390', use: { ...devices['iPhone 13'], viewport: { width: 390, height: 844 } } },
    { name: 'webkit-1440', use: { ...devices['Desktop Safari'], viewport: { width: 1440, height: 900 } } },
  ],
});
