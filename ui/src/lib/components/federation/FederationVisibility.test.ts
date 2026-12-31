import 'fake-indexeddb/auto';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '$lib/api/client';
import ResourceBrowser from '$lib/components/library/ResourceBrowser.svelte';
import ProfileSettings from '$lib/components/settings/ProfileSettings.svelte';
import { documentCoordination } from '$lib/document-coordination';
import { workspaceHealth } from '$lib/system';
import type { HealthResponse, IncomingItem } from '$lib/types/api';

const mocks = vi.hoisted(() => ({ url: new URL('http://localhost/library'), goto: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto: mocks.goto, beforeNavigate: vi.fn(), afterNavigate: vi.fn() }));
vi.mock('$app/state', () => ({ page: { get url() { return mocks.url; } } }));

// What the browser would send, so that nothing reaches another instance unnoticed.
let requested: string[];

function health(active: boolean): HealthResponse {
  return { status: 'healthy', providers: {}, federation: { active, reason: active ? null : 'federation_disabled' } };
}

const shared: IncomingItem = {
  item_id: 'fit_1', kind: 'document', title: 'Synthetic plan', status: 'pending', available: true,
  owner: {
    target_ref: 'fpr_1', handle: '@alice@cognis.example.org', display_name: 'Alice Example',
    instance: 'cognis.example.org', short_handle: null, bio: null, avatar_url: null
  },
  capabilities: [], local_conversation_id: null, starred: false, custom_views_allowed: false, agent_id: null, created_at: '2026-12-20T10:00:00Z', updated_at: '2026-12-20T10:00:00Z'
};

/** Only the shares exist here; everything else the page reads is unavailable. */
function answer(path: string): Response {
  const url = new URL(path, 'http://localhost');
  if (url.pathname !== '/api/v1/federation/items') return new Response('{}', { status: 404 });
  const pending = url.searchParams.getAll('status').includes('pending');
  return Response.json({ items: pending ? [shared] : [], pending_count: 1, next_cursor: null });
}

const federation = () => requested.filter((url) => url.includes('/api/v1/federation'));

async function open(address: string, active: boolean): Promise<void> {
  mocks.url = new URL(address, 'http://localhost');
  vi.spyOn(api.system, 'health').mockResolvedValue(health(active));
  await workspaceHealth.refresh();
}

describe('what a person sees of other instances', () => {
  beforeEach(async () => {
    // A signed-in document, so that requests of the page reach the network stub.
    await documentCoordination().beginLogin();
    await documentCoordination().verified('bob@example.org');
    requested = [];
    mocks.goto.mockReset().mockResolvedValue(undefined);
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = input instanceof Request ? input.url : String(input);
      requested.push(path);
      return answer(path);
    }));
    vi.spyOn(api.auth, 'me').mockResolvedValue({
      email: 'bob@example.org', name: 'Bob', role: 'user', avatar_url: null, username: 'bob',
      username_locked_at: null, bio: null, federation_discoverable: true, federation_listed: false, short_handle: null, home_identity: null,
      has_password: true, profile_version: 1
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('is nothing and asks nothing while federation is inactive', async () => {
    for (const address of ['/library', '/library?lib_tab=shared']) {
      await open(address, false);
      const library = render(ResourceBrowser);
      await screen.findByRole('tab', { name: 'Deliverables' });
      await waitFor(() => expect(requested.length).toBeGreaterThan(0));
      expect(screen.queryByRole('heading', { name: 'From other instances' })).not.toBeInTheDocument();
      expect(screen.queryByTestId('waiting-shares')).not.toBeInTheDocument();
      library.unmount();
    }
    render(ProfileSettings);
    await screen.findByLabelText('Username');
    expect(screen.queryByTestId('federation-blocks')).not.toBeInTheDocument();
    expect(federation()).toEqual([]);
  });

  it('lists what waits in Shared with me without opening any item', async () => {
    await open('/library?lib_tab=shared', true);
    render(ResourceBrowser);

    expect(await screen.findByText('Synthetic plan')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'From other instances' })).toBeInTheDocument();
    await fireEvent.mouseOver(screen.getByText('Synthetic plan'));
    expect(federation().length).toBeGreaterThan(0);
    // Only the list: opening one item would tell its sender that this person exists.
    expect(federation().every((url) => new URL(url, 'http://localhost').pathname === '/api/v1/federation/items')).toBe(true);
  });

  it('points from the Library to the shares that wait', async () => {
    await open('/library', true);
    render(ResourceBrowser);

    const notice = await screen.findByTestId('waiting-shares');
    expect(notice).toHaveTextContent('1 share from another instance is waiting for you.');
    await fireEvent.click(screen.getByRole('button', { name: 'Review' }));
    expect(mocks.goto).toHaveBeenCalledWith('/library?lib_tab=shared', { keepFocus: true });
  });
});
