/**
 * The chat surface contract on the full chat page: the conversation and checks of the window
 * and panel variants (chat-surface-contract.spec.ts) on the production route. Only the network
 * and the socket are fakes; expected values come from the synthetic server responses.
 */
import { expect, test, type Page } from '@playwright/test';
import {
  CHAT_INVENTORY, CONVERSATION, NOW, ROTATED_SESSION, SCOPE, SESSION, chatInventory, expectCaretAtPlaceholder,
  expectTranscriptUnderHeader, message, mockConversation,
} from './chat-surface-contract-fixture';

test.use({ serviceWorkers: 'block', viewport: { width: 1440, height: 900 } });

const agent = {
  agent_id: 'engineer', name: 'Engineer', display_name: 'Engineer', agent_type: 'primary', status: 'active',
  default_agent_profile_id: 'developer', llm_config: { model: 'model-a', provider_id: 'provider-a' },
  capabilities: { memory_backend: 'none', guardrails_backend: 'none' },
  agent_profiles: { developer: { profile_id: 'developer' }, architect: { profile_id: 'architect', quick_switch: true, quick_switch_index: 1 } },
};

const DELEGATE_SESSION = 'session-delegate';
const MANAGED_CONVERSATION = 'managed-conversation';
const MANAGED_SESSION = 'session-managed';
const node = { root_key: 'root', current: true, superseded: false, agent_id: 'engineer', ordinal: 1 };
/** The conversation's work tree: its root session, a delegate and a managed conversation. */
const TREE = [
  { ...node, key: 'root', kind: 'root', edge_kind: 'root', ordinal: 0, session_id: SESSION, event_store_session_id: SESSION,
    conversation_id: CONVERSATION, title: 'Synthetic maintenance chat', status: 'active', backing_session_ids: [SESSION] },
  { ...node, key: 'delegate', parent_key: 'root', kind: 'delegate', edge_kind: 'delegate', session_id: DELEGATE_SESSION,
    event_store_session_id: DELEGATE_SESSION, conversation_id: CONVERSATION, title: 'Review delegate', status: 'completed' },
  { ...node, key: 'managed', parent_key: 'root', kind: 'managed', edge_kind: 'managed_conversation', ordinal: 2,
    session_id: MANAGED_SESSION, event_store_session_id: MANAGED_SESSION, conversation_id: MANAGED_CONVERSATION,
    link_id: 'link-managed', title: 'Managed review', status: 'active' },
];

/** The nested timelines: each answers its own scope, so the opened transcript proves which one loaded. */
async function mockNested(page: Page): Promise<void> {
  const scopes: Record<string, { key: string; kind: string; conversation_id: string; session_id?: string }> = {
    [`/api/v1/chat/v2/sessions/${DELEGATE_SESSION}`]: { key: `session:${DELEGATE_SESSION}`, kind: 'session', session_id: DELEGATE_SESSION, conversation_id: CONVERSATION },
    [`/api/v1/chat/v2/conversations/${MANAGED_CONVERSATION}`]: { key: `conversation:${MANAGED_CONVERSATION}`, kind: 'conversation', conversation_id: MANAGED_CONVERSATION },
  };
  await page.route(url => Object.keys(scopes).some(prefix => url.pathname.startsWith(prefix))
    || url.pathname === `/api/v1/conversations/${MANAGED_CONVERSATION}`, async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === `/api/v1/conversations/${MANAGED_CONVERSATION}`) {
      await route.fulfill({ json: {
        conversation_id: MANAGED_CONVERSATION, agent_id: 'engineer', title: 'Managed review', status: 'active',
        active_session_id: MANAGED_SESSION, has_active_turn: false,
        managed_agent: { channel: 'agent_work', conversation_state: 'open', turn_state: 'idle', controller_conversation_id: CONVERSATION },
      } });
      return;
    }
    const prefix = Object.keys(scopes).find(candidate => path.startsWith(candidate))!;
    const scope = scopes[prefix];
    const label = scope.kind === 'session' ? 'Delegate synthetic finding' : 'Managed synthetic finding';
    const base = { schema_version: 2, projection_version: 'contract', scope, conversation_id: scope.conversation_id, server_time: NOW };
    let body: unknown;
    if (path.endsWith('/snapshot')) body = {
      ...base, conversation: { conversation_id: scope.conversation_id, agent_id: 'engineer', status: 'active' },
      timeline: { items: [message(1, label)], has_more_before: false, before_cursor: null },
      state: { state_version: 1, snapshot_generated_at: NOW, capabilities: [], active_turn: {}, pending: {}, active_session: {}, task: null },
      queue: { messages: [], queued_count: 0 }, runtime: null, cursor: `cursor:${scope.key}:1`,
    };
    else if (path.endsWith('/sync')) body = {
      ...base, cursor_before: `cursor:${scope.key}:1`, cursor_after: `cursor:${scope.key}:1`, ops: [], runtime: null,
      reset_required: false, has_more: false,
    };
    else if (path.endsWith('/timeline')) body = { ...base, items: [], has_more_before: false, before_cursor: null };
    if (body === undefined) await route.fallback();
    else await route.fulfill({ json: body });
  });
}

/** The app shell around the chat page. Registered after the conversation fixture, so these answers win. */
async function mockShell(page: Page, workstreams: unknown[] = []): Promise<void> {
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

test('the page sends once, streams, shows the session profile, compaction and an approval on one subscription', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const wire = await mockConversation(page);
  await mockShell(page);
  await page.goto(`/chat/${CONVERSATION}`);

  await expect(page.getByText('Earlier synthetic reply')).toBeVisible();
  await expect(page.getByText('Reducing conversation history before the next response.')).toBeVisible();
  // The conversation is pinned to developer; its active session runs architect.
  await expect(page.getByTitle('Profile: architect')).toBeVisible();

  const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
  await composer.fill('Status update');
  await page.getByRole('button', { name: /^send/i }).click();
  await expect.poll(() => wire.sent.map(payload => payload.content)).toEqual(['Status update']);
  await expect(composer).toHaveValue('');

  await expect.poll(() => Boolean(wire.socket)).toBe(true);
  wire.socket!.send(JSON.stringify({
    type: 'chat_v2_frame', schema_version: 2, projection_version: 'contract', scope: SCOPE, conversation_id: CONVERSATION,
    cursor_before: `cursor:${SCOPE.key}:1`, cursor_after: `cursor:${SCOPE.key}:2`, runtime: null, server_time: NOW,
    ops: [{ op: 'upsert_item', item: message(9, 'Live synthetic reply') }],
  }));
  await expect(page.getByText('Live synthetic reply')).toBeVisible();

  await page.getByRole('button', { name: 'Approve' }).click();
  await expect.poll(() => wire.resolved).toEqual(['notification-approval']);
  expect(wire.sent).toHaveLength(1);

  // Compaction rotates the conversation to a session that runs the pinned profile.
  wire.activeSession = ROTATED_SESSION;
  wire.socket!.send(JSON.stringify({
    type: 'session_compacted', conversation_id: CONVERSATION, session_id: ROTATED_SESSION, previous_session_id: SESSION,
    summary_preview: '', method: 'idle_checkpoint', turns_compacted: 1,
  }));
  await expect(page.getByTitle('Profile: developer')).toBeVisible();
  await expect(page.getByTitle('Profile: architect')).toHaveCount(0);

  const subscribes = wire.frames.filter(frame => frame.type === 'chat_v2_subscribe'
    && (frame.scope as { key?: string } | undefined)?.key === SCOPE.key);
  expect(subscribes).toHaveLength(1);
  expect(errors).toEqual([]);
});

test('the page opens a delegate and a managed conversation from its inspector and returns, on one subscription', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const wire = await mockConversation(page);
  await mockShell(page, TREE);
  await mockNested(page);
  await page.goto(`/chat/${CONVERSATION}`);
  await expect(page.getByText('Earlier synthetic reply')).toBeVisible();

  // The window's inspector: the same tabs and the conversation's work tree.
  await page.getByRole('button', { name: 'Toggle session details' }).first().click();
  const inspector = page.locator('#conversation-info-drawer');
  for (const tab of ['Overview', 'Work', 'Session']) {
    await expect(inspector.getByRole('tab', { name: tab, exact: true })).toBeVisible();
  }
  const expand = inspector.getByRole('button', { name: 'Expand Synthetic maintenance chat', exact: true });
  await expect(inspector.getByRole('button', { name: 'View session Synthetic maintenance chat', exact: true })).toBeVisible();
  if (await expand.count()) await expand.click();
  await inspector.getByRole('button', { name: 'View session Review delegate', exact: true }).click();

  const opened = page.getByTestId('child-chat-view');
  await expect(opened.locator(`[data-scope-key="session:${DELEGATE_SESSION}"]`)).toBeVisible();
  await expect(opened.getByText('Delegate synthetic finding')).toBeVisible();
  await expect(page.getByTestId('child-header')).toContainText('Review delegate');
  // A pinned inspector stays open and follows the opened session.
  await expect(inspector.getByTestId('child-sidebar-metadata')).toContainText('Review delegate');
  await page.getByRole('link', { name: 'Back to parent conversation', exact: true }).click();
  await expect(opened).toHaveCount(0);
  await expect(page.getByText('Earlier synthetic reply')).toBeVisible();
  await expect(inspector.getByTestId('conversation-sidebar-metadata')).toBeVisible();

  if (await expand.count()) await expand.click();
  await inspector.getByRole('button', { name: 'View session Managed review', exact: true }).click();
  await expect(opened.locator(`[data-scope-key="conversation:${MANAGED_CONVERSATION}"]`)).toBeVisible();
  await expect(opened.getByText('Managed synthetic finding')).toBeVisible();
  await expect(page.getByTestId('child-footer').getByTestId('managed-conversation-controls')).toBeVisible();
  await page.getByRole('link', { name: 'Back to parent conversation', exact: true }).click();
  await expect(opened).toHaveCount(0);
  await expect(page.getByText('Earlier synthetic reply')).toBeVisible();

  const subscribesFor = (key: string) => wire.frames.filter(frame => frame.type === 'chat_v2_subscribe'
    && (frame.scope as { key?: string } | undefined)?.key === key);
  // The conversation stays subscribed while its sessions open; each opened timeline subscribes once.
  expect(subscribesFor(SCOPE.key)).toHaveLength(1);
  expect(subscribesFor(`session:${DELEGATE_SESSION}`)).toHaveLength(1);
  expect(subscribesFor(`conversation:${MANAGED_CONVERSATION}`)).toHaveLength(1);
  expect(errors).toEqual([]);
});

const pendingBase = {
  status: 'pending', session_id: SESSION, task_id: null, step_name: null, step_run_id: null, resolution: null,
  // Asked just now: an approval expires five minutes after it is asked.
  resolved_at: null, conversation_id: CONVERSATION, created_at: new Date().toISOString(),
};
/** A question, an approval and a credential request waiting in the conversation. */
const PENDING = [
  { ...pendingBase, notification_id: 'notification-question', notification_type: 'step_question',
    payload: { questions: [{ id: 'window', question: 'Which maintenance window?', multiple: false, allow_custom: false,
      options: [{ id: 'tonight', label: 'Tonight' }, { id: 'weekend', label: 'Weekend' }] }] } },
  { ...pendingBase, notification_id: 'notification-approval', notification_type: 'escalation',
    payload: { tool_name: 'deploy_service', arguments_display: { environment: 'staging' },
      reasoning: 'Deployment changes external state.', risk: 'Service interruption', timeout_seconds: 300 } },
  { ...pendingBase, notification_id: 'notification-credential', notification_type: 'credential_request',
    payload: { credential_id: 'synthetic-token', kind: 'token', label: 'Synthetic service token', required_fields: ['token'] } },
];

test('the page answers a question, an approval and a credential once each in the shared pending panel', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const wire = await mockConversation(page);
  await mockShell(page);
  const decisions: Array<{ id: string; body: Record<string, unknown> }> = [];
  let releaseDecision = () => {};
  await page.route(url => url.pathname.endsWith('/notifications') || /\/notifications\/[^/]+\/resolve$/.test(url.pathname), async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/notifications')) {
      await route.fulfill({ json: PENDING.filter(item => !decisions.some(decision => decision.id === item.notification_id)) });
      return;
    }
    const id = path.split('/').at(-2)!;
    decisions.push({ id, body: route.request().postDataJSON() as Record<string, unknown> });
    // A slow answer: a second click while it is in flight must not send it again.
    await new Promise<void>(resolve => { releaseDecision = resolve; });
    await route.fulfill({ json: { ok: true, notification_id: id } });
  });
  await page.goto(`/chat/${CONVERSATION}`);
  const panel = page.getByTestId('page-pending-interactions');
  await expect(panel.getByText('Which maintenance window?')).toBeVisible();

  /** Click twice while the answer is in flight, then let the server answer. */
  async function decideTwice(button: string, shown: string): Promise<void> {
    const sent = decisions.length;
    await panel.getByRole('button', { name: button, exact: true }).click();
    await expect.poll(() => decisions.length).toBe(sent + 1);
    await panel.getByRole('button', { name: button, exact: true }).click({ force: true, timeout: 1_000 }).catch(() => undefined);
    releaseDecision();
    await expect(panel.getByText(shown)).toHaveCount(0);
  }
  await panel.getByLabel('Tonight').check();
  await decideTwice('Send response', 'Which maintenance window?');
  await decideTwice('Approve', 'Deployment changes external state.');
  await panel.getByLabel('token').fill('synthetic-secret-value');
  await decideTwice('Save and resume', 'Synthetic service token');

  expect(decisions.map(decision => decision.id))
    .toEqual(['notification-question', 'notification-approval', 'notification-credential']);
  expect(decisions.find(decision => decision.id === 'notification-approval')!.body).toMatchObject({ decision: 'approve' });
  expect(decisions.find(decision => decision.id === 'notification-credential')!.body).toMatchObject({
    decision: 'approve', credential: { credential_id: 'synthetic-token', payload: { token: 'synthetic-secret-value' } },
  });
  // Answers never go out as chat messages.
  expect(wire.sent).toEqual([]);
  expect(errors).toEqual([]);
});

test('the page sends a message with an attachment through the shared composer, its caret where its placeholder starts', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const wire = await mockConversation(page);
  await mockShell(page);
  await page.route('**/api/v1/artifacts/upload/limits', route => route.fulfill({ json: {
    max_upload_bytes: 1_000_000, max_attachments_per_message: 10,
  } }));
  await page.route('**/api/v1/artifacts/upload', route => route.fulfill({ json: {
    artifact_id: 'att_synthetic_notes', filename: 'notes.txt', kind: 'file', mime_type: 'text/plain', size_bytes: 15,
  } }));
  await page.goto(`/chat/${CONVERSATION}`);
  await expect(page.getByText('Earlier synthetic reply')).toBeVisible();

  const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
  await expectCaretAtPlaceholder(composer);
  await page.locator('label[aria-label="Attach files"] input[type="file"]').setInputFiles({
    name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('Synthetic notes'),
  });
  await expect(page.getByText('notes.txt', { exact: true })).toBeVisible();
  await composer.fill('Please read the notes');
  await page.getByRole('button', { name: /^send/i }).click();
  await expect.poll(() => wire.sent.length).toBe(1);
  expect(wire.sent[0]).toMatchObject({ content: 'Please read the notes', attachments: [{ artifact_id: 'att_synthetic_notes' }] });
  await expect(composer).toHaveValue('');
  await expect(page.getByRole('button', { name: /remove notes\.txt/i })).toHaveCount(0);
  expect(errors).toEqual([]);
});

for (const [device, viewport] of [['desktop', { width: 1440, height: 900 }], ['phone', { width: 390, height: 844 }]] as const) {
  test(`the page offers every chat's header actions, menu, composer and reply actions, ${device}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await mockConversation(page);
    await mockShell(page);
    await page.goto(`/chat/${CONVERSATION}`);
    const chat = page.getByTestId('chat-main');
    await expect(chat.getByText('Earlier synthetic reply')).toBeVisible();
    await expectTranscriptUnderHeader(page, chat);
    expect(await chatInventory(page, chat, 'Earlier synthetic reply')).toEqual(CHAT_INVENTORY[device]);
  });
}

test('the page queues a message behind the running turn and shows it in the queue', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const wire = await mockConversation(page, 1, 0, { runningTurn: true });
  await mockShell(page);
  await page.route(url => /\/chat\/v2\/conversations\/[^/]+\/messages\/[^/]+$/.test(url.pathname), async route => {
    if (route.request().method() !== 'PUT') return route.fallback();
    const payload = route.request().postDataJSON() as Record<string, unknown>;
    wire.sent.push(payload);
    await route.fulfill({ json: {
      status: 'queued', client_txn_id: payload.client_txn_id ?? payload.client_message_id, client_message_id: payload.client_message_id,
      conversation_id: CONVERSATION, message_id: null, queue_id: 'queue-synthetic', cursor: `cursor:${SCOPE.key}:1`, server_time: NOW,
    } });
  });
  await page.goto(`/chat/${CONVERSATION}`);
  await expect(page.getByText('Earlier synthetic reply')).toBeVisible();

  const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
  await composer.fill('After this turn, check the logs');
  await page.getByRole('button', { name: 'Queue message' }).click();
  await expect.poll(() => wire.sent.map(payload => payload.content)).toEqual(['After this turn, check the logs']);
  await expect(composer).toHaveValue('');
  await expect.poll(() => Boolean(wire.socket)).toBe(true);
  wire.socket!.send(JSON.stringify({
    type: 'chat_v2_frame', schema_version: 2, projection_version: 'contract', scope: SCOPE, conversation_id: CONVERSATION,
    cursor_before: `cursor:${SCOPE.key}:1`, cursor_after: `cursor:${SCOPE.key}:2`, runtime: null, server_time: NOW,
    ops: [{ op: 'replace_queue', queue: { queued_count: 1, messages: [{
      queue_id: 'queue-synthetic', client_message_id: wire.sent[0].client_message_id, content: 'After this turn, check the logs',
      attachments: [], status: 'queued', can_edit: true, position: 1, created_at: NOW,
    }] } }],
  }));
  await expect(page.getByRole('button', { name: /^Delete queued message: After this turn, check the logs/ })).toBeVisible();
  expect(wire.sent).toHaveLength(1);
  expect(errors).toEqual([]);
});

test('the page pages older history in through the shared timeline', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const wire = await mockConversation(page, 1, 0, { olderCursor: 'before:page-1' });
  await mockShell(page);
  const olderReads: string[] = [];
  await page.route(url => url.pathname.endsWith('/timeline'), async route => {
    const before = new URL(route.request().url()).searchParams.get('before') ?? '';
    olderReads.push(before);
    const first = before === 'before:page-1';
    await route.fulfill({ json: {
      schema_version: 2, projection_version: 'contract', scope: SCOPE, server_time: NOW,
      items: [{ ...message(first ? 0 : -1, first ? 'Older synthetic reply' : 'Oldest synthetic reply'),
        sort_key: `0000:${first ? '0000000002' : '0000000001'}:0000:message` }],
      has_more_before: first, before_cursor: first ? 'before:page-2' : null,
    } });
  });
  await page.goto(`/chat/${CONVERSATION}`);
  await expect(page.getByText('Earlier synthetic reply')).toBeVisible();
  // A short conversation fills the screen: both older pages come in, then the history ends.
  await expect(page.getByText('Older synthetic reply')).toBeVisible();
  await expect(page.getByText('Oldest synthetic reply')).toBeVisible();
  expect(olderReads).toEqual(['before:page-1', 'before:page-2']);
  const subscribes = wire.frames.filter(frame => frame.type === 'chat_v2_subscribe'
    && (frame.scope as { key?: string } | undefined)?.key === SCOPE.key);
  expect(subscribes).toHaveLength(1);
  expect(errors).toEqual([]);
});

test('the page shows a queued message in the shared list and reloads the conversation when deleting it fails', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const wire = await mockConversation(page);
  await mockShell(page);
  wire.queue = [{
    queue_id: 'queue-1', client_message_id: 'client-1', content: 'Queued synthetic message',
    attachments: [], created_at: NOW, position: 1, can_edit: true,
  }];
  await page.route(url => url.pathname.endsWith('/queue'), route => route.fulfill({ json: { messages: wire.queue, queued_count: wire.queue.length } }));
  await page.route(url => /\/chat\/v2\/conversations\/[^/]+\/queue\/[^/]+$/.test(url.pathname), route => route.fulfill({
    status: 404, json: { detail: 'Queued message not found.' },
  }));
  let snapshotReads = 0;
  page.on('request', request => { if (request.url().endsWith(`/chat/v2/conversations/${CONVERSATION}/snapshot`)) snapshotReads += 1; });
  await page.goto(`/chat/${CONVERSATION}`);
  const queue = page.getByRole('region', { name: 'Queued messages' });
  await expect(queue.getByText('Queued synthetic message')).toBeVisible();

  const before = snapshotReads;
  await queue.getByRole('button', { name: /^Delete queued message:/ }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Delete', exact: true }).click();
  await expect(queue.getByRole('alert')).toContainText('Queued message not found.');
  await expect.poll(() => snapshotReads).toBeGreaterThan(before);
  expect(errors).toEqual([]);
});
