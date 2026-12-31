import { getContext, setContext } from 'svelte';
import type { ActionDefinition } from './actions';
import { safeImageUrl, safeUrl, type RichMediaUrlFor } from '$lib/rich-deliverable';
import type { DeclaredShortcut, KeyResolver } from '$lib/rich/keymap';
import type { PageFilterScope } from '$lib/items/page-filter';

const key = Symbol('rich-viewer');
export interface RichViewerContext {
  exportMode: boolean;
  tabs: Map<string, string>;
  /** Each page's item filter and the lists it covers. */
  filterScopes: Map<string, PageFilterScope>;
  currentPage: () => string;
  /** Show another page of a `pages` document, as its tab would; set by the viewer once mounted. */
  openPage?: (id: string, values?: Record<string, unknown>) => void;
  /** Whether the document has a page with this id, so a link to it can be offered. */
  hasPage?: (id: string) => boolean;
  /** The revision whose definition the viewer renders; a followed head replaces it. */
  revision: () => string;
  /** Rendered revisions that received another revision's results; their custom views are retired. */
  superseded: Set<string>;
  /** The document's time zone, in which evaluation reads dates. */
  timezone: () => string;
  /** The document's declared actions, known before the lazy action runtime is configured. */
  actions: () => Record<string, ActionDefinition>;
  /** Document-level `number_format`; blocks layer their own override on top. */
  numberFormat: () => unknown;
  /**
   * Document-wide chart colours: the live evaluation's `series_colors`, else the
   * shown definition, from which charts derive the same map (rich-data.ts).
   */
  chartColors: () => { evaluated?: Record<string, number | string>; definition: unknown };
  /** The document's declared `language`, if any, for labels the viewer writes itself. */
  language: () => 'cs' | 'en' | undefined;
  /**
   * The document's media route for any key, before the manifest check blocks apply; the map block
   * derives its same-origin tile route from it.
   */
  mediaRoute: RichMediaUrlFor;
  /** The URL of media the reader may load (in the evaluated manifest), else empty, as blocks receive it. */
  mediaUrl: (mediaKey: string) => string;
  /** Basemap tile URL template of a live export; otherwise the map uses its document's tile route. */
  mapTileUrl?: string;
  /** The host of the instance a document comes from, when it is not this one. What it wrote is hostile. */
  foreignInstance?: () => string;
  /** The document the reader keeps view state for on this device (its filters, open groups). */
  documentId?: () => string;
  /** Resolves the document's key events: the reader's profile plus `shortcuts`. */
  keys?: KeyResolver;
  /** The shortcuts the document declares. */
  shortcuts?: () => readonly DeclaredShortcut[];
  /** Show the shortcut sheet (`?`). */
  showShortcuts?: () => void;
}
export function createRichViewerContext(
  exportMode: boolean, currentPage: () => string, revision: () => string = () => '', timezone: () => string = () => 'UTC',
  actions: () => Record<string, ActionDefinition> = () => ({}),
  numberFormat: () => unknown = () => undefined,
  chartColors: RichViewerContext['chartColors'] = () => ({ definition: undefined }),
  language: RichViewerContext['language'] = () => undefined,
  mediaRoute: RichMediaUrlFor = () => '',
  mediaUrl: RichViewerContext['mediaUrl'] = () => '',
): RichViewerContext {
  const context: RichViewerContext = {
    exportMode, tabs: new Map<string, string>(), filterScopes: new Map(), currentPage, revision, superseded: new Set<string>(), timezone, actions, numberFormat,
    chartColors, language, mediaRoute, mediaUrl,
  };
  setContext(key, context);
  return context;
}
export function getRichViewerContext(): RichViewerContext | undefined {
  return getContext(key);
}
/**
 * What a block may use as the address of a picture. In a document of another instance that is only the
 * document's own media route: any other address would tell somebody that the document was opened. Its
 * definition was cleaned before, but live data can put an address into any field of any block.
 * Call it while the component is created.
 */
export function pictureAddress(): (value: unknown) => string {
  const viewer = getRichViewerContext();
  if (!viewer?.foreignInstance?.()) return safeImageUrl;
  return value => {
    const url = safeImageUrl(value), route = safeUrl(viewer.mediaRoute(''));
    return url.startsWith('data:') || (route && url.startsWith(route)) ? url : '';
  };
}
