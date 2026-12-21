import { defineConfig, devices } from '@playwright/test';

const port = Number(process.env.DASHBOARD_HOME_PORT ?? 4196);

export default defineConfig({
  testDir: './e2e',
  testMatch: ['dashboard-home.spec.ts', 'dashboard-return.spec.ts', 'quick-chat.spec.ts'],
  workers: 1,
  retries: 0,
  use: { baseURL: `http://127.0.0.1:${port}`, trace: 'retain-on-failure' },
  webServer: {
    command: `npx vite preview --config vite.spa-preview.config.mjs --host 127.0.0.1 --port ${port} --strictPort`,
    url: `http://127.0.0.1:${port}`,
    reuseExistingServer: false,
  },
  projects: [
    { name: 'chromium-390', use: { ...devices['Desktop Chrome'], viewport: { width: 390, height: 844 }, hasTouch: true } },
    { name: 'chromium-1440', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    { name: 'chromium-1920', use: { ...devices['Desktop Chrome'], viewport: { width: 1920, height: 1080 } } },
  ],
});
