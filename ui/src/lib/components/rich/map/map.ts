/** Model of the Rich `map` block: rows, kinds, search and action prefill. Leaflet-free. */
import { browserTimeRangeLocale } from '$lib/time-range';
import { CHART_HUE_TOKENS, type ChartHueToken } from '$lib/rich-chart-colors';
import { richMediaDisplayUrl, type RichMediaUrlFor, type RichMediaWidth } from '$lib/rich-deliverable';
import type { TableRowAction } from '../actions';

export type Row = Record<string, unknown>;
export type Language = 'cs' | 'en';

export interface MapPoint {
  id: string;
  /** Null when the place has no coordinates yet. */
  lat: number | null;
  lon: number | null;
  label: string;
  kind: string;
  detail: string;
  photo: string;
  /** The row's `weight` (a finite number of at least 0), null when it has none. */
  weight: number | null;
  row: Row;
}

export interface MapKind {
  value: string;
  label: string;
  /** A chart hue token; every kind gets one. */
  color: ChartHueToken;
  icon: string;
  count: number;
}

/** An add or move action: inputs map action inputs to row columns (`lat`/`lon` are the map position). */
export interface MapAction extends TableRowAction {}

export const MAP_ICONS = [
  'map-pin', 'house', 'baby', 'heart', 'cross', 'church', 'star', 'flag', 'camera', 'building', 'tent', 'plane', 'car',
  'briefcase', 'graduation-cap',
] as const;
export type MapIcon = (typeof MAP_ICONS)[number];

export const COPY = {
  cs: {
    map: 'Mapa', search: 'Hledat místo', noMatch: 'Nic neodpovídá', fit: 'Zobrazit vše', add: 'Přidat bod',
    addHint: 'Klepněte do mapy na místo nového bodu.', cancel: 'Zrušit', move: 'Přesunout',
    moveHint: 'Přetáhněte bod nebo klepněte na nové místo.', close: 'Zavřít', open: 'Otevřít', noCoordinates: 'bez souřadnic',
    nothingHere: 'Nic tu není.',
    missing: (count: number) => `${count} ${count === 1 ? 'místo' : count >= 2 && count <= 4 ? 'místa' : 'míst'} bez souřadnic`,
    points: (count: number) => `${count} ${count === 1 ? 'bod' : count >= 2 && count <= 4 ? 'body' : 'bodů'}`,
    filter: 'Kategorie', tilesUnavailable: 'Podkladová mapa není dostupná.', loading: 'Načítám mapu…',
    empty: 'Žádná místa', unknown: '(bez názvu)', failed: 'Mapu se nepodařilo načíst. Obnovte stránku.',
  },
  en: {
    map: 'Map', search: 'Search places', noMatch: 'Nothing matches', fit: 'Show all', add: 'Add point',
    addHint: 'Click the map where the new point belongs.', cancel: 'Cancel', move: 'Move',
    moveHint: 'Drag the point or tap its new place.', close: 'Close', open: 'Open', noCoordinates: 'no coordinates',
    nothingHere: 'Nothing here yet.',
    missing: (count: number) => `${count} ${count === 1 ? 'place' : 'places'} without coordinates`,
    points: (count: number) => `${count} ${count === 1 ? 'point' : 'points'}`,
    filter: 'Categories', tilesUnavailable: 'The base map is unavailable.', loading: 'Loading map…',
    empty: 'No places', unknown: '(untitled)', failed: 'The map could not be loaded. Reload the page.',
  },
} as const;
export type Copy = (typeof COPY)[Language];

export function mapCopy(language: Language | undefined): Copy {
  return COPY[mapLanguage(language)];
}

/** The document's language, else the reader's browser language. */
export function mapLanguage(language: Language | undefined): Language {
  return language ?? browserTimeRangeLocale();
}

const text = (value: unknown): string =>
  typeof value === 'string' ? value : typeof value === 'number' ? String(value) : '';
const coordinate = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

export function rowsOf(value: unknown): Row[] {
  return Array.isArray(value) ? value.filter((row): row is Row => !!row && typeof row === 'object' && !Array.isArray(row)) : [];
}

/** Rows as points; rows without an id are dropped, rows without both coordinates keep null ones. */
export function toPoints(rows: Row[], copy: Copy): MapPoint[] {
  const points: MapPoint[] = [];
  for (const row of rows) {
    const raw = text(row.id);
    if (!raw) continue;
    // Integer 1 and string "1" are different points; actions still map the original row.id.
    const id = `${typeof row.id === 'number' ? 'n' : 's'}:${raw}`;
    const lat = coordinate(row.lat), lon = coordinate(row.lon);
    const located = lat !== null && lon !== null;
    points.push({
      id, lat: located ? lat : null, lon: located ? lon : null,
      label: text(row.label).trim() || copy.unknown, kind: text(row.kind), detail: text(row.detail), photo: text(row.photo),
      weight: typeof row.weight === 'number' && Number.isFinite(row.weight) && row.weight >= 0 ? row.weight : null, row,
    });
  }
  return points;
}

/** The point a param value names: its row id compared as text, as params carry it. */
export function pointByValue(points: MapPoint[], value: unknown): MapPoint | null {
  const wanted = text(value);
  return wanted ? points.find(point => text(point.row.id) === wanted) ?? null : null;
}

export const MARKER_MIN = 20;
export const MARKER_MAX = 44;

/** The largest weight of the points, or null when no point is weighted. */
export function maxWeight(points: MapPoint[]): number | null {
  let max: number | null = null;
  for (const point of points) if (point.weight !== null) max = Math.max(max ?? 0, point.weight);
  return max;
}

/**
 * Marker diameter in pixels: the area above the MARKER_MIN marker (no or zero weight) grows in
 * proportion to the weight, up to MARKER_MAX for the heaviest point. Unweighted maps keep the
 * default 22 px marker.
 */
export function markerSize(weight: number | null, max: number | null): number {
  if (max === null) return 22;
  if (!weight || max <= 0) return MARKER_MIN;
  const share = Math.min(weight, max) / max;
  return Math.round(Math.sqrt(MARKER_MIN ** 2 + (MARKER_MAX ** 2 - MARKER_MIN ** 2) * share));
}

/** Cluster diameter: by point count, or by the summed weight on a weighted map. */
export function clusterSize(count: number, weight: number | null): number {
  if (weight === null) return count < 10 ? 34 : count < 100 ? 40 : 48;
  return Math.round(Math.min(60, 34 + 7 * Math.log10(1 + weight)));
}

/** A summed weight as cluster text: compact (1.2k), at most one decimal. */
export function formatWeight(value: number, language: Language): string {
  return new Intl.NumberFormat(language, { notation: 'compact', maximumFractionDigits: 1 }).format(value);
}

/** A param link of the map: `value` names a column of the row it is used with. */
export type PopupLink = { param: string; value: string; page?: string; label?: string };
/** The block's declared `popup`. */
export type PopupSpec = {
  subtitle?: string;
  fields?: { label: string; value: string }[];
  list?: { title?: string; link?: PopupLink; empty?: string };
  actions?: { label: string; url?: string; link?: PopupLink }[];
};

/** A row of a popup list: the `point_rows` row of one point. */
export interface PointRow {
  key: string;
  title: string;
  subtitle: string;
  photo: string;
  crop: unknown;
  row: Row;
}

/** The `point_rows` of a point, in query order. */
export function rowsForPoint(rows: Row[], point: MapPoint): PointRow[] {
  const id = text(point.row.id);
  const result: PointRow[] = [];
  for (const [index, row] of rows.entries()) {
    if (text(row.point) !== id || !text(row.title).trim()) continue;
    result.push({
      key: `${index}`, title: text(row.title).trim(), subtitle: text(row.subtitle), photo: text(row.photo),
      crop: row.photo_crop, row,
    });
  }
  return result;
}

/** An http(s) address from data, or '' for anything else (javascript:, relative, malformed). */
export function externalUrl(value: unknown): string {
  if (typeof value !== 'string' || /[\u0000-\u001f\u007f]/.test(value)) return '';
  try {
    const url = new URL(value.trim());
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
  } catch {
    return '';
  }
}

/** Text of a popup value column; numbers as written, anything else empty. */
export const cellText = (value: unknown): string => text(value).trim();

/** A popup row value longer than this (or with a line break) is shown below its label. */
export const FIELD_INLINE_LENGTH = 32;
/** The most characters of one popup row value; the rest is cut with an ellipsis. */
export const FIELD_LIMIT = 400;

/** One key-value row of a popup: the value capped, and whether it needs the full width below its label. */
export function popupField(label: string, value: string): { label: string; value: string; long: boolean } {
  const characters = Array.from(value);
  const shown = characters.length > FIELD_LIMIT ? `${characters.slice(0, FIELD_LIMIT - 1).join('').trimEnd()}…` : value;
  return { label, value: shown, long: characters.length > FIELD_INLINE_LENGTH || value.includes('\n') };
}

export const located = (point: MapPoint): point is MapPoint & { lat: number; lon: number } =>
  point.lat !== null && point.lon !== null;

// Hues for kinds the document does not declare, in a stable, well separated order.
const AUTO_HUES: ChartHueToken[] = ['blue', 'orange', 'teal', 'violet', 'rose', 'green', 'amber', 'cyan', 'pink', 'indigo', 'lime', 'red'];
const isHue = (value: unknown): value is ChartHueToken =>
  typeof value === 'string' && (CHART_HUE_TOKENS as readonly string[]).includes(value);
const isIcon = (value: unknown): value is MapIcon =>
  typeof value === 'string' && (MAP_ICONS as readonly string[]).includes(value);

/**
 * Kinds in legend order: declared kinds first (in declaration order), then undeclared kinds the
 * rows use, in order of first appearance. Points without a kind are counted under ''.
 */
export function mapKinds(declared: unknown, points: MapPoint[]): MapKind[] {
  const spec = declared && typeof declared === 'object' && !Array.isArray(declared) ? declared as Record<string, unknown> : {};
  const counts = new Map<string, number>();
  for (const point of points) counts.set(point.kind, (counts.get(point.kind) ?? 0) + 1);
  const entries: { value: string; label: string; color: ChartHueToken | null; icon: string }[] = [];
  for (const [value, raw] of Object.entries(spec)) {
    const entry = raw && typeof raw === 'object' ? raw as Record<string, unknown> : {};
    entries.push({ value, label: text(entry.label) || value, color: isHue(entry.color) ? entry.color : null, icon: isIcon(entry.icon) ? entry.icon : '' });
  }
  for (const value of counts.keys()) {
    if (value && !Object.hasOwn(spec, value)) entries.push({ value, label: value, color: null, icon: '' });
  }
  // Kinds without a declared colour take the next automatic hue no declared kind uses.
  const used = new Set(entries.map(entry => entry.color));
  const free = AUTO_HUES.filter(hue => !used.has(hue));
  const pool = free.length ? free : AUTO_HUES;
  let next = 0;
  return entries.map(entry => ({
    ...entry, color: entry.color ?? pool[next++ % pool.length], count: counts.get(entry.value) ?? 0,
  }));
}

/** Lower case without diacritics, for accent-insensitive search ("Třebíč" matches "trebic"). */
export function fold(value: string): string {
  return value.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
}

/** Points whose label, detail or kind label contain every word of the query. */
export function searchPoints(points: MapPoint[], kinds: MapKind[], query: string, limit = 20): MapPoint[] {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (!words.length) return [];
  const labels = new Map(kinds.map(kind => [kind.value, kind.label]));
  const matches: MapPoint[] = [];
  for (const point of points) {
    const haystack = fold(`${point.label} ${point.detail} ${labels.get(point.kind) ?? point.kind}`);
    if (words.every(word => haystack.includes(word))) matches.push(point);
    if (matches.length >= limit) break;
  }
  return matches;
}

/** Points of the kinds that are not hidden. */
export function visiblePoints(points: MapPoint[], hidden: ReadonlySet<string>): MapPoint[] {
  return hidden.size ? points.filter(point => !hidden.has(point.kind)) : points;
}

/** Coordinates rounded to 6 decimals (about 10 cm), as the add and move forms receive them. */
export function roundCoordinate(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

/** Wraps a longitude Leaflet reports after panning across the antimeridian into -180..180. */
export function wrapLongitude(lon: number): number {
  return ((((lon + 180) % 360) + 360) % 360) - 180;
}

/**
 * The row an add or move form is prefilled from: the point's own row (for a move) with the
 * map position as `lat` and `lon`. `rowActionValues` then maps its columns to action inputs.
 */
export function positionedRow(row: Row, lat: number, lon: number): Row {
  return { ...row, lat: roundCoordinate(lat), lon: roundCoordinate(wrapLongitude(lon)) };
}

/** URL of an authorized photo sized for a slot; empty otherwise. */
export function photoUrl(artifactId: string, mediaUrlFor: RichMediaUrlFor, width: RichMediaWidth): string {
  if (!/^art_[0-9a-f]{32}$/.test(artifactId)) return '';
  const url = mediaUrlFor(`media_${artifactId.slice(4)}`);
  return url ? richMediaDisplayUrl(url, width) : '';
}

const MEDIA_ROUTE = /^(\/api\/v1\/(?:deliverables\/(?:share\/[^/?#]+|[^/?#]+)|public\/feedback|federation\/items\/[^/?#]+\/document))\/media\/[^/?#]+(\?[^#]*)?$/;

/**
 * Same-origin tile URL template for the document a media URL belongs to, keeping the media URL's
 * query (the reader's chat scope or a comment link's capability). Empty when the viewer has no
 * media route (offline copies).
 */
export function tileUrlTemplate(mediaUrlFor: RichMediaUrlFor): string {
  const probe = mediaUrlFor('media_00000000000000000000000000000000');
  const match = MEDIA_ROUTE.exec(probe);
  return match ? `${match[1]}/map-tiles/{z}/{x}/{y}.png${match[2] ?? ''}` : '';
}

export interface MapBounds { south: number; west: number; north: number; east: number }

/** Bounds of the located points, or null when none has coordinates. */
export function pointBounds(points: MapPoint[]): MapBounds | null {
  let bounds: MapBounds | null = null;
  for (const point of points) {
    if (!located(point)) continue;
    bounds = bounds
      ? { south: Math.min(bounds.south, point.lat), west: Math.min(bounds.west, point.lon),
          north: Math.max(bounds.north, point.lat), east: Math.max(bounds.east, point.lon) }
      : { south: point.lat, west: point.lon, north: point.lat, east: point.lon };
  }
  return bounds;
}
