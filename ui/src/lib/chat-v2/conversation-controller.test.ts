import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { loginFixtureAccount } from '../../test/verified-account';
import { auth } from '$lib/stores/auth';
import type { Agent } from '$lib/types/api';
import type { ChatRealtimeFrame, ChatSnapshot, TimelineScope } from './types';

const mocks = vi.hoisted(() => ({
  intarisDetail: vi.fn(),
  send: vi.fn(),
  snapshot: vi.fn(),
  sync: vi.fn(),
  timeline: vi.fn(),
}));
vi.mock('$lib/api/client', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/api/client')>(),
  api: {
    conversations: {
      sidebar: async () => ({ background_work: { items: [] } }),
      detail: async (id: string) => ({ conversation_id: id, agent_id: 'fixture-agent', status: 'active', active_session_id: 'session-1', is_readonly_for_caller: false }),
    },
    sessions: { intarisDetail: mocks.intarisDetail },
  },
}));
vi.mock('$lib/chat-v2/api', async (importOriginal) => {
  const original = await importOriginal<typeof import('$lib/chat-v2/api')>();
  return { ...original, chatV2Api: {
    ...original.chatV2Api,
    snapshot: mocks.snapshot, sync: mocks.sync, timeline: mocks.timeline, sendMessage: mocks.send,
    messageAdmission: vi.fn(async () => { throw new Error('not reached'); }),
  } };
});
// Views of one account share the conversation's controller and timeline.
vi.mock('$lib/offline/cache', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/offline/cache')>(),
  offlineCache: {
    currentOwner: 'conversation-controller-fixture@cognis.test',
    onOwnerChange: () => () => undefined,
    get: async () => null,
    put: async () => true,
  },
}));
vi.mock('$lib/components/chat-v2/ChatV2Composer.svelte', async () => import('$lib/components/chat-surface/SurfaceConversation.composer-test-fixture.svelte'));
vi.mock('$lib/components/chat-v2/ConversationPendingInteractions.svelte', async () => import('$lib/components/chat-surface/SurfaceConversation.interactions-test-fixture.svelte'));
vi.mock('$lib/components/chat-v2/QueuedMessagesPanel.svelte', async () => import('$lib/components/chat-surface/SurfaceConversation.queue-test-fixture.svelte'));

import { ScopedFixtureController } from './scoped-fixture';
import SurfaceConversation from '$lib/components/chat-surface/SurfaceConversation.svelte';
import { createIndexedDbChatV2Outbox } from './outbox';
import { attachmentUploads } from './attachment-uploads';
import { clearTimelineMemory } from './timeline-controller.svelte';
import { acquireConversation } from './conversation-controller.svelte';
import { wsClient } from '$lib/ws/client';

const conversationId = 'fixture-conversation';
const agent = { agent_id: 'fixture-agent', name: 'Fixture agent', default_agent_profile_id: 'default', agent_profiles: {} } as unknown as Agent;

describe('one conversation controller behind every mounted view', () => {
  let fixture: ScopedFixtureController;
  beforeAll(() => {
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  });
  beforeEach(async () => {
    await loginFixtureAccount();
    // The fixture replaces the browser socket with a fake that records every wire frame.
    fixture = new ScopedFixtureController();
    // The wiring under test does not depend on history; an empty window keeps jsdom rendering cheap.
    mocks.snapshot.mockReset().mockImplementation(async (scope: TimelineScope) => {
      const snapshot = await fixture.api.snapshot(scope);
      return {
        ...snapshot,
        conversation: { ...snapshot.conversation, active_session_id: 'session-1' },
        timeline: { items: [], has_more_before: false, before_cursor: null },
      } as ChatSnapshot;
    });
    mocks.sync.mockReset().mockImplementation((scope: TimelineScope, cursor: string) => fixture.api.sync(scope, cursor));
    mocks.timeline.mockReset().mockImplementation((scope: TimelineScope, options: { before?: string | null }) => fixture.api.timeline(scope, options));
    mocks.intarisDetail.mockReset().mockResolvedValue({ runtime_selection: null });
    mocks.send.mockReset();
    vi.spyOn(attachmentUploads, 'prepare').mockResolvedValue([]);
  });
  afterEach(async () => {
    cleanup();
    vi.restoreAllMocks();
    clearTimelineMemory();
    wsClient.disconnect();
    await auth.clear();
  });

  const subscribeFrames = () => fixture.operationLog.filter(entry => entry.startsWith(`subscribe:conversation:${conversationId}:`));

  it('subscribes once, reconciles once per turn event and reads the runtime once per revision for three views', async () => {
    for (let mount = 0; mount < 3; mount += 1) render(SurfaceConversation, { conversationId, agent });
    await waitFor(() => expect(subscribeFrames()).toHaveLength(1), { timeout: 5_000 });
    await waitFor(() => expect(mocks.intarisDetail).toHaveBeenCalledOnce(), { timeout: 5_000 });
    expect(mocks.snapshot).toHaveBeenCalledOnce();
    const syncs = mocks.sync.mock.calls.length;

    // The fixture's sync appends the settled turn's reply: one new session revision.
    fixture.realtime.emitFrame({ type: 'turn_settled', conversation_id: conversationId } as unknown as ChatRealtimeFrame);
    await waitFor(() => expect(mocks.sync).toHaveBeenCalledTimes(syncs + 1), { timeout: 5_000 });
    await new Promise(resolve => setTimeout(resolve, 300));

    expect(mocks.sync).toHaveBeenCalledTimes(syncs + 1);
    expect(subscribeFrames()).toHaveLength(1);
    expect(mocks.intarisDetail).toHaveBeenCalledTimes(2);
  });

  it('sends queued messages exactly once after the view that queued them is closed', async () => {
    const admissions: (() => void)[] = [];
    mocks.send.mockImplementation((id: string, clientTxnId: string, body: { client_message_id: string }) =>
      new Promise(resolve => {
        admissions.push(() => resolve({ status: 'accepted', conversation_id: id, client_txn_id: clientTxnId,
          client_message_id: body.client_message_id, server_time: '2026-01-01T00:00:00Z' }));
      }));
    const view = render(SurfaceConversation, { conversationId, agent });
    await waitFor(() => expect(subscribeFrames()).toHaveLength(1), { timeout: 5_000 });
    for (const text of ['First while open', 'Second while open']) {
      await fireEvent.input(screen.getByLabelText('Composer text'), { target: { value: text } });
      await fireEvent.click(screen.getByTestId('compact-composer-fixture'));
      await waitFor(() => expect(screen.getByLabelText('Composer text')).toHaveValue(''), { timeout: 5_000 });
    }
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce(), { timeout: 5_000 });

    view.unmount();
    admissions[0]();
    await waitFor(() => expect(mocks.send).toHaveBeenCalledTimes(2), { timeout: 5_000 });
    admissions[1]();

    const outbox = createIndexedDbChatV2Outbox();
    await waitFor(async () => expect((await outbox.list(conversationId)).every(entry => entry.admitted)).toBe(true),
      { timeout: 5_000 });
    const reopened = acquireConversation(conversationId);
    await reopened.controller.send.requestDrain();
    reopened.release();
    expect(mocks.send.mock.calls.map(call => call[2].content)).toEqual(['First while open', 'Second while open']);
    expect(new Set(mocks.send.mock.calls.map(call => call[1])).size).toBe(2);
  });

  it('keeps one wire subscription while the page, a window and a panel show the conversation', async () => {
    // The full chat page holds the conversation and attaches its timeline live, like every other view.
    const window = render(SurfaceConversation, { conversationId, agent });
    await waitFor(() => expect(subscribeFrames()).toHaveLength(1), { timeout: 5_000 });
    const page = acquireConversation(conversationId);
    const detachPage = page.controller.conversationTimeline.attachLive(wsClient);
    const panel = render(SurfaceConversation, { conversationId, agent });
    await new Promise(resolve => setTimeout(resolve, 50));
    expect(subscribeFrames()).toHaveLength(1);

    // Leaving the page detaches it; the window and panel keep the stream.
    detachPage();
    page.release();
    window.unmount();
    await new Promise(resolve => setTimeout(resolve, 50));
    expect(fixture.operationLog.filter(entry => entry === `unsubscribe:conversation:${conversationId}`)).toHaveLength(0);

    panel.unmount();
    await waitFor(() => expect(fixture.operationLog.filter(entry => entry === `unsubscribe:conversation:${conversationId}`))
      .toHaveLength(1), { timeout: 5_000 });
    expect(subscribeFrames()).toHaveLength(1);
  });

  it('shows an oversized message only with canonical history, or as failed when it is rejected', async () => {
    // Its own conversation: the rejected message stays in the account's outbox after the case.
    const rejectedConversation = 'fixture-rejected-conversation';
    let reject: (error: Error) => void = () => undefined;
    mocks.send.mockImplementation(() => new Promise((_, rejectSend) => { reject = rejectSend; }));
    render(SurfaceConversation, { conversationId: rejectedConversation, agent });
    await waitFor(() => expect(fixture.operationLog.some(entry => entry.startsWith(`subscribe:conversation:${rejectedConversation}:`)))
      .toBe(true), { timeout: 5_000 });
    // Over the server's 12 KiB limit, the message is stored as an attachment, so its own text never shows as sent.
    const oversized = 'Synthetic oversized paragraph. '.repeat(450).trim();
    await fireEvent.input(screen.getByLabelText('Composer text'), { target: { value: oversized } });
    await fireEvent.click(screen.getByTestId('compact-composer-fixture'));
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce(), { timeout: 5_000 });
    const { controller, release } = acquireConversation(rejectedConversation);
    const row = () => controller.conversationTimeline.store.visibleItems
      .find(item => item.kind === 'message' && item.role === 'user' && item.content === oversized);
    expect(row()).toBeUndefined();

    reject(Object.assign(new Error('Message rejected'), { status: 422 }));
    await waitFor(() => expect(row()?.status).toBe('failed'), { timeout: 5_000 });
    release();
  });

  it('reopens a queued oversized message without showing its text before canonical history', async () => {
    const reopened = 'fixture-reopened-conversation';
    // Admission never answers, so both messages stay queued while the view is open.
    mocks.send.mockImplementation(() => new Promise(() => undefined));
    const oversized = 'Synthetic reopened paragraph. '.repeat(450).trim();
    const queue = acquireConversation(reopened);
    const now = new Date().toISOString();
    for (const [index, content] of [oversized, 'Short queued message'].entries()) {
      await queue.controller.send.outbox.put({
        client_txn_id: `reopened-txn-${index}`, client_message_id: `reopened-message-${index}`, conversation_id: reopened,
        content, attachments: [], status: 'pending', created_at: now, updated_at: now,
      });
    }
    queue.release();

    render(SurfaceConversation, { conversationId: reopened, agent });
    const { controller, release } = acquireConversation(reopened);
    const rows = () => controller.conversationTimeline.store.visibleItems
      .filter(item => item.kind === 'message' && item.role === 'user').map(item => item.kind === 'message' ? item.content : '');
    await waitFor(() => expect(rows()).toContain('Short queued message'), { timeout: 5_000 });
    expect(rows()).not.toContain(oversized);
    release();
  });

  it('sends a voice message behind an earlier queued one and resolves once it is admitted', async () => {
    const ordered = 'fixture-ordered-conversation';
    const sent: string[] = [];
    let failures = 1;
    mocks.send.mockImplementation(async (id: string, clientTxnId: string, body: { client_message_id: string; content: string }) => {
      sent.push(body.content);
      if (body.content === 'Earlier message' && failures-- > 0) throw Object.assign(new Error('Unavailable'), { status: 503 });
      return { status: 'accepted', conversation_id: id, client_txn_id: clientTxnId,
        client_message_id: body.client_message_id, server_time: '2026-01-01T00:00:00Z' };
    });
    const { controller, release } = acquireConversation(ordered);
    const now = new Date().toISOString();
    await controller.send.outbox.put({
      client_txn_id: 'earlier-txn', client_message_id: 'earlier-message', conversation_id: ordered,
      content: 'Earlier message', attachments: [], status: 'pending', created_at: now, updated_at: now,
    });
    await controller.send.requestDrain();
    expect(sent).toEqual(['Earlier message']);

    // The earlier message is waiting for its retry; the voice message must not overtake it.
    const admitted = await controller.send.submit('Voice reply');
    expect(sent).toEqual(['Earlier message', 'Earlier message', 'Voice reply']);
    expect(admitted).toBe(mocks.send.mock.calls.at(-1)![2].client_message_id);
    release();
  });

  it('sends a message whose view closed while it was being queued', async () => {
    mocks.send.mockImplementation(async (id: string, clientTxnId: string, body: { client_message_id: string }) => ({
      status: 'accepted', conversation_id: id, client_txn_id: clientTxnId,
      client_message_id: body.client_message_id, server_time: '2026-01-01T00:00:00Z',
    }));
    const view = render(SurfaceConversation, { conversationId, agent });
    await waitFor(() => expect(subscribeFrames()).toHaveLength(1), { timeout: 5_000 });
    await fireEvent.input(screen.getByLabelText('Composer text'), { target: { value: 'Closed mid-submission' } });
    await fireEvent.click(screen.getByTestId('compact-composer-fixture'));
    view.unmount();

    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce(), { timeout: 5_000 });
    const outbox = createIndexedDbChatV2Outbox();
    await waitFor(async () => expect((await outbox.list(conversationId)).every(entry => entry.admitted)).toBe(true),
      { timeout: 5_000 });
    expect(mocks.send.mock.calls[0][2].content).toBe('Closed mid-submission');
  });
});
