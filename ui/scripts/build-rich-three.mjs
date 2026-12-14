import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { build } from 'vite';

// Run npm run generate:rich-three after updating the locked dependency. The frame
// inserts classic scripts, so bundle the ES modules together as one THREE global.
// Commit the result and update custom-library-pins.json. The .txt suffix keeps
// the script text out of the PWA's JS precache.
const check = process.argv.includes('--check');
const readJson = async path => JSON.parse(await readFile(new URL(path, import.meta.url), 'utf8'));
const lock = await readJson('../package-lock.json');
for (const name of ['three', 'vite']) {
  const installed = await readJson(`../node_modules/${name}/package.json`);
  if (installed.version !== lock.packages[`node_modules/${name}`].version) {
    throw new Error(`${name} does not match package-lock.json; run npm ci first.`);
  }
}
const pins = await readJson('../../cognis/rendering/assets/custom-library-pins.json');
const license = await readFile(new URL('../node_modules/three/LICENSE', import.meta.url), 'utf8');
const result = await build({
  configFile: false,
  publicDir: false,
  build: {
    write: false,
    lib: {
      entry: fileURLToPath(new URL('./rich-three-entry.mjs', import.meta.url)),
      name: 'THREE',
      formats: ['iife'],
      fileName: () => 'three.global.min.txt',
    },
    target: 'es2022',
    minify: 'oxc',
  },
});

const bundles = Array.isArray(result) ? result : [result];
const [chunk] = bundles.flatMap(bundle => bundle.output);
if (bundles.length !== 1 || bundles[0].output.length !== 1 || chunk.type !== 'chunk') {
  throw new Error('Expected exactly one classic three.js script.');
}
// Add the notice after minification so it is preserved in the served bytes.
const generated = Buffer.from(`/*! ${license.trimEnd()} */\n${chunk.code}`);
const asset = new URL(`../${pins.three.source}`, import.meta.url);
if (check) {
  const committed = await readFile(asset);
  if (!committed.equals(generated)) {
    throw new Error('The vendored three.js bundle is stale; run npm run generate:rich-three.');
  }
  const integrity = `sha384-${createHash('sha384').update(generated).digest('base64')}`;
  if (integrity !== pins.three.integrity) {
    throw new Error(`Update the three.js pin in custom-library-pins.json to ${integrity}.`);
  }
  console.log('The vendored three.js bundle and integrity pin match the lockfile.');
} else {
  await writeFile(asset, generated);
}
