import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';
import type { Conversation } from '$lib/types/api';

const detail = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/client', () => ({
  api: { conversations: { detail } },
  ApiError: class ApiError extends Error {},
}));
const socket = vi.hoisted(() => ({ emit: (_event: Record<string, unknown>) => {} }));
vi.mock('$lib/ws/client', () => ({
  wsClient: { subscribe: (listener: typeof socket.emit) => { socket.emit = listener; return () => { socket.emit = () => {}; }; } },
}));

import { dockChatSummaries, followDockChats, loadDockChats, markDockChatRead } from './dock-chats';

describe('markDockChatRead', () => {
  it('clears a kept chat dot and stays cleared for an unloaded chat', async () => {
    detail.mockResolvedValue({
      conversation_id: 'kept', has_unread: true, last_message_at: '2026-12-23T10:23:00Z',
    } as Conversation);
    loadDockChats('person@example.com', ['kept']);
    await vi.waitFor(() => expect(get(dockChatSummaries).kept?.has_unread).toBe(true));

    markDockChatRead('kept', '2026-12-23T10:23:00Z');
    markDockChatRead('other', '2026-12-23T10:23:00Z');

    expect(get(dockChatSummaries).kept).toMatchObject({ has_unread: false, last_read_at: '2026-12-23T10:23:00Z' });
    expect(get(dockChatSummaries).other).toBeUndefined();
  });
});

describe('followDockChats', () => {
  const summary = (overrides: Partial<Conversation> = {}) => ({
    conversation_id: 'pin', has_unread: true, last_message_at: '2026-12-23T10:23:00Z', ...overrides,
  } as Conversation);

  it('clears the dot of a chat that was read while no dashboard was on screen', async () => {
    detail.mockResolvedValue(summary());
    loadDockChats('return@example.com', ['pin']);
    const leave = followDockChats();
    await vi.waitFor(() => expect(get(dockChatSummaries).pin?.has_unread).toBe(true));
    leave();

    // The chat page read it; the dashboard comes back.
    detail.mockResolvedValue(summary({ has_unread: false, last_read_at: '2026-12-23T10:24:00Z' }));
    loadDockChats('return@example.com', ['pin']);
    const leaveAgain = followDockChats();
    await vi.waitFor(() => expect(get(dockChatSummaries).pin?.has_unread).toBe(false));
    leaveAgain();
  });

  it('reads the chats again after a reconnect and keeps a change that arrives meanwhile', async () => {
    detail.mockResolvedValue(summary());
    loadDockChats('reconnect@example.com', ['pin']);
    const leave = followDockChats();
    await vi.waitFor(() => expect(get(dockChatSummaries).pin?.has_unread).toBe(true));

    let answer!: (value: Conversation) => void;
    detail.mockReturnValue(new Promise<Conversation>((resolve) => { answer = resolve; }));
    socket.emit({ type: 'reconnected' });
    socket.emit({
      type: 'conversation_updated', conversation_id: 'pin', has_unread: false, last_read_at: '2026-12-23T10:24:00Z',
    });
    answer(summary({ title: 'Renamed' }));
    await vi.waitFor(() => expect(get(dockChatSummaries).pin?.title).toBe('Renamed'));
    expect(get(dockChatSummaries).pin?.has_unread).toBe(false);
    leave();
  });
});
