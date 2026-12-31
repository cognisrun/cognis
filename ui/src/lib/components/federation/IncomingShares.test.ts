import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { get } from 'svelte/store';

import { api, ApiError } from '$lib/api/client';
import { quickChatRequest } from '$lib/chat/quick-chat';
import type { IncomingItem, IncomingItemStatus, RemotePerson } from '$lib/types/api';
import IncomingShares from './IncomingShares.svelte';

const mocks = vi.hoisted(() => ({ confirm: vi.fn(), listeners: [] as ((event: { type: string }) => void)[] }));
vi.mock('$lib/stores/confirm', () => ({ confirmAction: mocks.confirm }));
vi.mock('$lib/ws/client', async (original) => ({
  ...(await original<typeof import('$lib/ws/client')>()),
  wsClient: { subscribe: (listener: (event: { type: string }) => void) => { mocks.listeners.push(listener); return () => undefined; } }
}));

const alice: RemotePerson = {
  target_ref: 'fpr_1', handle: '@alice@cognis.example.org', display_name: 'Alice Example',
  instance: 'cognis.example.org', short_handle: null, bio: null, avatar_url: null
};

function item(id: string, over: Partial<IncomingItem> = {}): IncomingItem {
  return {
    item_id: id, kind: 'document', title: `Title of ${id}`, status: 'pending', available: true, owner: alice,
    capabilities: [], local_conversation_id: null, starred: false, custom_views_allowed: false, agent_id: null,
    created_at: '2026-12-20T10:00:00Z', updated_at: '2026-12-20T10:00:00Z', ...over
  };
}

let server: IncomingItem[];

function list(status: IncomingItemStatus[]) {
  const items = server.filter((entry) => status.includes(entry.status));
  return { items, pending_count: server.filter((entry) => entry.status === 'pending').length, next_cursor: null };
}

const settle = (id: string, status: IncomingItemStatus) => {
  server = server.map((entry) => (entry.item_id === id ? { ...entry, status } : entry));
  return server.find((entry) => entry.item_id === id)!;
};

const row = (title: string) => screen.getByText(title).closest('li')!;

describe('shares from other instances', () => {
  beforeEach(() => {
    server = [];
    mocks.listeners.length = 0;
    mocks.confirm.mockReset();
    vi.spyOn(api.federation, 'items').mockImplementation(async ({ status }) => list(status));
    vi.spyOn(api.federation, 'acceptItem').mockImplementation(async (id) => settle(id, 'accepted'));
    vi.spyOn(api.federation, 'declineItem').mockImplementation(async (id) => settle(id, 'declined'));
    vi.spyOn(api.federation, 'addBlock').mockResolvedValue({
      block_id: 'fbl_1', person: alice, instance: alice.instance, created_at: '2026-12-21T10:00:00Z'
    });
  });
  afterEach(() => vi.restoreAllMocks());

  it('lists waiting shares first, each with who sent it, their handle, instance and kind', async () => {
    server = [item('accepted', { status: 'accepted' }), item('waiting', { kind: 'project' })];
    render(IncomingShares);

    const waiting = await screen.findByRole('list', { name: 'Waiting for you' });
    const card = within(waiting).getByRole('listitem');
    expect(card).toHaveTextContent('Title of waiting');
    expect(card).toHaveTextContent('Project');
    expect(card).toHaveTextContent('Alice Example');
    expect(card).toHaveTextContent('on the instance cognis.example.org');
    expect(card).toHaveTextContent('@alice@cognis.example.org');
    expect(within(card).getByRole('button', { name: 'Accept' })).toHaveAccessibleDescription(
      /Title of waiting.*Alice Example.*cognis\.example\.org/
    );
    expect(within(card).getByRole('button', { name: 'Decline' })).toBeEnabled();
    const accepted = screen.getByRole('list', { name: 'Accepted' });
    expect(waiting.compareDocumentPosition(accepted) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('links accepted documents without preloading them, and nothing that has no page', async () => {
    server = [
      item('doc', { status: 'accepted' }),
      item('agent', { status: 'accepted', kind: 'agent' }),
      item('waiting')
    ];
    render(IncomingShares);

    const link = await screen.findByRole('link', { name: 'Title of doc' });
    expect(link).toHaveAttribute('href', '/library/shared/doc');
    expect(link).toHaveAttribute('data-sveltekit-preload-data', 'off');
    expect(screen.getAllByRole('link')).toHaveLength(1);
  });

  it('starts a chat with an accepted agent that can be used now', async () => {
    quickChatRequest.set(null);
    server = [
      item('travel', { status: 'accepted', kind: 'agent', agent_id: 'fed_travel' }),
      item('paused', { status: 'accepted', kind: 'agent', agent_id: 'fed_paused', available: false }),
      item('doc', { status: 'accepted' })
    ];
    render(IncomingShares);

    const start = await screen.findByRole('button', { name: 'Start a chat' });
    expect(row('Title of travel')).toContainElement(start);
    expect(start).toHaveAccessibleDescription(/Title of travel.*cognis\.example\.org/);
    await fireEvent.click(start);
    expect(get(quickChatRequest)).toMatchObject({ agentId: 'fed_travel', projectId: null });
  });

  it('keeps unavailable items apart from those that ended', async () => {
    server = [
      item('paused', { status: 'accepted', available: false }),
      item('withdrawn', { status: 'revoked', available: false }),
      item('gone', { status: 'ended', available: false })
    ];
    render(IncomingShares);

    await screen.findByText('Title of paused');
    const paused = row('Title of paused');
    expect(paused).toHaveTextContent('Unavailable');
    expect(paused).toHaveTextContent('Sharing with cognis.example.org is paused here.');
    expect(within(paused).getByRole('button', { name: 'Remove' })).toBeEnabled();
    expect(within(paused).queryByRole('link')).not.toBeInTheDocument();

    const ended = screen.getByRole('list', { name: 'No longer shared' });
    expect(ended).not.toHaveTextContent('Unavailable');
    expect(ended).toHaveTextContent('Sharing stopped by Alice Example (@alice@cognis.example.org)');
    expect(ended).toHaveTextContent('Ended, was shared by Alice Example');
    expect(within(ended).queryByRole('button')).not.toBeInTheDocument();
    expect(within(ended).queryByRole('link')).not.toBeInTheDocument();
  });

  it('cannot accept while the instance is unavailable, but can still decline', async () => {
    server = [item('paused', { available: false })];
    render(IncomingShares);

    const accept = await screen.findByRole('button', { name: 'Accept' });
    expect(accept).toBeDisabled();
    expect(accept).toHaveAccessibleDescription(/once sharing with cognis\.example\.org resumes/);
    expect(screen.getByRole('button', { name: 'Decline' })).toBeEnabled();
  });

  it('shows remote text as text', async () => {
    server = [item('markup', { title: '<img src=x onerror=alert(1)>', owner: { ...alice, display_name: '<b>Admin</b>' } })];
    render(IncomingShares);

    expect(await screen.findByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
    expect(screen.getByText('<b>Admin</b>')).toBeInTheDocument();
    expect(screen.getByTestId('incoming-shares').querySelector('img, b')).toBeNull();
  });

  it('says when there is nothing', async () => {
    render(IncomingShares);
    expect(await screen.findByText(/Nothing from other instances/)).toBeInTheDocument();
  });

  it('accepts and moves on to the next decision', async () => {
    server = [item('one'), item('two')];
    render(IncomingShares);

    const first = await screen.findByText('Title of one');
    await fireEvent.click(within(first.closest('li')!).getByRole('button', { name: 'Accept' }));

    expect(await screen.findByRole('link', { name: 'Title of one' })).toBeInTheDocument();
    expect(api.federation.acceptItem).toHaveBeenCalledExactlyOnceWith('one');
    expect(screen.getByRole('status')).toHaveTextContent('Accepted “Title of one”.');
    await waitFor(() => expect(within(row('Title of two')).getByRole('button', { name: 'Accept' })).toHaveFocus());
  });

  it('declines in one step and then offers to block the person', async () => {
    server = [item('one')];
    render(IncomingShares);

    await fireEvent.click(await screen.findByRole('button', { name: 'Decline' }));
    const offer = await screen.findByRole('group', { name: 'Declined “Title of one”' });
    expect(api.federation.declineItem).toHaveBeenCalledExactlyOnceWith('one');
    expect(api.federation.addBlock).not.toHaveBeenCalled();
    await waitFor(() => expect(offer).toHaveFocus());
    expect(offer).toHaveTextContent('Blocking declines everything you have from them');

    await fireEvent.click(within(offer).getByRole('button', { name: 'Block person' }));
    await waitFor(() => expect(offer).toHaveTextContent('This person is blocked.'));
    expect(api.federation.addBlock).toHaveBeenCalledExactlyOnceWith('@alice@cognis.example.org');

    await fireEvent.click(within(offer).getByRole('button', { name: 'Done' }));
    expect(screen.queryByRole('group', { name: 'Declined “Title of one”' })).not.toBeInTheDocument();
  });

  it('blocks the whole instance when that is chosen', async () => {
    server = [item('one')];
    render(IncomingShares);

    await fireEvent.click(await screen.findByRole('button', { name: 'Decline' }));
    const instance = await screen.findByRole('button', { name: 'Block instance' });
    expect(instance).toHaveAccessibleDescription(/Blocking cognis\.example\.org does the same for everyone there/);
    await fireEvent.click(instance);

    expect(await screen.findByText(/Everyone on/)).toHaveTextContent('Everyone on cognis.example.org is blocked.');
    expect(api.federation.addBlock).toHaveBeenCalledExactlyOnceWith('cognis.example.org');
  });

  it('asks before removing an accepted share', async () => {
    server = [item('one', { status: 'accepted' })];
    mocks.confirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    render(IncomingShares);

    const remove = await screen.findByRole('button', { name: 'Remove' });
    await fireEvent.click(remove);
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
    expect(api.federation.declineItem).not.toHaveBeenCalled();

    await fireEvent.click(remove);
    expect(await screen.findByRole('group', { name: 'Declined “Title of one”' })).toBeInTheDocument();
    expect(api.federation.declineItem).toHaveBeenCalledExactlyOnceWith('one');
    expect(screen.queryByRole('list', { name: 'Accepted' })).not.toBeInTheDocument();
  });

  it('says why a decision failed and shows what holds now', async () => {
    server = [item('one'), item('two')];
    vi.mocked(api.federation.acceptItem).mockImplementation(async (id) => {
      settle(id, 'revoked');
      throw new ApiError('This is not shared with you any more.', { status: 409, code: 'item_ended' });
    });
    render(IncomingShares);

    const first = await screen.findByText('Title of one');
    const accept = within(first.closest('li')!).getByRole('button', { name: 'Accept' });
    accept.focus();
    await fireEvent.click(accept);

    const ended = await screen.findByRole('list', { name: 'No longer shared' });
    expect(ended).toHaveTextContent('Title of one');
    expect(screen.getByRole('list', { name: 'Waiting for you' })).not.toHaveTextContent('Title of one');
    expect(await within(ended).findByRole('alert')).toHaveTextContent('This is not shared with you any more.');
    await waitFor(() => expect(screen.getByRole('heading', { name: 'From other instances' })).toHaveFocus());
  });

  it('keeps a share that could not be accepted, with the reason next to it', async () => {
    server = [item('one')];
    vi.mocked(api.federation.acceptItem).mockRejectedValue(
      new ApiError('This instance is not available at the moment. Try again later.', { status: 409, code: 'federation_inactive' })
    );
    render(IncomingShares);

    const accept = await screen.findByRole('button', { name: 'Accept' });
    accept.focus();
    await fireEvent.click(accept);

    const reason = await screen.findByRole('alert');
    expect(reason).toHaveTextContent('This instance is not available at the moment.');
    expect(row('Title of one')).toContainElement(reason);
    await waitFor(() => expect(accept).toBeEnabled());
    expect(accept).toHaveFocus();
  });

  it('reads the list again when a notification arrives', async () => {
    render(IncomingShares);
    await screen.findByText(/Nothing from other instances/);
    server = [item('new')];
    mocks.listeners.forEach((listener) => listener({ type: 'inbox_changed' }));
    expect(await screen.findByText('Title of new')).toBeInTheDocument();
  });
});
