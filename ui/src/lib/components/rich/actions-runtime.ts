import { get, type Writable } from 'svelte/store';
import { request } from '$lib/feedback/transport';
import { FAILED_RUN_STATUSES, actionRunFinished, actionRunsParams, type ActionDefinition, type ActionRun, type ActionRunsQuery, type ActionState, type DocumentActionClient, type PendingAction } from './actions';
import type { LiveContext } from './live-data';

const POLL_MS = 1500, SAVED_MS = 2500;
const REFRESH_HINT = 'Refresh the data and try again.';

function privateActionClient(): DocumentActionClient {
  return {
    list: (id, query?: ActionRunsQuery) => request(`/api/v1/deliverables/${encodeURIComponent(id)}/action-runs${query
      ? `?${new URLSearchParams(actionRunsParams(query))}` : ''}`),
    run: (id, action, input) => request(`/api/v1/deliverables/${encodeURIComponent(id)}/actions/${encodeURIComponent(action)}/runs`,
      { method: 'POST', body: JSON.stringify(input) }),
    upload: async (id, action, input, key, slot, file, progress) => {
      const { uploadActionFile } = await import('./action-upload');
      return uploadActionFile(`/api/v1/deliverables/${encodeURIComponent(id)}/actions/${encodeURIComponent(action)}/uploads/${encodeURIComponent(input)}?${new URLSearchParams({ idempotency_key: key, filename: file.name, slot: String(slot) })}`, file, progress);
    },
    file: (id, run, artifact) => request(`/api/v1/deliverables/${encodeURIComponent(id)}/action-runs/${encodeURIComponent(run)}/files/${encodeURIComponent(artifact)}`),
  };
}

export function createActionsRuntime(state: Writable<ActionState>, live?: LiveContext) {
  let client: DocumentActionClient | null = null, privateClient: DocumentActionClient | undefined;
  let id = '', identity = '', mounted = false, generation = 0, loaded = false;
  let stopLive = () => {}, poll: ReturnType<typeof setInterval> | undefined;
  const savedTimers = new Map<string, ReturnType<typeof setTimeout>>();
  function patch(pendingId: string, change: Partial<PendingAction>) {
    state.update(value => ({ ...value, pending: value.pending.map(item => item.id === pendingId ? { ...item, ...change } : item) }));
  }
  function drop(pendingId: string) {
    clearTimeout(savedTimers.get(pendingId)); savedTimers.delete(pendingId);
    state.update(value => ({ ...value, pending: value.pending.filter(item => item.id !== pendingId) }));
  }
  function saved(pendingId: string) {
    patch(pendingId, { phase: 'saved' });
    savedTimers.set(pendingId, setTimeout(() => drop(pendingId), SAVED_MS));
  }
  function failure(run: ActionRun): string {
    // The document's own check explains itself; refreshing would not change its answer.
    if (run.error_source === 'document' && run.error) return run.error;
    return run.error ? `${run.error} ${REFRESH_HINT}` : REFRESH_HINT;
  }
  // A completed run is only shown as saved once a data load that started after the completion was applied.
  function settle() {
    for (const item of get(state).pending) {
      if (item.phase !== 'running' || !item.runId) continue;
      const run = get(state).items.find(value => value.run_id === item.runId);
      if (!run) continue;
      if (FAILED_RUN_STATUSES.has(run.status)) patch(item.id, { phase: 'failed', error: failure(run) });
      else if (run.status !== 'completed') continue;
      else if (!live) saved(item.id);
      else {
        patch(item.id, { phase: 'syncing', mark: get(live.state).requested ?? 0 });
        void live.refresh?.();
      }
    }
    watchRuns();
  }
  // The recorded runs follow the work: a run still going (after a reload, or started on another device) and a
  // document whose actions start agent work read again when work changes (the app's `work_invalidated` push,
  // never a timer), so a button is disabled for as long as its run is and comes back when the run ends.
  let stopWork: (() => void) | null = null, watchingWork = false, reloading = false, reloadAgain = false;
  function reloadOnWork() {
    // One read at a time; a push that arrives during it asks for one more.
    if (reloading) { reloadAgain = true; return; }
    reloading = true;
    void reload().finally(() => {
      reloading = false;
      if (reloadAgain) { reloadAgain = false; reloadOnWork(); }
    });
  }
  function watchRecordedRuns() {
    const { items, workOrigin } = get(state);
    const active = mounted && (!!workOrigin || items.some(run => !actionRunFinished(run.status)));
    if (active === watchingWork) return;
    watchingWork = active;
    if (!active) { stopWork?.(); stopWork = null; return; }
    // Loaded on demand: only an owner's document with agent work needs the work channel.
    void import('$lib/stores/workItems').then(({ onWorkChanged }) => {
      if (!watchingWork || stopWork) return;
      stopWork = onWorkChanged(reloadOnWork);
    });
  }
  function watchRuns() {
    const waiting = get(state).pending.some(item => item.phase === 'running');
    if (waiting && !poll && mounted) poll = setInterval(() => void reload(), POLL_MS);
    else if (!waiting && poll) { clearInterval(poll); poll = undefined; }
  }
  function syncData(data: { applied?: number; degraded?: number; requested?: number; loading: boolean; error: string }) {
    for (const item of get(state).pending) {
      if (item.phase !== 'syncing') continue;
      if ((data.applied ?? 0) > item.mark) saved(item.id);
      else if (!data.loading && (data.error ? (data.requested ?? 0) : (data.degraded ?? 0)) > item.mark) {
        patch(item.id, { phase: 'failed', committed: true, error: `The run completed, but the data could not be reloaded. ${REFRESH_HINT}` });
      }
    }
  }
  /** The list holds the newest runs only: one still waited for behind many newer ones is looked up by its action. */
  async function findOlder(source: DocumentActionClient, epoch: number) {
    const missing = () => get(state).pending.filter(item => item.phase === 'running' && item.runId && !get(state).items.some(run => run.run_id === item.runId));
    const action = [...new Set(missing().map(item => item.action))];
    let cursor: string | null | undefined;
    while (missing().length) {
      const older = await source.list(id, { mine: true, limit: 50, action, ...(cursor ? { cursor } : {}) });
      if (epoch !== generation) return;
      const found = older.items.filter(run => missing().some(item => item.runId === run.run_id));
      if (found.length) { state.update(value => ({ ...value, items: [...value.items, ...found] })); settle(); }
      cursor = older.next_cursor;
      if (!cursor) break;
    }
  }
  async function reload() {
    if (!client || !id || !mounted) return;
    const epoch = generation;
    try {
      const source = client;
      const result = await source.list(id);
      if (epoch !== generation) return;
      const origin = result.work_origin?.id ? { type: result.work_origin.type, id: result.work_origin.id } : null;
      loaded = true;
      state.update(value => ({ ...value, items: result.items, canAct: result.can_act, canInspect: result.can_inspect, agentName: result.agent_name ?? null, workOrigin: origin, error: '' }));
      settle();
      watchRecordedRuns();
      await findOlder(source, epoch);
    } catch (error) {
      if (epoch !== generation) return;
      const message = error instanceof Error ? error.message : 'Could not load actions.';
      // A failed refresh says so but keeps what the last load established: the person's access and the
      // recorded runs (a failure and its Retry) do not vanish because one request failed.
      state.update(value => loaded ? { ...value, error: message }
        : { ...value, items: [], selected: null, canAct: false, error: message });
    }
  }
  return {
    reload,
    /** The document the runtime acts on (the ID it was configured with). */
    documentId: () => id,
    configure(nextId: string, definitions: Record<string, ActionDefinition>, nextClient: DocumentActionClient | null | undefined) {
      const effectiveClient = nextClient === undefined ? (privateClient ??= privateActionClient()) : nextClient;
      const nextIdentity = JSON.stringify(definitions);
      if (identity === nextIdentity && client === effectiveClient) {
        // Following a newer revision of the same document keeps its runs and pending submissions;
        // the run list is shared by every revision of the document.
        if (id !== nextId) { id = nextId; void reload(); }
        return;
      }
      identity = nextIdentity; id = nextId; client = effectiveClient; generation++; loaded = false;
      state.update(value => ({ ...value, definitions, interactive: !!client, items: [], pending: [], canAct: false, error: '' }));
      void reload();
    },
    start() {
      mounted = true; void reload();
      stopLive = live ? live.state.subscribe(syncData) : () => {};
    },
    dispose() {
      mounted = false; generation++; loaded = false;
      watchRecordedRuns();
      stopLive(); stopLive = () => {};
      clearInterval(poll); poll = undefined;
      for (const timer of savedTimers.values()) clearTimeout(timer);
      savedTimers.clear();
      state.update(value => ({ ...value, definitions: {}, items: [], pending: [], interactive: false, canAct: false, open: false, selected: null }));
    },
    /** Shows a submitted action as pending at once, replacing an earlier attempt on the same target. */
    begin(action: string, fixed: Record<string, unknown>, values: Record<string, unknown>): string {
      const pendingId = crypto.randomUUID();
      const definition = get(state).definitions[action];
      const editable = Object.entries(definition?.inputs ?? {})
        .filter(([key, input]) => input.type !== 'file' && !Object.hasOwn(fixed, key)).map(([key]) => key);
      const target = JSON.stringify([action, fixed]);
      for (const stale of get(state).pending) if (JSON.stringify([stale.action, stale.fixed]) === target) drop(stale.id);
      state.update(value => ({ ...value, pending: [...value.pending, {
        id: pendingId, action, fixed, phase: 'submitting', runId: null, mark: 0, error: '',
        inputs: Object.fromEntries(editable.filter(key => key in values).map(key => [key, values[key]])),
        verb: editable.length ? 'Saving…' : 'Running…', done: editable.length ? 'Saved' : 'Done',
      }] }));
      return pendingId;
    },
    /** Reverts an attempt that was never admitted; the caller shows the error. */
    discard: drop,
    open(open: boolean, selected: string | null = null) {
      state.update(value => ({ ...value, open, selected }));
      if (open) void reload();
    },
    async upload(action: string, input: string, key: string, slot: number, file: File, progress: (value: number) => void) {
      if (!client || !get(state).canAct) throw new Error('Uploading is not permitted.');
      return client.upload(id, action, input, key, slot, file, progress);
    },
    async file(run: string, artifact: string) {
      if (!client) throw new Error('Action files are unavailable.');
      return client.file(id, run, artifact);
    },
    /** A page of runs for a history view; leaves the shared run list alone. */
    async history(query: ActionRunsQuery) {
      if (!client || !id) throw new Error('Action history is unavailable.');
      return client.list(id, query);
    },
    async run(
      action: string, inputs: Record<string, unknown>, params: Record<string, unknown>, idempotencyKey: string, pendingId?: string,
      /**
       * An item list names what the run acts on; an undo names the run it reverts. `work_anchor`
       * only places the "Spouští se…" card until the server's own anchor arrives; it is not sent.
       */
      { work_anchor, ...extra }: { item_label?: string; undo_of?: string; retry_of?: string; confirm_repeat?: boolean; work_anchor?: string } = {},
    ) {
      if (!client || !get(state).canAct) throw new Error('Running actions is not permitted.');
      const epoch = generation;
      const result = await client.run(id, action, { inputs, params, idempotency_key: idempotencyKey, ...extra });
      const { workOrigin, definitions } = get(state);
      if (workOrigin && result.task_id && !result.joined) {
        const label = definitions[action]?.label ?? action;
        const taskId = result.task_id;
        // Loaded on demand: only an owner's document shows work, and shared views never need it.
        void import('$lib/stores/workItems').then(({ insertOptimisticWork }) => insertOptimisticWork(
          { ...workOrigin, anchor: work_anchor ?? `action:${action}` },
          { id: `task:${taskId}`, title: extra.item_label ? `${label}: ${extra.item_label}` : label }));
      }
      if (epoch === generation) {
        state.update(value => ({ ...value, items: [result, ...value.items.filter(run => run.run_id !== result.run_id)] }));
        if (pendingId) { patch(pendingId, { phase: 'running', runId: result.run_id }); settle(); }
      }
      return result;
    },
  };
}
