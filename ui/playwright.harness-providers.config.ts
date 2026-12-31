import { defineConfig } from '@playwright/test';
import base from './playwright.step-profiles.config';

export default defineConfig({
  ...base,
  testMatch: ['harness-providers.spec.ts'],
  use: { ...base.use, baseURL: 'http://127.0.0.1:4247' },
  webServer: {
    command: 'npx vite preview --config vite.spa-preview.config.mjs --host 127.0.0.1 --port 4247 --strictPort',
    url: 'http://127.0.0.1:4247',
    reuseExistingServer: false
  }
});
