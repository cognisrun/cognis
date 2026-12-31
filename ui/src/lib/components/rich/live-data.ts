import { getContext, setContext } from 'svelte';
import { writable, type Writable } from 'svelte/store';
import type { RichDataResponse, RichDataWire, RichDeliverablePayload, RichParameter } from '$lib/rich-deliverable';
import type { RichDetails } from './details';

export interface LiveState {
  definitions: Record<string, RichParameter>;
  params: Record<string, unknown>;
  options: Record<string, unknown[]>;
  invalid: string[];
  result: RichDataResponse | null;
  error: string;
  /** The reader can no longer read the document or its sources; nothing loads again. */
  ended?: boolean;
  loading: boolean;
  stepBack?: { page: string | null; label: string };
  /** Sequence number of the latest data load started and of the latest one whose data was applied. */
  requested?: number;
  applied?: number;
  /** Latest load that returned stale, failed or unavailable blocks. */
  degraded?: number;
  canEdit?: boolean;
  /** The reader may download the document as a live app (it may change the document). */
  canExportLive?: boolean;
  defaults?: Record<string, unknown>;
  savingDefaults?: boolean;
  /**
   * The `pages` page the latest applied load evaluated; null for a document without pages.
   * `result` holds the blocks of every page evaluated for the current params and revision.
   */
  page?: string | null;
}
export interface LiveContext {
  state: Writable<LiveState>;
  filterParams: Writable<string[]>;
  change(name: string, value: unknown): void;
  changeMany?(values: Record<string, unknown>, destination?: { page: string; top: number }): void;
  saveDefaults(names: string[]): Promise<void>;
  refresh?: () => Promise<void>;
  /** The viewer switched pages: evaluate that page unless its data is already current. */
  showPage?: () => void;
  /** HTML of a custom block's declared source artifact, authorized like the document's data. */
  customSource?: (artifactId: string) => Promise<string>;
  /** Bytes of a custom block's declared image or font, authorized like its source; `owner` ends the read. */
  customAsset?: (artifactId: string, owner: AbortSignal) => Promise<Blob>;
  watchDocument?: DocumentWatcher;
  /**
   * Data source name → Library artifact ID for sources this viewer may open.
   * Share-link guests and unreadable sources get no entry (server-filtered details).
   */
  sourceArtifacts?: () => Promise<Record<string, string>>;
}
export interface DocumentChange { head_id: string | null; heads: Record<string, string | null>; unavailable?: boolean; action_runs_changed?: boolean; comments_changed?: boolean }
export interface DocumentDataClient {
  details?(): Promise<RichDetails>;
  /** Evaluates one `pages` page, or the whole document when `page` is omitted. */
  evaluate(params: Record<string, unknown>, page?: string): Promise<RichDataWire>;
  definition(): Promise<{ deliverable_id: string; rich_payload: RichDeliverablePayload }>;
  watch(changed: (event: DocumentChange) => void): () => void;
  customSource?(artifactId: string): Promise<{ artifact_id: string; source: string }>;
  customAsset?(artifactId: string, signal: AbortSignal): Promise<Blob>;
}
export const DOCUMENT_DATA_CLIENT = Symbol('rich-data-client');
export type DocumentWatcher = (
  viewId: string, id: string, mode: 'follow' | 'pinned', changed: (event: DocumentChange) => void, accessorConversationId?: string,
) => () => void;
export const DOCUMENT_WATCH = Symbol('rich-document-watch');
const key = Symbol('rich-live-data');
export function createLiveContext(definitions: Record<string, RichParameter> = {}): LiveContext {
  const context: LiveContext = {
    filterParams: writable([]),
    state: writable({
      definitions, params: Object.fromEntries(Object.entries(definitions).map(([name, definition]) => [name, definition.default])),
      options: {}, invalid: [], result: null, error: '', loading: false,
    }),
    change: (name, value) => context.state.update(state => ({ ...state, params: { ...state.params, [name]: value } })),
    saveDefaults: async () => {},
    watchDocument: getContext<DocumentWatcher | undefined>(DOCUMENT_WATCH),
  };
  setContext(key, context);
  return context;
}
export function getLiveContext(): LiveContext | undefined { return getContext(key); }

/**
 * The value a row link (data_table column, map, calendar, gallery) sets `param` to, or null
 * when the row offers no link. A text param takes the row value as text; a single-select
 * enum only a value that is one of its current options, as the option itself so a number
 * stays a number (an option may be ''). Pass the result to `LiveContext.change`, like a
 * select change. `textEligible` is the block's own rule for which row values a text param
 * link accepts; it defaults to a nonblank string or a finite number.
 */
export function linkTarget(
  state: LiveState | undefined, param: string, value: unknown,
  textEligible: (value: unknown) => boolean = nonblank,
): string | number | null {
  if (!state) return null;
  const definition = state.definitions[param];
  if (definition?.type === 'enum') {
    if (definition.multiple || (typeof value !== 'string' && typeof value !== 'number')) return null;
    const options = state.options[param] ?? (Array.isArray(definition.options) ? definition.options : []);
    return options.includes(value) ? value : null;
  }
  return textEligible(value) ? String(value) : null;
}

function isQueryGallery(block: Record<string, unknown>): boolean {
  return !!block.items && typeof block.items === 'object' && !Array.isArray(block.items);
}

function nonblank(value: unknown): boolean {
  return (typeof value === 'string' && value.trim() !== '') || (typeof value === 'number' && Number.isFinite(value));
}

export function applyEvaluation(payload: unknown, result: RichDataResponse | null, error = '', ended = false): unknown {
  if (!payload || typeof payload !== 'object') return payload;
  const copy = JSON.parse(JSON.stringify(payload)) as Record<string, unknown>;
  copy.media_manifest = { ...((copy.media_manifest as Record<string, unknown> | undefined) ?? {}), ...result?.media_manifest };
  const layouts = new Set(['section', 'stack', 'columns', 'grid', 'card_grid', 'tabs', 'accordion', 'modal', 'card', 'action']);
  const sourceNames = Object.keys((copy.data_sources as Record<string, unknown> | undefined) ?? {});
  /** Declared data sources a block's bind/query fields read (query tables and `data.<name>` are source names). */
  function blockSources(block: Record<string, unknown>): string[] {
    const texts = Object.values(block).flatMap((field) => {
      if (!field || typeof field !== 'object' || Array.isArray(field)) return [];
      const record = field as Record<string, unknown>;
      // Quoted SQL strings are values, not table references.
      return typeof record.query === 'string' ? [{ sql: true, text: record.query.replace(/'(?:[^']|'')*'/g, "''") }]
        : typeof record.bind === 'string' ? [{ sql: false, text: record.bind }] : [];
    });
    return sourceNames.filter((name) => {
      const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      // SQL identifiers are case-insensitive (`FROM SALES` reads `sales`); a binding reads a
      // source only as `data.<name>` or `data['<name>']`, never through other literals.
      const sql = new RegExp(`(?<![\\w.])${escaped}(?!\\w)`, 'i');
      const bind = new RegExp(`\\bdata\\s*(?:\\.\\s*${escaped}\\b|\\[\\s*(['"])${escaped}\\1\\s*\\])`);
      return texts.some(({ sql: isSql, text }) => (isSql ? sql : bind).test(text));
    });
  }
  function visit(value: unknown, path: string, fieldDefinition = true): [unknown, boolean] {
    if (!value || typeof value !== 'object') return [value, false];
    if (Array.isArray(value)) {
      const children = value.map((item, index) => visit(item, `${path}[${index}]`, false));
      return [children.map(([item]) => item), children.some(([, pending]) => pending)];
    }
    if (fieldDefinition && ('bind' in value || 'query' in value)) return [null, true];
    const data = result?.blocks[path];
    const block: Record<string, unknown> = { ...value };
    // The authored form decides a gallery's kind before evaluation replaces its items: data
    // items (a bind or query, as `is_query_gallery` on the server) make picture cards; figures
    // in `items`, `blocks` or `children` stay an authored gallery. Always derived, so an
    // authored marker never decides it.
    if (block.type === 'gallery') block.__gallery_rows = isQueryGallery(block);
    const dataSources = sourceNames.length ? blockSources(block) : [];
    if (dataSources.length) block.__data_sources = dataSources;
    if (data) Object.assign(block, data.fields, {
      __data_status: data.status, __data_error: data.error, __source_time: data.source_time,
    });
    let pending = false;
    const pendingFields: string[] = [];
    for (const [key, field] of Object.entries(block)) {
      // A query `when` is a visibility rule the viewer reads from `block_visibility`, not data.
      if ((data && Object.hasOwn(data.fields, key)) || key === 'when') continue;
      const [resolved, unresolved] = visit(field, `${path}.${key}`);
      block[key] = resolved;
      // A gallery's items are child blocks only when authored as a list; a bind or query
      // is the gallery's own data.
      const childBlocks = key === 'blocks' || key === 'children'
        || (key === 'items' && layouts.has(String(block.type)) && Array.isArray(field));
      if (!childBlocks && unresolved) { pending = true; pendingFields.push(key); }
    }
    // A failed request is a failure to load, not a missing source: only ended access is.
    if (pending && !data) {
      block.__data_status = ended ? 'unavailable' : error ? 'failed' : 'loading';
      // Renderers can keep room for the fields that are still on their way.
      block.__pending_fields = pendingFields;
    }
    return [block, pending];
  }
  if (Array.isArray(copy.pages)) {
    copy.pages = copy.pages.map((page, index) => {
      const record = page as Record<string, unknown>;
      const [blocks] = visit(record.blocks, `$.pages[${index}].blocks`);
      return { ...record, blocks };
    });
  } else [copy.blocks] = visit(copy.blocks ?? [], '$.blocks');
  return copy;
}
