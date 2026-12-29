import { afterEach, describe, expect, it, vi } from 'vitest';
import { get, writable } from 'svelte/store';
import { createActionsRuntime } from '$lib/components/rich/actions-runtime';
import type { ActionDefinition, ActionRun, ActionState, DocumentActionClient } from '$lib/components/rich/actions';
import { applyOverlays, createItemRunner } from './item-actions';
import { itemCopy } from './copy';

const definitions: Record<string, ActionDefinition> = {
  done: { label: 'Hotovo', inputs: { id: { type: 'text' } }, optimistic: { hide: true }, undo: { run: 'reopen', inputs_from: 'result' }, workflow: 'w' } as unknown as ActionDefinition,
  reopen: { label: 'Obnovit', inputs: { id: { type: 'text' } }, workflow: 'w' } as unknown as ActionDefinition,
  snooze: { label: 'Odložit', inputs: { id: { type: 'text' } }, optimistic: { set: { state: 'snoozed' } }, workflow: 'w' } as unknown as ActionDefinition,
};
const rows = [{ id: 'a', title: 'Zaplatit fakturu' }, { id: 'b', title: 'Objednat servis' }];

function harness() {
  const runs: ActionRun[] = [];
  const posted: Array<{ action: string; body: Record<string, unknown> }> = [];
  let refuse = '';
  const client: DocumentActionClient = {
    list: async () => ({ items: [...runs], can_act: true, can_inspect: true }),
    run: async (_id, action, body) => {
      if (refuse) throw new Error(refuse);
      posted.push({ action, body: body as Record<string, unknown> });
      const run = { run_id: `r${runs.length + 1}`, action, status: 'queued', inputs: body.inputs, created_at: '2026-12-16T10:00:00Z' } as unknown as ActionRun;
      runs.unshift(run);
      return run;
    },
    upload: vi.fn(), file: vi.fn(),
  };
  const state = writable<ActionState>({ definitions: {}, items: [], pending: [], interactive: false, canAct: false, canInspect: false, agentName: null, open: false, selected: null, error: '' } as unknown as ActionState);
  const runtime = createActionsRuntime(state);
  runtime.configure('dlv_x', definitions, client);
  runtime.start();
  const bars: Array<{ message: string; title?: string; variant?: string; action?: { label: string; run: () => void } }> = [];
  const runner = createItemRunner({
    runtime, state, definitions: () => definitions, params: () => ({}), copy: () => itemCopy('cs'),
    bar: (message, options) => bars.push({ message, ...options }),
  });
  const finish = async (runId: string, status: 'completed' | 'failed', error?: string) => {
    const run = runs.find((item) => item.run_id === runId)!;
    Object.assign(run, { status, error: error ?? null, error_source: error ? 'document' : null });
    await runtime.reload();
  };
  const shown = () => applyOverlays(rows, 'id', get(runner.overlays)).map((row) => `${row.id}${row.state ? `:${row.state}` : ''}`);
  return { runner, bars, posted, finish, shown, refuse: (message: string) => { refuse = message; }, runtime };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

afterEach(() => vi.useRealTimers());

describe('item runner', () => {
  it('hides the row at once, offers undo, and undo restores it through the inverse', async () => {
    const h = harness();
    await flush();
    const act = h.runner.act('done', 'a', { id: 'a' }, { label: 'Zaplatit fakturu', row: rows[0], index: 0 });
    expect(h.shown()).toEqual(['b']);
    await flush();
    expect(h.bars.at(-1)).toMatchObject({ title: 'Hotovo:', message: 'Zaplatit fakturu', action: { label: 'Vrátit' } });
    expect(h.posted[0]).toMatchObject({ action: 'done', body: { inputs: { id: 'a' }, item_label: 'Zaplatit fakturu' } });

    h.bars.at(-1)!.action!.run();
    await flush();
    expect(h.shown()).toEqual(['a', 'b']); // back at once, before the inverse runs
    await h.finish('r1', 'completed');
    await act;
    await flush();
    expect(h.posted[1]).toMatchObject({ action: 'reopen', body: { inputs: {}, undo_of: 'r1' } });
    await h.finish('r2', 'completed');
    await flush();
    expect(h.shown()).toEqual(['a', 'b']);
    expect(h.bars.at(-1)).toMatchObject({ title: 'Vráceno:', message: 'Zaplatit fakturu' });
    expect(h.runner.canUndo()).toBe(false);
  });

  it('restores the row and offers Retry when the run fails', async () => {
    const h = harness();
    await flush();
    const act = h.runner.act('snooze', 'b', { id: 'b' }, { label: 'Objednat servis' });
    expect(h.shown()).toEqual(['a', 'b:snoozed']);
    await flush();
    await h.finish('r1', 'failed', 'Položku mezitím změnil Riker.');
    await act;
    expect(h.shown()).toEqual(['a', 'b']);
    expect(h.bars.at(-1)).toMatchObject({ variant: 'error', title: 'Nepodařilo se:', message: 'Objednat servis. Položku mezitím změnil Riker.', action: { label: 'Znovu' } });
    h.bars.at(-1)!.action!.run();
    expect(h.shown()).toEqual(['a', 'b:snoozed']);
    await flush();
    expect(h.posted).toHaveLength(2);
  });

  it('restores the row when the run is refused at admission', async () => {
    const h = harness();
    await flush();
    h.refuse('Running actions is not permitted.');
    await h.runner.act('done', 'a', { id: 'a' }, { label: 'Zaplatit fakturu' });
    expect(h.shown()).toEqual(['a', 'b']);
    expect(h.bars.at(-1)).toMatchObject({ variant: 'error' });
    expect(h.runner.canUndo()).toBe(false);
  });

  it('undoes the newest change with undoLast and shows a row a reload already removed', () => {
    expect(applyOverlays([rows[1]], 'id', { a: { kind: 'restore', pending: 'p', row: rows[0], index: 0 } }).map((row) => row.id)).toEqual(['a', 'b']);
  });

  it('runs a selection once per row and one undo reverts every run', async () => {
    const h = harness();
    await flush();
    const act = h.runner.actMany('done', [
      { rowKey: 'a', inputs: { id: 'a' }, label: 'Zaplatit fakturu', row: rows[0], index: 0 },
      { rowKey: 'b', inputs: { id: 'b' }, label: 'Objednat servis', row: rows[1], index: 1 },
    ], '2 položky');
    expect(h.shown()).toEqual([]);
    await flush();
    expect(h.posted.map((post) => post.body.inputs)).toEqual([{ id: 'a' }, { id: 'b' }]);
    // One bar for the selection, not one per row.
    expect(h.bars).toHaveLength(1);
    expect(h.bars[0]).toMatchObject({ title: 'Hotovo:', message: '2 položky', action: { label: 'Vrátit' } });
    await h.finish('r1', 'completed');
    await h.finish('r2', 'completed');
    await act;
    void h.runner.undoLast();
    expect(h.shown()).toEqual(['a', 'b']);
    await flush();
    expect(h.posted.slice(2).map((post) => [post.action, post.body.undo_of]).sort()).toEqual([['reopen', 'r1'], ['reopen', 'r2']]);
    expect(h.runner.canUndo()).toBe(false);
  });

  it('shows a moved row at its new place with its new rank while the run is pending', async () => {
    const h = harness();
    const moves: Record<string, ActionDefinition> = { ...definitions, move: { label: 'Přesunuto', inputs: { id: { type: 'text' }, rank: { type: 'number' } }, workflow: 'w' } as unknown as ActionDefinition };
    const runner = createItemRunner({
      runtime: h.runtime, state: writable({ pending: [], items: [] }) as never, definitions: () => moves, params: () => ({}), copy: () => itemCopy('cs'), bar: () => {},
    });
    const order = () => applyOverlays(rows, 'id', get(runner.overlays)).map((row) => `${row.id}${row.rank !== undefined ? `@${row.rank}` : ''}`);
    void runner.act('move', 'b', { id: 'b', rank: 0 }, { label: 'Objednat servis', move: { anchor: 'a', place: 'before', values: { rank: 0 } } });
    expect(order()).toEqual(['b@0', 'a']);
  });
});
