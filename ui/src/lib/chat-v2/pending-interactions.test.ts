import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Notification } from '$lib/types/api';

const mocks = vi.hoisted(() => ({ list: vi.fn(), resolve: vi.fn() }));

vi.mock('$lib/api/client', () => ({
  api: { notifications: { list: mocks.list, resolve: mocks.resolve } },
  asApiError: (error: unknown) => ({ message: error instanceof Error ? error.message : 'Request failed' }),
}));
vi.mock('$lib/ws/client', () => ({
  wsClient: { subscribe: vi.fn(() => vi.fn()) },
  wsState: { subscribe: vi.fn(() => vi.fn()) },
}));

import { PendingInteractions } from './pending-interactions.svelte';

function waiting(id: string, type: string): Notification {
  return {
    notification_id: id, notification_type: type, status: 'pending', conversation_id: 'conversation-1',
    session_id: 'session-1', task_id: null, step_name: null, step_run_id: null, resolution: null,
    resolved_at: null, created_at: '2026-01-01T00:00:00Z', payload: {},
  } as unknown as Notification;
}

afterEach(() => vi.clearAllMocks());

describe('typed replies to waiting requests', () => {
  it('answers a question once, then sends the next message as a message even while the timeline still names it', async () => {
    mocks.list.mockResolvedValueOnce([waiting('question-1', 'step_question')]).mockResolvedValue([]);
    mocks.resolve.mockResolvedValue({ ok: true });
    const model = new PendingInteractions({ conversationId: 'conversation-1' });
    const release = model.watch();
    await vi.waitFor(() => expect(model.items).toHaveLength(1));

    expect(model.textReplyTarget(null)).toBe('question-1');
    await expect(model.replyWithText('question-1', 'Tonight')).resolves.toBe(true);
    expect(mocks.resolve).toHaveBeenCalledWith('question-1', { decision: 'continue', response: 'Tonight' });
    // The timeline's frame that settles the question has not arrived yet.
    expect(model.textReplyTarget('question-1')).toBeNull();
    release();
  });

  it('never takes a sign-in code from the composer', async () => {
    mocks.list.mockResolvedValue([waiting('challenge-1', 'auth_challenge')]);
    const model = new PendingInteractions({ conversationId: 'conversation-1' });
    const release = model.watch();
    await vi.waitFor(() => expect(model.items).toHaveLength(1));

    expect(model.textReplyTarget(null)).toBeNull();
    expect(model.textReplyTarget('challenge-1')).toBeNull();
    release();
  });
});
