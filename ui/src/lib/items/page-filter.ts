/**
 * Filters and search over the item lists of one page, in the browser: the lists of a page register
 * their rows, the page's `item_filter` block sets what passes. Nothing here queries.
 */
import { getContext, hasContext, setContext, type Snippet } from 'svelte';
import { get, writable, type Writable } from 'svelte/store';

type Row = Record<string, unknown>;
export interface ItemFacet { column: string; label: string; image_column?: string; values?: { value: string; label: string }[] }
export interface PageList { id: string; rows: Row[]; images: ReadonlyMap<string, string> }
export interface PageFilter { lists: readonly string[] | null; passes: (row: Row) => boolean }
export interface FacetOption { value: string; label: string; count: number; image?: string }

export interface PageFilterScope {
  /** The page the scope belongs to, for what the reader's device remembers. */
  page: string;
  lists: Writable<ReadonlyMap<symbol, PageList>>;
  /** What the reader chose; null while nothing narrows the page. */
  active: Writable<PageFilter | null>;
  /** The page's own param filters narrow what its lists were given: a board leaves out empty columns. */
  narrowed: Writable<boolean>;
}
const KEY = Symbol('rich-page-filter');

/**
 * The page's scope. The outermost block lists take it from the viewer's `pages`, since one page can be
 * drawn as several lists around a block that stays mounted; nested lists share it.
 */
export function pageFilterScope(pages?: Map<string, PageFilterScope>, page = ''): PageFilterScope {
  if (hasContext(KEY)) return getContext(KEY);
  const scope = pages?.get(page) ?? { page, lists: writable(new Map()), active: writable(null), narrowed: writable(false) };
  pages?.set(page, scope);
  return setContext(KEY, scope);
}

/** The page's param filters the item filter bar draws in its panel, and the params they set. */
export interface LeadingFilters { controls: Snippet; params: { name: string; label: string }[] }
const LEADING = Symbol('rich-leading-filters');
export function setLeadingFilters(filters: () => LeadingFilters | undefined): void { setContext(LEADING, filters); }
export function leadingFilters(): (() => LeadingFilters | undefined) | undefined { return getContext(LEADING); }
/** The page's own buttons drawn at the end of the bar. */
const LAUNCHER = Symbol('rich-bar-launcher');
export function setBarLauncher(launcher: () => Snippet | undefined): void { setContext(LAUNCHER, launcher); }
export function barLauncher(): (() => Snippet | undefined) | undefined { return getContext(LAUNCHER); }

/** Whether the reader looks at this element: drawn, and not in a window that is minimized or behind another. */
export function inFront(element: HTMLElement | null | undefined): boolean {
  if (!element?.offsetParent) return false;
  const pane = element.closest<HTMLElement>('.workspace-window');
  return !pane || (pane.dataset.minimized !== 'true' && pane.dataset.focused !== 'false');
}

export function registerList(scope: PageFilterScope, token: symbol, list: PageList): void {
  if (get(scope.lists).get(token)?.rows === list.rows) return;
  scope.lists.update((current) => new Map(current).set(token, list));
}
export function forgetList(scope: PageFilterScope, token: symbol): void {
  scope.lists.update((current) => { const next = new Map(current); next.delete(token); return next; });
}

/** A row's values for a facet: a list cell (an array, also as JSON text) has several. */
export function facetValues(cell: unknown): string[] {
  let value = cell;
  if (typeof value === 'string' && value.startsWith('[')) {
    try { value = JSON.parse(value); } catch { /* plain text */ }
  }
  return (Array.isArray(value) ? value : [value]).flatMap((entry) =>
    entry === null || entry === undefined || String(entry).trim() === '' ? [] : [String(entry)]);
}

/** The choices of a facet: the declared values first, in their order, then the rest by name. */
export function facetOptions(facet: ItemFacet, lists: Iterable<PageList>): FacetOption[] {
  const found = new Map<string, FacetOption>();
  for (const list of lists) {
    for (const row of list.rows) {
      for (const value of facetValues(row[facet.column])) {
        const option = found.get(value) ?? { value, label: facet.values?.find((entry) => entry.value === value)?.label ?? value, count: 0 };
        option.count += 1;
        option.image ||= facet.image_column ? list.images.get(String(row[facet.image_column])) : undefined;
        found.set(value, option);
      }
    }
  }
  const order = (option: FacetOption) => {
    const index = facet.values?.findIndex((entry) => entry.value === option.value) ?? -1;
    return index < 0 ? Number.MAX_SAFE_INTEGER : index;
  };
  return [...found.values()].sort((a, b) => order(a) - order(b) || a.label.localeCompare(b.label));
}

const plain = (value: string) => value.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase();

/** The test a row passes: one of the chosen values in every facet, and every word of the search. */
export function rowTest(choices: Readonly<Record<string, readonly string[]>>, query: string, searched: readonly string[]): ((row: Row) => boolean) | null {
  const chosen = Object.entries(choices).filter(([, values]) => values.length);
  const words = plain(query).split(/\s+/).filter(Boolean);
  if (!chosen.length && !words.length) return null;
  return (row) => {
    if (!chosen.every(([column, values]) => facetValues(row[column]).some((value) => values.includes(value)))) return false;
    if (!words.length) return true;
    const text = plain(searched.map((column) => facetValues(row[column]).join(' ')).join(' '));
    return words.every((word) => text.includes(word));
  };
}

/** What the bar holds at one moment, as a saved filter keeps it: only what narrows. */
export interface FilterState { facets: Record<string, string[]>; search: string; params: Record<string, unknown> }
export interface SavedFilter { id: string; name: string; state: FilterState }

/** The state in one written form, so that the same filter is the same text whoever wrote it. */
export function filterText(state: FilterState): string {
  const facets = Object.entries(state.facets).filter(([, values]) => values.length)
    .map(([column, values]) => [column, [...new Set(values)].sort()] as const).sort(([a], [b]) => (a < b ? -1 : 1));
  const params = Object.entries(state.params).sort(([a], [b]) => (a < b ? -1 : 1));
  return JSON.stringify({ facets: Object.fromEntries(facets), search: state.search.trim(), params: Object.fromEntries(params) });
}

const entries = (value: unknown) => Object.entries(value && typeof value === 'object' && !Array.isArray(value) ? value : {});
/** The saved filters of a page as its rows give them (`id`, `name`, `filter`); a row that holds no filter is left out. */
export function savedFilters(rows: unknown): SavedFilter[] {
  return (Array.isArray(rows) ? rows as Row[] : []).flatMap((row) => {
    let filter: Record<string, unknown> | null = null;
    try { filter = typeof row.filter === 'string' ? JSON.parse(row.filter) : row.filter as Record<string, unknown>; } catch { /* not a filter */ }
    if (!filter || typeof filter !== 'object' || !row.id || !row.name) return [];
    const state: FilterState = {
      facets: Object.fromEntries(entries(filter.facets).map(([column, values]) => [column, facetValues(values)])),
      search: typeof filter.search === 'string' ? filter.search : '',
      params: Object.fromEntries(entries(filter.params)),
    };
    return [{ id: String(row.id), name: String(row.name), state }];
  });
}
