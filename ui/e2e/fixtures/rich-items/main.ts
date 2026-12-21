import { mount } from 'svelte';
import RichDeliverable from '../../../src/lib/components/rich/RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentChange, type DocumentDataClient } from '../../../src/lib/components/rich/live-data';
import { DOCUMENT_ACTION_CLIENT, type ActionRun, type ActionRunsQuery, type DocumentActionClient } from '../../../src/lib/components/rich/actions';
import { setViewerTheme } from '../../../src/lib/components/rich/viewer-theme';
import { projectAppearance } from '../../../src/lib/theme/appearance';
import { wsClient } from '../../../src/lib/ws/client';
import { auth } from '../../../src/lib/stores/auth';
import '../../../src/app.css';

// A synthetic task list with every item gesture, quick capture, a detail sheet and action history,
// backed by a fake server that applies runs after `?delay=` ms (default 250).
//   ?theme=light|dark  ?fail=<action> makes that action fail  ?lang=cs|en
const query = new URLSearchParams(location.search);
const theme = query.get('theme') === 'light' ? 'light' : 'dark';
projectAppearance('classic', theme);
setViewerTheme(theme);
const delay = Number(query.get('delay') ?? 250);
const failing = query.get('fail') ?? '';
const language = query.get('lang') === 'en' ? 'en' : 'cs';
// ?limit=N shows the first N rows of the list; ?second=1 adds a second list after the history.
const limit = Number(query.get('limit') ?? 0) || undefined;
const second = query.get('second') === '1';
// ?work=1 reads as the owner's view: runs file live work under this origin (/api/v1/work-items is mocked by the spec).
const workOrigin = query.get('work') === '1' ? { type: 'document' as const, id: 'lin_items', anchor: null } : null;
(window as unknown as { __wsClient: unknown }).__wsClient = wsClient;
// API reads wait for a signed-in session; the spec mocks /api/auth/me.
if (workOrigin) await auth.bootstrap();

const id = 'dlv_' + 'e'.repeat(32);
type Row = { id: string; title: string; kind: string; due: string | null; state: string; source: string | null; url: string | null;
  source_kind: string | null; note: string; options: string[] | null; work: string[]; history: Array<{ at: string; actor: string; text: string }> };
const rows = new Map<string, Row>([
  ['t1', { id: 't1', title: 'Poslat rozpočet Janě', kind: 'reply', due: '2026-12-16T15:00:00+01:00', state: 'open', source: 'E-mail od Jany',
    url: 'https://example.org/mail/1', source_kind: 'mail', note: 'Chce to do konce dne, verze B.', options: null, work: [],
    history: [{ at: '2026-12-15T09:12:00+01:00', actor: 'Agent', text: 'Vytvořeno z e-mailu' }, { at: '2026-12-16T08:30:00+01:00', actor: 'Ty', text: 'Odloženo na dnes' }] }],
  ['t2', { id: 't2', title: 'Objednat servis auta', kind: 'task', due: '2026-12-15', state: 'open', source: null, url: null, source_kind: null,
    note: '', options: null, work: [], history: [] }],
  ['t3', { id: 't3', title: 'Vybrat dodavatele oken', kind: 'decision', due: '2026-12-18', state: 'open', source: 'Nabídky', url: null,
    source_kind: null, note: '', options: ['Okna Novák', 'Okna Plus'], work: [], history: [] }],
  ['t4', { id: 't4', title: 'Zavolat instalatérovi', kind: 'task', due: null, state: 'open', source: null, url: null, source_kind: null,
    note: '', options: null, work: ['wi_example'], history: [] }],
  ['t5', { id: 't5', title: 'Zaplatit fakturu za internet', kind: 'task', due: '2026-12-22', state: 'open', source: 'Faktura 2026-12',
    url: 'https://example.org/invoice', source_kind: 'link', note: '', options: null, work: [], history: [] }],
]);
let added = 0;
let runs: Array<ActionRun & { outputs?: Record<string, unknown> }> = [];
let head = 1;
let watcher: ((event: DocumentChange) => void) | undefined;
const emit = () => watcher?.({ head_id: id, heads: { tasks: String(head) }, action_runs_changed: true });

const text = (max = 200) => ({ type: 'text', max_length: max });
const undo = { run: 'restore', inputs_from: 'result', item_input: 'id' };
const actions = {
  complete: { label: language === 'cs' ? 'Hotovo' : 'Done', inputs: { id: text(), was: text() }, optimistic: { hide: true }, undo },
  snooze: { label: language === 'cs' ? 'Odloženo' : 'Snoozed', inputs: { id: text(), was: text(), until: { type: 'datetime' } }, optimistic: { hide: true }, undo },
  decide: { label: language === 'cs' ? 'Rozhodnuto' : 'Decided', inputs: { id: text(), choice: text(500) }, optimistic: { hide: true }, undo },
  drop: { label: language === 'cs' ? 'Zahozeno' : 'Dropped', inputs: { id: text() }, optimistic: { hide: true }, undo },
  restore: { label: language === 'cs' ? 'Obnovit' : 'Restore', inputs: { id: text(), state: text() } },
  edit: { label: language === 'cs' ? 'Upravit' : 'Edit', inputs: { id: text(), title: text(), note: { ...text(2000), default: '' } } },
  delegate: { label: language === 'cs' ? 'Předat' : 'Delegate', inputs: { id: text(), to: { type: 'enum', options: ['Agent', 'Jana', 'Petr'] } } },
  add: { label: language === 'cs' ? 'Úkoly' : 'Tasks', inputs: { title: text(500), due: { type: 'datetime', default: 'now' } } },
};
const columns = ['title', 'kind', 'due', 'state', 'source', 'url', 'source_kind', 'note', 'options', 'work', 'history']
  .map((key, index) => ({ key, label: key === 'state' ? (language === 'cs' ? 'Stav' : 'State') : key, priority: index === 0 ? 1 : 3 }));
const payload = {
  type: 'report', title: language === 'cs' ? 'Můj seznam' : 'My list', language, timezone: 'Europe/Prague',
  params: { morning: { type: 'text', default: '08:30', max_length: 5 } },
  data_sources: { tasks: { artifact: 'art_' + 'f'.repeat(32) } },
  actions,
  blocks: [
    {
      type: 'data_table', title: language === 'cs' ? 'Na tobě' : 'On you', layout: 'items', row_key: 'id', columns,
      rows: { query: "SELECT * FROM tasks WHERE state = 'open'" },
      item: {
        title_column: 'title', kind_column: 'kind', due_column: 'due', work_column: 'work',
        kinds: { task: { label: language === 'cs' ? 'Úkol' : 'Task', icon: 'check' }, reply: { label: language === 'cs' ? 'Odpovědět' : 'Reply', icon: 'people', hue: 'blue' },
          decision: { label: language === 'cs' ? 'Rozhodnout' : 'Decide', icon: 'flag', hue: 'violet' } },
        source: { label_column: 'source', url_column: 'url', kind_column: 'source_kind' },
        detail: { columns: ['state'], notes_column: 'note', history_column: 'history' },
        capture: { run: 'add', text_input: 'title', when_input: 'due' },
        done: { run: 'complete', inputs: { id: 'id', was: 'state' }, when: { column: 'kind', in: ['task', 'reply'] } },
        snooze: { run: 'snooze', inputs: { id: 'id', was: 'state' }, until_input: 'until', morning: { param: 'morning' }, evening: '19:00' },
        decide: { run: 'decide', inputs: { id: 'id' }, choice_input: 'choice', options_column: 'options', when: { column: 'kind', equals: 'decision' } },
        edit: { run: 'edit', inputs: { id: 'id', title: 'title', note: 'note' } },
        delegate: { run: 'delegate', inputs: { id: 'id' } },
        drop: { run: 'drop', inputs: { id: 'id' } },
        ...(limit ? { limit } : {}),
      },
    },
    { type: 'action_history', title: language === 'cs' ? 'Co jsem udělal' : 'What I did', limit: 4 },
    ...(second ? [{
      type: 'data_table', title: language === 'cs' ? 'Další' : 'Later', layout: 'items', row_key: 'id', columns,
      rows: { query: "SELECT id, title FROM tasks WHERE state = 'later'" },
      item: { title_column: 'title', done: { run: 'drop', inputs: { id: 'id' } } },
    }] : []),
  ],
};
const later = [{ id: 'l1', title: language === 'cs' ? 'Uklidit sklep' : 'Tidy the cellar' }];

const dataClient: DocumentDataClient = {
  async evaluate(requested) {
    return {
      deliverable_id: id, source_vector: {}, params: { morning: '08:30', ...(requested ?? {}) }, options: {}, invalid_params: [], default_params: {},
      blocks: { '$.blocks[0]': { status: 'fresh', error: null, source_time: null,
        fields: { rows: [...rows.values()].filter((row) => row.state === 'open') } },
        '$.blocks[2]': { status: 'fresh', error: null, source_time: null, fields: { rows: later } } },
      evaluated_at: '2026-12-16T13:37:00Z', evaluator_version: 'rich-data-1',
    } as never;
  },
  async definition() { return { deliverable_id: id, rich_payload: payload as never }; },
  watch(changed) { watcher = changed; return () => { watcher = undefined; }; },
};

function undoState(run: ActionRun & { outputs?: Record<string, unknown> }) {
  const definition = actions[run.action as keyof typeof actions];
  if (!('undo' in definition) || run.status !== 'completed') return null;
  const index = runs.indexOf(run);
  if (runs.some((other) => other.undo_of === run.run_id)) return { run: 'restore', available: false, reason: 'undone' as const };
  const later = runs.slice(0, index).some((other) => other.inputs.id === run.inputs.id && !['failed', 'cancelled'].includes(other.status));
  if (later) return { run: 'restore', available: false, reason: 'changed' as const };
  return { run: 'restore', available: true, reason: null };
}
const actionClient: DocumentActionClient = {
  async list(_id, request?: ActionRunsQuery) {
    if (!request?.limit) return { items: runs, can_act: true, can_inspect: true, work_origin: workOrigin };
    const start = request.cursor ? Number(request.cursor) : 0;
    const page = runs.slice(start, start + request.limit).map((run) => ({ ...run, undo: undoState(run) }));
    const next = start + request.limit < runs.length ? String(start + request.limit) : null;
    return { items: page, can_act: true, can_inspect: true, next_cursor: next, work_origin: workOrigin };
  },
  async upload() { throw new Error('No uploads.'); },
  async file() { throw new Error('No files.'); },
  async run(_id, action, request) {
    let inputs = request.inputs as Record<string, unknown>;
    if (request.undo_of) {
      const original = runs.find((run) => run.run_id === request.undo_of);
      if (!original || !undoState(original)?.available) throw new Error('Tuto akci už nelze vrátit.');
      inputs = original.outputs?.undo as Record<string, unknown>;
    }
    const run: ActionRun & { outputs?: Record<string, unknown> } = {
      run_id: `run_${runs.length + 1}`, deliverable_id: id, action, triggered_by: 'user:reader@example.org',
      surface: 'owner', guest_label: null, status: 'running', outcome_summary: null, error: null, task_id: workOrigin ? `t_run${runs.length + 1}` : null,
      submission_id: null, created_at: new Date().toISOString(), completed_at: null, conversation_id: null,
      share_id: null, inputs, params: {}, steps: [], owner_attention: null,
      item_label: request.item_label ?? (request.undo_of ? runs.find((other) => other.run_id === request.undo_of)?.item_label : null) ?? null,
      undo_of: request.undo_of ?? null,
    };
    runs = [run, ...runs];
    setTimeout(() => {
      if (action === failing) {
        run.status = 'failed';
        run.error = language === 'cs' ? 'Položku mezitím změnil někdo jiný.' : 'Someone else changed the item meanwhile.';
        emit();
        return;
      }
      const row = rows.get(String(inputs.id));
      if (action === 'add') {
        const key = `n${++added}`;
        rows.set(key, { id: key, title: String(inputs.title), kind: 'task', due: inputs.due ? String(inputs.due) : null, state: 'open',
          source: null, url: null, source_kind: null, note: '', options: null, work: [], history: [] });
      } else if (row && action === 'restore') row.state = String(inputs.state);
      else if (row && action === 'edit') { row.title = String(inputs.title); row.note = String(inputs.note ?? ''); }
      else if (row && action !== 'delegate') {
        run.outputs = { undo: { id: row.id, state: row.state } };
        row.state = { complete: 'done', snooze: 'snoozed', decide: 'decided', drop: 'dropped' }[action] ?? row.state;
      }
      run.status = 'completed';
      run.completed_at = new Date().toISOString();
      head++;
      emit();
    }, delay);
    return { ...run };
  },
};
(window as unknown as { __items: unknown }).__items = { rows, runs: () => runs };
mount(RichDeliverable, {
  target: document.getElementById('app')!,
  props: { payload, instanceId: id, surface: 'standalone', title: payload.title, audioEnabled: false },
  context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, dataClient], [DOCUMENT_ACTION_CLIENT, actionClient]]),
});
