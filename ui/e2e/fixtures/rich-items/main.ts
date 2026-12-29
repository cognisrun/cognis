import { mount } from 'svelte';
import RichDeliverable from '../../../src/lib/components/rich/RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentChange, type DocumentDataClient } from '../../../src/lib/components/rich/live-data';
import { DOCUMENT_ACTION_CLIENT, type ActionRun, type ActionRunsQuery, type DocumentActionClient } from '../../../src/lib/components/rich/actions';
import { setViewerTheme } from '../../../src/lib/components/rich/viewer-theme';
import { projectAppearance } from '../../../src/lib/theme/appearance';
import { wsClient } from '../../../src/lib/ws/client';
import { auth } from '../../../src/lib/stores/auth';
import { keymapProfile } from '../../../src/lib/rich/keymap';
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
const second = query.get('second') === '1' || query.get('move') === '1' || query.get('kanban') === '1';
// ?work=1 reads as the owner's view: runs file live work under this origin (/api/v1/work-items is mocked by the spec).
const workOrigin = query.get('work') === '1' || query.get('kanban') === '1' ? { type: 'document' as const, id: 'lin_items', anchor: null } : null;
// ?board=1 declares agent work on the list (verbs, agents, the external key), as a board does; without ?work=1
// it is a reader who is not the owner (no work origin). ?board=1 also hosts the mini chat.
const board = query.get('board') === '1' || query.get('kanban') === '1';
// ?pipelines=1 adds a task verb with declared pipelines and per-stage authorization (work-board-v2 §9).
const pipelines = query.get('pipelines') === '1';
// ?inline=1 shows the row's first two verbs as buttons on the row (work.inline), as a board does.
const inlineVerbs = query.get('inline') === '1';
// ?framework=1 declares who holds each row, the plan slot, manual order and bulk actions; ?group=1 also
// groups the rows by lane (?collapsed=1 starts the groups collapsed).
// ?move=1 (implies ?group=1 and ?second=1) declares where rows move: lanes (and an empty one), plan days,
// owners to hand over to, and the second list, which takes rows.
// ?kanban=1 (implies ?move=1) shows the lanes as board columns, with work verbs and a long title and source.
const kanban = query.get('kanban') === '1';
const movable = query.get('move') === '1' || kanban;
// ?empty_second=1 (with ?move=1) starts the second list empty and hidden when empty.
const emptySecond = query.get('empty_second') === '1';
const framework = query.get('framework') === '1' || query.get('group') === '1' || movable;
const grouped = query.get('group') === '1' || movable;
const collapsedGroups = query.get('collapsed') === '1';
// ?detail=1 puts the list on a page, declares detail sections for the open item and an item page.
const detailed = query.get('detail') === '1';
// ?runs=1 (with ?work=1&board=1) adds the page of agent work: live work, finished work, and the item of the opened one.
// ?runs=today is the same with only the results still to read, a list that hides when it is empty, and a filter bar.
const withRuns = query.has('runs');
const onlyUnread = query.get('runs') === 'today';
// ?notes=1 gives each item notes in place of its one note.
const noted = query.get('notes') === '1';
// ?keymap=vim reads as a reader with the Vim profile; ?shortcuts=1 declares the app's own keys.
if (query.get('keymap') === 'vim') keymapProfile.set('vim');
const shortcuts = query.get('shortcuts') === '1'
  ? [{ key: 'b', label: language === 'cs' ? 'Zahodit' : 'Drop', slot: 'drop' }] : undefined;
(window as unknown as { __wsClient: unknown }).__wsClient = wsClient;
// API reads wait for a signed-in session; the spec mocks /api/auth/me.
if (workOrigin) await auth.bootstrap();

const id = 'dlv_' + 'e'.repeat(32);
type Row = { id: string; title: string; kind: string; due: string | null; state: string; source: string | null; url: string | null;
  source_kind: string | null; note: string; options: string[] | null; work: string[]; history: Array<{ at: string; actor: string; text: string }>;
  notes?: Array<Record<string, unknown>>;
  holder?: string; holder_kind?: string; waiting_on?: string; rank?: number; plan_day?: string; lane?: string };
const FRAMEWORK: Record<string, Partial<Row>> = {
  t1: { holder: 'Agent A', holder_kind: 'agent', waiting_on: 'Alice Example', rank: 1, lane: 'Na tobě' },
  t2: { holder: 'Alice Example', holder_kind: 'person', waiting_on: '', rank: 2, lane: 'Na tobě' },
  t3: { holder: 'Alice Example', holder_kind: 'person', waiting_on: 'Bob Example', rank: 3, lane: 'Čeká na jiné' },
  t4: { holder: 'Agent B', holder_kind: 'agent', waiting_on: '', rank: 4, lane: 'Na tobě' },
  t5: { holder: 'Bob Example', holder_kind: 'person', waiting_on: 'Bob Example', rank: 5, lane: 'Čeká na jiné' },
};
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
if (kanban) {
  Object.assign(rows.get('t1')!, { title: 'Přepsat úvodní stránku tak, aby odpovídala novému vizuálnímu stylu a nové struktuře nabídky', source: 'E-mail od Jany Příkladové · zkontrolováno před 3 min' });
}
if (framework) for (const [key, extra] of Object.entries(FRAMEWORK)) Object.assign(rows.get(key)!, { plan_day: '' }, extra);
if (noted) rows.get('t1')!.notes = [
  { id: 'n1', text: 'Nejdřív ověřit cenu dopravy.\nPak teprve poslat.', author: 'reader@example.org', at: '2026-12-15T08:10:00Z', edited: true, mine: true },
  { id: 'n3', text: 'Mám k tomu podklady z minula.', author: 'bob@example.org', at: '2026-12-15T10:00:00Z', edited: false, mine: false },
];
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
  restore: { label: language === 'cs' ? 'Obnovit' : 'Restore', inputs: { id: text(), state: text(), lane: { ...text(), default: '' } } },
  set_lane: { label: language === 'cs' ? 'Přesunuto' : 'Moved', inputs: { id: text(), lane: text() }, undo },
  set_state: { label: language === 'cs' ? 'Přesunuto' : 'Moved', inputs: { id: text(), state: text() }, undo },
  edit: { label: language === 'cs' ? 'Upravit' : 'Edit', inputs: { id: text(), title: text(), note: { ...text(2000), default: '' } } },
  delegate: { label: language === 'cs' ? 'Předat' : 'Delegate', inputs: { id: text(), to: { type: 'enum', options: ['Agent', 'Jana', 'Petr'] } } },
  ...(withRuns ? { seen: { label: 'Seen', inputs: { id: text() } } } : {}),
  add: { label: language === 'cs' ? 'Úkoly' : 'Tasks', inputs: { title: text(500), due: { type: 'datetime', default: 'now' } } },
  plan: { label: language === 'cs' ? 'Naplánováno' : 'Planned', inputs: { id: text(), day: { ...text(10), default: '' }, preset: { ...text(10), default: '' } } },
  ...(noted ? {
    note_add: { label: 'Poznámka', inputs: { id: text(), text: text(2048) } },
    note_edit: { label: 'Upravit poznámku', inputs: { note: text(), text: text(2048) } },
    note_delete: { label: 'Smazat poznámku', inputs: { note: text() } },
  } : {}),
  move: { label: language === 'cs' ? 'Přesunuto' : 'Moved', inputs: { id: text(), rank: { type: 'number', min: -1e9, max: 1e9 } } },
};
const frameworkColumns = framework ? ['holder', 'holder_kind', 'waiting_on', 'rank', 'plan_day', 'lane', 'lane_page'] : [];
const columns = ['title', 'kind', 'due', 'state', 'source', 'url', 'source_kind', 'note', 'options', 'work', 'history', 'ref', ...(noted ? ['notes'] : []), ...frameworkColumns]
  .map((key, index) => ({ key, label: key === 'state' ? (language === 'cs' ? 'Stav' : 'State') : key, priority: index === 0 ? 1 : 3 }));
const payload = {
  type: 'report', title: language === 'cs' ? 'Můj seznam' : 'My list', language, timezone: 'Europe/Prague',
  params: { morning: { type: 'text', default: '08:30', max_length: 5 },
    ...(detailed ? { open: { type: 'text', max_length: 64, transient: true } } : {}),
    ...(withRuns ? { open_work: { type: 'text', max_length: 200, transient: true, default: '' } } : {}) },
  data_sources: { tasks: { artifact: 'art_' + 'f'.repeat(32) } },
  actions,
  ...(shortcuts ? { shortcuts } : {}),
} as Record<string, unknown>;
const stepsTable = { type: 'data_table', title: language === 'cs' ? 'Kroky' : 'Steps', row_key: 'step',
  columns: [{ key: 'step', label: language === 'cs' ? 'Krok' : 'Step' }], rows: { query: 'SELECT step FROM tasks WHERE id = $open' } };
const listBlocks = [
    {
      type: 'data_table', id: 'on_you', title: language === 'cs' ? 'Na tobě' : 'On you', layout: 'items', row_key: 'id', columns,
      rows: { query: "SELECT * FROM tasks WHERE state = 'open'" },
      item: {
        title_column: 'title', kind_column: 'kind', due_column: 'due', work_column: 'work',
        kinds: { task: { label: language === 'cs' ? 'Úkol' : 'Task', icon: 'check' }, reply: { label: language === 'cs' ? 'Odpovědět' : 'Reply', icon: 'people', hue: 'blue' },
          decision: { label: language === 'cs' ? 'Rozhodnout' : 'Decide', icon: 'flag', hue: 'violet' } },
        source: { label_column: 'source', url_column: 'url', kind_column: 'source_kind' },
        detail: { columns: ['state'], history_column: 'history',
          ...(noted ? { notes: { list_column: 'notes',
            hint: 'Poznámky si přečte každý v projektu i agenti nástěnky a její datový soubor, který může vlastník sdílet, uchovává i upravené a smazané.',
            add: { run: 'note_add', inputs: { id: 'id' }, text_input: 'text' },
            edit: { run: 'note_edit', id_input: 'note', text_input: 'text' }, delete: { run: 'note_delete', id_input: 'note' } } } : { notes_column: 'note' }),
          ...(detailed ? { param: 'open', sections: [stepsTable], page: 'item' } : {}) },
        capture: { run: 'add', text_input: 'title', when_input: 'due' },
        done: { run: 'complete', inputs: { id: 'id', was: 'state' }, ...(framework ? {} : { when: { column: 'kind', in: ['task', 'reply'] } }) },
        snooze: { run: 'snooze', inputs: { id: 'id', was: 'state' }, until_input: 'until', morning: { param: 'morning' }, evening: '19:00' },
        decide: { run: 'decide', inputs: { id: 'id' }, choice_input: 'choice', options_column: 'options', when: { column: 'kind', equals: 'decision' } },
        edit: { run: 'edit', inputs: { id: 'id', title: 'title', note: 'note' } },
        delegate: { run: 'delegate', inputs: { id: 'id' }, ...(movable ? { target_input: 'to', targets: [
          { value: 'Agent', label: 'Agent A', kind: 'agent' }, { value: 'Jana', label: 'Jana', kind: 'person' }] } : {}) },
        drop: { run: 'drop', inputs: { id: 'id' } },
        ...(limit ? { limit } : {}),
        ...(framework ? {
          holder_column: 'holder', holder_kind_column: 'holder_kind', waiting_on_column: 'waiting_on',
          plan: { run: 'plan', inputs: { id: 'id' }, day_input: 'day', ...(movable ? { preset_input: 'preset', days: 3 } : {}) },
          order: { run: 'move', inputs: { id: 'id' }, rank_column: 'rank', rank_input: 'rank' },
          bulk: ['done', 'snooze', 'plan', 'drop'],
          // With ?detail=1 the first lane's header opens the item page; the other names a page the document lacks.
          ...(grouped ? { group: { column: 'lane', collapsed: collapsedGroups, ...(kanban ? { layout: 'columns' } : {}), ...(detailed ? { page_column: 'lane_page' } : {}), ...(movable ? { move: {
            run: 'set_lane', inputs: { id: 'id' }, value_input: 'lane',
            targets: [...(kanban ? [{ value: 'Na tobě', label: 'Na tobě' }, { value: 'Čeká na jiné', label: 'Čeká na jiné' }] : []),
              { value: language === 'cs' ? 'Později' : 'Someday', label: language === 'cs' ? 'Později' : 'Someday' }] } } : {}) } } : {}),
        } : {}),
        ...(board ? { work: {
          verbs: [
            { id: 'review', label: language === 'cs' ? 'Posoudit' : 'Review', prompt: 'Review the item.' },
            { id: 'reply', label: language === 'cs' ? 'Odpovědět' : 'Reply', prompt: 'Draft a reply.', when: { column: 'kind', equals: 'reply' } },
            ...(pipelines ? [{ id: 'fix', label: language === 'cs' ? 'Opravit' : 'Fix', mode: 'task', workflow: 'wf_fix' }] : []),
          ],
          agents: pipelines ? [{ id: 'agent_a', max_parallel: 2 }, 'agent_b'] : ['agent_a', 'agent_b'],
          ...(inlineVerbs ? { inline: 2 } : {}),
          ...(pipelines ? { pipelines: [
            { id: 'fix_and_ship', label: 'Fix and ship', workflow: 'wf_pipeline', authorize_default: ['investigate'], stages: [
              { id: 'investigate', label: 'Investigate', kind: 'agent' },
              { id: 'reply', label: 'Reply to the requester', kind: 'communication' },
              { id: 'publish', label: 'Publish the change', kind: 'action', authorizable: false },
            ] },
            { id: 'investigate_only', label: 'Investigate only', workflow: 'wf_look', stages: [{ id: 'look', label: 'Investigate', kind: 'agent' }] },
          ] } : {}),
          context: { key_column: 'ref', title_column: 'title', fields: ['source', 'due'] },
        } } : {}),
      },
    },
    { type: 'action_history', title: language === 'cs' ? 'Co jsem udělal' : 'What I did', limit: 4 },
    ...(second ? [{
      type: 'data_table', title: language === 'cs' ? 'Další' : 'Later', layout: 'items', row_key: 'id', columns,
      ...(emptySecond ? { hide_when_empty: true } : {}),
      rows: { query: "SELECT id, title FROM tasks WHERE state = 'later'" },
      item: { title_column: 'title', done: { run: 'drop', inputs: { id: 'id' } },
        ...(movable ? { receive: { run: 'set_state', inputs: { id: 'id' }, value_input: 'state', value: 'later' } } : {}) },
    }] : []),
];
// ?mirror=1 (with ?detail=1) adds a second list of the same rows, so both show the same row keys.
const mirror = detailed && query.get('mirror') === '1';
if (mirror) listBlocks.push({ ...listBlocks[0], id: 'mirror', title: language === 'cs' ? 'Zrcadlo' : 'Mirror' } as (typeof listBlocks)[number]);
const runsAt = listBlocks.length;
if (withRuns) listBlocks.push(
  { type: 'work_list', title: 'Working now', filter: { items: true, states: ['waiting', 'running'] } } as never,
  { type: 'data_table', id: 'runs', title: onlyUnread ? 'Results to read' : 'Finished work', hide_when_empty: onlyUnread, layout: 'items', row_key: 'work_id', rows: { query: 'SELECT * FROM runs' },
    columns: ['title', 'badge', 'work_id', 'result', 'unread'].map((key) => ({ key, label: key })),
    item: { title_column: 'title', badge_column: 'badge', detail: { param: 'open_work' }, run: { id_column: 'work_id', result_column: 'result' },
      done: { run: 'seen', label: 'Seen', inputs: { id: 'work_id' }, when: { column: 'unread', equals: true } } } } as never,
  { ...listBlocks[0], id: 'run_item', title: undefined, hide_when_empty: true, rows: { query: 'SELECT * FROM tasks WHERE id = $open_work' },
    item: { ...listBlocks[0].item, capture: undefined, detail: { ...(listBlocks[0].item as { detail: object }).detail, param: 'open_work' } } } as never,
  ...(onlyUnread ? [{ type: 'item_filter', id: 'filter', facets: [{ column: 'lane', label: 'Lane' }], placeholder: 'Search', search_columns: ['title'] } as never] : []),
);
if (detailed) payload.pages = [
  { id: 'list', title: language === 'cs' ? 'Seznam' : 'List', blocks: listBlocks },
  { id: 'item', title: language === 'cs' ? 'Položka' : 'Item', blocks: [stepsTable] },
];
else payload.blocks = listBlocks;
// Synthetic steps of each item, as the detail sections and the item page show them.
const steps = (key: unknown) => [1, 2].map((n) => ({ step: `${key} · ${n}` }));
const later = emptySecond ? [] : [{ id: 'l1', title: language === 'cs' ? 'Uklidit sklep' : 'Tidy the cellar' }];

const dataClient: DocumentDataClient = {
  async evaluate(requested, page) {
    const fresh = (rows: unknown[]) => ({ status: 'fresh', error: null, source_time: null, fields: { rows } });
    const open = requested?.open;
    const list = detailed ? '$.pages[0].blocks[0]' : '$.blocks[0]';
    return {
      deliverable_id: id, source_vector: {}, params: { morning: '08:30', ...(requested ?? {}) }, options: {}, invalid_params: [], default_params: {},
      blocks: {
        ...(detailed && open ? { [`${list}.item.detail.sections[0]`]: fresh(steps(open)), '$.pages[1].blocks[0]': fresh(steps(open)) } : {}),
        ...(page === 'item' ? {} : Object.fromEntries((mirror ? [list, '$.pages[0].blocks[2]'] : [list]).map((address) => [address, { status: 'fresh', error: null, source_time: null,
        fields: { rows: [...rows.values()].filter((row) => row.state === 'open')
          .sort((a, b) => (framework ? (grouped ? (a.lane ?? '').localeCompare(b.lane ?? '', 'cs') * -1 : 0) || (a.rank ?? 0) - (b.rank ?? 0) : 0))
          .map((row) => ({ ...row, ref: `example/repo#${row.id.slice(1)}`, lane_page: row.lane === 'Na tobě' ? 'item' : 'missing',
            ...(noted ? { notes: JSON.stringify(row.notes ?? []) } : {}) })) } }]))),
        ...(withRuns ? {
          [`$.blocks[${runsAt + 1}]`]: fresh([
            { work_id: 'conv:a', title: 'Renew the greenhouse insurance', badge: 'Review · Finished', result: 'The policy ends on 12 January.', unread: true },
            { work_id: 'conv:gone', title: 'Old alert', badge: 'Review · Finished', result: 'All is well.', unread: false }].map((row) => ({ ...row, unread: row.unread && !runs.some((run) => run.action === 'seen' && run.inputs.id === row.work_id) }))
            .filter((row) => !onlyUnread || row.unread)),
          [`$.blocks[${runsAt + 2}]`]: fresh([...rows.values()].filter((row) => ['conv:a', `example/repo#${row.id.slice(1)}`].includes(String(requested?.open_work ?? '')) && (row.id === 't1' || requested?.open_work !== 'conv:a'))
            .map((row) => ({ ...row, ref: `example/repo#${row.id.slice(1)}` }))),
        } : {}),
        '$.blocks[2]': { status: 'fresh', error: null, source_time: null, fields: { rows: [...later, ...[...rows.values()].filter((row) => row.state === 'later')] } } },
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
      const owner = [...rows.values()].find((entry) => entry.notes?.some((note) => note.id === inputs.note));
      const note = owner?.notes?.find((entry) => entry.id === inputs.note);
      if (row && action === 'note_add') row.notes = [...(row.notes ?? []), { id: `n${100 + ++added}`, text: inputs.text, author: 'reader@example.org',
        at: '2026-12-16T13:37:00Z', edited: false, mine: true }];
      else if (note && action === 'note_edit') Object.assign(note, { text: inputs.text, edited: true });
      else if (owner && action === 'note_delete') owner.notes = owner.notes!.filter((entry) => entry !== note);
      else if (action === 'add') {
        const key = `n${++added}`;
        rows.set(key, { id: key, title: String(inputs.title), kind: 'task', due: inputs.due ? String(inputs.due) : null, state: 'open',
          source: null, url: null, source_kind: null, note: '', options: null, work: [], history: [] });
      } else if (row && action === 'restore') { row.state = String(inputs.state); if (inputs.lane) row.lane = String(inputs.lane); }
      else if (row && action === 'set_lane') { run.outputs = { undo: { id: row.id, state: row.state, lane: row.lane } }; row.lane = String(inputs.lane); }
      else if (row && action === 'set_state') { run.outputs = { undo: { id: row.id, state: row.state } }; row.state = String(inputs.state); }
      else if (row && action === 'edit') { row.title = String(inputs.title); row.note = String(inputs.note ?? ''); }
      else if (row && action === 'plan') row.plan_day = String(inputs.day ?? '');
      else if (row && action === 'delegate') { row.holder = String(inputs.to); row.holder_kind = inputs.to === 'Agent' ? 'agent' : 'person'; }
      else if (row && action === 'move') row.rank = Number(inputs.rank);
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
(window as unknown as { __items: unknown }).__items = { rows, runs: () => runs, changed: () => { head++; emit(); } };
if (board) mount((await import('./MiniChatHost.svelte')).default, { target: document.body });
mount(RichDeliverable, {
  target: document.getElementById('app')!,
  props: { payload, instanceId: id, surface: 'standalone', title: payload.title, audioEnabled: false },
  context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, dataClient], [DOCUMENT_ACTION_CLIENT, actionClient]]),
});
