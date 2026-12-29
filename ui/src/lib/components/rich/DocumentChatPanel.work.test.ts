import { cleanup, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { DocumentChatState } from './document-chat';
import { DocumentChatView } from './document-chat-view.svelte';
import DocumentChatPanel from './DocumentChatPanel.svelte';

const work = vi.hoisted(() => ({ listener: null as null | (() => void) }));
vi.mock('$lib/stores/workItems', () => ({
  onWorkChanged: (listener: () => void) => { work.listener = listener; return () => { work.listener = null; }; },
}));

const state = (over: Partial<DocumentChatState>): DocumentChatState => ({
  available: true, can_chat: true, reason: null, message: null, agent_name: 'Atlas', agent_avatar_url: null,
  greeting: null, suggestions: [], conversation_id: null, items: [], pending: false, ...over,
});

beforeEach(() => { work.listener = null; });
afterEach(() => cleanup());

async function open(conversation_id: string | null) {
  const client = { state: vi.fn(async () => state({ conversation_id })), send: vi.fn() };
  const view = new DocumentChatView(client, 'dlv_1');
  view.show(true);
  await waitFor(() => expect(view.state).not.toBeNull());
  render(DocumentChatPanel, { props: { view, params: () => ({}) } });
  return { client, view };
}

it('shows the result of work that ends while the owner has the chat open', async () => {
  const { client } = await open('conv_1');
  await waitFor(() => expect(work.listener).not.toBeNull());
  client.state.mockResolvedValue(state({
    conversation_id: 'conv_1',
    items: [{ id: 'm1', kind: 'message', role: 'assistant', content: 'Reviewed: two findings.' }] as DocumentChatState['items'],
  }));
  work.listener?.();
  expect(await screen.findByText('Reviewed: two findings.')).toBeTruthy();
});

it('does not follow work for a reader who does not own the chat', async () => {
  await open(null);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(work.listener).toBeNull();
});
