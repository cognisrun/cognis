import { get, writable } from 'svelte/store';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { RichDataResponse } from '$lib/rich-deliverable';
import { PublicFeedbackClient } from '$lib/feedback/public-api';
import { startLiveData } from './live-data-controller';
import type { DocumentChange, DocumentDataClient, LiveContext, LiveState } from './live-data';

const first = 'dlv_' + 'a'.repeat(32);
const second = 'dlv_' + 'b'.repeat(32);
const payload = {
  data_sources: { s: { artifact: 'art_' + 'c'.repeat(32) } },
  pages: [
    { id: 'one', title: 'One', blocks: [{ type: 'metric', label: 'A', value: { query: 'SELECT 1 AS value FROM s' } }] },
    { id: 'two', title: 'Two', blocks: [{ type: 'metric', label: 'B', value: { query: 'SELECT 2 AS value FROM s' } }] },
    { id: 'three', title: 'Three', blocks: [{ type: 'metric', label: 'C', value: { query: 'SELECT 3 AS value FROM s' } }] },
  ],
};

function response(id: string, page: string, value = 1): RichDataResponse {
  const index = ['one', 'two', 'three'].indexOf(page);
  return {
    deliverable_id: id, source_vector: {}, params: {}, options: {}, invalid_params: [],
    evaluated_at: '2026-11-26T00:00:00Z', evaluator_version: 'rich-data-2',
    blocks: { [`$.pages[${index}].blocks[0]`]: { status: 'fresh', fields: { value }, error: null, source_time: null } },
    media_manifest: { [`image-${page}`]: { mime_type: 'image/png' } },
  };
}

let shown = 'one';
let changed: (event: DocumentChange) => void = () => {};
let stop = () => {};
function context(): LiveContext {
  return {
    state: writable<LiveState>({ definitions: {}, params: {}, options: {}, invalid: [], result: null, error: '', loading: false }),
    filterParams: writable([]),
    change: () => {},
    saveDefaults: async () => {},
    watchDocument: (_view, _id, _mode, onChange) => { changed = onChange; return () => {}; },
  };
}
function start(live: LiveContext, definition = vi.fn(), prepareDefinition?: (value: unknown) => Promise<void> | null) {
  stop = startLiveData({
    id: first, payload, context: live, endpoint: `/api/v1/deliverables/${first}`,
    embedded: true, mode: 'follow', definition, prepareDefinition, page: () => shown,
  });
  return definition;
}
function show(live: LiveContext, page: string) {
  shown = page;
  live.showPage?.();
}
const settled = (live: LiveContext) => vi.waitFor(() => expect(get(live.state).loading).toBe(false));
const requests = () => vi.mocked(fetch).mock.calls.map(([input]) => {
  const url = new URL(String(input), location.origin);
  return `${url.pathname.split('/').at(-1)}:${url.searchParams.get('page') ?? ''}`;
});

beforeEach(() => {
  shown = 'one';
  localStorage.clear();
  history.replaceState({}, '', '/library');
});
afterEach(() => { stop(); vi.unstubAllGlobals(); });

it('restores query choices and uses the evaluated default after a choice disappears', async () => {
  const live = context();
  const params = {
    item: { type: 'enum', options: { query: 'SELECT id AS value FROM s' }, history: true, default: 2 },
  };
  let choices = [1, 2, 3];
  vi.stubGlobal('fetch', vi.fn(async () => {
    const item = Number(get(live.state).params.item ?? 2);
    return Response.json({ ...response(first, 'one'), options: { item: choices },
      params: { item }, invalid_params: choices.includes(item) ? [] : ['item'] });
  }));
  stop = startLiveData({
    id: first, payload: { ...payload, params }, context: live, endpoint: '/view',
    embedded: true, mode: 'follow', definition: () => {}, page: () => shown,
  });
  await settled(live);
  live.change('item', 3);
  await settled(live);
  history.back();
  await vi.waitFor(() => expect(get(live.state).params.item).toBe(2));
  history.forward();
  await vi.waitFor(() => expect(get(live.state).params.item).toBe(3));
  live.change('item', 1);
  await settled(live);
  choices = [1, 2];
  history.back();
  await vi.waitFor(() => expect(get(live.state).params.item).toBe(2));
  history.forward();
  await vi.waitFor(() => expect(get(live.state).params.item).toBe(1));
});

it('restores a step without undoing a remembered preference', async () => {
  const live = context();
  const params = {
    step: { type: 'enum', options: ['pick', 'review'], history: true },
    compact: { type: 'boolean', default: false },
  };
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(response(first, 'one'))));
  stop = startLiveData({
    id: first, payload: { ...payload, params, number_format: { locale: 'cs-CZ' } }, context: live, endpoint: '/view',
    embedded: true, mode: 'follow', definition: () => {}, page: () => shown,
  });
  await settled(live);
  const initial = history.length;
  live.change('step', 'review');
  live.change('compact', true);
  expect(get(live.state).stepBack).toEqual({ page: 'one', label: '‹ Zpět' });
  expect(history.length).toBe(initial + 1);
  history.back();
  await vi.waitFor(() => expect(get(live.state).params).toEqual({ compact: true }));
  history.forward();
  await vi.waitFor(() => expect(get(live.state).params).toEqual({ step: 'review', compact: true }));
});

it('sends only its own parameters when the page address carries another document\'s', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(response(first, 'one'))));
  // A standalone page follows its document through server events.
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  const params = { method: { type: 'text', max_length: 40, default: '' }, search: { type: 'text', max_length: 40, default: '' } };
  const open = async (address: string, embedded = true) => {
    history.replaceState({}, '', address);
    vi.mocked(fetch).mockClear();
    const live = context();
    stop = startLiveData({
      id: first, payload: { ...payload, params }, context: live, endpoint: `/api/v1/deliverables/${first}`,
      embedded, mode: 'follow', definition: () => {}, page: () => shown,
    });
    await settled(live);
    stop();
    return vi.mocked(fetch).mock.calls.map(([input]) =>
      JSON.parse(new URL(String(input), location.origin).searchParams.get('params')!));
  };
  const values = encodeURIComponent(JSON.stringify({ car: 'a5', search: 'oil', method: 'v60' }));

  // A dashboard shows several documents in workspace windows under one address; another
  // window wrote these values, a same-named filter included.
  expect(await open(`/?params=${values}&params_for=${second}`)).toEqual([{}]);
  // Values without a document are a link: this document takes the ones it declares.
  expect(await open(`/?params=${values}`)).toEqual([{ search: 'oil', method: 'v60' }]);
  // A standalone page shows one document: its address is its own, even after a new revision.
  expect(await open(`/share/view?params=${values}&params_for=${second}`, false))
    .toEqual([{ search: 'oil', method: 'v60' }]);

  // The values a document writes name it.
  history.replaceState({}, '', '/');
  const live = context();
  stop = startLiveData({
    id: first, payload: { ...payload, params }, context: live, endpoint: `/api/v1/deliverables/${first}`,
    embedded: true, mode: 'follow', definition: () => {}, page: () => shown,
  });
  await settled(live);
  live.change('method', 'chemex');
  await settled(live);
  const address = new URL(location.href).searchParams;
  expect([JSON.parse(address.get('params')!).method, address.get('params_for')]).toEqual(['chemex', first]);
});

it('remembers a page-scoped filter per page and a document filter for every page', async () => {
  const params = {
    q: { type: 'text', max_length: 40, default: '', scope: 'page' },
    sort: { type: 'enum', options: ['due', 'rank'], default: 'due' },
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), location.origin);
    return Response.json({ ...response(first, url.searchParams.get('page')!), params: JSON.parse(url.searchParams.get('params')!) });
  }));
  const sent = () => vi.mocked(fetch).mock.calls.map(([input]) => {
    const url = new URL(String(input), location.origin);
    return [url.searchParams.get('page'), JSON.parse(url.searchParams.get('params')!)];
  });
  const begin = () => {
    const live = context();
    live.state.update((state) => ({ ...state, definitions: params as never }));
    stop = startLiveData({
      id: first, payload: { ...payload, params }, context: live, endpoint: '/view',
      embedded: true, mode: 'follow', definition: () => {}, page: () => shown,
    });
    return live;
  };
  let live = begin();
  await settled(live);
  live.changeMany!({ q: 'invoice', sort: 'rank' });
  await settled(live);
  show(live, 'two');
  await settled(live);
  // The other page starts without the first page's search but with the shared sort.
  expect(get(live.state).params).toEqual({ sort: 'rank' });
  live.change('q', 'car');
  await settled(live);
  show(live, 'one');
  await settled(live);
  expect(get(live.state).params).toEqual({ q: 'invoice', sort: 'rank' });
  // The first page was evaluated with its own values, so it shows again without a request.
  expect(sent()).toEqual([
    ['one', {}], ['one', { q: 'invoice', sort: 'rank' }], ['two', { sort: 'rank' }], ['two', { q: 'car', sort: 'rank' }],
  ]);
  expect(get(live.state).result!.params).toEqual({ q: 'invoice', sort: 'rank' });

  // Opening the document again on a page (not from a link) brings back that page's own values.
  stop();
  history.replaceState({}, '', '/library');
  shown = 'two';
  vi.mocked(fetch).mockClear();
  live = begin();
  await settled(live);
  expect(sent()).toEqual([['two', { q: 'car', sort: 'rank' }]]);
});

it('keeps blocks and media of loaded pages and reuses a loaded page without a request', async () => {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const page = new URL(String(input), location.origin).searchParams.get('page')!;
    return Response.json(response(first, page));
  }));
  const live = context();
  start(live);
  await settled(live);
  show(live, 'two');
  await vi.waitFor(() => expect(get(live.state).page).toBe('two'));
  await settled(live);
  show(live, 'one');

  expect(requests()).toEqual(['data:one', 'data:two']);
  const state = get(live.state);
  expect(state.page).toBe('one');
  expect(Object.keys(state.result!.blocks).sort()).toEqual(['$.pages[0].blocks[0]', '$.pages[1].blocks[0]']);
  expect(Object.keys(state.result!.media_manifest!).sort()).toEqual(['image-one', 'image-two']);
});

it('keeps an independent page available offline after changing a query parameter elsewhere', async () => {
  const live = context();
  const pages = [...payload.pages];
  pages[0] = { ...pages[0], blocks: [{ type: 'metric', label: 'Selected', value: { query: 'SELECT $choice AS value FROM s' } }] };
  let online = true;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), location.origin);
    const page = url.searchParams.get('page')!;
    const choice = JSON.parse(url.searchParams.get('params')!).choice;
    return online ? Response.json(response(first, page, page === 'two' ? 42 : choice === 'b' ? 2 : 1)) : new Response('', { status: 503 });
  }));
  stop = startLiveData({
    id: first, payload: { ...payload, pages, params: { choice: { type: 'enum', options: ['a','b'] } } },
    context: live, endpoint: '/view', embedded: true, mode: 'follow', definition: vi.fn(), page: () => shown,
  });
  await settled(live);
  show(live, 'two');
  await settled(live);
  show(live, 'one');
  live.change('choice', 'b');
  await settled(live);
  expect(get(live.state).result!.blocks['$.pages[0].blocks[0]'].fields.value).toBe(2);
  online = false;
  show(live, 'two');
  await settled(live);
  expect(get(live.state).error).toBe('');
  expect(get(live.state).result!.blocks['$.pages[1].blocks[0]'].fields.value).toBe(42);
});

it('a failed page load leaves a loaded page fresh and its error ends when that page is shown', async () => {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const page = new URL(String(input), location.origin).searchParams.get('page')!;
    return page === 'two' ? new Response('', { status: 503 }) : Response.json(response(first, page));
  }));
  const live = context();
  start(live);
  await settled(live);
  show(live, 'two');
  await vi.waitFor(() => expect(get(live.state).error).not.toBe(''));
  await settled(live);
  expect(get(live.state).result!.blocks['$.pages[0].blocks[0]'].status).toBe('fresh');

  show(live, 'one');
  expect(get(live.state).error).toBe('');
  expect(get(live.state).page).toBe('one');
  expect(requests()).toEqual(['data:one', 'data:two']);
  // The failed page is evaluated again when it is shown next.
  show(live, 'two');
  await vi.waitFor(() => expect(requests()).toEqual(['data:one', 'data:two', 'data:two']));
});

it('a failed first page leaves the shared header of a loaded later page fresh', async () => {
  let failOne = false;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const page = new URL(String(input), location.origin).searchParams.get('page')!;
    if (page === 'one' && failOne) return new Response('', { status: 503 });
    const value = response(first, page);
    // A later page also returns the document header hoisted from the first page.
    if (page === 'two') value.blocks['$.pages[0].blocks[0]'] = { status: 'fresh', fields: { value: 10 }, error: null, source_time: null };
    return Response.json(value);
  }));
  const live = context();
  start(live);
  await settled(live);
  show(live, 'two');
  await vi.waitFor(() => expect(get(live.state).page).toBe('two'));
  await settled(live);
  // A source change reloads the shown page; page one revalidates when shown and fails.
  changed({ head_id: null, heads: { s: 'art_new' } });
  await vi.waitFor(() => expect(requests()).toEqual(['data:one', 'data:two', 'data:two']));
  await settled(live);
  failOne = true;
  show(live, 'one');
  await vi.waitFor(() => expect(get(live.state).error).not.toBe(''));
  await settled(live);
  expect(get(live.state).result!.blocks['$.pages[0].blocks[0]'].status).toBe('stale');

  show(live, 'two');
  const state = get(live.state);
  expect(state.error).toBe('');
  expect(state.result!.blocks['$.pages[0].blocks[0]']).toMatchObject({ status: 'fresh', fields: { value: 10 } });
  expect(requests()).toEqual(['data:one', 'data:two', 'data:two', 'data:one']);
});

it('after access is denied a loaded page is not shown again without asking the server', async () => {
  let denied = false;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const page = new URL(String(input), location.origin).searchParams.get('page')!;
    return denied ? new Response('', { status: 403 }) : Response.json(response(first, page));
  }));
  const live = context();
  start(live);
  await settled(live);
  denied = true;
  show(live, 'two');
  await vi.waitFor(() => expect(get(live.state).error).not.toBe(''));
  await settled(live);
  expect(get(live.state).result).toBeNull();

  show(live, 'one');
  await vi.waitFor(() => expect(requests()).toEqual(['data:one', 'data:two', 'data:one']));
  await settled(live);
  expect(get(live.state).result).toBeNull();
  expect(get(live.state).error).not.toBe('');
});

it('a document data client reporting lost access also forgets loaded pages', async () => {
  let denied = false;
  const evaluate = vi.fn(async (_params: Record<string, unknown>, page?: string) => {
    if (denied) throw Object.assign(new Error('Public feedback unavailable (404).'), { status: 404 });
    return response(first, page!);
  });
  const client: DocumentDataClient = {
    evaluate,
    definition: async () => ({ deliverable_id: first, rich_payload: payload as never }),
    watch: () => () => {},
  };
  const live = context();
  stop = startLiveData({
    id: first, payload, context: live, endpoint: '/api/v1/public/feedback',
    embedded: false, mode: 'follow', definition: vi.fn(), page: () => shown, client,
  });
  await settled(live);
  denied = true;
  show(live, 'two');
  await vi.waitFor(() => expect(get(live.state).error).not.toBe(''));
  await settled(live);

  show(live, 'one');
  await vi.waitFor(() => expect(evaluate.mock.calls.map(([, page]) => page)).toEqual(['one', 'two', 'one']));
  await settled(live);
  expect(get(live.state).result).toBeNull();
});

it.each(['', 'dlv_' + 'e'.repeat(32)])('stops asking when the data never is of the revision of the definition (%s)', async named => {
  let honest = false;
  const evaluate = vi.fn(async () => response(honest ? first : named, 'one'));
  const client: DocumentDataClient = {
    evaluate,
    definition: async () => ({ deliverable_id: first, rich_payload: payload as never }),
    watch: () => () => {},
  };
  const live = context();
  stop = startLiveData({
    id: first, payload, context: live, endpoint: '/api/v1/public/feedback',
    embedded: false, mode: 'follow', definition: vi.fn(), page: () => shown, client,
  });
  await vi.waitFor(() => expect(get(live.state).error).toContain('Data is unavailable.'));
  await settled(live);
  expect(evaluate).toHaveBeenCalledTimes(4);

  honest = true;
  show(live, 'two');
  await vi.waitFor(() => expect(get(live.state).result?.deliverable_id).toBe(first));
  expect(get(live.state).error).toBe('');
});

it('stops asking when a removed choice and another revision take turns', async () => {
  const params = { item: { type: 'enum', options: { query: 'SELECT id AS value FROM s' }, history: true, default: 0 } };
  // Never the choice that is asked for, and every second time another revision.
  let asked = 0;
  const evaluate = async (wanted: Record<string, unknown>) => ++asked % 2
    ? { ...response(first, 'one'), options: { item: [Number(wanted.item ?? 0) + 1] }, invalid_params: ['item'] }
    : response(second, 'one');
  const client: DocumentDataClient = {
    evaluate,
    definition: async () => ({ deliverable_id: first, rich_payload: { ...payload, params } as never }),
    watch: () => () => {},
  };
  const live = context();
  stop = startLiveData({
    id: first, payload: { ...payload, params }, context: live, endpoint: '/api/v1/public/feedback',
    embedded: false, mode: 'follow', definition: vi.fn(), page: () => shown, client,
  });
  await vi.waitFor(() => expect(asked).toBeGreaterThan(2));
  await new Promise(resolve => setTimeout(resolve, 100));
  expect(asked).toBeLessThan(6);
  expect(get(live.state).loading).toBe(false);
});

it('a response authorized before access ended is dropped when it arrives after the denial', async () => {
  const pending: Record<string, { resolve: (value: RichDataResponse) => void; reject: (error: unknown) => void }> = {};
  const evaluate = vi.fn((_params: Record<string, unknown>, page?: string) => page === 'one'
    ? Promise.resolve(response(first, 'one'))
    : new Promise<RichDataResponse>((resolve, reject) => { pending[page!] = { resolve, reject }; }));
  const client: DocumentDataClient = {
    evaluate,
    definition: async () => ({ deliverable_id: first, rich_payload: payload as never }),
    watch: () => () => {},
  };
  const live = context();
  stop = startLiveData({
    id: first, payload, context: live, endpoint: '/api/v1/public/feedback',
    embedded: false, mode: 'follow', definition: vi.fn(), page: () => shown, client,
  });
  await settled(live);
  show(live, 'two');
  show(live, 'three');
  await vi.waitFor(() => expect(Object.keys(pending).sort()).toEqual(['three', 'two']));

  pending.two.reject(Object.assign(new Error('Public feedback unavailable (404).'), { status: 404 }));
  await vi.waitFor(() => expect(get(live.state).error).not.toBe(''));
  pending.three.resolve(response(first, 'three'));
  await Promise.resolve();
  await new Promise(resolve => setTimeout(resolve, 0));

  expect(get(live.state).result).toBeNull();
  show(live, 'one');
  await vi.waitFor(() => expect(evaluate.mock.calls.map(([, page]) => page)).toEqual(['one', 'two', 'three', 'one']));
});

it('an expired share link ends access like a denial from the server', async () => {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const page = new URL(String(input), location.origin).searchParams.get('page')!;
    return Response.json(response(first, page));
  });
  const publicClient = new PublicFeedbackClient(fetcher as typeof fetch);
  publicClient.resume({ capability: 'cap', expires_at: new Date(Date.now() + 60_000).toISOString() } as never);
  const client: DocumentDataClient = { ...publicClient.data(), watch: () => () => {} };
  const live = context();
  stop = startLiveData({
    id: first, payload, context: live, endpoint: '/api/v1/public/feedback',
    embedded: false, mode: 'follow', definition: vi.fn(), page: () => shown, client,
  });
  await settled(live);
  expect(get(live.state).result).not.toBeNull();

  publicClient.resume({ capability: 'cap', expires_at: new Date(Date.now() - 1000).toISOString() } as never);
  show(live, 'two');
  await vi.waitFor(() => expect(get(live.state).error).toContain('expired'));
  show(live, 'one');
  await settled(live);
  expect(get(live.state).result).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it('evaluates once when the watch announces the heads the running load reads, and again for other heads', async () => {
  const source = 'art_' + 'c'.repeat(32);
  const vector = { s: { lineage_id: source, artifact_id: source, revision: 1, source_time: '2026-11-26T00:00:00Z' } };
  const pending: Array<() => void> = [];
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => new Promise<Response>((resolve) => {
    const page = new URL(String(input), location.origin).searchParams.get('page')!;
    pending.push(() => resolve(Response.json({ ...response(first, page), source_vector: vector })));
  })));
  const live = context();
  start(live);
  await vi.waitFor(() => expect(pending).toHaveLength(1));
  // The watch starts while the first page loads and names the same revision and source.
  changed({ head_id: first, heads: { [first]: first, [source]: source } });
  pending[0]();
  await settled(live);
  expect(requests()).toEqual(['data:one']);
  expect(get(live.state).result!.blocks['$.pages[0].blocks[0]'].status).toBe('fresh');

  // A loaded page that answers a repeated announcement is reused.
  changed({ head_id: first, heads: { [source]: source, [first]: first } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(requests()).toEqual(['data:one']);

  // A source revision the data did not read is evaluated, also when it is announced during a load.
  show(live, 'two');
  await vi.waitFor(() => expect(pending).toHaveLength(2));
  changed({ head_id: first, heads: { [first]: first, [source]: 'art_' + 'd'.repeat(32) } });
  pending[1]();
  await vi.waitFor(() => expect(pending).toHaveLength(3));
  expect(requests()).toEqual(['data:one', 'data:two', 'data:two']);
});

it('a newer head announced during a load is not rolled back by the announcement that load was to answer', async () => {
  const source = 'art_' + 'c'.repeat(32);
  const vector = { s: { lineage_id: source, artifact_id: source, revision: 1, source_time: '2026-11-26T00:00:00Z' } };
  let releaseFirst = () => {};
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname.endsWith('/definition')) return Response.json({ deliverable_id: second, rich_payload: payload });
    const id = url.pathname.split('/').at(-2)!;
    if (id === first) {
      await new Promise<void>((resolve, reject) => {
        releaseFirst = resolve;
        init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
      });
    }
    return Response.json({ ...response(id, url.searchParams.get('page')!, id === second ? 2 : 1), source_vector: vector });
  }));
  const live = context();
  start(live);
  await vi.waitFor(() => expect(requests()).toEqual(['data:one']));
  changed({ head_id: first, heads: { [first]: first, [source]: source } });
  changed({ head_id: second, heads: { [first]: second, [source]: source } });
  releaseFirst();
  await vi.waitFor(() => expect(get(live.state).result?.deliverable_id).toBe(second));
  await settled(live);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(get(live.state).result!.deliverable_id).toBe(second);
  expect(vi.mocked(fetch).mock.calls.map(([input]) => new URL(String(input), location.origin).pathname.split('/').slice(-2).join('/')))
    .toEqual([`${first}/data`, `${second}/definition`, `${second}/data`]);
});

it('a revalidation that answers 304 for sources announced away meanwhile evaluates again', async () => {
  const source = 'art_' + 'c'.repeat(32);
  const vector = (artifact: string) => ({ s: { lineage_id: source, artifact_id: artifact, revision: 1, source_time: '2026-11-26T00:00:00Z' } });
  let release304 = () => {};
  let calls = 0;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    calls += 1;
    const page = new URL(String(input), location.origin).searchParams.get('page')!;
    if (calls === 2) {
      // The page revalidates against the sources it was evaluated with; the answer comes late.
      await new Promise<void>((resolve) => { release304 = resolve; });
      return new Response(null, { status: 304, headers: { ETag: '"e1"' } });
    }
    const artifact = calls === 1 ? source : 'art_' + 'e'.repeat(32);
    return new Response(JSON.stringify({ ...response(first, page, calls), source_vector: vector(artifact) }),
      { headers: { ETag: `"e${calls}"`, 'Content-Type': 'application/json' } });
  }));
  const live = context();
  start(live);
  await settled(live);
  changed({ head_id: first, heads: { [first]: first, [source]: 'art_' + 'd'.repeat(32) } });
  await vi.waitFor(() => expect(calls).toBe(2));
  changed({ head_id: first, heads: { [first]: first, [source]: 'art_' + 'e'.repeat(32) } });
  release304();
  await vi.waitFor(() => expect(calls).toBe(3));
  await settled(live);
  expect(get(live.state).result!.blocks['$.pages[0].blocks[0]'].fields.value).toBe(3);
});

it('a head change still loads when the reader switches to a loaded page meanwhile', async () => {
  let releaseDefinition = () => {};
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname.endsWith('/definition')) {
      if (vi.mocked(fetch).mock.calls.filter(([item]) => String(item).endsWith('/definition')).length === 1) {
        // The first definition request is still running when the reader switches pages.
        await new Promise<void>((resolve, reject) => {
          releaseDefinition = resolve;
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
        });
      }
      return Response.json({ deliverable_id: second, rich_payload: payload });
    }
    const id = url.pathname.split('/').at(-2)!;
    return Response.json(response(id, url.searchParams.get('page')!, id === second ? 2 : 1));
  }));
  const live = context();
  const definition = start(live);
  await settled(live);
  show(live, 'two');
  await settled(live);

  changed({ head_id: second, heads: { s: 'art_new' } });
  await vi.waitFor(() => expect(requests()).toContain('definition:'));
  show(live, 'one');
  releaseDefinition();

  await vi.waitFor(() => expect(definition).toHaveBeenCalledWith(payload, second));
  await settled(live);
  expect(get(live.state).result!.deliverable_id).toBe(second);
  expect(get(live.state).result!.blocks['$.pages[0].blocks[0]'].fields.value).toBe(2);
});

/** Definitions name the head the notification announced; data answers for the revision asked. */
function stubHeads() {
  let head = second;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname.endsWith('/definition')) return Response.json({ deliverable_id: head, rich_payload: payload });
    const id = url.pathname.split('/').at(-2)!;
    return Response.json(response(id, url.searchParams.get('page')!, id === first ? 1 : 2));
  }));
  return { moveHead: (id: string) => { head = id; } };
}

it('shows and evaluates a followed head only once the view is ready for it', async () => {
  stubHeads();
  // The viewer is still loading a renderer the head adds.
  let ready = () => {};
  const prepare = vi.fn(() => new Promise<void>((resolve) => { ready = resolve; }));
  const live = context();
  const definition = start(live, vi.fn(), prepare);
  await settled(live);

  changed({ head_id: second, heads: { s: 'art_new' } });
  await vi.waitFor(() => expect(prepare).toHaveBeenCalledWith(payload));
  await new Promise((resolve) => setTimeout(resolve, 50));
  // Neither the definition nor its data reach the view yet.
  expect(definition).not.toHaveBeenCalled();
  expect(requests()).toEqual(['data:one', 'definition:']);

  ready();
  await vi.waitFor(() => expect(get(live.state).result!.deliverable_id).toBe(second));
  expect(definition).toHaveBeenCalledWith(payload, second);
  expect(get(live.state).result!.blocks['$.pages[0].blocks[0]'].fields.value).toBe(2);
});

it('opens a linked tab of a repeated page that only the followed head adds', async () => {
  const repeated = {
    ...payload, params: { car: { type: 'text', max_length: 20 } },
    pages: [payload.pages[0], { ...payload.pages[1], id: 'car', repeat: { query: 'SELECT id AS value FROM s', param: 'car' } }],
  };
  const asked: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname.endsWith('/definition')) return Response.json({ deliverable_id: second, rich_payload: repeated });
    asked.push(JSON.parse(url.searchParams.get('params')!));
    return Response.json(response(url.pathname.split('/').at(-2)!, 'one'));
  }));
  history.replaceState(null, '', '/library/deliverable/x#car-a6');
  try {
    const live = context();
    start(live);
    await settled(live);
    changed({ head_id: second, heads: { s: 'art_new' } });
    await vi.waitFor(() => expect(asked).toHaveLength(2));
    expect(asked).toEqual([{}, { car: 'a6' }]);
  } finally {
    history.replaceState(null, '', '/');
  }
});

it('never shows a followed head superseded while the view got ready for it', async () => {
  const heads = stubHeads();
  const third = 'dlv_' + 'd'.repeat(32);
  const releases: Array<() => void> = [];
  const prepare = vi.fn(() => new Promise<void>((resolve) => { releases.push(resolve); }));
  const live = context();
  const definition = start(live, vi.fn(), prepare);
  await settled(live);

  changed({ head_id: second, heads: { s: 'art_2' } });
  await vi.waitFor(() => expect(prepare).toHaveBeenCalledTimes(1));
  heads.moveHead(third);
  changed({ head_id: third, heads: { s: 'art_3' } });
  await vi.waitFor(() => expect(prepare).toHaveBeenCalledTimes(2));
  // The older head's renderers arrive after the newer head was announced.
  releases[0]();
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(definition).not.toHaveBeenCalled();

  releases[1]();
  await vi.waitFor(() => expect(get(live.state).result!.deliverable_id).toBe(third));
  expect(definition.mock.calls).toEqual([[payload, third]]);
});

it('reads every document request of a managed output in the conversation that wrote it', async () => {
  const conversation = 'conv_' + 'd'.repeat(32);
  stubHeads();
  let watchedIn: string | undefined;
  const live = context();
  live.watchDocument = (_view, _id, _mode, onChange, accessor) => { changed = onChange; watchedIn = accessor; return () => {}; };
  stop = startLiveData({
    id: first, payload, context: live, endpoint: `/api/v1/deliverables/${first}`,
    embedded: true, mode: 'follow', definition: vi.fn(), page: () => shown, accessorConversationId: conversation,
  });
  await settled(live);
  changed({ head_id: second, heads: { s: 'art_new' } });
  await vi.waitFor(() => expect(get(live.state).result?.deliverable_id).toBe(second));
  await live.customSource!('art_' + 'e'.repeat(32));

  expect(watchedIn).toBe(conversation);
  const scopes = vi.mocked(fetch).mock.calls.map(([input]) => {
    const url = new URL(String(input), location.origin);
    return [url.pathname.split('/').slice(4).join('/'), url.searchParams.get('accessor_conversation_id')];
  });
  expect(scopes).toEqual([
    [`${first}/data`, conversation],
    [`${second}/definition`, conversation],
    [`${second}/data`, conversation],
    [`${second}/custom-sources/art_${'e'.repeat(32)}`, conversation],
  ]);
});

it('scopes the standalone stream, details and defaults, and never a share link', async () => {
  const conversation = 'conv_' + 'd'.repeat(32);
  const streams: string[] = [];
  vi.stubGlobal('EventSource', class {
    constructor(url: string) { streams.push(url); }
    addEventListener() {}
    close() {}
  });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), location.origin);
    return url.pathname.endsWith('/data') ? Response.json(response(first, url.searchParams.get('page')!)) : Response.json({});
  }));
  for (const [endpoint, accessorConversationId] of [
    [`/api/v1/deliverables/${first}`, conversation],
    ['/api/v1/deliverables/share/token-1', ''],
  ]) {
    const live = context();
    stop = startLiveData({
      id: first, payload, context: live, endpoint, embedded: false, mode: 'follow',
      definition: vi.fn(), page: () => shown, accessorConversationId,
    });
    await settled(live);
    await live.sourceArtifacts!();
    await live.saveDefaults([]);
    stop();
  }

  const scope = (input: string) => new URL(input, location.origin).searchParams.get('accessor_conversation_id');
  expect(streams.map(scope)).toEqual([conversation, null]);
  expect(vi.mocked(fetch).mock.calls.map(([input]) => {
    const url = new URL(String(input), location.origin);
    return [url.pathname.split('/').at(-1), scope(String(input))];
  })).toEqual([
    ['data', conversation], ['details', conversation], ['defaults', conversation],
    ['data', null], ['details', null], ['defaults', null],
  ]);
});

it('navigating a transient param keeps the shown data, stays out of remembered filters and ends on the latest choice', async () => {
  const tree = {
    data_sources: payload.data_sources,
    params: {
      focus: { type: 'text', max_length: 32, default: '', transient: true },
      person: { type: 'text', max_length: 32, default: '', transient: true },
      week: { type: 'enum', options: ['w1', 'w2'], default: 'w1', transient: true },
      year: { type: 'number', default: 2000 },
    },
    blocks: [{ type: 'metric', label: 'Shown', value: { query: 'SELECT 1 AS value FROM s' } }],
  };
  const answer = (person: string): RichDataResponse => ({
    ...response(first, 'one'), params: { focus: '', person, year: 2000 },
    blocks: { '$.blocks[0]': { status: 'fresh', fields: { value: person }, error: null, source_time: null } },
  });
  const pending = new Map<string, (value: Response) => void>();
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const person = JSON.parse(new URL(String(input), location.origin).searchParams.get('params') ?? '{}').person ?? '';
    return person ? new Promise<Response>(resolve => pending.set(person, resolve)) : Promise.resolve(Response.json(answer('')));
  }));
  const live = context();
  stop = startLiveData({
    id: first, payload: tree, context: live, endpoint: `/api/v1/deliverables/${first}`,
    embedded: true, mode: 'follow', definition: vi.fn(), page: () => '',
  });
  await settled(live);

  live.change('year', 2001);
  await settled(live);
  live.change('week', 'w2');
  await settled(live);
  live.change('person', 'I1');
  expect(get(live.state).result?.blocks['$.blocks[0]'].fields.value).toBe('');
  live.change('person', 'I2');
  await vi.waitFor(() => expect(pending.size).toBe(2));
  pending.get('I2')!(Response.json(answer('I2')));
  await vi.waitFor(() => expect(get(live.state).result?.blocks['$.blocks[0]'].fields.value).toBe('I2'));
  pending.get('I1')!(Response.json(answer('I1')));
  await settled(live);

  expect(get(live.state).result?.blocks['$.blocks[0]'].fields.value).toBe('I2');
  expect(JSON.parse(new URL(location.href).searchParams.get('params')!)).toEqual({ focus: '', person: 'I2', week: 'w2', year: 2001 });
  expect(JSON.parse(localStorage.getItem(`cognis-rich-params:${first}`)!)).toEqual({ year: 2001 });
});
