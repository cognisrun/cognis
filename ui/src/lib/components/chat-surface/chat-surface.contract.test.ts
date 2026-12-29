/**
 * The chat surface contract: the same behaviour checks run against every
 * variant. Expected values come from the fixture's server responses, never
 * from the component. Only the network and the socket are fakes.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { readable } from 'svelte/store';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  ChatRealtimeFrame,
  ChatSnapshot,
  ChatSyncResponse,
  SendMessageV2Request,
  SendMessageV2Response,
  TimelineItem,
  TimelineScope,
} from '$lib/chat-v2/types';
import type { Agent, BackgroundWorkItem, Notification, RuntimeSelection } from '$lib/types/api';
import { loginFixtureAccount } from '../../../test/verified-account';
import { auth } from '$lib/stores/auth';
import { createIndexedDbChatV2Outbox } from '$lib/chat-v2/outbox';
import { clearActivityOverview } from '$lib/activityOverviewCache';
import { loadOngoingWorkDrawerBody } from '$lib/components/timeline/TimelineOngoingWorkDrawer.svelte';
import type { SurfaceVariant } from './features';

const net = vi.hoisted(() => ({
  snapshot: vi.fn(),
  sync: vi.fn(),
  timeline: vi.fn(),
  sendMessage: vi.fn(),
  activityOverview: vi.fn(),
  upload: vi.fn(),
  signedUrl: vi.fn(),
  detail: vi.fn(),
  agent: vi.fn(),
  intarisDetail: vi.fn(),
  sessionDetail: vi.fn(),
  notifications: vi.fn(),
  resolve: vi.fn(),
  slashCommandSuggestions: vi.fn(),
}));
/** The socket: every listener and every wire subscription the surfaces made. */
const socket = vi.hoisted(() => {
  const listeners = new Set<(event: unknown) => void>();
  return {
    listeners,
    emit: (event: unknown) => { for (const listener of [...listeners]) listener(event); },
    subscribe: (listener: (event: unknown) => void) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    acquireChatV2: (() => {}) as (scope: { key: string }, cursor: string) => void,
    releaseChatV2: (() => {}) as (key: string) => void,
  };
});
const chatWork = vi.hoisted(() => ({ items: [] as unknown[] }));

vi.mock('$lib/chat-v2/api', () => ({ chatV2Api: {
  snapshot: net.snapshot, sync: net.sync, timeline: net.timeline, sendMessage: net.sendMessage,
  activityOverview: net.activityOverview,
},
// The conversation's side threads: none.
request: async (path: string) => {
  if (path.endsWith('/side-threads')) return { threads: [] };
  throw new Error(`unexpected request ${path}`);
} }));
vi.mock('$lib/ws/client', () => {
  const state = { subscribe: (run: (value: unknown) => void) => { run({ status: 'connected', attempts: 0, lastError: null }); return () => undefined; } };
  return {
    wsClient: {
      subscribe: socket.subscribe,
      acquireChatV2: (scope: { key: string }, cursor: string) => socket.acquireChatV2(scope, cursor),
      updateChatV2Cursor: () => undefined,
      releaseChatV2: (key: string) => socket.releaseChatV2(key),
      consumeCatchUp: () => null,
      reconnectNow: () => undefined,
      state,
    },
    wsState: state,
  };
});
vi.mock('$lib/api/client', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/api/client')>(),
  api: {
    agents: { detail: net.agent },
    notifications: { list: net.notifications, resolve: net.resolve },
    sessions: { intarisDetail: net.intarisDetail, detail: net.sessionDetail },
    conversations: {
      detail: net.detail,
      sessions: vi.fn(async () => []),
      slashCommandSuggestions: net.slashCommandSuggestions,
      backgroundWork: vi.fn(async () => ({ background_work_changed: true, background_work: { items: [], truncated: false } })),
    },
    artifacts: { upload: net.upload, signedUrl: net.signedUrl },
  },
}));
// Tasks and managed conversations a chat started come from the work store.
vi.mock('$lib/stores/chatWork', () => ({
  chatTaskWork: readable<BackgroundWorkItem[]>([], (set) => { set(chatWork.items as BackgroundWorkItem[]); }),
}));
vi.mock('$lib/feedback/api', async (importOriginal) => {
  const original = await importOriginal<typeof import('$lib/feedback/api')>();
  return { ...original, feedbackApi: { ...original.feedbackApi,
    staging: vi.fn(async (conversation_id: string) => ({ conversation_id, version: 1, items: [], receipts: [] })),
  } };
});
// Every view of one account shares the conversation's controller and timeline.
vi.mock('$lib/offline/cache', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/offline/cache')>(),
  offlineCache: {
    currentOwner: 'surface-contract@cognis.test',
    onOwnerChange: () => () => undefined,
    get: async () => null,
    put: async () => true,
  },
}));
vi.mock('$lib/chat-v2/attachment-uploads', async (importOriginal) => {
  const original = await importOriginal<typeof import('$lib/chat-v2/attachment-uploads')>();
  return { ...original, attachmentUploads: new original.AttachmentUploadManager(undefined, blob => net.upload(blob)) };
});

import ChatSurface from './ChatSurface.svelte';
import ChatPanel from './ChatPanel.svelte';
import { clearTimelineMemory } from '$lib/chat-v2/timeline-controller.svelte';

const CONVERSATION = 'conv-contract';
const SESSION = 'session-contract';

const agent = {
  agent_id: 'engineer', name: 'Engineer', default_agent_profile_id: 'developer',
  agent_profiles: {
    developer: { profile_id: 'developer' },
    architect: { profile_id: 'architect', quick_switch: true, quick_switch_index: 1 },
  },
} as unknown as Agent;

function runtime(profileId: string): RuntimeSelection {
  return {
    revision: 1, profile_id: profileId, profile_source: 'session',
    model: 'model-a', provider_id: 'provider-a', model_source: 'agent_profile',
    reasoning_effort: 'high', reasoning_effort_source: 'agent_profile',
    fast_mode: null, fast_mode_source: 'provider_default',
  };
}

const compaction = {
  id: 'compaction:session-earlier', kind: 'compaction', sort_key: '0001:0000000003:0000:compaction',
  source_refs: [{ source: 'intaris', session_id: SESSION, event_seq: 3, event_type: 'compaction_summary' }],
  created_at: '2026-08-01T00:00:00Z', status: 'running', stable: false, session_id: SESSION,
  previous_session_id: 'session-earlier', summary_preview: '', method: 'idle_checkpoint', turns_compacted: 0,
  trigger: 'pre_turn_auto', reason: 'context_pressure', effective_usage_percentage: 87,
} as unknown as TimelineItem;

let items: TimelineItem[] = [];

function snapshot(scope: TimelineScope): ChatSnapshot {
  const conversationId = scope.conversation_id ?? scope.key;
  return {
    schema_version: 2, projection_version: 'contract', scope,
    conversation: {
      conversation_id: conversationId, agent_id: agent.agent_id, status: 'active',
      active_session_id: SESSION, agent_profile_id: 'developer',
    },
    timeline: { items: scope.kind === 'conversation' || scope.session_id === SESSION ? items : [], has_more_before: false, before_cursor: null },
    state: {
      state_version: 1, snapshot_generated_at: '2026-08-01T00:00:00Z', capabilities: [],
      active_turn: {}, pending: {}, active_session: {}, task: null,
    },
    queue: { messages: [], queued_count: 0 },
    runtime: {
      runtime_epoch: 'epoch-1', runtime_revision: 0, generated_at: '2026-08-01T00:00:00Z',
      has_active_turn: false, active_turn: null, volatile_items: [],
    },
    cursor: `cursor:${scope.key}:1`, server_time: '2026-08-01T00:00:00Z',
  } as ChatSnapshot;
}

function syncResponse(scope: TimelineScope, cursor: string): ChatSyncResponse {
  return {
    schema_version: 2, projection_version: 'contract', scope, conversation_id: scope.conversation_id ?? scope.key,
    cursor_before: cursor, cursor_after: cursor, ops: [], runtime: null,
    reset_required: false, reset_reason: null, has_more: false, server_time: '2026-08-01T00:00:01Z',
  };
}

function admission(conversationId: string, clientTxnId: string, payload: SendMessageV2Request): SendMessageV2Response {
  return {
    status: 'accepted', client_txn_id: clientTxnId, client_message_id: payload.client_message_id,
    conversation_id: conversationId, message_id: 'message-1', queue_id: null,
    cursor: `cursor:conversation:${conversationId}:1`, server_time: '2026-08-01T00:00:01Z',
  };
}

function escalation(): Notification {
  return {
    notification_id: 'notification-approval', notification_type: 'escalation', status: 'pending',
    session_id: SESSION, task_id: null, step_name: null, step_run_id: null, resolution: null, resolved_at: null,
    conversation_id: CONVERSATION, created_at: new Date().toISOString(),
    payload: { tool_name: 'deploy_service', arguments_display: { environment: 'staging' },
      reasoning: 'Deployment changes external state.', risk: 'Service interruption', timeout_seconds: 300 },
  } as Notification;
}

function work(kind: BackgroundWorkItem['kind'], fields: Partial<BackgroundWorkItem>): BackgroundWorkItem {
  return { kind, work_id: `${kind}:${fields.title}`, actions: [], controller_conversation_id: CONVERSATION,
    title: kind, agent_id: agent.agent_id, status: 'running', todos: [], ...fields };
}

function mount(variant: SurfaceVariant, props: Record<string, unknown> = {}) {
  return render(ChatSurface, { variant, conversationId: CONVERSATION, ...props });
}

beforeAll(async () => {
  await loadOngoingWorkDrawerBody();
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});
beforeEach(loginFixtureAccount);
beforeEach(() => {
  localStorage.clear();
  items = [];
  chatWork.items = [];
  socket.acquireChatV2 = vi.fn();
  socket.releaseChatV2 = vi.fn();
  net.snapshot.mockImplementation(async (scope: TimelineScope) => snapshot(scope));
  net.sync.mockImplementation(async (scope: TimelineScope, cursor: string) => syncResponse(scope, cursor));
  net.timeline.mockResolvedValue({ items: [], has_more_before: false, before_cursor: null });
  net.sendMessage.mockImplementation(async (conversationId: string, clientTxnId: string, payload: SendMessageV2Request) =>
    admission(conversationId, clientTxnId, payload));
  // A delegate outside the loaded work tree is opened under its owning conversation, read from its session.
  net.sessionDetail.mockImplementation(async (sessionId: string) => ({
    session_id: sessionId, conversation_id: 'conv-contract', agent_id: 'engineer', status: 'completed',
    delegation_mode: 'delegate', delegation_task: 'Review delegate',
  }));
  net.activityOverview.mockImplementation(async (scope: TimelineScope) => ({
    scope, workstreams: [], summary: { mutations: 0, commands: 0, changed_files: 0, artifacts: 0 }, recent: {},
  }));
  net.detail.mockImplementation(async (id: string) => ({
    conversation_id: id, agent_id: agent.agent_id, active_session_id: SESSION, status: 'active',
    agent_profile_id: 'developer', is_readonly_for_caller: false,
  }));
  net.agent.mockResolvedValue(agent);
  net.intarisDetail.mockResolvedValue({ runtime_selection: runtime('architect') });
  net.notifications.mockResolvedValue([]);
  net.resolve.mockResolvedValue({});
  net.slashCommandSuggestions.mockResolvedValue({ items: [] });
  net.upload.mockResolvedValue({ artifact_id: 'artifact-pasted', filename: 'pasted.png', mime_type: 'image/png', size_bytes: 5 });
  net.signedUrl.mockResolvedValue({ url: 'https://example.test/pasted.png' });
});
afterEach(async () => {
  cleanup();
  clearTimelineMemory();
  clearActivityOverview();
  vi.clearAllMocks();
  await auth.clear();
});

describe.each<SurfaceVariant>(['window', 'panel'])('ChatSurface contract: %s', (variant) => {
  it('sends a message and clears the composer once the server admits it', async () => {
    const onSent = vi.fn();
    mount(variant, { onSent });
    const composer = await screen.findByRole('textbox', { name: /message/i });
    await fireEvent.input(composer, { target: { value: 'Status update' } });
    await fireEvent.click(screen.getByRole('button', { name: /^send/i }));

    await waitFor(() => expect(net.sendMessage).toHaveBeenCalledWith(
      CONVERSATION, expect.any(String), expect.objectContaining({ content: 'Status update' }),
    ));
    await waitFor(() => expect(composer).toHaveValue(''));
    await waitFor(() => expect(onSent).toHaveBeenCalledOnce());
  });

  it('keeps a send the network refused in the durable outbox', async () => {
    net.sendMessage.mockRejectedValue(new Error('Controller unavailable'));
    mount(variant);
    const composer = await screen.findByRole('textbox', { name: /message/i });
    await fireEvent.input(composer, { target: { value: 'Keep this' } });
    await fireEvent.click(screen.getByRole('button', { name: /^send/i }));

    expect(await screen.findByText('Message saved. It will be sent automatically when the connection recovers.')).toBeVisible();
    const [, clientTxnId, payload] = net.sendMessage.mock.calls[0] as [string, string, SendMessageV2Request];
    const rows = (await createIndexedDbChatV2Outbox().list(CONVERSATION))
      .filter(row => row.client_message_id === payload.client_message_id);
    expect(rows).toEqual([expect.objectContaining({ content: 'Keep this', client_txn_id: clientTxnId })]);
  });

  it('sends a pasted attachment', async () => {
    mount(variant);
    const composer = await screen.findByRole('textbox', { name: /message/i });
    const file = new File(['image'], 'pasted.png', { type: 'image/png' });
    await fireEvent.paste(composer, { clipboardData: { files: [file], items: [] } as unknown as DataTransfer });
    expect(await screen.findByRole('img', { name: 'pasted.png' })).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: /^send/i }));

    await waitFor(() => expect(net.sendMessage).toHaveBeenCalledWith(CONVERSATION, expect.any(String),
      expect.objectContaining({ attachments: [expect.objectContaining({ artifact_id: 'artifact-pasted' })] })));
  });

  it('shows a row the socket delivers live', async () => {
    mount(variant);
    const scope = { key: `conversation:${CONVERSATION}`, kind: 'conversation', conversation_id: CONVERSATION };
    await waitFor(() => expect(socket.acquireChatV2).toHaveBeenCalledWith(expect.objectContaining({ key: scope.key }), `cursor:${scope.key}:1`));
    socket.emit({
      type: 'chat_v2_frame', schema_version: 2, projection_version: 'contract', scope, conversation_id: CONVERSATION,
      cursor_before: `cursor:${scope.key}:1`, cursor_after: `cursor:${scope.key}:2`, runtime: null, server_time: '',
      ops: [{ op: 'upsert_item', item: {
        id: 'live-row', kind: 'message', role: 'assistant', message_id: 'live-row', content: 'Live reply',
        sort_key: '0001', source_refs: [], stable: true, status: 'complete', attachments: [], partial: false,
      } }],
    } as unknown as ChatRealtimeFrame);

    expect(await screen.findByText('Live reply')).toBeVisible();
  });

  it('shows the profile the active session runs on, with no host data', async () => {
    mount(variant);
    // The conversation is pinned to developer; the session's runtime runs architect.
    expect(await screen.findByTitle('Profile: architect')).toBeInTheDocument();
    expect(net.intarisDetail.mock.calls.map(([sessionId]) => sessionId)).toEqual([SESSION]);
  });

  it('shows a compaction notice from the timeline', async () => {
    items = [compaction];
    mount(variant);
    expect(await screen.findByText('Reducing conversation history before the next response.')).toBeVisible();
  });

  it('shows an approval for the conversation and resolves it once', async () => {
    net.notifications.mockResolvedValue([escalation()]);
    mount(variant);
    await fireEvent.click(await screen.findByRole('button', { name: 'Approve' }));

    await waitFor(() => expect(net.resolve).toHaveBeenCalledOnce());
    expect(net.resolve.mock.calls[0][0]).toBe('notification-approval');
  });

  it('lists managed conversations and delegates in Ongoing work and opens a delegate in place', async () => {
    chatWork.items = [
      work('managed_conversation', { title: 'Phase worker', target_conversation_id: 'conv-worker' }),
      work('delegated_session', { title: 'Review delegate', session_id: 'session-delegate' }),
      // Another chat's work stays out of this one.
      work('managed_conversation', { title: 'Elsewhere', target_conversation_id: 'conv-x', controller_conversation_id: 'conv-other' }),
    ];
    mount(variant);
    const drawer = await screen.findByRole('button', { name: /Ongoing work/ });
    expect(drawer).toHaveTextContent('2 running');
    await fireEvent.click(drawer);
    const sessions = within(await screen.findByRole('region', { name: 'Agent sessions' }));
    expect(sessions.getByRole('link', { name: 'Phase worker' })).toHaveAttribute('href', '/chat/conv-worker');
    expect(sessions.queryByText('Elsewhere')).toBeNull();

    await fireEvent.click(sessions.getByRole('button', { name: 'Review delegate' }));
    const header = await screen.findByTestId('child-header');
    expect(header).toHaveTextContent('Review delegate');
    // A child is read-only; the parent link returns to the conversation and its composer.
    expect(screen.queryByRole('textbox', { name: /message/i })).toBeNull();
    await fireEvent.click(within(header).getByRole('link'));
    await waitFor(() => expect(screen.queryByTestId('child-header')).toBeNull());
    expect(await screen.findByRole('textbox', { name: /message/i })).toBeInTheDocument();
  });

  it('offers no composer until the caller may write, and none when access cannot be read', async () => {
    let confirm!: () => void;
    net.detail.mockImplementationOnce((id: string) => new Promise((resolve) => {
      confirm = () => resolve({ conversation_id: id, agent_id: agent.agent_id, active_session_id: SESSION,
        status: 'active', agent_profile_id: 'developer', is_readonly_for_caller: false });
    }));
    items = [compaction];
    mount(variant);
    expect(await screen.findByText('Reducing conversation history before the next response.')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: /message/i })).toBeNull();
    confirm();
    expect(await screen.findByRole('textbox', { name: /message/i })).toBeInTheDocument();

    cleanup();
    clearTimelineMemory();
    net.detail.mockRejectedValueOnce(new Error('Controller unavailable'));
    mount(variant);
    expect(await screen.findByText('Reducing conversation history before the next response.')).toBeVisible();
    await waitFor(() => expect(net.detail).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('textbox', { name: /message/i })).toBeNull();
    expect(net.sendMessage).not.toHaveBeenCalled();
  });

  it('shows a shared reader the timeline without a composer', async () => {
    net.detail.mockImplementation(async (id: string) => ({
      conversation_id: id, agent_id: agent.agent_id, active_session_id: SESSION, status: 'active',
      agent_profile_id: 'developer', is_readonly_for_caller: true,
    }));
    items = [compaction];
    mount(variant);
    expect(await screen.findByText('Reducing conversation history before the next response.')).toBeVisible();
    await waitFor(() => expect(screen.queryByRole('textbox', { name: /message/i })).toBeNull());
  });
});

/**
 * The transcript of a session or task step: the same rows, live updates and
 * navigation as a chat, no composer, and the requests waiting for the user.
 */
describe('ChatSurface contract: logs', () => {
  const STEP = { stepRunId: 'step-run-1', taskId: 'task-1' };
  const stepScope = { key: `task_step:${STEP.stepRunId}`, kind: 'task_step' };
  function mountLogs(props: Record<string, unknown> = {}) {
    return mount('logs', { sessionId: SESSION, ...props });
  }
  function request(fields: Partial<Notification>): Notification {
    return { ...escalation(), session_id: null, task_id: STEP.taskId, step_run_id: STEP.stepRunId, step_name: 'execute', ...fields } as Notification;
  }

  it('renders the session\'s rows read-only: no composer, no profile switcher', async () => {
    items = [compaction];
    mountLogs();
    expect(await screen.findByText('Reducing conversation history before the next response.')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: /message/i })).toBeNull();
    expect(screen.queryByTitle('Profile: architect')).toBeNull();
    expect(net.sendMessage).not.toHaveBeenCalled();
  });

  it('shows a row the socket delivers live', async () => {
    mountLogs();
    const scope = { key: `session:${SESSION}`, kind: 'session', conversation_id: CONVERSATION, session_id: SESSION };
    const cursor = `cursor:${scope.key}:1`;
    await waitFor(() => expect(socket.acquireChatV2).toHaveBeenCalledWith(expect.objectContaining({ key: scope.key }), cursor));
    socket.emit({
      type: 'chat_v2_frame', schema_version: 2, projection_version: 'contract', scope, conversation_id: CONVERSATION,
      cursor_before: cursor, cursor_after: `cursor:${scope.key}:2`, runtime: null, server_time: '',
      ops: [{ op: 'upsert_item', item: {
        id: 'live-row', kind: 'message', role: 'assistant', message_id: 'live-row', content: 'Live reply',
        sort_key: '0001', source_refs: [], stable: true, status: 'complete', attachments: [], partial: false,
      } }],
    } as unknown as ChatRealtimeFrame);
    expect(await screen.findByText('Live reply')).toBeVisible();
  });

  it('reads a task step through its step scope', async () => {
    mountLogs({ logsContext: { ...STEP, label: 'execute' } });
    await waitFor(() => expect(socket.acquireChatV2).toHaveBeenCalled());
    expect(vi.mocked(socket.acquireChatV2).mock.calls[0][0]).toMatchObject(stepScope);
  });

  it('shows the approval of its session and resolves it once', async () => {
    net.notifications.mockResolvedValue([escalation()]);
    mountLogs();
    await fireEvent.click(await screen.findByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(net.resolve).toHaveBeenCalledOnce());
    expect(net.resolve.mock.calls[0][0]).toBe('notification-approval');
  });

  it('hides the approval of an unrelated session', async () => {
    net.notifications.mockResolvedValue([{ ...escalation(), session_id: 'session-elsewhere' }]);
    mountLogs();
    await waitFor(() => expect(net.notifications).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByTestId('pending-interactions-loading')).toBeNull());
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
  });

  it('answers a question of its task step with the typed answer, once', async () => {
    net.notifications.mockResolvedValue([request({
      notification_id: 'question-mine', notification_type: 'step_question',
      payload: { question: 'Which region for this step?', question_id: 'region' },
    })]);
    mountLogs({ logsContext: { ...STEP, label: 'execute' } });
    await fireEvent.input(await screen.findByPlaceholderText('Custom answer'), { target: { value: 'eu-west' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Send response' }));
    await waitFor(() => expect(net.resolve).toHaveBeenCalledOnce());
    expect(net.resolve).toHaveBeenCalledWith('question-mine', {
      decision: 'continue',
      response_payload: { answers: [{ question_id: 'region', selected_option_ids: [], custom_answer: 'eu-west' }] },
    });
  });

  it('decides a gate of its task step', async () => {
    net.notifications.mockResolvedValue([request({
      notification_id: 'gate-1', notification_type: 'gate',
      payload: { question: 'Ship the report?', options: [{ action: 'approve', label: 'Ship it' }, { action: 'reject', label: 'Request changes' }] },
    })]);
    mountLogs({ logsContext: { ...STEP, label: 'execute' } });
    await fireEvent.input(await screen.findByPlaceholderText('Add guidance for the next attempt.'), { target: { value: 'Add totals' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Request changes' }));
    await waitFor(() => expect(net.resolve).toHaveBeenCalledOnce());
    expect(net.resolve).toHaveBeenCalledWith('gate-1', { decision: 'reject', feedback: 'Add totals' });
  });

  it('answers a sign-in challenge of its task step', async () => {
    net.notifications.mockResolvedValue([request({
      notification_id: 'auth-1', notification_type: 'auth_challenge',
      payload: { kind: 'otp_code', message: 'Enter the one-time code' },
    })]);
    mountLogs({ logsContext: { ...STEP, label: 'execute' } });
    await fireEvent.input(await screen.findByPlaceholderText('Custom answer'), { target: { value: '123456' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Send response' }));
    await waitFor(() => expect(net.resolve).toHaveBeenCalledWith('auth-1', { decision: 'continue', response: '123456' }));
  });

  it('does not decide a request twice while it is also listed by its conversation', async () => {
    let release!: () => void;
    net.resolve.mockImplementation(() => new Promise<void>((resolve) => { release = resolve; }));
    net.notifications.mockResolvedValue([request({ notification_id: 'approval-routed', notification_type: 'escalation', session_id: SESSION, step_run_id: null })]);
    // A chat of the conversation and the task's transcript list the same request.
    mount('window');
    mountLogs({ logsContext: { ...STEP, label: 'execute' } });
    // Each view lists the request once its own pending read lands.
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Approve' })).toHaveLength(2));
    const approvals = screen.getAllByRole('button', { name: 'Approve' });
    await fireEvent.click(approvals[0]);
    await fireEvent.click(approvals[1]);
    release();
    await waitFor(() => expect(net.resolve).toHaveBeenCalledOnce());
  });

  it('shows a question of its task step and none of the task\'s other steps', async () => {
    net.notifications.mockResolvedValue([
      request({ notification_id: 'question-other', notification_type: 'step_question', step_run_id: 'step-run-2', payload: { question: 'Which region for the other step?' } }),
      request({ notification_id: 'question-mine', notification_type: 'step_question', payload: { question: 'Which region for this step?' } }),
    ]);
    mountLogs({ logsContext: { ...STEP, label: 'execute' } });
    expect(await screen.findByText('Which region for this step?')).toBeVisible();
    expect(screen.queryByText('Which region for the other step?')).toBeNull();
    expect(net.notifications).toHaveBeenCalledWith(null, expect.objectContaining({ taskId: STEP.taskId }));
  });

  it('shows a sign-in request and a credential request of its task step', async () => {
    net.notifications.mockResolvedValue([
      request({ notification_id: 'auth-1', notification_type: 'auth_challenge', payload: { kind: 'otp_code', message: 'Enter the one-time code' } }),
      request({ notification_id: 'credential-1', notification_type: 'credential_request', payload: { credential_id: 'cred-1', label: 'Registry token', kind: 'token', required_fields: ['token'] } }),
    ]);
    mountLogs({ logsContext: { ...STEP, label: 'execute' } });
    expect(await screen.findByText('Enter the one-time code')).toBeVisible();
    expect(await screen.findByText('Registry token')).toBeVisible();
  });

  it('opens a delegate from Ongoing work in place and returns to the session', async () => {
    chatWork.items = [work('delegated_session', { title: 'Review delegate', session_id: 'session-delegate' })];
    // The delegate belongs to another conversation than the one shown; its timeline is read under that owner.
    net.sessionDetail.mockImplementation(async (sessionId: string) => ({
      session_id: sessionId, conversation_id: 'conv-owner', agent_id: 'engineer', status: 'completed',
      delegation_mode: 'delegate', delegation_task: 'Review delegate',
    }));
    mountLogs();
    await fireEvent.click(await screen.findByRole('button', { name: /Ongoing work/ }));
    const sessions = within(await screen.findByRole('region', { name: 'Agent sessions' }));
    await fireEvent.click(sessions.getByRole('button', { name: 'Review delegate' }));
    const header = await screen.findByTestId('child-header');
    expect(header).toHaveTextContent('Review delegate');
    await waitFor(() => expect(net.snapshot.mock.calls.map(([scope]) => scope as TimelineScope))
      .toContainEqual(expect.objectContaining({ key: 'session:session-delegate', conversation_id: 'conv-owner' })));
    await fireEvent.click(within(header).getByRole('link'));
    await waitFor(() => expect(screen.queryByTestId('child-header')).toBeNull());
  });

  it('keeps a delegate\'s approval visible while it is open, even when the work tree is unavailable', async () => {
    chatWork.items = [work('delegated_session', { title: 'Review delegate', session_id: 'session-delegate' })];
    net.activityOverview.mockRejectedValue(new Error('Overview unavailable'));
    net.notifications.mockResolvedValue([{ ...escalation(), session_id: 'session-delegate' }]);
    mountLogs();
    await fireEvent.click(await screen.findByRole('button', { name: /Ongoing work/ }));
    await fireEvent.click(within(await screen.findByRole('region', { name: 'Agent sessions' })).getByRole('button', { name: 'Review delegate' }));
    await screen.findByTestId('child-header');
    expect(await screen.findByRole('button', { name: 'Approve' })).toBeVisible();
  });

  it('keeps the session\'s approval visible while a child is open', async () => {
    chatWork.items = [work('delegated_session', { title: 'Review delegate', session_id: 'session-delegate' })];
    net.notifications.mockResolvedValue([escalation()]);
    mountLogs();
    await screen.findByRole('button', { name: 'Approve' });
    await fireEvent.click(await screen.findByRole('button', { name: /Ongoing work/ }));
    await fireEvent.click(within(await screen.findByRole('region', { name: 'Agent sessions' })).getByRole('button', { name: 'Review delegate' }));
    await screen.findByTestId('child-header');
    expect(screen.getByRole('button', { name: 'Approve' })).toBeVisible();
  });
});

describe('ChatSurface contract: across variants', () => {
  it('keeps one wire subscription and one read per conversation for a window, a panel and another window', async () => {
    mount('window');
    mount('panel');
    mount('window');
    await waitFor(() => expect(screen.getAllByTitle('Profile: architect')).toHaveLength(3));
    await waitFor(() => expect(socket.acquireChatV2).toHaveBeenCalled());

    const subscriptions = vi.mocked(socket.acquireChatV2).mock.calls.map(([scope]) => scope.key);
    expect(subscriptions).toEqual([`conversation:${CONVERSATION}`]);
    expect(net.snapshot).toHaveBeenCalledOnce();
    expect(net.detail).toHaveBeenCalledOnce();
    expect(net.agent).toHaveBeenCalledOnce();
    expect(net.intarisDetail).toHaveBeenCalledOnce();
    expect(net.notifications).toHaveBeenCalledOnce();
    cleanup();
    expect(socket.releaseChatV2).toHaveBeenCalledWith(`conversation:${CONVERSATION}`);
  });

  it('places the inspector by variant: docked beside a wide window, over a panel', async () => {
    const original = HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect = () => ({ width: 1200, height: 800 }) as DOMRect;
    try {
      const window = mount('window', { inspectorOpen: true });
      await waitFor(() => expect(window.container.querySelector('[data-variant="window"]')).toHaveAttribute('data-layout', 'wide'));
      cleanup();
      // The panel's host header holds the chat's inspector toggle.
      const panel = render(ChatPanel, { conversationId: CONVERSATION, title: 'Contract chat', onClose: () => {} });
      expect(panel.container.querySelector('[data-variant="panel"]')).toHaveAttribute('data-layout', 'narrow');
      await fireEvent.click(within(panel.container.querySelector('header')!).getByRole('button', { name: /details/i }));
      expect(await screen.findByRole('dialog', { name: 'Conversation inspector' })).toBeInTheDocument();
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });
});
