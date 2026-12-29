/**
 * First estimate of an inline Rich card's height before its document loads, from the content-free
 * `render_metadata.layout` the server records once per revision (`rich_layout_hint`): one
 * `[type, ...units]` entry per top-level block of the first page. The constants follow the inline
 * renderer (rich-blocks.css, rich-publication.css); the container is narrow at 430px and below.
 */
type LayoutEntry = [string, ...number[]];

const PROSE_CHAR = 7.4, PROSE_LINE = 28.4, PROSE_MEASURE = 630;
const BLOCK_GAP = 24, DASHBOARD_GAP = 28, DEFAULT_BLOCK = 160, BOTTOM = 24;

const lines = (chars: number, charWidth: number, width: number) => Math.max(1, Math.ceil((chars * charWidth) / Math.max(width, 1)));
const prose = (chars: number, width: number) => lines(chars, PROSE_CHAR, Math.min(width, PROSE_MEASURE)) * PROSE_LINE;

function blockHeight([type, a = 0, b = 0, c = 0]: LayoutEntry, width: number, narrow: boolean): number {
  switch (type) {
    case 'hero': {
      const title = narrow ? 30 : 44, measure = Math.min(width, 650);
      return 40 + (a ? lines(a, title * 0.55, measure) * title * 1.14 : 0) + (b ? lines(b, 9, measure) * 31.4 : 0);
    }
    case 'markdown':
      return (a ? prose(a, width) : 0) + b * (narrow ? 27 : 31) + Math.max(0, c - 1) * 16;
    case 'table':
    case 'data_table':
      return narrow ? a * (Math.max(b, 1) * 48 + 29) + 18 : 34 + a * 57;
    case 'callout':
      return prose(a, width - 54) + 51;
    case 'chart':
      return 160;
    case 'code':
      // Card padding and border around preformatted lines; wrapped long lines only add to it.
      return 36 + a * 20;
    case 'dashboard':
    case 'grid':
    case 'columns': {
      const columns = narrow ? 2 : Math.min(Math.max(a, 1), 3), rows = Math.ceil(Math.max(a, 1) / columns);
      return rows * (narrow ? 79 : 101) + (rows - 1) * 10;
    }
    default:
      return DEFAULT_BLOCK;
  }
}

/** Estimated card height at `width` px, or null when the revision recorded no Rich layout. */
export function estimateRichCardHeight(metadata: Record<string, unknown> | null | undefined, width: number): number | null {
  if (!metadata || width <= 0) return null;
  const dashboard = metadata.presentation === 'dashboard', narrow = width <= 430, content = width - 11;
  const top = dashboard ? (narrow ? 64 : 78) : 11, gap = dashboard ? DASHBOARD_GAP : BLOCK_GAP;
  const layout = Array.isArray(metadata.layout)
    ? (metadata.layout as unknown[]).filter((entry): entry is LayoutEntry => Array.isArray(entry) && typeof entry[0] === 'string')
    : null;
  // Revisions written before the layout hint reserve nothing: their block count spans every page.
  if (!layout?.length) return null;
  return Math.round(top + BOTTOM + layout.reduce((sum, entry) => sum + blockHeight(entry, content, narrow), 0) + (layout.length - 1) * gap);
}
