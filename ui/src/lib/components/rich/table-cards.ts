import type { RichBlock } from '$lib/rich-deliverable';
import type { ColumnDef } from './block-helpers';

/** Most fact chips a picture card shows. Mirrors RICH_TABLE_MAX_CHIPS. */
export const MAX_CARD_CHIPS = 3;

/** Split text into plain runs and http(s) links. Mirrors `link_parts` in table_cards.py (one shared fixture). */
export function linkParts(text: string): { text: string; href: string | null }[] {
  const parts: { text: string; href: string | null }[] = [];
  const opener: Record<string, string> = { ')': '(', ']': '[', '}': '{' };
  let position = 0;
  for (const found of text.matchAll(/https?:\/\/[^\s<>"'`]+/g)) {
    let url = found[0];
    // Browsers treat backslashes as path separators, unlike Python's urlsplit.
    if (url.includes('\\')) continue;
    const count = (char: string) => url.split(char).length - 1;
    while (url && (/[.,;:!?"']/.test(url.at(-1)!) || (url.at(-1)! in opener && count(url.at(-1)!) > count(opener[url.at(-1)!])))) url = url.slice(0, -1);
    let host = '';
    try { host = new URL(url).hostname; } catch { /* not a link */ }
    if (!host) continue;
    if (found.index > position) parts.push({ text: text.slice(position, found.index), href: null });
    parts.push({ text: url, href: url });
    position = found.index + url.length;
  }
  if (position < text.length) parts.push({ text: text.slice(position), href: null });
  return parts;
}

/** A value this long, with whitespace, is a paragraph in an expanded row. Mirrors PROSE_LENGTH. */
export const PROSE_LENGTH = 40;
export const isProse = (text: string) => text.includes('\n') || (text.length >= PROSE_LENGTH && /\s/.test(text));

export type TableLayout = 'table' | 'cards' | 'list';

/** Which column plays which part in a picture card or a list row. */
export type CardPlan = {
  image: ColumnDef | null;
  title: ColumnDef | null;
  subtitle: ColumnDef | null;
  /** Text of the status badge. */
  status: ColumnDef | null;
  /** Row field holding the badge's or icon's tone. */
  toneKey: string;
  chips: ColumnDef[];
  /** The date or value at the end of a list row. */
  trailing: ColumnDef | null;
  /** List rows: row fields (not columns) holding the kind icon, its hue and its accessible name. */
  iconKey: string | null;
  colorKey: string | null;
  labelKey: string | null;
  /** A list row that is its text, with the other columns in an expansion. */
  expandable: boolean;
};

/**
 * The layout a data_table shows. An explicit `layout` wins; a table with an image column
 * shows cards on a phone unless it asks for the table.
 */
export function tableLayout(block: RichBlock, columns: ColumnDef[], phone: boolean): TableLayout {
  const layout = block.layout;
  if (layout === 'table' || layout === 'cards' || layout === 'list') return layout;
  return phone && columns.some(column => column.format === 'image') ? 'cards' : 'table';
}

/**
 * Assign columns to roles. Declared `title_column`, `subtitle_column`, `status_column`,
 * `trailing_column` and `chip_columns` win; the rest fall back in column order: the first
 * priority 1 columns (not the image or the status) are title and subtitle, and the other
 * columns of priority 1 and 2 become chips (a list row's first one is its trailing value).
 * Mirrors the static renderer (rendering/table_cards.py).
 */
export function cardPlan(block: RichBlock, columns: ColumnDef[]): CardPlan {
  const prioritized = columns.some(column => column.priority !== undefined);
  const priority = (column: ColumnDef) => column.priority ?? (prioritized ? 3 : 1);
  const declared = (field: string) => {
    const key = block[field];
    return typeof key === 'string' ? columns.find(column => column.key === key && column.format !== 'image') ?? null : null;
  };
  const image = columns.find(column => column.format === 'image') ?? null;
  const status = declared('status_column')
    ?? columns.find(column => column.key === 'status' && column.format !== 'image') ?? null;
  const chipKeys = Array.isArray(block.chip_columns) ? block.chip_columns : null;
  const declaredChips = chipKeys
    ? chipKeys.flatMap(key => columns.filter(column => column.key === key && column.format !== 'image')).slice(0, MAX_CARD_CHIPS) : null;
  const title = declared('title_column');
  const listRows = block.layout === 'list';
  const expandable = listRows && block.expandable === true;
  // An expandable row is its text and a marker; every other column, including a declared
  // subtitle, trailing value or chip, is part of the expansion.
  const subtitle = expandable ? null : declared('subtitle_column');
  const trailing = expandable ? null : declared('trailing_column');
  const chips = expandable ? [] : declaredChips;
  const taken = new Set<ColumnDef | null>([image, status, title, subtitle, trailing, ...(chips ?? [])]);
  const free = (limit: number) => columns.filter(column => !taken.has(column) && column.format !== 'image' && priority(column) <= limit);
  const lead = free(1);
  const chosenTitle = title ?? lead.shift() ?? null;
  const chosenSubtitle = subtitle ?? (expandable ? null : lead.shift() ?? null);
  taken.add(chosenTitle).add(chosenSubtitle);
  const rest = free(2);
  const chosenTrailing = trailing ?? (listRows && !expandable ? rest.shift() ?? null : null);
  const rowField = (name: string) => (listRows && typeof block[name] === 'string' && block[name] ? block[name] as string : null);
  return {
    image,
    title: chosenTitle,
    subtitle: chosenSubtitle,
    status,
    toneKey: typeof block.tone_column === 'string' ? block.tone_column : 'tone',
    chips: chips ?? rest.slice(0, MAX_CARD_CHIPS),
    trailing: chosenTrailing,
    iconKey: rowField('icon_column'),
    colorKey: rowField('color_column'),
    labelKey: rowField('icon_label_column'),
    expandable,
  };
}
