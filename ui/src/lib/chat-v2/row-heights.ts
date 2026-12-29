/**
 * Rendered heights of timeline rows whose content arrives after they mount (a deliverable, comment counts,
 * sent comments, images), so a row that opens again starts at its final height instead of growing.
 *
 * Heights depend on the width they were laid out at, so each entry is per row and width. Entries hold only
 * row keys (opaque item ids) and pixel numbers; the newest few hundred are kept on the device.
 */
import { getContext, onDestroy, setContext } from 'svelte';

const STORAGE_KEY = 'cognis-timeline-row-heights';
const LIMIT = 400;

let heights: Map<string, number> | null = null;
let saveScheduled = false;

function entries(): Map<string, number> {
  if (heights) return heights;
  heights = new Map();
  try {
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]') as unknown;
    if (Array.isArray(stored)) {
      for (const entry of stored) {
        if (Array.isArray(entry) && typeof entry[0] === 'string' && typeof entry[1] === 'number') heights.set(entry[0], entry[1]);
      }
    }
  } catch {
    // Storage is unavailable or holds something else: start empty, heights are only a layout hint.
  }
  return heights;
}

function save(): void {
  if (saveScheduled) return;
  saveScheduled = true;
  setTimeout(() => {
    saveScheduled = false;
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify([...entries()]));
    } catch {
      // Quota or private mode: the in-memory copy still serves this session.
    }
  }, 1000);
}

const entryKey = (rowKey: string, width: number) => `${rowKey}@${Math.round(width)}`;

/** The height a row last settled at at this width, if it is known. */
export function rememberedRowHeight(rowKey: string, width: number): number | null {
  return entries().get(entryKey(rowKey, width)) ?? null;
}

/** Record the height a row settled at once all of its content arrived. */
export function rememberRowHeight(rowKey: string, width: number, height: number): void {
  const map = entries();
  const key = entryKey(rowKey, width);
  const rounded = Math.round(height);
  if (map.get(key) === rounded) return;
  map.delete(key);
  map.set(key, rounded);
  while (map.size > LIMIT) map.delete(map.keys().next().value!);
  save();
}

/**
 * A block whose content arrives after it mounts calls this while it waits; the returned function ends the
 * wait. Its row keeps its remembered height until every block in it is done waiting.
 */
export type AsyncBlockWait = () => () => void;

const WAIT = Symbol('timeline-async-block-wait');
const REMEMBERED = Symbol('timeline-row-remembered');

/** `remembered` tells whether the row has a settled height at its current width. */
export function provideAsyncBlockWait(wait: AsyncBlockWait, remembered: () => boolean): void {
  setContext(WAIT, wait);
  setContext(REMEMBERED, remembered);
}

/**
 * How a block in a timeline row reports that its content is still on the way. Call it while the component
 * initializes. Outside a timeline row it does nothing.
 */
export function asyncBlockWaiter(): {
  waiting(value: boolean): void;
  until(promise: PromiseLike<unknown> | null): void;
  /** The row keeps a settled height while blocks wait, so a block's own size estimate is not needed. */
  rowRemembered(): boolean;
} {
  const wait = getContext<AsyncBlockWait | undefined>(WAIT);
  const remembered = getContext<(() => boolean) | undefined>(REMEMBERED);
  let end: (() => void) | undefined;
  onDestroy(() => {
    end?.();
    end = undefined;
  });
  return {
    waiting(value) {
      if (value) end ??= wait?.();
      else {
        end?.();
        end = undefined;
      }
    },
    until(promise) {
      if (!promise || !wait) return;
      const done = wait();
      promise.then(done, done);
    },
    rowRemembered: () => remembered?.() ?? false,
  };
}
