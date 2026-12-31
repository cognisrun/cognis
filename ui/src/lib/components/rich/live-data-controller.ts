import { get } from 'svelte/store';
import { accountConfirmed } from '$lib/document-coordination';
import { resolveDataResponse, type RichDataResponse, type RichPage, type RichParameter } from '$lib/rich-deliverable';
import type { RichDetails } from './details';
import type { DocumentChange, DocumentDataClient, LiveContext } from './live-data';

const ASSET_READ_MS = 5 * 60_000;

/** One mounted view owns generations, aborts, parameters and its event subscription. */
export function startLiveData(options: {
  onStep?: () => void;
  id: string; payload: Record<string, unknown>; context: LiveContext;
  endpoint: string; embedded: boolean; mode: 'follow' | 'pinned';
  /** Show the followed head's payload and its revision ID, whose media URLs it references. */
  definition: (value: unknown, revisionId: string) => void;
  /**
   * Get the view ready for a followed head's payload before it is shown (renderers it adds).
   * The load waits for it, then shows the definition only if it is still current.
   */
  prepareDefinition?: (value: unknown) => Promise<void> | null;
  client?: DocumentDataClient;
  actionsChanged?: () => void;
  /** The `pages` page the view shows; ignored for a document without pages. */
  page?: () => string;
  /**
   * The reader's conversation the document is read in, which authorizes a reference to a
   * document the reader does not own (a task or managed-work output shown in that chat).
   */
  accessorConversationId?: string;
}): () => void {
  const { context, payload } = options;
  let locale = (payload.number_format as { locale?: string })?.locale;
  let generation = 0, abort: AbortController | undefined, disposed = false;
  let shownId = options.id, endpoint = options.endpoint, previousHeads = '';
  // The load running now, and heads the watch announced meanwhile: that load's answer
  // decides whether they need another evaluation (a watch announces its heads when it starts).
  let running: number | undefined;
  let awaitedHeads: DocumentChange | undefined;
  // A followed head whose definition is not loaded yet; a newer load that aborts its
  // request takes it over, so a page switch never drops a head change.
  let pendingHead: string | undefined;
  // How many loads in a row led to another one by their answer alone. The answer can come from another instance.
  let rounds = 0;
  let definitionPages = pageIds(payload);
  let pageInputs = pageDefinitions(payload);
  /**
   * A document URL scoped to the reader's conversation, when there is one. Endpoints are
   * query-free bases (a share link carries its token in the path).
   */
  function scoped(path: string, search: Record<string, string> = {}): string {
    const url = new URL(path, location.origin);
    for (const [name, value] of Object.entries(search)) url.searchParams.set(name, value);
    if (options.accessorConversationId) url.searchParams.set('accessor_conversation_id', options.accessorConversationId);
    return url.origin === location.origin ? `${url.pathname}${url.search}` : url.href;
  }
  // Evaluated pages of the shown revision for the current params. Returning to a current
  // page reuses its data; a source change marks every page for revalidation by ETag.
  const pages = new Map<string, { result: RichDataResponse; etag: string; current: boolean }>();
  /** The page a load evaluates: the shown one, or the first page if the definition lacks it. */
  function activePage(): string | null {
    if (!definitionPages.length) return null;
    const wanted = options.page?.();
    return wanted && definitionPages.includes(wanted) ? wanted : definitionPages[0];
  }
  /** Blocks and media of every evaluated page, with document-level fields of the latest response. */
  function merged(latest: RichDataResponse): RichDataResponse {
    const results = [...pages.values()].map(entry => entry.result);
    return {
      ...latest,
      blocks: Object.assign({}, ...results.map(result => result.blocks), latest.blocks),
      media_manifest: Object.assign({}, ...results.map(result => result.media_manifest ?? {}), latest.media_manifest ?? {}),
    };
  }
  /**
   * Access ended. Every load in flight is dropped, even one authorized earlier, and no
   * loaded page is shown again; only a new request may show data.
   */
  function endAccess(error: string) {
    generation += 1;
    abort?.abort();
    awaitedHeads = undefined;
    pages.clear();
    stop();
    context.state.update(state => ({ ...state, result: null, options: {}, error, ended: true, loading: false }));
  }
  /** Address prefix of a page's blocks; every block for a document without pages. */
  function pagePrefix(page: string | null): string {
    return page === null ? '' : `$.pages[${definitionPages.indexOf(page)}].`;
  }
  const storageKey = `cognis-rich-params:${options.id}`;
  let params: Record<string, unknown> = {};
  /** The page whose values the page-scoped params in `params` are; null for a document without pages. */
  let paramsPage: string | null = activePage();
  const pageScoped = (name: string) => get(context.state)?.definitions?.[name]?.scope === 'page';
  /** The remembered values of a page's page-scoped params (`cognis-rich-params:<document>:<page>`). */
  function storedPageValues(page: string | null): Record<string, unknown> {
    if (page === null) return {};
    const declared = get(context.state).definitions;
    try {
      const values: unknown = JSON.parse(localStorage.getItem(`${storageKey}:${page}`) ?? '{}');
      if (!values || typeof values !== 'object' || Array.isArray(values)) return {};
      return Object.fromEntries(Object.entries(values).filter(([name]) =>
        declared[name]?.scope === 'page' && !transientParam(declared, name)));
    } catch { return {}; }
  }
  /** `values` with the page-scoped params replaced by what `page` remembers, then `explicit`. */
  function onPage(page: string | null, values: Record<string, unknown>, explicit: Record<string, unknown> = {}) {
    const shared = Object.fromEntries(Object.entries(values).filter(([name]) => !pageScoped(name)));
    return { ...shared, ...storedPageValues(page), ...explicit };
  }
  /**
   * This document's values in the page address. In the app one address serves every document a
   * page shows (a dashboard's workspace windows, a chat), so the values a document writes there
   * name it; values without a name are a link to whichever document opens it. A standalone page
   * shows one document and owns its address.
   */
  function linkedValues(): string | null {
    const address = new URL(location.href).searchParams;
    const owner = address.get('params_for');
    return !options.embedded || owner === null || owner === options.id ? address.get('params') : null;
  }
  /**
   * A link to a repeated page's tab (`#<page>-<value>`) without values selects the tab's value. Once the reader
   * navigates, the address carries the values and this no longer applies.
   */
  function linkedTab(definition: Record<string, unknown> | undefined) {
    const tab = location.hash.slice(1);
    const repeated = ((definition?.pages ?? []) as RichPage[]).find(page => page.repeat && tab.startsWith(`${page.id}-`));
    if (new URL(location.href).searchParams.has('params') || !repeated?.repeat) return;
    try { params[repeated.repeat.param] = decodeURIComponent(tab.slice(repeated.id.length + 1)); } catch { /* Not a tab. */ }
  }
  /** Transient params (a selected person) live in the URL only, never in remembered filters. */
  const remembered = (values: Record<string, unknown>) => Object.fromEntries(Object.entries(values)
    .filter(([name]) => !transientParam(get(context.state).definitions, name)));
  try {
    const linked = linkedValues();
    const encoded = linked ?? localStorage.getItem(storageKey);
    const declared = (payload.params ?? {}) as Record<string, RichParameter>;
    const values: unknown = encoded ? JSON.parse(encoded) : {};
    // Links and remembered values may predate this revision: only the document's own
    // parameters are kept, as the evaluator refuses every other name.
    if (values && typeof values === 'object' && !Array.isArray(values)) {
      params = Object.fromEntries(Object.entries(values).filter(([name]) =>
        Object.hasOwn(declared, name) && (linked !== null || !transientParam(declared, name))));
    }
    // A link carries the shown page's values; otherwise that page's own remembered ones apply.
    if (linked === null && paramsPage !== null) {
      const remembered = localStorage.getItem(`${storageKey}:${paramsPage}`);
      const pageValues: unknown = remembered ? JSON.parse(remembered) : {};
      params = Object.fromEntries(Object.entries(params).filter(([name]) => declared[name]?.scope !== 'page'));
      if (pageValues && typeof pageValues === 'object' && !Array.isArray(pageValues)) {
        Object.assign(params, Object.fromEntries(Object.entries(pageValues).filter(([name]) =>
          declared[name]?.scope === 'page' && !transientParam(declared, name))));
      }
    }
  } catch { /* Corrupt or unavailable optional view preferences do not grant access. */ }
  linkedTab(payload);
  // Load sequence numbers outlive a restart of this view so pending actions keep comparing against them.
  let loadSeq = get(context.state).requested ?? 0;
  context.state.set({
    definitions: (payload.params ?? {}) as Record<string, RichParameter>, params,
    options: {}, invalid: [], result: null, error: '', loading: true,
    requested: loadSeq, applied: get(context.state).applied ?? 0,
  });
  const scope = crypto.randomUUID();
  const path = location.pathname;
  function persist(push = false, page?: string) {
    const url = new URL(location.href);
    if (page) url.hash = page;
    url.searchParams.set('params', JSON.stringify(params));
    if (options.embedded) url.searchParams.set('params_for', options.id);
    if (push) {
      history.pushState({ ...history.state, richIndex: (history.state?.richIndex ?? 0) + 1,
        richTop: undefined, richStep: scope, richPage: activePage(), richValues: params }, '', url);
      options.onStep?.();
    }
    else history.replaceState(history.state, '', url);
    const kept = remembered(params);
    try {
      if (paramsPage === null) localStorage.setItem(storageKey, JSON.stringify(kept));
      else {
        // Each page remembers its own page-scoped values; the rest belong to the document.
        const own = Object.entries(kept);
        localStorage.setItem(storageKey, JSON.stringify(Object.fromEntries(own.filter(([name]) => !pageScoped(name)))));
        localStorage.setItem(`${storageKey}:${paramsPage}`, JSON.stringify(Object.fromEntries(own.filter(([name]) => pageScoped(name)))));
      }
    } catch { /* Optional persistence. */ }
  }
  /**
   * The reader is on another page than the one the params hold values for: its page-scoped
   * params take that page's remembered values. A loaded page was evaluated with its own values,
   * so its data stays current.
   */
  function enterShownPage() {
    const page = activePage();
    if (page === paramsPage) return;
    paramsPage = page;
    const next = onPage(page, params);
    if (Object.keys({ ...params, ...next }).every(name => params[name] === next[name])) return;
    params = next;
    persist(false);
    context.state.update(state => ({ ...state, params }));
  }
  async function load(followed?: string, corrected = false) {
    const headId = followed ?? pendingHead;
    pendingHead = headId;
    const ownGeneration = ++generation;
    const ownLoad = ++loadSeq;
    running = ownGeneration;
    abort?.abort();
    abort = new AbortController();
    const signal = abort.signal;
    context.state.update(state => ({ ...state, loading: true, error: '', requested: ownLoad }));
    let page: string | null = null;
    try {
      if (headId && headId !== shownId && options.mode === 'follow') {
        context.state.update(state => ({ ...state, result: null }));
        const definitionUrl = scoped(options.embedded
          ? `/api/v1/deliverables/${encodeURIComponent(headId)}/definition`
          : `${endpoint}/definition`);
        let definition;
        if (options.client) definition = await options.client.definition();
        else {
          const response = await fetch(definitionUrl, { credentials: 'same-origin', signal });
          if (!response.ok) throw Object.assign(new Error('Document is unavailable.'), { status: response.status });
          definition = await response.json();
        }
        if (ownGeneration !== generation || disposed) return;
        // The head may have moved again since the notification: the definition names its
        // own revision, which then owns the data and source endpoints too.
        const revisionId: string = definition.deliverable_id;
        const ready = options.prepareDefinition?.(definition.rich_payload);
        if (ready) {
          await ready;
          // A newer head, ended access or unmount supersedes this definition.
          if (ownGeneration !== generation || disposed) return;
        }
        options.definition(definition.rich_payload, revisionId);
        locale = (definition.rich_payload?.number_format as { locale?: string })?.locale;
        definitionPages = pageIds(definition.rich_payload);
        pageInputs = pageDefinitions(definition.rich_payload);
        pages.clear();
        params = Object.fromEntries(Object.entries(params).filter(([name]) => name in (definition.rich_payload?.params ?? {})));
        // The followed head may be the revision that added the linked repeated page.
        linkedTab(definition.rich_payload);
        context.state.update(state => ({
          ...state, definitions: definition.rich_payload?.params ?? {},
        }));
        // An endpoint that names the shown revision (embedded, or an owner's standalone page)
        // follows to the head, so data and custom sources match the definition now shown.
        // A share link's endpoint already resolves to the head.
        const named = endpoint === `/api/v1/deliverables/${encodeURIComponent(shownId)}`;
        shownId = revisionId;
        if (options.embedded || named) endpoint = `/api/v1/deliverables/${encodeURIComponent(revisionId)}`;
      }
      pendingHead = undefined;
      enterShownPage();
      page = activePage();
      const key = page ?? '';
      const cached = pages.get(key);
      let response: Response | undefined;
      let result: RichDataResponse;
      if (options.client) result = resolveDataResponse(await options.client.evaluate(params, page ?? undefined));
      else {
        // A live app has a data client and may have no origin (file:// in Firefox).
        const url = scoped(`${endpoint}/data`, { params: JSON.stringify(params), ...(page ? { page } : {}) });
        await accountConfirmed();
        response = await fetch(url, {
          credentials: 'same-origin', signal, headers: cached?.etag ? { 'If-None-Match': cached.etag } : {},
        });
        if (response.status === 304 && cached) {
          if (ownGeneration === generation && !disposed) {
            const missed = unanswered(cached.result);
            if (missed) {
              void load(missed.head_id ?? undefined);
              return;
            }
            cached.current = true;
            context.state.update(state => ({ ...state, result: merged(cached.result), applied: ownLoad, page }));
          }
          return;
        }
        if (!response.ok) {
          throw Object.assign(
            new Error(response.status === 422 ? 'Invalid filter values.' : 'Data is unavailable.'),
            { status: response.status },
          );
        }
        result = resolveDataResponse(await response.json());
      }
      if (ownGeneration !== generation || disposed) return;
      if (options.client && options.mode === 'follow' && result.deliverable_id !== shownId) {
        // A document that is saved just now agrees after a round. One of another instance may never.
        if (rounds >= 3) throw new Error('Data is unavailable.');
        rounds++;
        await load(result.deliverable_id);
        return;
      }
      const missed = unanswered(result);
      if (missed) {
        rounds = 0;
        void load(missed.head_id ?? undefined);
        return;
      }
      // A followed source can advance to a new artifact without a new document revision.
      artifacts = null;
      const degraded = Object.values(result.blocks).some(block => block.status !== 'fresh' && block.status !== 'empty');
      if (degraded) previousHeads = '';
      const definitions = get(context.state).definitions;
      // Re-evaluate the page, not just the picker, when a saved choice disappeared.
      // An unavailable query is not evidence that the choice was removed.
      const corrections: Record<string, unknown> = {};
      for (const name of result.invalid_params) {
        const def = definitions[name];
        if (def?.type !== 'enum' || !def.history || !('query' in def.options)) continue;
        const choices = result.options[name];
        if (!choices?.length || choices.includes(params[name])) continue;
        corrections[name] = choices.includes(def.default) ? def.default : choices[0];
      }
      if (!corrected && rounds < 3 && Object.keys(corrections).length) {
        rounds++;
        const next = { ...params, ...corrections };
        if (history.state?.richOwner === scope) history.replaceState({ ...history.state, richValues: next }, '');
        update(next, false, true);
        return;
      }
      rounds = 0;
      for (const [name, value] of Object.entries(result.params)) {
        if (!(name in params) && definitions[name]?.type !== 'date_range') params[name] = value;
      }
      // A degraded page is shown but evaluated again when the reader returns to it.
      pages.set(key, { result, etag: response?.headers.get('ETag') ?? '', current: !degraded });
      const shown = merged(result);
      context.state.update(state => ({
        // The reader may have left this page while it loaded; `page` stays the shown one.
        ...state, result: shown, page: activePage() === page ? page : state.page,
        params: { ...params }, options: result.options, invalid: result.invalid_params,
        // Only a load whose blocks are all fresh can confirm a saved action value.
        applied: degraded ? state.applied : ownLoad, degraded: degraded ? ownLoad : state.degraded,
        defaults: result.default_params,
        canEdit: response?.headers.get('X-Rich-Can-Edit') === 'true',
        canExportLive: response?.headers.get('X-Rich-Can-Export-Live') === 'true',
      }));
    } catch (error) {
      // The fetch above and a document data client both carry the HTTP status.
      if ([401, 403, 404].includes((error as { status?: unknown }).status as number)) {
        if (!disposed) endAccess(String(error));
        return;
      }
      if (ownGeneration === generation && !disposed && !signal.aborted && awaitedHeads) {
        // Heads announced during the failed load are evaluated anew, as they would have been.
        const announced = awaitedHeads;
        awaitedHeads = undefined;
        rounds = 0;
        void load(announced.head_id ?? undefined);
        return;
      }
      if (ownGeneration === generation && !disposed && !signal.aborted) {
        rounds = 0;
        previousHeads = '';
        const failed = pages.get(page ?? '');
        if (failed) Object.assign(failed, { current: false, etag: '' });
        // Only the requested page failed; other loaded pages keep their fresh data.
        const prefix = pagePrefix(page);
        context.state.update(state => ({
          ...state, error: String(error), page,
          result: state.result ? {
            ...state.result,
            blocks: Object.fromEntries(Object.entries(state.result.blocks).map(([key, block]) => [
              key, block.status === 'fresh' && key.startsWith(prefix) ? { ...block, status: 'stale', error: String(error) } : block,
            ])),
          } : null,
        }));
      }
    } finally {
      if (running === ownGeneration) running = undefined;
      if (ownGeneration === generation && !disposed) context.state.update(state => ({ ...state, loading: false }));
    }
  }
  /**
   * Whether a response was evaluated against these heads: the announced revision and the
   * revision of every source it read. Such a response needs no second evaluation.
   */
  /** Heads announced while a load ran that its answer was not evaluated against; taken once. */
  function unanswered(result: RichDataResponse): DocumentChange | undefined {
    const announced = awaitedHeads;
    awaitedHeads = undefined;
    return announced && !answers(result, announced) ? announced : undefined;
  }
  function answers(result: RichDataResponse, event: DocumentChange): boolean {
    if (!event.head_id || result.deliverable_id !== event.head_id) return false;
    const sources = Object.values(result.source_vector ?? {});
    return sources.every(source => event.heads[source.lineage_id] === source.artifact_id)
      && Object.entries(event.heads).every(([lineage, id]) => id === event.head_id
        || sources.some(source => source.lineage_id === lineage));
  }
  // Keep unrelated pages warm. A name anywhere in the definition counts as a
  // possible dependency, including shared options and the hoisted header.
  function update(values: Record<string, unknown>, push: boolean, corrected = false, page?: string) {
    // A page-scoped value belongs to the page it was set on: other pages keep theirs.
    const sameValue = (key: string) => params[key] === values[key];
    const changed = Object.keys({ ...params, ...values }).filter(key => !sameValue(key) && !pageScoped(key));
    const changedHere = Object.keys({ ...params, ...values }).some(key => !sameValue(key) && pageScoped(key));
    params = values;
    for (const [id, entry] of pages) {
      const inputs = pageInputs.get(id);
      const target = page ?? activePage();
      if (!inputs || id === activePage() || !entry.current || (changedHere && id === target) ||
          changed.some(key => inputs.includes(key.toLowerCase()))) pages.delete(id);
      else {
        const own = Object.fromEntries(Object.entries(entry.result.params ?? {}).filter(([key]) => pageScoped(key)));
        entry.result = { ...entry.result, params: { ...values, ...own } };
      }
    }
    const state = get(context.state);
    const keep = Object.keys({ ...state.params, ...params }).every(name =>
      params[name] === state.params[name] || transientParam(state.definitions, name));
    persist(push, page);
    context.state.update(s => ({ ...s, params, result: keep ? s.result : null, error: '',
      stepBack: history.state?.richStep === scope ? {
        page: history.state.richPage,
        label: /^cs(-|$)/i.test(locale ||
          document.documentElement.lang || navigator.language) ? '‹ Zpět' : '‹ Back',
      } : undefined }));
    void load(undefined, corrected);
  }
  context.changeMany = (values, destination) => {
    const defs = get(context.state).definitions;
    const push = !!destination || Object.keys(values).some(name => {
      const def = defs[name];
      return def?.type === 'enum' && def.history && params[name] !== values[name];
    });
    if (push) history.replaceState({ ...history.state, richOwner: scope,
      richTop: destination?.top, richValues: params }, '', location.href);
    // Values sent to another page are that page's; its other page-scoped params keep its own.
    if (destination?.page && destination.page !== paramsPage && definitionPages.includes(destination.page)) {
      paramsPage = destination.page;
      update(onPage(destination.page, params, values), push, false, destination.page);
      return;
    }
    update({ ...params, ...values }, push, false, destination?.page);
  };
  context.change = (name, value) => context.changeMany?.({ [name]: value });
  function restore(event: PopStateEvent) {
    if (location.pathname !== path || disposed || event.state?.richOwner !== scope) return;
    const next = { ...params };
    const saved = event.state.richValues;
    // History enums and transient values (an opened item, a selected person) come back as they were.
    const definitions = get(context.state).definitions;
    for (const name of Object.keys(definitions)) {
      if (!transientParam(definitions, name)) continue;
      if (Object.hasOwn(saved, name)) next[name] = saved[name];
      else delete next[name];
    }
    update(next, false);
  }
  window.addEventListener('popstate', restore);
  context.refresh = async () => {
    for (const entry of pages.values()) Object.assign(entry, { current: false, etag: '' });
    await load();
  };
  context.showPage = () => {
    if (disposed) return;
    enterShownPage();
    const page = activePage();
    const cached = pages.get(page ?? '');
    if (pendingHead !== undefined || !cached?.current) {
      void load();
      return;
    }
    // The page's data is current. A load still running for the page the reader left is
    // dropped; that page loads again when it is shown. The page's own response wins over
    // blocks another page marked stale, such as the shared document header.
    generation += 1;
    abort?.abort();
    context.state.update(state => ({ ...state, result: merged(cached.result), page, error: '', loading: false }));
  };
  context.customSource = async artifactId => {
    if (options.client) {
      if (!options.client.customSource) throw new Error('Custom block sources are unavailable.');
      return (await options.client.customSource(artifactId)).source;
    }
    const response = await fetch(scoped(`${endpoint}/custom-sources/${encodeURIComponent(artifactId)}`), { credentials: 'same-origin' });
    if (!response.ok) throw new Error('The custom view source is unavailable.');
    return (await response.json()).source;
  };
  // A view may ask for hundreds of assets at once; reads past the link's rate budget wait for
  // it (Retry-After, else a few seconds) instead of failing the asset.
  // Reads and their waits stop when the requesting block or the viewer goes away, so they never
  // spend the next view's budget. One stalled transfer fails after ASSET_READ_MS instead of
  // holding the view's other assets.
  const assetReads = new AbortController();
  const throttled = (status: unknown, retryAfter: unknown) =>
    status === 429 ? Math.min(60, Math.max(1, Number(retryAfter) || 3)) * 1000 : null;
  context.customAsset = async (artifactId, owner) => {
    const stopped = AbortSignal.any([assetReads.signal, owner]);
    for (;;) {
      stopped.throwIfAborted();
      const signal = AbortSignal.any([stopped, AbortSignal.timeout(ASSET_READ_MS)]);
      let wait: number | null;
      if (options.client) {
        if (!options.client.customAsset) throw new Error('Custom block assets are unavailable.');
        try {
          return await options.client.customAsset(artifactId, signal);
        } catch (error) {
          const { status, retryAfter } = error as { status?: unknown; retryAfter?: unknown };
          wait = throttled(status, retryAfter);
          if (wait === null) throw error;
        }
      } else {
        const response = await fetch(scoped(`${endpoint}/custom-assets/${encodeURIComponent(artifactId)}`), { credentials: 'same-origin', signal });
        if (response.ok) return response.blob();
        wait = throttled(response.status, response.headers.get('Retry-After'));
        if (wait === null) throw new Error('A custom view asset is unavailable.');
      }
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(resolve, wait);
        stopped.addEventListener('abort', () => { clearTimeout(timer); reject(stopped.reason); }, { once: true });
      });
    }
  };
  // Fetched once per shown revision, only when a reader opens a chart's provenance.
  let artifacts: { id: string; value: Promise<Record<string, string>> } | null = null;
  context.sourceArtifacts = () => {
    if (artifacts?.id !== shownId) {
      const details: Promise<RichDetails | null> = options.client
        ? options.client.details?.() ?? Promise.resolve(null)
        // Scoped to the shown page so provenance never evaluates the whole document.
        : fetch(scoped(`${endpoint}/details`, activePage() ? { page: activePage()! } : {}), { credentials: 'same-origin' })
          .then(response => response.ok ? response.json() : null);
      artifacts = {
        id: shownId,
        value: details.then(value => Object.fromEntries((value?.data ?? [])
          .filter(entry => entry.artifact_id)
          .map(entry => [entry.name, entry.artifact_id as string]))),
      };
    }
    return artifacts.value;
  };
  context.saveDefaults = async (names) => {
    if (disposed || get(context.state).savingDefaults) return;
    const saved = Object.fromEntries(names.map(name => [name, get(context.state).result?.params[name]]));
    context.state.update(state => ({ ...state, savingDefaults: true }));
    try {
      await accountConfirmed();
      const response = await fetch(scoped(`${endpoint}/defaults`), {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ params: saved }),
      });
      if (!response.ok) throw new Error('Could not save defaults.');
      if (!disposed) context.state.update(state => ({ ...state, defaults: { ...state.defaults, ...saved } }));
    } catch {
      if (!disposed) context.state.update(state => ({ ...state, error: 'Could not save defaults.' }));
    } finally {
      if (!disposed) context.state.update(state => ({ ...state, savingDefaults: false }));
    }
  };
  function changed(event: DocumentChange) {
    if (disposed) return;
    if (event.action_runs_changed || event.unavailable) options.actionsChanged?.();
    const heads = JSON.stringify(event.heads);
    if (heads === previousHeads && !event.unavailable) return;
    previousHeads = heads;
    if (event.unavailable) {
      endAccess('Source unavailable.');
      return;
    }
    // Sources may have changed: an evaluated page is reused only if it answers these heads.
    for (const entry of pages.values()) if (!answers(entry.result, event)) entry.current = false;
    if (pendingHead === undefined && event.head_id === shownId) {
      // The running load decides once it answers; a shown page that answers needs nothing.
      if (running !== undefined) {
        awaitedHeads = event;
        return;
      }
      if (pages.get(activePage() ?? '')?.current) return;
    }
    // This announcement supersedes any a running load was to answer.
    awaitedHeads = undefined;
    rounds = 0;
    void load(event.head_id ?? undefined);
  }
  let stop = () => {};
  if (options.client) {
    stop = options.client.watch(changed);
  } else if (options.embedded) {
    const viewId = crypto.randomUUID();
    if (context.watchDocument) stop = context.watchDocument(viewId, options.id, options.mode, changed, options.accessorConversationId);
    else context.state.update(state => ({ ...state, error: 'Live app connection unavailable.' }));
  } else {
    const events = new EventSource(scoped(`${endpoint}/events`));
    events.addEventListener('document_changed', event => changed(JSON.parse((event as MessageEvent).data)));
    events.addEventListener('expired', () => {
      changed({ head_id: null, heads: {}, unavailable: true });
    });
    stop = () => events.close();
  }
  void load();
  return () => {
    disposed = true; generation += 1; abort?.abort(); stop();
    context.change = () => {};
    context.changeMany = undefined;
    window.removeEventListener('popstate', restore);
    context.refresh = undefined;
    context.showPage = undefined;
    context.customSource = undefined;
    assetReads.abort();
    context.customAsset = undefined;
    context.sourceArtifacts = undefined;
  };
}

function transientParam(definitions: Record<string, RichParameter>, name: string): boolean {
  const definition = definitions[name];
  return ((definition?.type === 'text' || definition?.type === 'date_range' || definition?.type === 'enum') && definition.transient === true)
    || (definition?.type === 'enum' && definition.history === true);
}

function pageIds(definition: unknown): string[] {
  const pages = (definition as { pages?: unknown } | null)?.pages;
  return Array.isArray(pages) ? pages.map(page => String((page as { id?: unknown }).id)) : [];
}

function pageDefinitions(definition: unknown): Map<string, string> {
  const { pages, params, ...shared } = (definition ?? {}) as Record<string, unknown>;
  if (!Array.isArray(pages)) return new Map();
  const first = pages[0]?.blocks?.[0];
  const common = JSON.stringify([shared, Object.values(params ?? {}), pages.map(p => [p.when, p.repeat]),
    first?.type === 'metric' ? null : first]).toLowerCase();
  return new Map(pages.map(page => [page.id, common + JSON.stringify(page).toLowerCase()]));
}
