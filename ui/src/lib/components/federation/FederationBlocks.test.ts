import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '$lib/api/client';
import type { FederationBlock } from '$lib/types/api';
import FederationBlocks from './FederationBlocks.svelte';

const mocks = vi.hoisted(() => ({ confirm: vi.fn() }));
vi.mock('$lib/stores/confirm', () => ({ confirmAction: mocks.confirm }));

const person: FederationBlock = {
  block_id: 'fbl_1', instance: 'cognis.example.org', created_at: '2026-12-21T10:00:00Z',
  person: {
    target_ref: 'fpr_1', handle: '@alice@cognis.example.org', display_name: 'Alice Example',
    instance: 'cognis.example.org', short_handle: null, bio: null, avatar_url: null
  }
};
const instance: FederationBlock = { block_id: 'fbl_2', person: null, instance: 'other.example.org', created_at: '2026-12-21T10:00:00Z' };

let server: FederationBlock[];

describe('blocked people and instances', () => {
  beforeEach(() => {
    server = [person, instance];
    mocks.confirm.mockReset().mockResolvedValue(true);
    vi.spyOn(api.federation, 'blocks').mockImplementation(async () => server);
    vi.spyOn(api.federation, 'removeBlock').mockImplementation(async (id) => {
      server = server.filter((block) => block.block_id !== id);
      return { ok: true };
    });
  });
  afterEach(() => vi.restoreAllMocks());

  it('lists people with their instance and whole instances', async () => {
    render(FederationBlocks);
    const rows = await screen.findAllByRole('listitem');
    expect(rows[0]).toHaveTextContent('Alice Example');
    expect(rows[0]).toHaveTextContent('on the instance cognis.example.org');
    expect(rows[1]).toHaveTextContent('Everyone on other.example.org');
  });

  it('says that declined shares do not come back, and unblocks only when confirmed', async () => {
    mocks.confirm.mockResolvedValueOnce(false);
    render(FederationBlocks);
    const unblock = (await screen.findAllByRole('button', { name: 'Unblock' }))[0];
    expect(unblock).toHaveAccessibleDescription(/@alice@cognis\.example\.org/);

    await fireEvent.click(unblock);
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
    expect(mocks.confirm.mock.calls[0][0].message).toContain('Declined shares stay declined.');
    expect(api.federation.removeBlock).not.toHaveBeenCalled();

    await fireEvent.click(unblock);
    expect(await screen.findByText(/Declined shares stay declined/, { selector: '[role="status"]' })).toBeInTheDocument();
    expect(api.federation.removeBlock).toHaveBeenCalledExactlyOnceWith('fbl_1');
    expect(screen.getAllByRole('listitem')).toHaveLength(1);
  });

  it('says when nobody is blocked', async () => {
    server = [];
    render(FederationBlocks);
    expect(await screen.findByText('You have not blocked anyone.')).toBeInTheDocument();
  });

  it('can read the list again after a failure', async () => {
    vi.mocked(api.federation.blocks).mockRejectedValueOnce(new Error('Server unavailable'));
    render(FederationBlocks);
    expect(await screen.findByRole('alert')).toHaveTextContent('Server unavailable');
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findAllByRole('listitem')).toHaveLength(2);
  });
});
