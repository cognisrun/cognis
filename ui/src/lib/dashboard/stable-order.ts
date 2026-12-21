/**
 * The order of a dashboard list that sorts by activity (agents, apps, recent conversations), kept still
 * while the person looks at it. The first order comes from what is on screen already (the snapshot of the
 * last visit); a later order, and rows that newly appear above the ones shown, wait `SETTLE_MS` and are
 * taken when the person is not using the list. Rows that no longer exist leave at once, and rows that
 * come after the last one shown (the next page) join at once, since they move nothing. The list animates
 * the move (FLIP), so a revalidation never jumps. The same idea as the dock's `DockOrderGate`, for a plain
 * key list.
 */

export const SETTLE_MS = 1_500;

export interface StableOrderInput {
  now: number;
  /** The person hovers, touches or has focus in the list. */
  interacting: boolean;
  /** The page is still assembling its first picture: take every order as it comes. */
  settling?: boolean;
}

export class StableOrder {
  private shown: string[] = [];
  /** When the proposed order first differed from the shown one; null while they agree. */
  private differingSince: number | null = null;

  constructor(private readonly settleMs = SETTLE_MS) {}

  /** The keys to render, given the order the data proposes now. */
  order(proposed: readonly string[], input: StableOrderInput): string[] {
    const present = new Set(proposed);
    const kept = this.shown.filter((key) => present.has(key));
    const known = new Set(kept);
    // Rows past the last one shown move nothing above them: they join at once.
    let end = proposed.length;
    while (end > 0 && !known.has(proposed[end - 1])) end -= 1;
    const base = [...kept, ...proposed.slice(end)];
    if (base.length === proposed.length && base.every((key, index) => key === proposed[index])) {
      this.differingSince = null;
      this.shown = base;
      return [...base];
    }
    this.differingSince ??= input.now;
    const due = !input.interacting && input.now - this.differingSince >= this.settleMs;
    if (input.settling || due) {
      this.shown = [...proposed];
      this.differingSince = null;
      return [...this.shown];
    }
    this.shown = base;
    return [...base];
  }

  /** When a held order may be taken, for the caller's timer; null when the shown order is current. */
  nextAt(): number | null {
    return this.differingSince === null ? null : this.differingSince + this.settleMs;
  }
}

/** `items` in the order of `keys`; an item whose key is not (yet) in `keys` is left out. */
export function inOrder<T>(items: readonly T[], keyOf: (item: T) => string, keys: readonly string[]): T[] {
  const byKey = new Map(items.map((item) => [keyOf(item), item]));
  return keys.flatMap((key) => {
    const item = byKey.get(key);
    return item === undefined ? [] : [item];
  });
}
