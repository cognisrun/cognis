/**
 * Optimistic item actions with undo.
 *
 * A run changes the row at once (hide it or overlay columns, as the action
 * declares), commits immediately, and offers its declared inverse in an undo bar.
 * The overlay ends when the run's data reload is applied (the new rows show the
 * server's truth) or when the run fails, which restores the row and says why with
 * Retry. Undo restores the row at once and runs the inverse as a new run with the
 * inputs the server kept from the completed run.
 */
import { get, writable, type Readable } from 'svelte/store';
import type { ActionDefinition, ActionRun, ActionState } from '$lib/components/rich/actions';
import type { ItemCopy } from './copy';

export type Row = Record<string, unknown>;
export type Overlay =
  | { kind: 'hide'; pending: string }
  | { kind: 'set'; pending: string; values: Record<string, unknown> }
  | { kind: 'restore'; pending: string; row: Row; index: number };

/** The part of the actions runtime an item list uses. */
export interface ItemRuntime {
  begin(action: string, fixed: Record<string, unknown>, values: Record<string, unknown>): string;
  discard(pendingId: string): void;
  run(
    action: string, inputs: Record<string, unknown>, params: Record<string, unknown>, key: string, pendingId?: string,
    extra?: { item_label?: string; undo_of?: string; work_anchor?: string },
  ): Promise<ActionRun>;
}

export interface ItemRunnerDeps {
  runtime: ItemRuntime;
  state: Readable<ActionState>;
  definitions: () => Record<string, ActionDefinition>;
  params: () => Record<string, unknown>;
  copy: () => ItemCopy;
  bar: (message: string, options: { title?: string; variant?: 'success' | 'error'; action?: { label: string; run: () => void } }) => void;
  key?: () => string;
}

interface Undoable { runId: string; inverse: string; rowKey: string; label: string; done: Promise<boolean>; row: Row | null; index: number }

/** `committed`: the run completed but its data reload failed, so the change stands and must not be repeated. */
type Outcome = { ok: true; committed?: false } | { ok: true; committed: true; error: string } | { ok: false; error: string };

export function createItemRunner(deps: ItemRunnerDeps) {
  const overlays = writable<Record<string, Overlay>>({});
  const stack: Undoable[] = [];
  const key = deps.key ?? (() => crypto.randomUUID());

  function setOverlay(rowKey: string, overlay: Overlay | null) {
    overlays.update((value) => {
      const next = { ...value };
      if (overlay) next[rowKey] = overlay; else delete next[rowKey];
      return next;
    });
  }
  function clearOverlay(rowKey: string, pending: string) {
    if (get(overlays)[rowKey]?.pending === pending) setOverlay(rowKey, null);
  }

  /** Resolves when the pending submission is saved (its data reload applied) or failed. */
  function settled(pendingId: string): Promise<Outcome> {
    return new Promise((resolve) => {
      let unsubscribe = () => {};
      let done = false;
      const finish = (outcome: Outcome) => { if (!done) { done = true; queueMicrotask(() => unsubscribe()); resolve(outcome); } };
      unsubscribe = deps.state.subscribe((value) => {
        const item = value.pending.find((entry) => entry.id === pendingId);
        if (!item) finish({ ok: true });
        else if (item.phase === 'saved') finish({ ok: true });
        else if (item.phase === 'failed') finish(item.committed ? { ok: true, committed: true, error: item.error } : { ok: false, error: item.error });
      });
      if (done) unsubscribe();
    });
  }

  function failed(label: string, error: string, retry: () => void) {
    const copy = deps.copy();
    deps.bar(`${label ? `${label}. ` : ''}${error}`.trim(), { title: `${copy.failed}:`, variant: 'error', action: { label: copy.retry, run: retry } });
  }
  /** The change was saved but the list could not show it; there is nothing to retry. */
  function unseen(label: string, title: string) {
    deps.bar(`${label ? `${label}. ` : ''}${deps.copy().savedUnseen}`, { title: `${title}:`, variant: 'error' });
  }

  async function submit(action: string, inputs: Record<string, unknown>, rowKey: string, pending: string, extra: { item_label?: string; undo_of?: string }) {
    // The row's card shows the work at once; the server stamps the real anchor.
    const work_anchor = `action:${action}:${rowKey}`;
    try {
      return await deps.runtime.run(action, inputs, deps.params(), key(), pending, { ...extra, work_anchor });
    } catch (error) {
      deps.runtime.discard(pending);
      throw error instanceof Error ? error : new Error(String(error));
    }
  }

  /**
   * Run `action` on the row: apply its optimistic change, commit, offer undo.
   * `row` and `index` let undo show the row again after a reload removed it.
   */
  async function act(action: string, rowKey: string, inputs: Record<string, unknown>, options: { label: string; row?: Row; index?: number } = { label: '' }): Promise<void> {
    const definition = deps.definitions()[action];
    if (!definition) return;
    const pending = deps.runtime.begin(action, { __item: rowKey }, inputs);
    const optimistic = definition.optimistic;
    const overlay: Overlay | null = optimistic && 'hide' in optimistic ? { kind: 'hide', pending }
      : optimistic && 'set' in optimistic ? { kind: 'set', pending, values: optimistic.set } : null;
    if (overlay) setOverlay(rowKey, overlay);
    const retry = () => void act(action, rowKey, inputs, options);
    let run: ActionRun;
    try {
      run = await submit(action, inputs, rowKey, pending, options.label ? { item_label: options.label.slice(0, 200) } : {});
    } catch (error) {
      clearOverlay(rowKey, pending);
      failed(options.label, (error as Error).message, retry);
      return;
    }
    const done = settled(pending).then((outcome) => {
      // The overlay ends with its run; a later reload shows the server's rows either way.
      clearOverlay(rowKey, pending);
      if (outcome.ok && outcome.committed) unseen(options.label, definition.label);
      if (!outcome.ok) {
        drop(run.run_id);
        failed(options.label, outcome.error, retry);
      }
      return outcome.ok;
    });
    if (definition.undo && deps.definitions()[definition.undo.run]) {
      const entry: Undoable = { runId: run.run_id, inverse: definition.undo.run, rowKey, label: options.label, done, row: options.row ?? null, index: options.index ?? 0 };
      stack.push(entry);
      const copy = deps.copy();
      deps.bar(options.label, { title: `${definition.label}:`, action: { label: copy.undo, run: () => void undo(run.run_id) } });
    }
    await done;
  }

  function drop(runId: string) {
    const index = stack.findIndex((entry) => entry.runId === runId);
    if (index >= 0) stack.splice(index, 1);
  }

  /** Revert a run this list made, through the action's declared inverse. */
  async function undo(runId: string): Promise<void> {
    const entry = stack.find((item) => item.runId === runId);
    if (!entry) return;
    drop(runId);
    const inverse = entry.inverse;
    const pending = deps.runtime.begin(inverse, { __undo: runId }, {});
    if (entry.row) setOverlay(entry.rowKey, { kind: 'restore', pending, row: entry.row, index: entry.index });
    else setOverlay(entry.rowKey, null);
    if (!(await entry.done)) { deps.runtime.discard(pending); clearOverlay(entry.rowKey, pending); return; }
    const retry = () => { stack.push(entry); void undo(runId); };
    // A failed undo drops the restored row: the loaded rows show the item as the action left it.
    try {
      await submit(inverse, {}, entry.rowKey, pending, { undo_of: runId });
    } catch (error) {
      clearOverlay(entry.rowKey, pending);
      failed(entry.label, (error as Error).message, retry);
      return;
    }
    const outcome = await settled(pending);
    clearOverlay(entry.rowKey, pending);
    if (!outcome.ok) { failed(entry.label, outcome.error, retry); return; }
    if (outcome.committed) { unseen(entry.label, deps.copy().undone); return; }
    deps.bar(entry.label, { title: `${deps.copy().undone}:` });
  }

  /** Offer undo for a run a form started (edit and other slots that ask first), once it completed. */
  function adopt(action: string, runId: string, rowKey: string, label: string) {
    const definition = deps.definitions()[action];
    if (!runId || !definition?.undo || !deps.definitions()[definition.undo.run]) return;
    const inverse = definition.undo.run;
    let stopWatching = () => {};
    let finished = false;
    stopWatching = deps.state.subscribe((value) => {
      const run = value.items.find((item) => item.run_id === runId);
      if (finished || !run || !['completed', 'failed', 'cancelled', 'rejected', 'denied', 'error'].includes(run.status)) return;
      finished = true;
      queueMicrotask(() => stopWatching());
      if (run.status !== 'completed') return;
      stack.push({ runId, inverse, rowKey, label, done: Promise.resolve(true), row: null, index: 0 });
      deps.bar(label, { title: `${definition.label}:`, action: { label: deps.copy().undo, run: () => void undo(runId) } });
    });
    if (finished) stopWatching();
  }

  return {
    overlays: { subscribe: overlays.subscribe },
    act,
    adopt,
    undo,
    /** Undo the newest run this list made (the `z` key). */
    undoLast: () => (stack.length ? undo(stack[stack.length - 1].runId) : Promise.resolve()),
    canUndo: () => stack.length > 0,
  };
}

/** The rows to show: hidden rows left out, set values overlaid, restored rows put back. */
export function applyOverlays(rows: Row[], rowKey: string, overlays: Record<string, Overlay>): Row[] {
  const present = new Set(rows.map((row) => String(row[rowKey])));
  const shown = rows.flatMap((row) => {
    const overlay = overlays[String(row[rowKey])];
    if (overlay?.kind === 'hide') return [];
    if (overlay?.kind === 'set') return [{ ...row, ...overlay.values }];
    return [row];
  });
  for (const [key, overlay] of Object.entries(overlays)) {
    if (overlay.kind === 'restore' && !present.has(key)) shown.splice(Math.min(overlay.index, shown.length), 0, overlay.row);
  }
  return shown;
}
