// An opened document renders its blocks in document order up to a size budget per task, and the
// rest in later tasks with a paint between them, so opening a long report never blocks the page
// for hundreds of milliseconds. Blocks past the budget are empty until their turn, which only ever
// adds content after what is already shown. The budget counts payload size rather than time so a
// document always splits at the same blocks.
import { flushSync, getContext, setContext } from 'svelte';

const key = Symbol('rich-render-budget');
// About 40 ms of rendering on a phone.
const TASK_BUDGET_CHARS = 12_000;

export interface RenderBudget {
  /** Off for inline chat cards and exports, which render at once. */
  enabled: boolean;
  /** True when a block may render now; otherwise `show` runs in a later task, in document order. */
  admit(block: unknown, show: () => void): boolean;
  /** Render every waiting block now, before code that looks for an element in the document. */
  flushAll(): void;
}

function isBlockList(value: unknown): boolean {
  return Array.isArray(value) && value.length > 0 && value.every(item => !!item && typeof item === 'object' && typeof (item as { type?: unknown }).type === 'string');
}

/**
 * The size of a block's own content: nested blocks are admitted on their own, and the viewer's
 * `__` annotations (link targets for the whole document) render nothing.
 */
function blockCost(block: unknown): number {
  return JSON.stringify(block, (key, value) => (key.startsWith('__') || isBlockList(value) ? undefined : value))?.length ?? 0;
}

export function createRenderBudget(): RenderBudget {
  const queue: (() => void)[] = [];
  let spent = 0;
  let resetScheduled = false;
  let insertAt: number | null = null;
  let scheduled = false;

  function drain(all = false): void {
    scheduled = false;
    spent = 0;
    while (queue.length && (all || spent < TASK_BUDGET_CHARS)) {
      const show = queue.shift()!;
      // Blocks that this one nests and defers come before the rest of the queue.
      insertAt = 0;
      show();
      flushSync();
      insertAt = null;
    }
    schedule();
  }

  function schedule(): void {
    if (scheduled || !queue.length) return;
    scheduled = true;
    // A task of its own, so input and paint can run in between.
    setTimeout(() => drain());
  }

  const budget: RenderBudget = {
    enabled: false,
    admit(block, show) {
      if (!budget.enabled) return true;
      if (insertAt === null && !queue.length && !resetScheduled) {
        // A render that starts in a later task (another page, new content) gets a budget of its own.
        spent = 0;
        resetScheduled = true;
        setTimeout(() => { resetScheduled = false; });
      }
      if (spent < TASK_BUDGET_CHARS && (insertAt !== null || !queue.length)) {
        spent += blockCost(block);
        return true;
      }
      if (insertAt === null) queue.push(show);
      else queue.splice(insertAt++, 0, show);
      schedule();
      return false;
    },
    flushAll() {
      if (queue.length) drain(true);
    },
  };
  return budget;
}

export function setRenderBudget(budget: RenderBudget): void {
  setContext(key, budget);
}

export function getRenderBudget(): RenderBudget | undefined {
  return getContext<RenderBudget | undefined>(key);
}
