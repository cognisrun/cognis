export type RichBlock = Record<string, unknown> & { type?: string; kind?: string; blocks?: unknown[] };
export const RICH_FILTER_BLOCK_TYPES = new Set(['select', 'date_range', 'toggle', 'search', 'segmented']);

export const SUPPORTED_RICH_BLOCK_TYPES = new Set([
  'hero',
  'section',
  'stack',
  'columns',
  'grid',
  'tabs',
  'accordion',
  'modal',
  'markdown',
  'callout',
  'card',
  'card_grid',
  'dashboard',
  'status',
  'status_grid',
  'action',
  'actions',
  'action_history',
  'proposal',
  'work_list',
  'item_filter',
  'metric',
  'kv',
  'key_value',
  'timeline',
  'steps',
  'step_timer',
  'quiz',
  'model',
  'day_agenda',
  'incident_timeline',
  'incident_checklist',
  'checklist',
  'quote',
  'divider',
  'figure',
  'video',
  'gallery',
  'table',
  'data_table',
  'select',
  'date_range',
  'toggle',
  'search',
  'segmented',
  'comparison_matrix',
  'decision_matrix',
  'product_comparison',
  'research_answer',
  'evidence_report',
  'claim_cards',
  'chart',
  'mermaid',
  'link',
  'link_preview',
  'source_list',
  'code',
  'section_header',
  'custom',
]);

export interface RichPage {
  layout?: 'board';
  /** `compact`: the reader's header is one low row of title and tabs on this page. */
  header?: 'compact';
  when?: { query: string } | { param: string; equals: boolean | number | string };
  /** One tab per row of the query; the tab sets `param` to the row's value. */
  repeat?: { query: string; param: string };
  id: string;
  title: string;
  icon?: string;
  blocks: RichBlock[];
}

export interface RichFollowUp { label: string; comment: string }

export interface RichDeliverablePayload {
  follow_ups?: RichFollowUp[];
  actions?: Record<string, import('./components/rich/actions').ActionDefinition>;
  chat?: import('./components/rich/document-chat').DocumentChatDeclaration;
  /** Keyboard shortcuts the document adds to the reader's keymap (validated on publish). */
  shortcuts?: import('./rich/keymap').DeclaredShortcut[];
  data_sources?: Record<string, { artifact: string; pinned?: string }>;
  params?: Record<string, RichParameter>;
  timezone?: string;
  /** Language of labels the viewer writes into blocks (genealogy); the browser's when omitted. */
  language?: 'cs' | 'en';
  /** Document default for unit-formatted numbers; blocks may override it. */
  number_format?: { locale?: string; grouping?: string };
  /** Document chart colours by series name: a hue token or #rrggbb. */
  chart_colors?: Record<string, string>;
  type?: 'report' | 'dashboard' | 'pulse' | 'explainer';
  audience?: 'preschool' | 'elementary' | 'lower_secondary' | 'high_school' | 'university' | 'expert';
  /** Optional payload-level document title. The host-supplied `title` prop
   * on `RichDeliverable` (the deliverable's own stored title/label) always
   * takes precedence when set -- this is only a fallback for payloads
   * authored with the title inline instead of as separate host metadata. */
  title?: string;
  blocks: RichBlock[];
  pages?: RichPage[];
  assets: Record<string, unknown>[];
  sources: Record<string, unknown>[];
  datasets: Record<string, unknown>[];
  exports: Record<string, unknown>[];
  metadata: Record<string, unknown>;
  media_manifest?: Record<string, Record<string, unknown>>;
}

/**
 * Media URL for a manifest key. `revisionId` names the revision whose manifest holds the key
 * when a viewer follows a newer revision than the one it was opened with.
 */
export type RichMediaUrlFor = (mediaKey: string, revisionId?: string) => string;

/** A data gallery's picture for rows without one (`GalleryFallbackImage`); published documents carry `key`. */
export interface RichGalleryFallbackImage {
  ref?: string | null;
  key?: string | null;
  alt?: string | null;
}

export function privateDeliverableMediaUrl(
  deliverableId: string,
  mediaKey: string,
  accessorConversationId = '',
): string {
  const query = accessorConversationId
    ? `?accessor_conversation_id=${encodeURIComponent(accessorConversationId)}`
    : '';
  return `/api/v1/deliverables/${encodeURIComponent(deliverableId)}/media/${encodeURIComponent(mediaKey)}${query}`;
}

/** Widths the deliverable media routes serve as downscaled copies (`?w=`). */
export type RichMediaWidth = 160 | 320 | 640 | 960 | 1280 | 1920;
const DELIVERABLE_MEDIA_PATH = /^\/api\/v1\/(?:deliverables\/(?:share\/[^/]+|[^/]+)|public\/feedback|federation\/items\/[^/]+\/document)\/media\/media_[0-9a-f]+$/;

/**
 * URL of a deliverable image sized for a slot `width` pixels wide (device
 * pixels included). The server returns the original when that is not wider,
 * so the browser always lays out the bytes it actually received. Other URLs
 * are returned unchanged; viewers that enlarge an image use the original URL.
 */
export function richMediaDisplayUrl(src: string, width: RichMediaWidth): string {
  if (!src) return src;
  const origin = globalThis.location?.origin ?? 'http://relative.invalid';
  let url: URL;
  try {
    url = new URL(src, origin);
  } catch {
    return src;
  }
  // Only this instance's media routes make sized copies; never touch other hosts' URLs.
  if (url.origin !== origin || !DELIVERABLE_MEDIA_PATH.test(url.pathname)) return src;
  url.searchParams.set('w', String(width));
  return src.startsWith('/') ? `${url.pathname}${url.search}` : url.href;
}

export type RichPresentation = 'default' | 'pulse' | 'dashboard';

export function richPresentation(metadata: Record<string, unknown>): RichPresentation {
  if (metadata.presentation === 'pulse') return 'pulse';
  if (metadata.presentation === 'dashboard') return 'dashboard';
  return 'default';
}

/** Host-managed canvas width intent. `standard` preserves each surface's
 * existing bounded width (unchanged); `wide` opts a payload into a
 * materially wider bounded canvas in the surfaces that own their own width
 * (full-view modal, standalone page) -- dense multi-column dashboards need
 * more lateral room than long-form prose. Embedded chat rendering already
 * fills whatever width its host container grants (no self-imposed cap), so
 * `wide` there is a no-op by design: the host, not this component, decides
 * how much room an embedded card gets. */
export type RichCanvas = 'standard' | 'wide';

export function richCanvas(metadata: Record<string, unknown>): RichCanvas {
  return metadata.canvas === 'wide' ? 'wide' : 'standard';
}

export type RichDensity = 'airy' | 'dense';

/** Block types that read as "scan quickly" status-at-a-glance content
 * (dashboards, RCA/ops archetypes) rather than long-form reading
 * (research, publication, notes archetypes). Used only to pick a spacing
 * rhythm (tighter for dense, more generous for airy) -- never to change
 * typography or per-block treatment. */
const DENSITY_SIGNAL_TYPES = new Set([
  'dashboard', 'status', 'status_grid', 'metric', 'kv', 'key_value',
  'table', 'comparison_matrix', 'decision_matrix', 'chart', 'incident_timeline',
  'incident_checklist', 'checklist', 'section_header',
]);

/** Density is a spacing-rhythm heuristic, not an authoring requirement:
 * an explicit `metadata.density` always wins. Otherwise, count
 * density-signal block types (recursively, including nested/grid
 * children) against the total block count. A composition dominated by
 * dashboards/metrics/tables/status blocks reads as "dense" (tighter
 * rhythm); a composition dominated by prose/research/narrative blocks
 * stays "airy" (the default, more generous rhythm). Requires a minimum
 * absolute count so a single metric in an otherwise long-form document
 * doesn't flip the whole document dense.
 *
 * `compact`/`comfortable` are the author-facing metadata vocabulary and
 * are accepted as aliases of the internal `dense`/`airy` values so both
 * vocabularies resolve identically -- no behavior change for existing
 * `dense`/`airy` authors. */
export function richDensity(metadata: Record<string, unknown>, blocks: RichBlock[]): RichDensity {
  if (metadata.density === 'dense' || metadata.density === 'compact') return 'dense';
  if (metadata.density === 'airy' || metadata.density === 'comfortable') return 'airy';
  let total = 0;
  let signals = 0;
  const visit = (block: RichBlock) => {
    total += 1;
    if (DENSITY_SIGNAL_TYPES.has(blockType(block))) signals += 1;
    for (const child of blockChildren(block)) visit(child);
  };
  for (const block of blocks) visit(block);
  if (total === 0) return 'airy';
  return signals >= 3 && signals / total >= 0.35 ? 'dense' : 'airy';
}

export function safeUrl(value: unknown): string {
  if (typeof value !== 'string') return '';
  try {
    const origin = typeof window !== 'undefined' ? window.location.origin : 'https://cognis.local';
    // A downloaded file has an opaque origin ("null"), not a valid URL base.
    // Absolute links remain usable; relative links must not resolve to local files.
    const base = origin === 'null' ? undefined : origin;
    const url = new URL(value, base);
    return ['http:', 'https:', 'mailto:', 'tel:'].includes(url.protocol) ? url.href : '';
  } catch {
    return '';
  }
}

const SECTION_LINK_SCHEMES = ['https://', 'mailto:', 'tel:'];

/**
 * The usable `href` of a section's action link, or ''. An `https:`, `mailto:` or `tel:` address, or a
 * non-empty `#fragment` naming a heading of this document. Mirrors `section_link_href` in rich_pages.py.
 */
export function sectionLinkHref(value: unknown): string {
  // Control characters are refused and only ASCII spaces are trimmed: Python and JS trim
  // different Unicode whitespace, so anything wider would validate there and vanish here.
  // eslint-disable-next-line no-control-regex
  if (typeof value !== 'string' || /[\u0000-\u001f\u007f-\u009f]/.test(value)) return '';
  const candidate = value.replace(/^ +| +$/g, '');
  if (candidate.startsWith('#')) return candidate.length > 1 ? candidate : '';
  const lowered = candidate.toLowerCase();
  const scheme = SECTION_LINK_SCHEMES.find(prefix => lowered.startsWith(prefix));
  return scheme && candidate.length > scheme.length ? candidate : '';
}

export function safeImageUrl(value: unknown): string {
  if (typeof value !== 'string') return '';
  const source = value.trim();
  if (/^data:image\/(?:png|jpeg|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(source)) return source;
  if (source.toLowerCase().startsWith('data:image/svg+xml,')) {
    try {
      const svg = decodeURIComponent(source.slice(source.indexOf(',') + 1)).trim();
      const unsafe = !svg.toLowerCase().startsWith('<svg')
        || svg.length > 100_000
        || /<(?:script|foreignobject|image|use)\b|\bon[a-z]+\s*=|\b(?:href|xlink:href)\s*=|url\s*\(/i.test(svg);
      return unsafe ? '' : source;
    } catch {
      return '';
    }
  }
  return safeUrl(source);
}

export function normalizeRichDeliverable(value: unknown): RichDeliverablePayload {
  const raw = value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
  const list = (key: string): Record<string, unknown>[] =>
    Array.isArray(raw[key]) ? (raw[key] as unknown[]).filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object' && !Array.isArray(item)) : [];
  const blocks = Array.isArray(raw.blocks)
    ? raw.blocks.map((block) => block && typeof block === 'object' && !Array.isArray(block) ? block as RichBlock : { type: 'unknown', raw: block })
    : [];
  const type = raw.type === 'report' || raw.type === 'dashboard' || raw.type === 'pulse' || raw.type === 'explainer'
    ? raw.type : undefined;
  const metadata = raw.metadata && typeof raw.metadata === 'object' && !Array.isArray(raw.metadata)
    ? { ...raw.metadata as Record<string, unknown> } : {};
  if (type === 'report') delete metadata.presentation;
  else if (type) metadata.presentation = type;
  const suggestions = list('follow_ups');
  const followUps: RichFollowUp[] = [];
  const labels = new Set<string>();
  for (const { label, comment } of suggestions) {
    if (typeof label !== 'string' || !label.trim() || [...label].length > 48
      || typeof comment !== 'string' || !comment.trim() || [...comment].length > 500) break;
    const folded = label.normalize('NFKC').replace(/^[\p{White_Space}\x1c-\x1f]+|[\p{White_Space}\x1c-\x1f]+$/gu, '')
      .toLowerCase().replaceAll('ß', 'ss');
    if (labels.has(folded)) break;
    labels.add(folded);
    followUps.push({ label: label.trim(), comment: comment.trim() });
  }
  return {
    type,
    audience: raw.audience as RichDeliverablePayload['audience'],
    data_sources: raw.data_sources as RichDeliverablePayload['data_sources'],
    follow_ups: Array.isArray(raw.follow_ups) && raw.follow_ups.length === followUps.length
      && followUps.length <= 4 ? followUps : [],
    params: raw.params as RichDeliverablePayload['params'],
    timezone: typeof raw.timezone === 'string' ? raw.timezone : 'UTC',
    language: raw.language === 'cs' || raw.language === 'en' ? raw.language : undefined,
    number_format: raw.number_format && typeof raw.number_format === 'object' && !Array.isArray(raw.number_format)
      ? raw.number_format as RichDeliverablePayload['number_format'] : undefined,
    chart_colors: raw.chart_colors && typeof raw.chart_colors === 'object' && !Array.isArray(raw.chart_colors)
      ? raw.chart_colors as Record<string, string> : undefined,
    title: typeof raw.title === 'string' ? raw.title : undefined,
    blocks,
    pages: Array.isArray(raw.pages) ? raw.pages as RichPage[] : undefined,
    assets: list('assets'),
    sources: list('sources'),
    datasets: list('datasets'),
    exports: list('exports'),
    actions: raw.actions as RichDeliverablePayload['actions'],
    chat: raw.chat && typeof raw.chat === 'object' && !Array.isArray(raw.chat)
      ? raw.chat as RichDeliverablePayload['chat'] : undefined,
    shortcuts: list('shortcuts').filter((item) => typeof item.key === 'string' && typeof item.label === 'string') as unknown as RichDeliverablePayload['shortcuts'],
    metadata,
    media_manifest: raw.media_manifest && typeof raw.media_manifest === 'object' && !Array.isArray(raw.media_manifest)
      ? Object.fromEntries(Object.entries(raw.media_manifest as Record<string, unknown>)
        .filter((entry): entry is [string, Record<string, unknown>] =>
          Boolean(entry[1]) && typeof entry[1] === 'object' && !Array.isArray(entry[1])))
      : {},
  };
}

export type RichBinding<T> = T | { bind: string } | { query: string };
export type RichParameter = (
  | { type: 'enum'; history?: boolean; transient?: boolean; multiple?: boolean; options: (string | number)[] | { bind: string } | { query: string }; default?: string | number | (string | number)[] | null }
  | { type: 'date_range'; default: string | [string, string]; max_span_days: number; presets?: string[] | null; transient?: boolean }
  | { type: 'number'; min: number; max: number; default: number }
  | { type: 'boolean'; default?: boolean }
  | { type: 'text'; max_length: number; default?: string; transient?: boolean }
) & {
  /** `page`: each document page remembers its own value (cognis/models/rich_data.py `scope`). */
  scope?: 'document' | 'page';
};

/**
 * The data response as sent: each distinct enum choice list once in `action_choice_sets`,
 * and `action_choices` names it by index per action input.
 */
export type RichDataWire = Omit<RichDataResponse, 'action_options' | 'action_option_labels'> & {
  action_choices?: Record<string, Record<string, number>>;
  action_choice_sets?: unknown[][];
  /** The labels of each choice set, by the same index; null for a set without labels. */
  action_choice_labels?: (OptionLabel[] | null)[];
};

/** Display text of one option from a query's label column; null shows the value. */
export type OptionLabel = string | null;

/** Resolve the shared enum choice lists into per-action-input lists. */
export function resolveDataResponse(wire: RichDataWire): RichDataResponse {
  const { action_choice_sets: sets = [], action_choice_labels: labels = [], action_choices: indexes = {}, ...result } = wire;
  const options: Record<string, Record<string, unknown[]>> = {};
  const optionLabels: Record<string, Record<string, OptionLabel[]>> = {};
  for (const [action, inputs] of Object.entries(indexes)) {
    options[action] = {};
    for (const [input, index] of Object.entries(inputs)) {
      options[action][input] = sets[index] ?? [];
      const set = labels[index];
      if (set) (optionLabels[action] ??= {})[input] = set;
    }
  }
  return { ...result, action_options: options, action_option_labels: optionLabels };
}

export interface RichPageTab {
  value: string;
  label: string;
}

/** The page id of a repeated page's tab: the page's id and the tab's value, safe in a URL fragment. */
export function repeatedPageId(page: string, value: string): string {
  return `${page}-${encodeURIComponent(value)}`;
}

/** The accent a `viewer_identity.theme` query chose; see the Rich guide's "Live accent". */
export interface RichLiveTheme {
  accent?: string | null;
  accent_end?: string | null;
  band_tone?: 'light' | 'dark' | null;
  celestial?: 'sun' | 'moon' | null;
  arc?: number | null;
  refresh_at?: string | null;
}

export interface RichDataResponse {
  page_visibility?: Record<string, boolean>;
  /** The tabs of each repeated page, in query order. */
  page_tabs?: Record<string, RichPageTab[]>;
  /** Top-level blocks with a query `when`, by evaluation address; only `true` shows one. */
  block_visibility?: Record<string, boolean>;
  theme?: RichLiveTheme | null;
  media_manifest?: Record<string, Record<string, unknown>>;
  default_params?: Record<string, unknown>;
  action_options?: Record<string, Record<string, unknown[]>>;
  /** Labels of action input choices from a query with a label column. */
  action_option_labels?: Record<string, Record<string, OptionLabel[]>>;
  /** Action inputs whose options query failed: `options_failed`. */
  action_option_errors?: Record<string, Record<string, string>>;
  /** Bound action input defaults that evaluated to a valid value. */
  action_defaults?: Record<string, Record<string, unknown>>;
  deliverable_id: string;
  source_vector: Record<string, { lineage_id: string; artifact_id: string; revision: number; source_time: string }>;
  params: Record<string, unknown>;
  options: Record<string, unknown[]>;
  /** Labels of param options from a query with a label column, in the order of `options`. */
  option_labels?: Record<string, OptionLabel[]>;
  /** Params whose options query failed: `options_failed`; their value is invalid. */
  option_errors?: Record<string, string>;
  invalid_params: string[];
  blocks: Record<string, {
    status: 'fresh' | 'empty' | 'stale' | 'failed' | 'unavailable';
    fields: Record<string, unknown>;
    error: string | null;
    source_time: string | null;
  }>;
  /** Document-wide chart colours by series key: a palette slot, or a hue token or #rrggbb pin. */
  series_colors?: Record<string, number | string>;
  evaluated_at: string;
  evaluator_version: string;
}

export interface RichDefinitionResponse {
  deliverable_id: string;
  title: string;
  rich_payload: Record<string, unknown>;
}

export interface RichDocumentWatch {
  view_id: string;
  deliverable_id: string;
  mode: 'follow' | 'pinned';
}

export function resolveRichMedia(
  payload: RichDeliverablePayload,
  mediaUrlFor: RichMediaUrlFor,
): RichDeliverablePayload {
  const manifest = payload.media_manifest ?? {};
  let firstFilter = true;
  const resolveBlock = (block: RichBlock): RichBlock => {
    const resolved = { ...block };
    delete resolved.__filter_defaults;
    if (RICH_FILTER_BLOCK_TYPES.has(String(block.type)) && firstFilter) {
      resolved.__filter_defaults = true;
      firstFilter = false;
    }
    const media = block.media && typeof block.media === 'object' && !Array.isArray(block.media)
      ? block.media as Record<string, unknown>
      : null;
    const key = typeof media?.key === 'string' ? media.key : '';
    if (/^media_[0-9a-f]{24}$/.test(key) && manifest[key]) {
      const src = mediaUrlFor(key);
      if (src) {
        resolved.media = {
          ...media,
          src,
        };
      }
    }
    if (block.type === 'data_table' && Array.isArray(block.columns)) {
      resolved.columns = block.columns.map(column => {
        if (!column || typeof column !== 'object') return column;
        const value = column as Record<string, unknown>;
        if (value.format !== 'image') return value;
        const images = (Array.isArray(value.images) ? value.images : []).flatMap(image => {
          const declaration = image as Record<string, unknown>;
          const key = typeof declaration?.key === 'string' ? declaration.key : '';
          const entry = manifest[key];
          return /^media_(?:[0-9a-f]{24}|[0-9a-f]{32})$/.test(key) && typeof entry?.mime_type === 'string' && entry.mime_type.startsWith('image/')
            ? [{ ...declaration, ref: entry.artifact_ref, url: mediaUrlFor(key) }] : [];
        });
        return { ...value, images };
      });
    }
    for (const childKey of ['blocks', 'children', 'items'] as const) {
      const children = block[childKey];
      if (Array.isArray(children)) {
        resolved[childKey] = children.map((child) =>
          child && typeof child === 'object' && !Array.isArray(child)
            ? resolveBlock(child as RichBlock)
            : child);
      }
    }
    return resolved;
  };
  return {
    ...payload,
    blocks: payload.blocks.map(resolveBlock),
    pages: payload.pages?.map(page => {
      firstFilter = true;
      return { ...page, blocks: page.blocks.map(resolveBlock) };
    }),
  };
}

/** Only controls authored on this page contribute to its filter affordances. */
export function richFilterParams(blocks: RichBlock[]): string[] {
  const names = new Set<string>();
  const visit = (block: RichBlock) => {
    if (RICH_FILTER_BLOCK_TYPES.has(String(block.type)) && typeof block.param === 'string') names.add(block.param);
    blockChildren(block).forEach(visit);
  };
  blocks.forEach(visit);
  return [...names];
}

/** Whether a custom block loads its source or assets from artifacts, which needs the live data endpoint. */
export function richUsesCustomSourceArtifact(payload: unknown): boolean {
  const normalized = normalizeRichDeliverable(payload);
  const visit = (block: RichBlock): boolean =>
    (block.type === 'custom' && (typeof block.source_artifact === 'string'
      || (!!block.assets && typeof block.assets === 'object' && Object.keys(block.assets).length > 0)))
    || blockChildren(block).some(visit);
  return [...normalized.blocks, ...(normalized.pages ?? []).flatMap(page => page.blocks)].some(visit);
}

/** Whether any page of the document has a block of this type. */
export function richHasBlock(payload: unknown, type: string): boolean {
  const normalized = normalizeRichDeliverable(payload);
  const visit = (block: RichBlock): boolean => block.type === type || blockChildren(block).some(visit);
  return [...normalized.blocks, ...(normalized.pages ?? []).flatMap(page => page.blocks)].some(visit);
}

export function blockText(block: Record<string, unknown>, key = 'content'): string {
  const value = block[key];
  return typeof value === 'string' ? value : '';
}

/**
 * Body text for blocks with no separate summary/dek display slot (e.g.
 * callout). Authors use `text`/`body`/`summary`/`dek`/`description` instead of
 * `content` -- these must never be silently dropped. Only use this for
 * blocks where `summary`/`dek`/`description` aren't already rendered
 * elsewhere, or the same text would appear twice.
 */
export function blockBody(block: Record<string, unknown>): string {
  return (
    blockText(block, 'content')
    || blockText(block, 'text')
    || blockText(block, 'body')
    || blockText(block, 'summary')
    || blockText(block, 'dek')
    || blockText(block, 'description')
  );
}

/**
 * Secondary description text with the same summary/dek fallback chain, for
 * blocks that already render `content` separately (metric, dashboard) and
 * only need the explanatory line to accept the wider vocabulary.
 */
export function blockDescription(block: Record<string, unknown>): string {
  return (
    blockText(block, 'description')
    || blockText(block, 'summary')
    || blockText(block, 'dek')
  );
}

export function blockType(block: Record<string, unknown>): string {
  return String(block.type ?? block.kind ?? 'unknown');
}

export function blockTitle(block: Record<string, unknown>): string {
  return blockText(block, 'title') || blockText(block, 'label') || blockText(block, 'name') || blockText(block, 'heading');
}

/**
 * Resolves a block's media/image reference. `media` is the one canonical
 * field, the same shape used directly by CardBlock/FigureBlock -- most
 * usefully for a hero block wrapping an agent-generated banner image as
 * the report's lead visual. Deliberately does not accept aliases (`image`/
 * `banner`/etc.): the Python standalone/PDF renderer's `_render_card_media`
 * only resolves `block["media"]`, so a second accepted field name here
 * would silently lose the banner in that renderer.
 */
export function blockMedia(block: Record<string, unknown>): unknown {
  return block.media;
}

export function blockChildren(block: Record<string, unknown>): RichBlock[] {
  const type = blockType(block);
  const itemBackedBlocks = new Set(['accordion', 'tabs', 'modal', 'gallery']);
  const explicitChildren = Array.isArray(block.blocks) ? block.blocks : block.children;
  const renderedChildren = [
    ...(Array.isArray(explicitChildren) ? explicitChildren : []),
    ...(itemBackedBlocks.has(type) && Array.isArray(block.items) ? block.items : []),
  ];
  return renderedChildren.map((child) =>
    child && typeof child === 'object' && !Array.isArray(child)
      ? child as RichBlock
      : { type: 'unknown', raw: child }
  );
}

export function richBlockRenderPlan(payload: unknown): { type: string; title: string; fallback: boolean }[] {
  const normalized = normalizeRichDeliverable(payload);
  const plan: { type: string; title: string; fallback: boolean }[] = [];
  const visit = (block: RichBlock) => {
    const type = blockType(block);
    plan.push({ type, title: blockTitle(block), fallback: !SUPPORTED_RICH_BLOCK_TYPES.has(type) });
    for (const child of blockChildren(block)) visit(child);
  };
  for (const block of normalized.blocks) visit(block);
  return plan;
}

