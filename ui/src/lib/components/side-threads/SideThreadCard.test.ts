import { get } from 'svelte/store';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import SideThreadCard from './SideThreadCard.svelte';
import { SideThreadStore } from '$lib/side-threads/store.svelte';
import { closeMiniChat, miniChatRequest } from '$lib/chat/mini-chat';
import type { SideThread } from '$lib/side-threads/types';

function thread(overrides: Partial<SideThread> = {}): SideThread {
  return {
    thread_id: 'sess_btw', conversation_id: 'c1', kind: 'btw', status: 'completed', anchor: null, after_item_id: 'm1',
    question: 'Why Postgres?', answer_preview: 'Because of **JSONB** support.', turn_count: 1, follow_up_allowed: true,
    created_at: '2026-11-22T10:00:00Z', updated_at: '2026-11-22T10:00:01Z', ...overrides,
  };
}
function setup(value: SideThread) {
  const store = new SideThreadStore(
    { listSideThreads: async () => [], createSideThread: vi.fn(), sendSideThreadMessage: vi.fn() },
    { subscribe: () => () => {}, state: { subscribe: (fn) => { fn({ status: 'connected' }); return () => {}; } } },
  );
  store.bind('c1', true);
  store.upsert(value);
  return store;
}

describe('SideThreadCard', () => {
  afterEach(() => closeMiniChat());

  it('is one line: the question and a plain-text answer preview', () => {
    const view = render(SideThreadCard, { thread: thread(), store: setup(thread()) });
    expect(view.getByText('Why Postgres?')).toBeTruthy();
    expect(view.getByText('Because of JSONB support.')).toBeTruthy();
    expect(view.queryByRole('button', { name: 'Expand' })).toBeNull();
  });

  it('shows a running answer', () => {
    const running = thread({ status: 'running', answer_preview: null });
    const view = render(SideThreadCard, { thread: running, store: setup(running) });
    expect(view.getByText('Thinking…')).toBeTruthy();
    expect(view.getByText('Answering')).toBeTruthy();
  });

  it('reports a failed answer', () => {
    const failed = thread({ status: 'failed', answer_preview: null });
    const view = render(SideThreadCard, { thread: failed, store: setup(failed) });
    expect(view.getByText('The answer failed.')).toBeTruthy();
    expect(view.getByText('Failed')).toBeTruthy();
  });

  it('opens the thread in the mini chat by the card, and focus goes back to Open', async () => {
    const view = render(SideThreadCard, { thread: thread(), store: setup(thread()) });
    const open = view.getByRole('button', { name: 'Open' });
    await fireEvent.click(open);
    const request = get(miniChatRequest);
    expect(request).toMatchObject({ conversationId: 'c1', sideThreadId: 'sess_btw', title: 'Side question', context: 'Why Postgres?' });
    expect(request?.anchor.focus?.()).toBe(open);
  });
});
