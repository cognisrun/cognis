/**
 * The synthetic conversation behind the chat surface contract: every variant reads the
 * same server responses, so expected values come from here, never from the component.
 */
import { expect, type Locator, type Page, type WebSocketRoute } from '@playwright/test';

/** The x (CSS px) of the first painted column inside an element's screenshot: where its text starts. */
async function inkStart(field: Locator): Promise<number> {
  const png = (await field.screenshot({ animations: 'disabled', caret: 'hide', scale: 'css' })).toString('base64');
  // Decoded by the browser itself; the background is what the far-left column shows.
  return field.page().evaluate(async (source) => {
    const image = new Image();
    image.src = `data:image/png;base64,${source}`;
    await image.decode();
    const canvas = document.createElement('canvas');
    canvas.width = image.width; canvas.height = image.height;
    const context = canvas.getContext('2d')!;
    context.drawImage(image, 0, 0);
    const { data } = context.getImageData(0, 0, image.width, image.height);
    const at = (x: number, y: number) => (y * image.width + x) * 4;
    for (let x = 1; x < image.width; x += 1) {
      for (let y = 0; y < image.height; y += 1) {
        const pixel = at(x, y); const ground = at(0, y);
        if (Math.abs(data[pixel] - data[ground]) + Math.abs(data[pixel + 1] - data[ground + 1])
          + Math.abs(data[pixel + 2] - data[ground + 2]) > 60) return x;
      }
    }
    throw new Error('The field paints no text.');
  }, png);
}

/**
 * Typed text, and so the caret, starts at exactly the x where the placeholder starts (±1 px):
 * the empty field's placeholder and the same words typed into it are painted from the same edge.
 */
export async function expectCaretAtPlaceholder(field: Locator): Promise<void> {
  const placeholder = await field.getAttribute('placeholder');
  expect(placeholder).toBeTruthy();
  await field.fill('');
  const placeholderStart = await inkStart(field);
  await field.fill(placeholder!);
  const textStart = await inkStart(field);
  await field.fill('');
  expect(Math.abs(textStart - placeholderStart), `text starts at ${textStart}px, the placeholder at ${placeholderStart}px`).toBeLessThanOrEqual(1);
}

/** Controls a host adds around a chat; they may differ between the page, a window and a panel. */
const HOST_CHROME = new Set([
  'Open conversation in separate window', 'Return to task',
  // A window's own items in the chat's "…" menu.
  'Open full page', 'Center / default', 'Left 50%', 'Right 50%', 'Maximize', 'Restore',
]);

async function visibleNames(scope: Locator, selector: string): Promise<string[]> {
  const names = await scope.locator(selector).evaluateAll(nodes => nodes
    .filter(node => (node as HTMLElement).offsetParent !== null && node.getBoundingClientRect().width > 0)
    .map(node => (node.getAttribute('aria-label') ?? node.textContent ?? '').trim()));
  return names.filter(name => name && !HOST_CHROME.has(name));
}

export type ChatInventory = { header: string[]; menu: string[]; composer: string[]; row: string[] };

/**
 * What one chat offers its reader, by accessible name: the header actions in the host's header row,
 * the "…" menu's items, the composer's controls and an assistant reply's actions.
 */
export async function chatInventory(page: Page, chat: Locator, reply: string): Promise<ChatInventory> {
  const controls = page.getByTestId('chat-header-controls');
  await expect(controls).toHaveCount(1);
  const header = await visibleNames(controls, 'button');
  let menu: string[] = [];
  const more = controls.getByRole('button', { name: 'More conversation options' });
  if (await more.isVisible()) {
    await more.click();
    await expect(page.getByRole('menu', { name: 'Conversation options' })).toBeVisible();
    menu = await visibleNames(page.getByRole('menu', { name: 'Conversation options' }), '[role="menuitem"], button');
    await page.keyboard.press('Escape');
  }
  const composer = await visibleNames(chat.locator('.chat-composer-surface'), 'button, label[aria-label]');
  const article = chat.locator('article[data-message-role="assistant"]').filter({ hasText: reply }).first();
  const row = await visibleNames(article, 'button');
  return { header, menu, composer, row };
}

/** What every chat offers, on the page, in a window and in a panel: only host chrome may differ. */
export const CHAT_INVENTORY: Record<'desktop' | 'phone', ChatInventory> = {
  desktop: {
    header: ['Search conversation', 'Toggle session details', 'More conversation options'],
    menu: ['Show comments', 'Keep in Dock'],
    composer: ['Attach files', 'Chat settings', 'Open conversation mode', 'Record voice message. Tap to start, or press and hold to record.'],
    row: ['Read aloud', 'Copy raw markdown', 'Comment on this message', 'Fork conversation from this message'],
  },
  phone: {
    header: ['Toggle session details', 'More conversation options'],
    menu: ['Show comments', 'Search conversation', 'Keep in Dock'],
    composer: ['Attach files', 'Chat settings', 'Open conversation mode', 'Record voice message. Tap to start, or press and hold to record.'],
    row: ['Read aloud', 'Copy raw markdown', 'Comment on this message', 'Fork conversation from this message'],
  },
};

/**
 * The transcript starts directly under the host's single header row: between the row that holds the chat's header
 * actions and the scrolling transcript there is no room for another row.
 */
export async function expectTranscriptUnderHeader(page: Page, chat: Locator): Promise<void> {
  const headerBottom = await page.getByTestId('chat-header-controls').evaluate(node =>
    (node.closest('header, [data-testid="chat-header"]') as HTMLElement).getBoundingClientRect().bottom);
  const transcriptTop = await chat.locator('article[data-message-role]').first().evaluate(node => {
    let scroller: HTMLElement | null = node.parentElement;
    while (scroller && !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
    return scroller!.getBoundingClientRect().top;
  });
  // A header row of controls is at least 32px tall: a gap below that cannot hold one.
  expect(transcriptTop - headerBottom, 'the transcript starts right under the host header').toBeLessThan(16);
  expect(transcriptTop - headerBottom).toBeGreaterThanOrEqual(-1);
}

export const CONVERSATION = 'acceptance-conversation-3';
export const SESSION = 'acceptance-session-3';
/** The session a compaction rotates to; it runs the conversation's pinned profile. */
export const ROTATED_SESSION = 'acceptance-session-4';
export const SCOPE = { key: `conversation:${CONVERSATION}`, kind: 'conversation', conversation_id: CONVERSATION };
export const NOW = '2026-08-01T00:00:00Z';
/** The delegate's own todos: one of three done. */
export const DELEGATE_TODOS = [
  { content: 'Read the service code', status: 'completed', priority: 'normal' },
  { content: 'Write the fix', status: 'in_progress', priority: 'normal' },
  { content: 'Run the tests', status: 'pending', priority: 'normal' },
];
/** A managed conversation this chat started: two of four todos done, a title too long for one row. */
export const MANAGED_WORK = {
  id: 'conv:link-managed', kind: 'conversation', title: 'Migrate the synthetic billing service to the new queue and verify every consumer',
  agent_id: 'engineer', project_id: null, origin: { type: 'chat', id: CONVERSATION, label: null, anchor: null }, external: null,
  state: 'running', waiting: null, step: null, last_result: null, failure: null, open_url: '/chat/managed-conversation',
  started_at: NOW, updated_at: NOW, actions: ['open'],
  todos: [
    { content: 'Inventory consumers', status: 'completed' }, { content: 'Switch producers', status: 'completed' },
    { content: 'Switch consumers', status: 'in_progress' }, { content: 'Verify', status: 'pending' },
  ],
};

export type Wire = {
  socket?: WebSocketRoute; sent: Array<Record<string, unknown>>; resolved: string[]; detailReads: number;
  /** The conversation's active session; a test rotates it to ROTATED_SESSION. */
  activeSession: string;
  /** Every frame the client wrote to the socket. */
  frames: Array<Record<string, unknown>>;
  /** The conversation's queued messages, as the server lists them. */
  queue: Array<Record<string, unknown>>;
};

export function message(index: number, content: string) {
  return {
    id: `message:${index}`, message_id: `message-${index}`, kind: 'message', role: 'assistant', content,
    sort_key: `0001:${String(index).padStart(10, '0')}:0000:message`,
    source_refs: [{ store: 'intaris', session_id: SESSION, seq: index, event_type: 'assistant_message' }], created_at: NOW,
    status: 'complete', stable: true, partial: false, attachments: [],
  };
}

const compaction = {
  id: 'compaction:session-earlier', kind: 'compaction', sort_key: '0001:0000000003:0000:compaction',
  source_refs: [{ source: 'intaris', session_id: SESSION, event_seq: 3, event_type: 'compaction_summary' }],
  created_at: NOW, status: 'running', stable: false, session_id: SESSION, previous_session_id: 'session-earlier',
  summary_preview: '', method: 'idle_checkpoint', turns_compacted: 0, trigger: 'pre_turn_auto',
  reason: 'context_pressure', effective_usage_percentage: 87,
};

/** What the conversation looks like when it opens: a running turn, or older history before its first page. */
export type ConversationShape = {
  runningTurn?: boolean; olderCursor?: string | null;
  /** The chat is a task's chat: the detail read carries the server's linked-task state. */
  task?: { id: string; title: string };
  /** The transcript rows instead of the default earlier replies; read on every snapshot. */
  items?: unknown[];
};

export async function mockConversation(page: Page, earlierRows = 1, failedDetailReads = 0, shape: ConversationShape = {}): Promise<Wire> {
  const wire: Wire = { sent: [], resolved: [], detailReads: 0, frames: [], queue: [], activeSession: SESSION };
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    let body: unknown = {};
    if (path.endsWith('/auth/me')) body = { email: 'surface-contract@cognis.test', role: 'user' };
    // A delegate outside the loaded work tree is opened under its owning conversation, read from its session.
    else if (/^\/api\/v1\/sessions\/[^/]+$/.test(path)) body = {
      session_id: path.split('/').pop(), conversation_id: CONVERSATION, agent_id: 'engineer', status: 'completed',
      delegation_mode: 'delegate', delegation_task: 'Review delegate',
    };
    else if (path.endsWith('/snapshot')) body = {
      schema_version: 2, projection_version: 'contract', scope: SCOPE,
      conversation: { conversation_id: CONVERSATION, agent_id: 'engineer', status: 'active', active_session_id: wire.activeSession, agent_profile_id: 'developer' },
      timeline: {
        items: shape.items ?? [
          ...Array.from({ length: earlierRows }, (_, index) => message(index + 1, index ? `Synthetic progress ${index}\n\n${'Checked one more service. '.repeat(12)}` : 'Earlier synthetic reply')),
          { ...compaction, sort_key: `0001:${String(earlierRows + 2).padStart(10, '0')}:0000:compaction` },
        ],
        has_more_before: Boolean(shape.olderCursor), before_cursor: shape.olderCursor ?? null,
      },
      state: { state_version: 1, snapshot_generated_at: NOW, capabilities: [], pending: {}, active_session: {}, task: null,
        active_turn: shape.runningTurn ? { turn_id: 'turn-running', status: 'running' } : {} },
      queue: { messages: wire.queue, queued_count: wire.queue.length },
      runtime: { runtime_epoch: 'epoch-1', runtime_revision: shape.runningTurn ? 1 : 0, generated_at: NOW,
        has_active_turn: Boolean(shape.runningTurn), volatile_items: [],
        active_turn: shape.runningTurn ? { turn_id: 'turn-running', status: 'running', started_at: NOW } : null },
      cursor: `cursor:${SCOPE.key}:1`, server_time: NOW,
    };
    else if (path.endsWith('/sync')) body = {
      schema_version: 2, projection_version: 'contract', scope: SCOPE, conversation_id: CONVERSATION,
      cursor_before: `cursor:${SCOPE.key}:1`, cursor_after: `cursor:${SCOPE.key}:1`, ops: [], runtime: null,
      // A rotated session's history starts over: the client reloads the snapshot.
      reset_required: wire.activeSession !== SESSION, reset_reason: wire.activeSession !== SESSION ? 'history_compacted' : null,
      has_more: false, server_time: NOW,
    };
    else if (/\/chat\/v2\/conversations\/[^/]+\/messages\/[^/]+$/.test(path) && request.method() === 'PUT') {
      const payload = request.postDataJSON() as Record<string, unknown>;
      wire.sent.push(payload);
      body = {
        status: 'accepted', client_txn_id: path.split('/').pop(), client_message_id: payload.client_message_id,
        conversation_id: CONVERSATION, message_id: 'message-sent', queue_id: null,
        cursor: `cursor:${SCOPE.key}:1`, server_time: NOW,
      };
    }
    else if (path.endsWith('/conversations/background-work')) body = {
      background_work_changed: true,
      background_work: { truncated: false, items: [{
        kind: 'delegated_session', work_id: 'delegated_session:review', controller_conversation_id: CONVERSATION,
        title: 'Review delegate', session_id: 'session-delegate', parent_session_id: SESSION, agent_id: 'engineer', status: 'running', todos: DELEGATE_TODOS, actions: [],
      }] },
    };
    else if (path === '/api/v1/work-items') body = { items: [MANAGED_WORK], next_cursor: null, revision: 1 };
    else if (path.endsWith(`/sessions/${SESSION}/intaris`) || path.endsWith(`/sessions/${ROTATED_SESSION}/intaris`)) body = {
      session_id: path.split('/').at(-2), intaris_session_id: path.split('/').at(-2), status: 'active',
      runtime_selection: { revision: 1, profile_id: path.includes(SESSION) ? 'architect' : 'developer', profile_source: 'session', model: 'model-a', provider_id: 'provider-a',
        model_source: 'agent_profile', reasoning_effort: 'high', reasoning_effort_source: 'agent_profile', fast_mode: null, fast_mode_source: 'provider_default' },
    };
    else if (path.endsWith('/notifications')) body = wire.resolved.length ? [] : [{
      notification_id: 'notification-approval', notification_type: 'escalation', status: 'pending',
      session_id: SESSION, task_id: null, step_name: null, step_run_id: null, resolution: null, resolved_at: null,
      conversation_id: CONVERSATION, created_at: new Date().toISOString(),
      payload: { tool_name: 'deploy_service', arguments_display: { environment: 'staging' },
        reasoning: 'Deployment changes external state.', risk: 'Service interruption', timeout_seconds: 300 },
    }];
    else if (/\/notifications\/[^/]+\/resolve$/.test(path)) {
      wire.resolved.push(path.split('/').at(-2)!);
      body = { ok: true, notification_id: 'notification-approval', decision: 'approve' };
    }
    else if (path.endsWith('/staging')) body = { conversation_id: CONVERSATION, version: 1, items: [], receipts: [] };
    else if (path.endsWith('/agents/engineer')) body = {
      agent_id: 'engineer', name: 'Engineer', default_agent_profile_id: 'developer',
      agent_profiles: { developer: { profile_id: 'developer' }, architect: { profile_id: 'architect', quick_switch: true, quick_switch_index: 1 } },
    };
    else if (path.endsWith('/conversations/resolve') && request.method() === 'POST') body = {
      conversation_id: CONVERSATION, agent_id: 'engineer', title: null, active_session_id: SESSION,
      status: 'active', agent_profile_id: 'developer', is_readonly_for_caller: false,
    };
    else if (path.endsWith(`/conversations/${CONVERSATION}`) && ++wire.detailReads <= failedDetailReads) {
      // The caller's access is read once per view; a flaky network loses that read.
      await route.fulfill({ status: 503, json: { detail: 'Service unavailable' } });
      return;
    }
    else if (path.endsWith(`/conversations/${CONVERSATION}`)) body = {
       conversation_id: CONVERSATION, agent_id: 'engineer', title: 'Synthetic maintenance chat', active_session_id: SESSION,
       status: 'active', agent_profile_id: 'developer', is_readonly_for_caller: false,
       ...(shape.task ? { conversation_state: {
         conversation_id: CONVERSATION, conversation_kind: 'task', linked_task_id: shape.task.id,
         task: { task_id: shape.task.id, title: shape.task.title, status: 'running' },
       } } : {}),
     };
    else if (path.endsWith('/timeline')) body = { schema_version: 2, projection_version: 'contract', scope: SCOPE, items: [], has_more_before: false, before_cursor: null, server_time: NOW };
    else if (['/sessions', '/models', '/interactions', '/todos', '/side-threads'].some(suffix => path.endsWith(suffix))) body = path.endsWith('/side-threads') ? { threads: [] } : [];
    await route.fulfill({ json: body });
  });
  await page.routeWebSocket('**/api/ws', ws => {
    wire.socket = ws;
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage(raw => {
      const frame = JSON.parse(String(raw)) as Record<string, unknown>;
      wire.frames.push(frame);
      if (frame.type === 'ping') ws.send(JSON.stringify({ type: 'pong' }));
    });
  });
  return wire;
}

const agent = {
  agent_id: 'engineer', name: 'Engineer', display_name: 'Engineer', agent_type: 'primary', status: 'active',
  default_agent_profile_id: 'developer', llm_config: { model: 'model-a', provider_id: 'provider-a' },
  capabilities: { memory_backend: 'none', guardrails_backend: 'none' },
  agent_profiles: { developer: { profile_id: 'developer' }, architect: { profile_id: 'architect', quick_switch: true, quick_switch_index: 1 } },
};

/** The app shell around the chat page. Registered after the conversation fixture, so these answers win. */
export async function mockShell(page: Page, workstreams: unknown[] = []): Promise<void> {
  const conversation = { conversation_id: CONVERSATION, agent_id: 'engineer', title: 'Synthetic maintenance chat',
    status: 'active', agent_profile_id: 'developer', context: { type: 'web', platform_data: {} }, created_at: NOW, updated_at: NOW };
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const path = new URL(route.request().url()).pathname;
    let body: unknown;
    if (path === '/api/health') body = { status: 'ok', services: {}, llm_available: true };
    else if (path === '/api/bootstrap-status') body = { has_users: true, needs_bootstrap: false };
    else if (path === '/api/v1/dashboard/navigation-summary') body = {
      chat_groups: [], dashboard: { total: 0, critical: 0, warning: 0, info: 0, truncated: false }, schedules: 0, tasks: 0,
    };
    else if (path === '/api/v1/inbox') body = { items: [], unread_count: 0, next_cursor: null };
    else if (path === '/api/v1/agents') body = [agent];
    else if (path === '/api/v1/projects') body = [];
    else if (path.endsWith('/sidebar')) body = {
      agents: [agent], agent_direct_chats: [], context_types: ['web'],
      conversations: { items: [conversation], next_cursor: null, has_more: false },
      background_work: { items: [], truncated: false },
    };
    else if (path === '/api/v1/conversations') body = { items: [conversation], next_cursor: null, has_more: false };
    else if (path === `/api/v1/conversations/${CONVERSATION}`) body = {
      ...conversation, active_session_id: SESSION, is_readonly_for_caller: false,
    };
    else if (path.endsWith('/snapshot/cache-only')) {
      // No server-cached copy: the page loads the snapshot.
      await route.fulfill({ status: 404, json: { detail: 'Not cached' } });
      return;
    }
    else if (path.endsWith('/activity-overview')) body = {
      schema_version: 2, detail: 'lightweight', projection_version: 'contract', scope: SCOPE, root_key: 'root',
      summary: { mutations: 0, commands: 0, changed_files: 0, artifacts: 0, deliverables: 0, additions: 0, deletions: 0, omitted_files: 0 },
      materialization: { state: 'live', completed_streams: 0, total_streams: 0, covered_events: 0, target_events: 0, failed_streams: 0, retry_after_ms: null },
      workstreams, recent: {}, recent_work: { commands: [], mutations: [], files: [], artifacts: [], deliverables: [] },
      graph_fingerprint: 'contract-empty', overview_revision: 'contract-empty', work_revision: 0, graph_revision: 0,
      graph_truncated: false, server_time: NOW,
    };
    else if (path.endsWith('/queue')) body = { messages: [], queued_count: 0 };
    else if (path.endsWith('/user-preferences') || path.includes('/ui-state')) body = {};
    else if (path.includes('/llm/providers')) body = [{ provider_id: 'provider-a', enabled: true }];
    if (body === undefined) await route.fallback();
    else await route.fulfill({ json: body });
  });
}
