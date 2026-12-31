import 'fake-indexeddb/auto';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import AccessKeys from './AccessKeys.svelte';
import { documentCoordination } from '$lib/document-coordination';
import type { AccessKey } from '$lib/types/api';

const mocks = vi.hoisted(() => ({ confirm: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn(), afterNavigate: vi.fn() }));
vi.mock('$lib/stores/confirm', () => ({ confirmAction: mocks.confirm }));

const SECRET = `cak_${'0'.repeat(32)}_${'A'.repeat(43)}`;
const BASE = '/api/v1/agents/gardener/access-keys';
const planner: AccessKey = {
  access_key_id: 'fak_1', agent_id: 'gardener', name: 'Planner', status: 'not_shown', step_profile_id: 'system:federation',
  returns_documents: false, origin: null, expires_at: null, last_used_at: null, created_at: '2026-12-20T10:00:00Z',
};

let keys: AccessKey[];
let sent: { method: string; path: string; body: Record<string, unknown> | null }[];

function answer(method: string, path: string): Response {
  if (path === BASE && method === 'GET') return Response.json({ keys, card_url: 'https://a.example.org/card' });
  if (path === BASE) {
    keys = [planner];
    return Response.json(planner, { status: 201 });
  }
  if (path === `${BASE}/fak_1/secret`) {
    if (keys[0].status !== 'not_shown') return Response.json({ error: { code: 'already_shown', message: 'It was shown before.' } }, { status: 409 });
    keys = [{ ...planner, status: 'active' }];
    return Response.json({ secret: SECRET, card_url: 'https://a.example.org/card' });
  }
  if (path === `${BASE}/fak_1`) {
    keys = [];
    return Response.json({ ok: true });
  }
  if (path === '/api/v1/agents/gardener/federation') return Response.json({ step_profile_id: 'wide', returns_documents: true });
  if (path === '/api/v1/workflows/step-profiles') {
    return Response.json([
      { profile_id: 'system:federation', name: 'Web only', mode: 'hard', config: {} },
      { profile_id: 'wide', name: 'Garden tools', mode: 'hard', config: {} },
      { profile_id: 'system:default', name: 'Default', mode: 'soft', config: {} },
    ]);
  }
  return new Response('{}', { status: 404 });
}

describe('access keys of an agent', () => {
  beforeEach(async () => {
    await documentCoordination().beginLogin();
    await documentCoordination().verified('alice@example.org');
    keys = [];
    sent = [];
    mocks.confirm.mockReset().mockResolvedValue(true);
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost');
      const method = init?.method ?? 'GET';
      sent.push({ method, path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
      return answer(method, url.pathname);
    }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('issues a key with the choices of the agent, and shows it once', async () => {
    render(AccessKeys, { agentId: 'gardener', agentName: 'Gardener' });
    await fireEvent.click(await screen.findByRole('button', { name: 'New key' }));
    const dialog = await screen.findByRole('dialog', { name: 'New access key' });
    await waitFor(() => expect((within(dialog).getByRole('checkbox') as HTMLInputElement).checked).toBe(true));
    const issue = within(dialog).getByRole('button', { name: 'Issue key' }) as HTMLButtonElement;
    expect(issue.disabled).toBe(true);
    await fireEvent.input(within(dialog).getByLabelText('Program that gets the key'), { target: { value: 'Planner' } });
    await fireEvent.input(within(dialog).getByLabelText(/Address of the program/), { target: { value: 'https://planner.example.com' } });
    await fireEvent.click(issue);

    expect((await within(dialog).findByTestId('access-key-secret')).textContent).toBe(SECRET);
    expect(within(dialog).getByTestId('access-key-card').textContent).toBe('https://a.example.org/card');
    const body = sent.find((request) => request.method === 'POST' && request.path === BASE)?.body;
    expect(body).toMatchObject({ name: 'Planner', step_profile_id: 'wide', returns_documents: true, origin: 'https://planner.example.com' });
    const days = (Date.parse(String(body?.expires_at)) - Date.now()) / 86_400_000;
    expect(days).toBeGreaterThan(89.9);
    expect(days).toBeLessThan(90.1);

    // Nothing but the button closes it, and then the key is nowhere on the page.
    await fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByTestId('access-key-secret')).toBeTruthy();
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(document.body.textContent).not.toContain(SECRET);
    expect((await screen.findByText('Planner')).textContent).toContain('Planner');
    expect(screen.queryByRole('button', { name: /Show the key/ })).toBeNull();
    expect(sent.filter((request) => request.method === 'GET' && request.path === BASE)).toHaveLength(2);
  });

  it('shows a key that an agent issued, and says when somebody was faster', async () => {
    keys = [planner];
    render(AccessKeys, { agentId: 'gardener', agentName: 'Gardener' });
    expect(await screen.findByText('Not seen yet')).toBeTruthy();
    await fireEvent.click(screen.getByRole('button', { name: 'Show the key of Planner' }));
    const dialog = await screen.findByRole('dialog', { name: 'Key for Planner' });
    // It says what the agent chose, and opening the sheet does not use up the only look.
    await waitFor(() => expect(within(dialog).getByTestId('access-key-choices').textContent)
      .toBe('It can ask for the tools of “Web only” and never gets documents and files with results.'));
    expect(sent.some((request) => request.path.endsWith('/secret'))).toBe(false);
    keys = [{ ...planner, status: 'active' }];
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Show key' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('shown before');
  });

  it('asks before it revokes', async () => {
    keys = [{ ...planner, status: 'active' }];
    render(AccessKeys, { agentId: 'gardener', agentName: 'Gardener' });
    mocks.confirm.mockResolvedValueOnce(false);
    await fireEvent.click(await screen.findByRole('button', { name: 'Revoke the key of Planner' }));
    expect(sent.some((request) => request.method === 'DELETE')).toBe(false);
    await fireEvent.click(screen.getByRole('button', { name: 'Revoke the key of Planner' }));
    expect(await screen.findByText('No program has a key for this agent.')).toBeTruthy();
  });
});
