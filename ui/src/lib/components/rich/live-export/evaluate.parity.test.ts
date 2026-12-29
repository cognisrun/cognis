// @vitest-environment node
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { evaluateLive, InvalidParameters, type LiveManifest, type LiveQueryEngine } from './evaluate';

// The server's evaluation of the fixture document, pinned by tests/unit/test_rich_live_parity.py.
const fixture = path.resolve(__dirname, '../../../../../../tests/fixtures/rich_live_parity');
const document = JSON.parse(readFileSync(path.join(fixture, 'document.json'), 'utf8'));
const expected = JSON.parse(readFileSync(path.join(fixture, 'expected.json'), 'utf8'));

async function engine(): Promise<LiveQueryEngine> {
  const require = createRequire(import.meta.url);
  const dist = path.dirname(require.resolve('@duckdb/duckdb-wasm/dist/duckdb-node-blocking.cjs'));
  const duckdb = require('@duckdb/duckdb-wasm/dist/duckdb-node-blocking.cjs');
  const bundles = {
    mvp: { mainModule: path.join(dist, 'duckdb-mvp.wasm'), mainWorker: '' },
    eh: { mainModule: path.join(dist, 'duckdb-eh.wasm'), mainWorker: '' },
  };
  const db = await duckdb.createDuckDB(bundles, new duckdb.VoidLogger(), duckdb.NODE_RUNTIME);
  await db.instantiate();
  db.open({});
  db.registerFileBuffer('catalog.duckdb', gunzipSync(readFileSync(path.join(fixture, 'catalog.duckdb.gz'))));
  const connection = db.connect();
  for (const statement of [
    'SET autoload_known_extensions=false',
    "ATTACH 'catalog.duckdb' AS catalog (READ_ONLY)",
    'USE catalog',
    'SET enable_external_access=false',
  ]) connection.query(statement);
  return { query: async (sql: string) => connection.query(sql) };
}

describe('live app evaluation', () => {
  it('returns what the server returns for every pinned parameter set', async () => {
    const defaults = expected.cases[0];
    const manifest: LiveManifest = {
      exported_at: expected.now, frozen: true, timezone: 'UTC',
      viewer_param: expected.plan.viewer_param, blocks: expected.plan.blocks, pages: expected.plan.pages,
      snapshot: {
        deliverable_id: 'dlv_parity', source_vector: {}, params: defaults.params, options: defaults.options,
        invalid_params: [], default_params: defaults.default_params, blocks: defaults.blocks,
        evaluated_at: expected.now, evaluator_version: 'rich-data-2',
      },
      media: { purpose: {}, documents: {}, uploads: {} }, tiles: null,
    };
    const queries = await engine();
    for (const kase of expected.cases) {
      const evaluation = evaluateLive(document, manifest, queries, kase.supplied, undefined, Date.parse(expected.now));
      if (kase.error) {
        await expect(evaluation, JSON.stringify(kase.supplied)).rejects.toBeInstanceOf(InvalidParameters);
        continue;
      }
      const result = await evaluation;
      expect({ supplied: kase.supplied, params: result.params }).toEqual({ supplied: kase.supplied, params: kase.params });
      expect(result.invalid_params).toEqual(kase.invalid_params);
      const blocks = Object.fromEntries(Object.entries(result.blocks).map(([address, block]) => [
        address, { status: block.status, fields: block.fields, error: block.error },
      ]));
      expect(blocks).toEqual(kase.blocks);
    }
  }, 60_000);

  it('evaluates only the blocks of the requested page', async () => {
    const manifest = {
      exported_at: expected.now, frozen: true, timezone: 'UTC', viewer_param: 'viewer_email',
      blocks: expected.plan.blocks, pages: expected.plan.pages,
      snapshot: { ...expected.cases[0], deliverable_id: 'dlv_parity', source_vector: {}, evaluated_at: expected.now, evaluator_version: 'rich-data-2' },
      media: { purpose: {}, documents: {}, uploads: {} }, tiles: null,
    } as LiveManifest;
    const result = await evaluateLive(document, manifest, await engine(), {}, 'entries', Date.parse(expected.now));
    expect(Object.keys(result.blocks).sort()).toEqual([...expected.plan.pages.entries].sort());
  }, 60_000);

  it('resolves timer scale and pill queries, without emptying the steps', async () => {
    const address = '$.blocks[0]';
    const query = 'SELECT 1 AS base, $dose AS value WHERE $dose > 10';
    const payload = {
      params: { dose: { type: 'number', min: 5, max: 60, default: 15 } },
      blocks: [{
        type: 'step_timer', steps: [{ at: 0, label: 'Bloom', target: 3 }], scale: { query },
        summary: { query: "SELECT 'Dose' AS label, $dose AS value, 1 AS ignored" },
      }],
    };
    const manifest: LiveManifest = {
      exported_at: expected.now, frozen: true, timezone: 'UTC', viewer_param: 'viewer_email',
      blocks: { [address]: { queries: { scale: ['dose'], summary: ['dose'] }, binds: [], depends: ['dose'] } }, pages: null,
      snapshot: {
        deliverable_id: 'dlv_parity', source_vector: {}, params: {}, options: {}, invalid_params: [],
        default_params: {}, blocks: {}, evaluated_at: expected.now, evaluator_version: 'rich-data-2',
      },
      media: { purpose: {}, documents: {}, uploads: {} }, tiles: null,
    };
    const queries = await engine();
    for (const [dose, scale] of [[20, { base: 1, value: 20 }], [5, null]] as const) {
      const result = await evaluateLive(payload, manifest, queries, { dose }, undefined, Date.parse(expected.now));
      expect(result.blocks[address]).toMatchObject({ status: 'fresh', error: null });
      expect(result.blocks[address].fields).toEqual({ scale, summary: [{ label: 'Dose', value: dose }] });
    }
    payload.blocks[0].summary.query = "SELECT 'Dose' AS label WHERE $dose > 10";
    const invalid = await evaluateLive(payload, manifest, queries, { dose: 20 }, undefined, Date.parse(expected.now));
    expect(invalid.blocks[address]).toMatchObject({ status: 'failed', error: 'binding_failed' });
  }, 60_000);

  it('takes a hero dek and markdown text from one text value, as the server does', async () => {
    const text = { query: '' };
    const payload = {
      blocks: [
        { type: 'hero', title: 'Day', dek: { query: "SELECT '3 to do' AS value" } },
        { type: 'markdown', content: text },
      ],
    };
    const manifest: LiveManifest = {
      exported_at: expected.now, frozen: true, timezone: 'UTC', viewer_param: 'viewer_email',
      blocks: {
        '$.blocks[0]': { queries: { dek: [] }, binds: [], depends: [] },
        '$.blocks[1]': { queries: { content: [] }, binds: [], depends: [] },
      },
      pages: null,
      snapshot: {
        deliverable_id: 'dlv_parity', source_vector: {}, params: {}, options: {}, invalid_params: [],
        default_params: {}, blocks: {}, evaluated_at: expected.now, evaluator_version: 'rich-data-2',
      },
      media: { purpose: {}, documents: {}, uploads: {} }, tiles: null,
    };
    const queries = await engine();
    const cases: [string, unknown][] = [
      ["SELECT '**Ship it.** Today.' AS value", '**Ship it.** Today.'],
      ['SELECT CAST(NULL AS VARCHAR) AS value', null],
      ['SELECT 1 AS value WHERE false', null],
    ];
    for (const [query, content] of cases) {
      text.query = query;
      const result = await evaluateLive(payload, manifest, queries, {}, undefined, Date.parse(expected.now));
      expect(result.blocks['$.blocks[0]'].fields).toEqual({ dek: '3 to do' });
      expect(result.blocks['$.blocks[1]'].fields).toEqual({ content });
    }
    for (const query of ["SELECT 'a' AS text", 'SELECT 1 AS value', "SELECT 'a' AS value UNION ALL SELECT 'b'"]) {
      text.query = query;
      const result = await evaluateLive(payload, manifest, queries, {}, undefined, Date.parse(expected.now));
      expect(result.blocks['$.blocks[1]']).toMatchObject({ status: 'failed', error: 'binding_failed' });
    }
  }, 60_000);

  it('keeps images the export authorized for literal table rows', async () => {
    const photo = `art_${'e'.repeat(32)}`;
    const key = `media_${'e'.repeat(32)}`;
    const item = { artifact_ref: photo, mime_type: 'image/png' };
    const table = {
      type: 'data_table', row_key: 'id', columns: [{ key: 'photo', label: 'Photo', format: 'image' }],
      rows: [{ id: 1, photo }],
    };
    const manifest = {
      exported_at: expected.now, frozen: true, timezone: 'UTC', viewer_param: 'viewer_email', blocks: {}, pages: null,
      snapshot: {
        deliverable_id: 'dlv_parity', source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
        media_manifest: { [key]: item }, evaluated_at: expected.now, evaluator_version: 'rich-data-2',
      },
      media: { purpose: {}, documents: {}, uploads: {} }, tiles: null,
    } as LiveManifest;
    const result = await evaluateLive({ blocks: [table] }, manifest, { query: async () => { throw new Error('no queries'); } }, {}, undefined, Date.parse(expected.now));
    expect(result.media_manifest).toEqual({ [key]: item });
    expect(result.blocks['$.blocks[0]'].fields.columns).toEqual([{ ...table.columns[0], images: [{ key }] }]);
  });
});
