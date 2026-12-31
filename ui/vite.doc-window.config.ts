import { fileURLToPath, URL } from 'node:url';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig } from 'vite';

const shim = fileURLToPath(new URL('./e2e/doc-window/app-shim.ts', import.meta.url));
export default defineConfig({
  root: 'e2e/doc-window',
  // The app's Svelte config, so documents get the Rich stylesheets it injects (rich-document-styles.js).
  plugins: [svelte({ configFile: fileURLToPath(new URL('./svelte.config.js', import.meta.url)) })],
  resolve: {
    alias: {
      $lib: fileURLToPath(new URL('./src/lib', import.meta.url)),
      '$app/environment': shim,
      '$app/navigation': shim,
      '$app/paths': shim,
      '$app/state': shim,
      '$env/dynamic/public': shim,
      '$env/static/public': shim,
    },
  },
  build: { outDir: '../../.doc-window-build', emptyOutDir: true },
});
