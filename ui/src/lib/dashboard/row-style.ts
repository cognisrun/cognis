/**
 * One row look for every list on the dashboard home, so hover and focus match everywhere:
 * the whole row is the target, the highlight covers it edge to edge and nothing shifts.
 * Used on a Button (ghost, inline) or a link; the classes override the ghost hover and ring.
 */
const ROW = 'flex min-h-14 min-w-0 items-center justify-start gap-3 rounded-none px-3 py-2 text-left transition-colors hover:bg-raised/50';
const ROW_FOCUS = 'focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent focus-visible:ring-0';

/** A row that is itself the one control (a link or a button). */
export const HOME_ROW = `${ROW} ${ROW_FOCUS}`;

/**
 * A row with its own control next to the one that opens it: the opening control stretches over the row
 * (`ROW_OPEN` on it), the other control sits above it (`relative z-10`).
 */
export const HOME_ROW_WITH_ACTION = `relative ${ROW} has-[.row-open:focus-visible]:outline has-[.row-open:focus-visible]:outline-2 has-[.row-open:focus-visible]:-outline-offset-2 has-[.row-open:focus-visible]:outline-accent`;
/**
 * A text link or button in a section header ("Board", "All chats", "New task"). Its padding makes the target
 * taller than the 18px line (24px at least; a thumb needs more) and the negative margin gives the room back,
 * so the header keeps its height.
 */
export const HOME_HEADER_ACTION = '-my-2 shrink-0 py-2 text-sm';
export const ROW_OPEN = "row-open min-w-0 flex-1 flex-col items-start justify-start rounded-none text-left outline-none hover:bg-transparent focus-visible:ring-0 after:absolute after:inset-0 after:content-['']";
