/**
 * The one rule for how a dashboard list grows. A list shows its first few rows. "Show more" expands the
 * card once, to a bounded height, and the rows scroll inside it; "Show fewer" folds it back. The page
 * never grows with the data, so the sections below stay where they are.
 */

/** The rows to render: the first `limit` while folded, every loaded row (inside the scroller) once expanded. */
export function listRows<T>(rows: readonly T[], limit: number, expanded: boolean): T[] {
  return expanded ? [...rows] : rows.slice(0, limit);
}

/** Whether the list has more to reveal: loaded rows beyond the folded size, or more on the server. */
export function canExpandList(loaded: number, limit: number, serverHasMore = false): boolean {
  return loaded > limit || serverHasMore;
}

export interface ScrollMetrics {
  scrollTop: number;
  clientHeight: number;
  scrollHeight: number;
}

/** Which edges of a scroller still have rows beyond them, for the edge fades. */
export function scrollEdges({ scrollTop, clientHeight, scrollHeight }: ScrollMetrics): { before: boolean; after: boolean } {
  return { before: scrollTop > 1, after: scrollTop + clientHeight < scrollHeight - 1 };
}

/** Whether the next page should load: the scroller is near its end, or too short to scroll at all. */
export function needsNextPage(metrics: ScrollMetrics, threshold = 96): boolean {
  return metrics.scrollHeight - (metrics.scrollTop + metrics.clientHeight) <= threshold;
}
