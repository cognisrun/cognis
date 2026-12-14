import type { RichBlock } from '$lib/rich-deliverable';
import type { ColumnDef } from './block-helpers';

/** Most fact chips a picture card shows. Mirrors RICH_TABLE_MAX_CHIPS. */
export const MAX_CARD_CHIPS = 3;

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
  const subtitle = declared('subtitle_column');
  const trailing = declared('trailing_column');
  const taken = new Set<ColumnDef | null>([image, status, title, subtitle, trailing, ...(declaredChips ?? [])]);
  const free = (limit: number) => columns.filter(column => !taken.has(column) && column.format !== 'image' && priority(column) <= limit);
  const lead = free(1);
  const chosenTitle = title ?? lead.shift() ?? null;
  const chosenSubtitle = subtitle ?? lead.shift() ?? null;
  taken.add(chosenTitle).add(chosenSubtitle);
  const rest = free(2);
  const chosenTrailing = trailing ?? (block.layout === 'list' ? rest.shift() ?? null : null);
  return {
    image,
    title: chosenTitle,
    subtitle: chosenSubtitle,
    status,
    toneKey: typeof block.tone_column === 'string' ? block.tone_column : 'tone',
    chips: declaredChips ?? rest.slice(0, MAX_CARD_CHIPS),
    trailing: chosenTrailing,
  };
}
