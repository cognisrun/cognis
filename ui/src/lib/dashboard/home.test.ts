import { describe, expect, it } from 'vitest';

import {
  actionRunOpenUrl,
  agentStripEntries,
  conversationRowState,
  documentByline,
  dockApps,
  isDockAppDocument,
  finishedToday,
  needsYouNoticeKey,
  needsYouRows,
  needsYouWork,
  recentConversations,
  recentlyUpdatedDocuments,
  resolveRecentDocuments,
  usageProviders,
  waitingWork,
  workInFlightItems,
  workSummaryLine,
} from './home';
import type { LibraryItem } from '$lib/library';
import type {
  Agent, AgentDirectChat, AttentionActionSummary, BackgroundWorkItem, Conversation, DashboardIssue, InboxItem,
  LinkPreviewItem, PackageConfigurationSummary, ProviderMonitor, TaskBoard, TaskBoardItem, WorkItem,
} from '$lib/types/api';

const NOW = Date.parse('2026-12-16T12:00:00Z');

function task(overrides: Partial<TaskBoardItem>): TaskBoardItem {
  return {
    task_id: 't', title: 'Task', status: 'running', priority: 0, agent_id: 'atlas', workflow_id: null,
    project_id: null, source_type: 'chat', source_ref: null, created_at: '2026-12-16T10:00:00Z',
    started_at: '2026-12-16T10:00:00Z', completed_at: null, updated_at: '2026-12-16T10:00:00Z',
    result_summary: null, ...overrides,
  };
}

function work(id: string, state: WorkItem['state'], overrides: Partial<WorkItem> = {}): WorkItem {
  return {
    id, kind: 'task', title: id, agent_id: 'atlas', project_id: null, origin: { type: 'chat', id: 'c', anchor: null },
    external: null, state, waiting: null, step: null, last_result: null, failure: null, open_url: `/tasks/${id}`,
    started_at: '2026-12-16T10:00:00Z', updated_at: '2026-12-16T10:00:00Z', actions: ['open'], ...overrides,
  };
}

function board(items: TaskBoardItem[], hasMoreDone = false): TaskBoard {
  const column = (statuses: string[]) => {
    const rows = items.filter((item) => statuses.includes(item.status));
    return { items: rows, groups: [], cursor: null, has_more: false, total_count: rows.length };
  };
  return {
    columns: {
      running: column(['running']),
      paused: column(['paused']),
      done: { ...column(['completed', 'failed', 'cancelled']), has_more: hasMoreDone },
    },
  };
}

function action(id: string): AttentionActionSummary {
  return {
    action_id: id, kind: 'escalation', status: 'pending', availability: 'actionable', title: 'Answer',
    source: { conversation_id: 'c', task_id: 't' }, can_resolve: true, has_action_form: true,
    expires_at: null, revision: 1, convergence_id: id,
  } as AttentionActionSummary;
}

function conversation(overrides: Partial<Conversation>): Conversation {
  return {
    conversation_id: 'c', root_controller_conversation_id: null, user_email: 'user@example.com',
    agent_id: 'atlas', project_id: null, title: 'Chat', title_source: 'auto',
    context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} },
    pending_notification_types: [], starred_at: null, status: 'active',
    last_message_at: '2026-12-16T09:00:00Z', last_read_at: null, has_unread: false, has_active_turn: false,
    ...overrides,
  } as Conversation;
}

const directChat = (id: string, agentId: string, overrides: Partial<Conversation> = {}) => conversation({
  conversation_id: id, agent_id: agentId, title: agentId,
  context: { type: 'web', ref: `web:agent_direct:user@example.com:${agentId}`, platform_data: { kind: 'agent_direct' }, memory_labels: {} },
  ...overrides,
});

describe('work lists', () => {
  it('puts only what waits for the person in Needs you, newest first', () => {
    const items = [
      work('old-ask', 'waiting_for_you', { updated_at: '2026-12-16T09:00:00Z' }),
      work('run', 'running'),
      work('new-ask', 'waiting_for_you', { updated_at: '2026-12-16T11:00:00Z' }),
      work('done', 'done'),
    ];

    expect(waitingWork(items).map((item) => item.id)).toEqual(['new-ask', 'old-ask']);
  });

  it('lists paused, recently failed, running and queued work in flight, never what waits or finished', () => {
    const flight = workInFlightItems([
      work('run', 'running'),
      work('queued', 'queued', { updated_at: '2026-12-16T09:00:00Z' }),
      work('ask', 'waiting_for_you'),
      work('stuck', 'paused'),
      work('bad', 'failed', { updated_at: '2026-12-16T08:00:00Z' }),
      work('ok', 'done'),
    ]);

    expect(flight.rows.map((row) => row.id)).toEqual(['stuck', 'bad', 'run', 'queued']);
    expect(flight.counts).toEqual({ paused: 1, failed: 1, running: 1, queued: 1 });
  });

  it('keeps schedule fires out unless they pause or fail', () => {
    const fire = (id: string, state: WorkItem['state']) => work(id, state, { origin: { type: 'schedule', id: 's', anchor: null } });
    const flight = workInFlightItems([
      fire('maintenance', 'running'), fire('queued-fire', 'queued'), fire('blocked-run', 'paused'),
    ]);

    expect(flight.rows.map((row) => row.id)).toEqual(['blocked-run']);
  });

  it('counts what finished today and joins it with the next run', () => {
    const finished = finishedToday(board([
      task({ task_id: 'a', status: 'completed', completed_at: '2026-12-16T11:00:00Z' }),
      task({ task_id: 'b', status: 'completed', completed_at: '2026-12-16T10:30:00Z' }),
      task({ task_id: 'c', status: 'completed', completed_at: '2026-12-15T11:00:00Z' }),
      task({ task_id: 'd', status: 'cancelled', completed_at: '2026-12-16T10:00:00Z' }),
    ]), NOW);

    expect(finished.doneToday).toBe(2);
    expect(workSummaryLine(finished, { at: '2026-12-16T12:22:00Z' }, NOW)).toBe('2 done today · next run in 22 min');
    expect(workSummaryLine(finishedToday(board([]), NOW), null, NOW)).toBeNull();
  });
});

const ids = (rows: Conversation[]) => rows.map((row) => row.conversation_id);

describe('recentConversations', () => {
  it('lists topic and project conversations by last activity, each once, waiting ones in their place', () => {
    const pinned = conversation({ conversation_id: 'pin', last_message_at: '2026-12-10T09:00:00Z' });
    const waiting = conversation({
      conversation_id: 'wait', last_message_at: '2026-12-15T09:00:00Z', pending_notification_types: ['gate'],
    });
    const newest = conversation({ conversation_id: 'new', last_message_at: '2026-12-16T11:00:00Z', project_id: 'p1' });
    const older = conversation({ conversation_id: 'old', last_message_at: '2026-12-16T08:00:00Z' });

    const rows = recentConversations({
      conversations: [older, pinned, newest, waiting], waiting: [waiting],
    });

    expect(ids(rows)).toEqual(['new', 'old', 'wait', 'pin']);
  });

  it('never lists the agents\' direct chats, nor channel, task or worker chats', () => {
    const channel = conversation({
      conversation_id: 'sig',
      context: { type: 'web', ref: null, platform_data: { kind: 'channel' }, memory_labels: {} },
    });
    const worker = conversation({ conversation_id: 'worker', root_controller_conversation_id: 'main' });
    const topic = conversation({ conversation_id: 'topic' });

    const rows = recentConversations({
      conversations: [directChat('main', 'atlas'), channel, worker, topic],
      waiting: [directChat('waiting-main', 'vela', { pending_notification_types: ['gate'] })],
    });

    expect(ids(rows)).toEqual(['topic']);
  });

  it('leaves archived conversations out', () => {
    expect(recentConversations({
      conversations: [conversation({ conversation_id: 'gone', status: 'archived' })], waiting: [],
    })).toEqual([]);
  });
});

describe('conversationRowState', () => {
  const work = (id: string): BackgroundWorkItem => ({
    kind: 'managed_conversation', work_id: id, controller_conversation_id: 'c', status: 'running',
    started_at: '2026-12-15T09:00:00Z', title: id, agent_id: 'v', actions: [], todos: [],
  } as BackgroundWorkItem);

  it('counts running workers without a duration', () => {
    expect(conversationRowState(conversation({}), [work('w1'), work('w2')]))
      .toEqual({ label: '2 workers running', tone: 'running' });
    expect(conversationRowState(conversation({}), [work('w1')]).label).toBe('1 worker running');
  });

  it('says waiting for you, or result ready for unread replies, and nothing for a quiet chat', () => {
    expect(conversationRowState(conversation({ pending_notification_types: ['escalation'] }))
      .label).toBe('Waiting for you');
    expect(conversationRowState(conversation({ has_unread: true })).label).toBe('Result ready');
    expect(conversationRowState(conversation({})).label).toBe('');
  });
});

describe('resolveRecentDocuments', () => {
  const preview = (overrides: Partial<LinkPreviewItem>): LinkPreviewItem => ({
    link: '/d/dlv_a', available: true, kind: 'document', open_href: '/d/dlv_a', app: null,
    document: { kind: 'deliverable', id: 'dlv_a', lineage_id: 'lin_a', title: 'Quarterly report', format: 'rich', icon: null },
    ...overrides,
  });
  const appConfig = {
    id: 'pcfg_journal', title: 'Journal', status: 'active', icon_url: null,
    app: { icon: { name: 'book' }, accent: 'green', category: 'work', entry: 'dashboard' },
    entry: { kind: 'deliverable', id: 'dlv_journal', title: null },
  } as PackageConfigurationSummary;

  it('drops unavailable links and keeps one entry per document lineage, newest open', () => {
    const previews = new Map<string, LinkPreviewItem>([
      ['/d/dlv_a', preview({})],
      ['/d/dlv_a2', preview({ link: '/d/dlv_a2', open_href: '/d/dlv_a2', document: { kind: 'deliverable', id: 'dlv_a2', lineage_id: 'lin_a', title: 'Quarterly report', format: 'rich', icon: null } })],
      ['/d/dlv_gone', preview({ available: false, open_href: null, document: null })],
    ]);

    const entries = resolveRecentDocuments([
      { href: '/d/dlv_a', at: 100 }, { href: '/d/dlv_gone', at: 300 }, { href: '/d/dlv_a2', at: 200 },
    ], previews, []);

    expect(entries.map((entry) => [entry.key, entry.at, entry.openHref])).toEqual([['document:lin_a', 200, '/d/dlv_a2']]);
  });

  it('leaves out apps and the entry document of an installed app, since the Apps strip has them', () => {
    const previews = new Map<string, LinkPreviewItem>([
      ['/d/dlv_journal', preview({
        link: '/d/dlv_journal', open_href: '/d/dlv_journal',
        document: { kind: 'deliverable', id: 'dlv_journal', lineage_id: 'lin_journal', title: 'Journal dashboard', format: 'rich', icon: null },
      })],
      ['/apps/pcfg_car', preview({
        link: '/apps/pcfg_car', open_href: '/apps/pcfg_car', kind: 'app', document: null,
        app: { configuration_id: 'pcfg_car', package_id: 'pkg', title: 'Car service', app: null, icon_url: null, entry: null },
      })],
    ]);

    expect(resolveRecentDocuments([
      { href: '/d/dlv_journal', at: 50 }, { href: '/apps/pcfg_car', at: 60 },
    ], previews, [appConfig])).toEqual([]);
  });
});

describe('which documents the dashboard offers to open', () => {
  const file = (id: string, format: string, title: string) => ({
    kind: 'artifact', id, lineage_id: id, title, format, icon: null,
  } as const);
  const preview = (document: ReturnType<typeof file>): LinkPreviewItem => ({
    link: `/d/${document.id}`, available: true, kind: 'document', open_href: `/d/${document.id}`, app: null, document,
  });

  it('lists the files the reader can display and leaves out the ones it can only download', () => {
    const documents = [
      file('art_pdf', 'application/pdf', 'Lease.pdf'), file('art_png', 'image/png', 'Render.png'),
      file('art_html', 'text/html', 'Page.html'), file('art_md', 'text/markdown', 'Notes.md'),
      file('art_zip', 'application/zip', 'Backup.zip'), file('art_xls', 'application/vnd.ms-excel', 'Budget.xls'),
    ];
    const previews = new Map(documents.map((document) => [`/d/${document.id}`, preview(document)] as const));

    const entries = resolveRecentDocuments(documents.map((document, index) => ({ href: `/d/${document.id}`, at: 100 - index })), previews, []);

    expect(entries.map((entry) => entry.title)).toEqual(['Lease.pdf', 'Render.png', 'Page.html', 'Notes.md']);
  });

  const libraryItem = (overrides: Partial<LibraryItem>): LibraryItem => ({
    id: 'dlv_a', kind: 'deliverable', title: 'Quarterly report', format: 'rich', owner_email: 'alice@example.com', agent_id: null,
    agent_name: null, project_id: null, project_name: null, conversation_id: null, conversation_title: null, task_id: null,
    task_title: null, lineage_id: 'lin_a', revision: 1, created_at: '2026-12-16T11:00:00Z', updated_at: '2026-12-16T11:50:00Z',
    size_bytes: 10, status: 'approved', origin: 'agent', is_readonly: false, ...overrides,
  });
  const journal = { id: 'dlv_journal', title: 'Journal', status: 'active', icon_url: null, app: { icon: { name: 'book' }, accent: 'green', category: 'work', entry: 'dashboard' }, entry: { kind: 'deliverable', id: 'dlv_journal', title: null } } as PackageConfigurationSummary;

  it('keeps the newest-updated order, one row per document, without apps or files it cannot display', () => {
    const items = [
      libraryItem({ id: 'dlv_1', lineage_id: 'lin_1', title: 'Newest' }),
      libraryItem({ id: 'dlv_1_old', lineage_id: 'lin_1', title: 'Newest, older revision' }),
      libraryItem({ id: 'dlv_journal', lineage_id: 'dlv_journal', title: 'Journal' }),
      libraryItem({ id: 'art_zip', kind: 'artifact', format: 'application/zip', title: 'Backup.zip', lineage_id: 'art_zip' }),
      libraryItem({ id: 'art_pdf', kind: 'artifact', format: 'application/pdf', title: 'Lease.pdf', lineage_id: 'art_pdf' }),
    ];

    expect(recentlyUpdatedDocuments(items, [journal]).map((item) => item.title)).toEqual(['Newest', 'Lease.pdf']);
  });

  it('says what happened and who did it', () => {
    const now = Date.parse('2026-12-16T12:00:00Z');
    const byAgent = libraryItem({ agent_name: 'Atlas', revision: 3 });

    expect(documentByline(byAgent, 'alice@example.com', now)).toMatch(/^Updated \D*10\D* · by Atlas$/);
    expect(documentByline(libraryItem({ origin: 'user' }), 'alice@example.com', now)).toMatch(/^Created .* · by you$/);
    expect(documentByline(libraryItem({ origin: 'user', owner_email: 'bob@example.com' }), 'alice@example.com', now)).not.toContain('by');
  });
});

describe('what the Apps dock lists', () => {
  const app = (overrides: Partial<PackageConfigurationSummary>): PackageConfigurationSummary => ({
    id: 'pcfg_journal', title: 'Journal', status: 'active', icon_url: null,
    app: { icon: { name: 'book' }, accent: 'green', category: 'work', entry: 'dashboard' },
    entry: { kind: 'deliverable', id: 'dlv_journal', title: null }, ...overrides,
  } as PackageConfigurationSummary);

  it('lists configured apps that are not removed', () => {
    const listed = dockApps([app({}), app({ id: 'gone', status: 'removed' }), app({ id: 'plain', app: null })]);

    expect(listed.map((item) => item.id)).toEqual(['pcfg_journal']);
  });

  it('recognises an app document by its entry id, its lineage or the app configuration it opens', () => {
    const apps = [app({})];

    expect(isDockAppDocument({ id: 'dlv_journal' }, apps)).toBe(true);
    expect(isDockAppDocument({ id: 'dlv_journal_v2', lineage_id: 'dlv_journal' }, apps)).toBe(true);
    expect(isDockAppDocument({ id: 'dlv_other', app_configuration_id: 'pcfg_journal' }, apps)).toBe(true);
    expect(isDockAppDocument({ id: 'dlv_report', lineage_id: 'dlv_report' }, apps)).toBe(false);
  });

  it('does not treat the document of an app the dock does not list as an app document', () => {
    expect(isDockAppDocument({ id: 'dlv_journal' }, [app({ status: 'removed' })])).toBe(false);
    expect(isDockAppDocument({ id: 'dlv_journal' }, [])).toBe(false);
  });
});

describe('agentStripEntries', () => {
  const agent = (id: string, name: string, overrides: Partial<Agent> = {}): Agent => ({
    agent_id: id, name, display_name: name, avatar_url: null, status: 'active', agent_type: 'primary',
    is_system: false, hidden: false, disabled: false, ...overrides,
  } as Agent);
  const chat = (a: Agent, conversationOverrides: Partial<Conversation> = {}): AgentDirectChat => ({
    agent: a, conversation: directChat(`chat-${a.agent_id}`, a.agent_id, conversationOverrides),
  });

  it('offers the primary agents and none of the hidden, disabled, system, secondary or contact-only ones', () => {
    const entries = agentStripEntries([
      agent('vela', 'Vela'), agent('atlas', 'Atlas'), agent('h', 'Hidden', { hidden: true }),
      agent('d', 'Disabled', { disabled: true }), agent('s', 'System', { is_system: true }),
      agent('w', 'Worker', { agent_type: 'secondary' }), agent('c', 'Contact', { is_contact_only: true }),
    ], []);

    expect(entries.map((entry) => entry.agent.name)).toEqual(['Atlas', 'Vela']);
  });

  it('orders agents by the last message of their direct chat, newest first, and the rest by name', () => {
    const [atlas, forge, vela, iris] = ['atlas', 'forge', 'vela', 'iris'].map((id) => agent(id, id[0].toUpperCase() + id.slice(1)));

    const entries = agentStripEntries([atlas, forge, vela, iris], [
      chat(atlas, { last_message_at: '2026-12-16T08:00:00Z' }),
      chat(forge, { last_message_at: '2026-12-16T11:59:00Z' }),
      chat(vela, { last_message_at: null }),
    ]);

    expect(entries.map((entry) => entry.agent.agent_id)).toEqual(['forge', 'atlas', 'iris', 'vela']);
  });

  it('breaks a tie by name and does not depend on the order the agents arrive in', () => {
    const [atlas, forge] = ['atlas', 'forge'].map((id) => agent(id, id[0].toUpperCase() + id.slice(1)));
    const same = { last_message_at: '2026-12-16T08:00:00Z' };

    const forwards = agentStripEntries([atlas, forge], [chat(atlas, same), chat(forge, same)]);
    const backwards = agentStripEntries([forge, atlas], [chat(forge, same), chat(atlas, same)]);

    expect(forwards.map((entry) => entry.agent.agent_id)).toEqual(['atlas', 'forge']);
    expect(backwards.map((entry) => entry.agent.agent_id)).toEqual(['atlas', 'forge']);
  });

  it('gives each agent the direct chat its avatar reports on: the one that wants the person, else the newest', () => {
    const atlas = agent('atlas', 'Atlas');
    const quiet = directChat('quiet', 'atlas', { last_message_at: '2026-12-16T11:00:00Z' });
    const asking = directChat('asking', 'atlas', { last_message_at: '2026-12-16T07:00:00Z', pending_notification_types: ['gate'] });

    const [entry] = agentStripEntries([atlas], [{ agent: atlas, conversation: quiet }], [asking]);

    expect(entry.conversation?.conversation_id).toBe('asking');
    expect(entry.lastActivity).toBe(Date.parse('2026-12-16T11:00:00Z'));
  });

  it('takes a waiting direct chat from the waiting list too, and ignores waiting chats that are not direct chats', () => {
    const atlas = agent('atlas', 'Atlas');
    const topic = conversation({ conversation_id: 'topic', agent_id: 'atlas', pending_notification_types: ['gate'] });

    const [entry] = agentStripEntries([atlas], [], [topic, directChat('w', 'atlas', { pending_notification_types: ['escalation'] })]);

    expect(entry.conversation?.conversation_id).toBe('w');
  });

  it('has no chat and no activity for an agent that never talked', () => {
    const [entry] = agentStripEntries([agent('atlas', 'Atlas')], []);

    expect(entry.conversation).toBeNull();
    expect(entry.lastActivity).toBe(0);
  });
});

describe('needsYouRows', () => {
  const issue = (id: string, severity: DashboardIssue['severity']): DashboardIssue => ({
    id, severity, kind: 'executor_degraded', title: id, detail: '', observed_at: null,
    resource: { type: 'executor', id, label: id }, action_url: '/settings',
  });
  const note = (id: string, readAt: string | null): InboxItem => ({
    notification_id: id, kind: 'sharing', title: id, body: '', href: '/', created_at: '2026-12-16T00:00:00Z', read_at: readAt,
  });

  it('puts answers first, then issues by severity, then unread notifications', () => {
    const rows = needsYouRows({
      work: [work('ask', 'waiting_for_you'), work('running', 'running')],
      conversations: [conversation({ conversation_id: 'chat', attention_actions: [action('a2')] })],
      issues: [issue('info', 'info'), issue('crit', 'critical')],
      notifications: [
        note('seen', '2026-12-16T01:00:00Z'), note('fresh', null),
        { ...note('passed-since', null), resolved_at: '2026-12-16T02:00:00Z' },
      ],
    });

    expect(rows.map((row) => row.key)).toEqual([
      'work:ask', 'conversation:chat', 'issue:crit', 'issue:info', 'notification:fresh',
    ]);
  });

  it('lists a waiting task or conversation once, whatever row would also point at it', () => {
    const answer = (taskId: string | null, conversationId: string) => ({
      ...action(`a-${conversationId}`), source: { ...action('x').source, task_id: taskId, conversation_id: conversationId },
    });
    const rows = needsYouRows({
      work: [
        work('task:t1', 'waiting_for_you', { open_url: '/tasks/t1' }),
        work('conv:link1', 'waiting_for_you', { kind: 'conversation', open_url: '/chat/target1' }),
      ],
      conversations: [
        conversation({ conversation_id: 'task-chat', attention_actions: [answer('t1', 'task-chat')] }),
        conversation({ conversation_id: 'target1', attention_actions: [answer(null, 'target1')] }),
        conversation({ conversation_id: 'other', attention_actions: [answer('t9', 'other')] }),
      ],
      issues: [],
      notifications: [
        { ...note('about-task', null), href: '/tasks/t1' },
        { ...note('about-chat', null), href: '/chat/target1?x=1' },
        { ...note('elsewhere', null), href: '/tasks/t2' },
      ],
    });

    expect(rows.map((row) => row.key)).toEqual([
      'work:task:t1', 'work:conv:link1', 'conversation:other', 'notification:elsewhere',
    ]);
  });

  it('lists a failed document action run once, in place of the notification about the same task', () => {
    const failedAction = work('task:t7', 'failed', {
      origin: { type: 'document', id: 'dlv_doc', label: 'Decisions', anchor: 'action:lapse' },
      failure: { reason: 'The decision is already closed.', at: '2026-12-16T11:00:00Z' }, actions: ['open', 'retry'],
    });
    const rows = needsYouRows({
      work: [
        failedAction,
        // Failed work that no button started stays in Work in flight; it is not an entry here.
        work('task:t8', 'failed', { origin: { type: 'chat', id: 'c', anchor: null } }),
      ],
      conversations: [],
      issues: [],
      notifications: [{ ...note('failed-note', null), href: '/tasks/t7' }, { ...note('other-note', null), href: '/tasks/t8' }],
    });

    expect(rows.map((row) => row.key)).toEqual(['work:task:t7', 'notification:other-note']);
  });

  it('opens a failed action run at the document, scrolled to its button, and treats its notification as the same entry', () => {
    const failedAction = work('task:t7', 'failed', {
      origin: { type: 'document', id: 'dlv_doc', label: 'Decisions', anchor: 'action:lapse:row 3' },
    });
    expect(actionRunOpenUrl(failedAction)).toBe('/d/dlv_doc?action=lapse');
    expect(actionRunOpenUrl({ origin: { type: 'app', id: 'pcfg_1', anchor: 'action:water' } })).toBe('/apps/pcfg_1?action=water');
    expect(actionRunOpenUrl({ origin: { type: 'chat', id: 'c', anchor: null } })).toBeNull();

    const rows = needsYouRows({
      work: [failedAction], conversations: [], issues: [],
      notifications: [{ ...note('failed-note', null), href: '/d/dlv_doc?action=lapse' }],
    });
    expect(rows.map((row) => row.key)).toEqual(['work:task:t7']);
  });

  it('leaves a failed action\'s notification to the bell once its failure no longer counts', () => {
    // The work row is gone (the document moved on): the notification is not a Needs you row on its own.
    const rows = needsYouRows({
      work: [], conversations: [], issues: [],
      notifications: [{ ...note('old-failure', null), href: '/d/dlv_doc?action=lapse' }, note('other', null)],
    });
    expect(rows.map((row) => row.key)).toEqual(['notification:other']);
  });

  it('keeps a dismissed row gone without letting the notification or chat about the same item take its place', () => {
    const waiting = work('task:t1', 'waiting_for_you', {
      open_url: '/tasks/t1', waiting: { kind: 'question', prompt: 'Which?', options: [], since: '2026-12-16T10:00:00Z' },
    });
    const input = {
      work: [waiting], conversations: [], issues: [],
      notifications: [{ ...note('about-task', null), href: '/tasks/t1' }, note('other', null)],
    };
    const [first] = needsYouRows(input);
    const key = needsYouNoticeKey(first);
    expect(key).toBe(`work:task:t1:${Date.parse('2026-12-16T10:00:00Z')}`);

    const rows = needsYouRows({ ...input, hidden: (noticeKey) => noticeKey === key });
    expect(rows.map((row) => row.key)).toEqual(['notification:other']);

    // The same task asking again is a new item and shows again.
    const again = { ...waiting, waiting: { ...waiting.waiting!, since: '2026-12-16T12:00:00Z' } };
    expect(needsYouRows({ ...input, work: [again], hidden: (noticeKey) => noticeKey === key }).map((row) => row.key))
      .toEqual(['work:task:t1', 'notification:other']);
  });

  it('keeps a failed action run out of Work in flight, where only other failures remain', () => {
    const flight = workInFlightItems([
      work('button', 'failed', { origin: { type: 'app', id: 'pcfg_1', label: 'Garden', anchor: 'action:water:row-3' } }),
      work('chat-task', 'failed', { origin: { type: 'chat', id: 'c', anchor: null } }),
    ]);

    expect(flight.rows.map((item) => item.id)).toEqual(['chat-task']);
  });

  it('shows a failed action run its agent is on in Work, not in Needs you', () => {
    const origin = { type: 'app', id: 'pcfg_1', label: 'Garden', anchor: 'action:water:row-3' } as const;
    const handled = work('button', 'failed', { origin, agent_on_it: true });

    expect(needsYouWork([handled])).toEqual([]);
    expect(workInFlightItems([handled]).rows.map((item) => item.id)).toEqual(['button']);
  });
});

describe('usageProviders', () => {
  const window = (used: number, minutes: number | null, resetsAt: string | null = '2026-12-16T23:10:00Z') => ({
    used_percent: used, window_duration_mins: minutes, resets_at: resetsAt,
  });
  const provider = (
    id: string, name: string, primary: ReturnType<typeof window> | null, secondary: ReturnType<typeof window> | null,
    extra: Record<string, unknown> = {},
  ) => ({
    provider_id: id, display_name: name,
    usage: { ok: true, source: 'anthropic_subscription_usage', primary, secondary, additional_rate_limits: [], ...extra },
  }) as unknown as ProviderMonitor;

  it('lists every provider with all its windows, the most constrained provider first, each with its most used window', () => {
    const providers = usageProviders([
      provider('codex', 'Codex', window(23, 10080), null),
      provider('claude', 'Claude', window(41, 300), window(78, 10080), {
        additional_rate_limits: [{
          limit_id: 'opus', limit_name: 'Opus weekly limit', primary: window(12, 10080), secondary: null,
        }],
      }),
    ]);

    expect(providers.map((item) => [item.name, item.top.window, item.top.usedPercent])).toEqual([
      ['Claude', 'Weekly', 78], ['Codex', 'Weekly', 23],
    ]);
    expect(providers[0].windows.map((item) => [item.window, item.usedPercent])).toEqual([
      ['5-hour', 41], ['Weekly', 78], ['Opus weekly limit', 12],
    ]);
  });

  it('names both windows of a named extra limit and keeps providers without quota out', () => {
    const providers = usageProviders([
      provider('codex', 'Codex', window(10, 300), window(20, 10080), {
        additional_rate_limits: [{
          limit_id: 'spark', limit_name: 'Spark', primary: window(5, 300), secondary: window(6, 10080),
        }],
      }),
      provider('local', 'Local', null, null),
      { provider_id: 'down', display_name: 'Down', usage: null } as unknown as ProviderMonitor,
    ]);

    expect(providers.map((item) => item.name)).toEqual(['Codex']);
    expect(providers[0].windows.map((item) => item.window)).toEqual(['5-hour', 'Weekly', 'Spark · 5-hour', 'Spark · Weekly']);
  });

  it('ignores per-minute header snapshots of a pay-as-you-go API', () => {
    const headers = provider('api', 'Anthropic API', null, null, {
      source: 'anthropic_rate_limit_headers',
      additional_rate_limits: [{ limit_id: 'requests', limit_name: 'Requests', primary: window(40, 1), secondary: null }],
    });

    expect(usageProviders([headers])).toEqual([]);
  });

  it.each(['claude_code_subscription_usage', 'claude_code_rate_limit_events'])(
    'lists the windows of a Claude Code subscription from %s', (source) => {
    const claudeCode = provider('claude-code', 'Claude Code', window(30, 300), window(64, 10080), { source });

    expect(usageProviders([claudeCode]).map((item) => [item.name, item.top.window, item.top.usedPercent])).toEqual([
      ['Claude Code', 'Weekly', 64],
    ]);
  });
});
