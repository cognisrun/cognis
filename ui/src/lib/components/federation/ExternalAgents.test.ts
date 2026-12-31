import 'fake-indexeddb/auto';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ExternalAgents from './ExternalAgents.svelte';
import { documentCoordination } from '$lib/document-coordination';
import type { ExternalAgent, ExternalAgentCard, ExternalWayIn } from '$lib/types/api';

const mocks = vi.hoisted(() => ({ chat: vi.fn(), confirm: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn(), afterNavigate: vi.fn() }));
vi.mock('$lib/chat/quick-chat', () => ({ openQuickChat: mocks.chat }));
vi.mock('$lib/stores/confirm', () => ({ confirmAction: mocks.confirm }));

const open: ExternalWayIn = { kind: 'none', header: null, token_url: null, scopes: [] };
const key: ExternalWayIn = { kind: 'api_key', header: 'X-Api-Key', token_url: null, scopes: [] };
const card: ExternalAgentCard = {
  name: 'Timetable <b>', description: 'Knows when trains go.', provider: 'Synthetic Railways', host: 'agent.example.net',
  card_url: 'https://agent.example.net/.well-known/agent-card.json', skills: [{ name: 'Trains', description: 'Finds a train.' }],
  streaming: false, takes_files: false, ways_in: [key], terms: 'terms-1',
};
const ready: ExternalAgent = {
  external_agent_id: 'fxa_1', agent_id: 'fed_fxa_1', name: 'Trains', own_name: 'Trains', status: 'ready', review: null,
  problem: null, card: { ...card, ways_in: [open] }, way_in: open, credential: null, client_id: null,
  local_conversation_id: null, created_at: '2026-12-20T10:00:00Z', updated_at: '2026-12-20T10:00:00Z',
};
const credential = {
  credential_id: 'timetable', label: 'Timetable', kind: 'token', scope: 'user', status: 'active', source: 'builtin',
  connection_id: null, field_names: ['token'],
};

let agents: ExternalAgent[];
let offered: ExternalAgentCard;
let sent: { method: string; path: string; body: unknown }[];
let refuse: { path: string; code: string; message: string } | null;

function answer(method: string, path: string): Response {
  if (refuse?.path === `${method} ${path}`) {
    return Response.json({ error: { code: refuse.code, message: refuse.message } }, { status: 409 });
  }
  if (path === '/api/v1/external-agents') return Response.json(method === 'GET' ? { agents } : ready);
  if (path === '/api/v1/external-agents/preview') return Response.json(offered);
  if (path === '/api/v1/credentials') return Response.json([credential]);
  if (path === '/api/v1/credential-stores') return Response.json([]);
  if (path.startsWith('/api/v1/external-agents/fxa_1')) return Response.json(method === 'DELETE' ? { ok: true } : agents[0]);
  return new Response('{}', { status: 404 });
}

const requests = (method: string) => sent.filter((request) => request.method === method);

describe('external agents', () => {
  beforeEach(async () => {
    await documentCoordination().beginLogin();
    await documentCoordination().verified('alice@example.org');
    agents = [];
    offered = card;
    sent = [];
    refuse = null;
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

  async function lookUp(address = 'https://agent.example.net'): Promise<HTMLElement> {
    render(ExternalAgents);
    await fireEvent.click(await screen.findByRole('button', { name: 'Add external agent' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add an external agent' });
    await fireEvent.input(within(dialog).getByLabelText('Address of its Agent Card'), { target: { value: address } });
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Continue' }));
    await within(dialog).findByText('Timetable <b>');
    return dialog;
  }

  it('shows what the card says as plain text, and adds the agent with a stored credential', async () => {
    const dialog = await lookUp();
    // The host stands apart from what the agent says of itself, and what it cannot do is said before.
    expect(within(dialog).getByText('agent.example.net')).toBeTruthy();
    expect(dialog.querySelector('b')).toBeNull();
    expect(dialog.textContent).toContain('It takes text, and at most text files.');
    expect(dialog.textContent).toContain('Its answers appear when they are finished');
    expect(dialog.textContent).toContain('Sent to agent.example.net only.');
    const add = within(dialog).getByRole('button', { name: 'Add agent' }) as HTMLButtonElement;
    expect(add.disabled).toBe(true);

    await waitFor(() => expect(requests('GET').some((request) => request.path === '/api/v1/credentials')).toBe(true));
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Choose the value of API key' }));
    const picker = await screen.findByRole('dialog', { name: 'Choose a value for API key' });
    await fireEvent.click(await within(picker).findByRole('radio', { name: /Timetable/ }));
    await fireEvent.click(within(picker).getByRole('button', { name: 'Use' }));
    await waitFor(() => expect(add.disabled).toBe(false));
    await fireEvent.click(add);
    await waitFor(() => expect(requests('POST').at(-1)).toEqual({
      method: 'POST', path: '/api/v1/external-agents',
      body: { url: card.card_url, name: '', terms: 'terms-1', way_in: 0, credential: '$credential:timetable.token', client_id: '' },
    }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('looks up a host without the rest of an address', async () => {
    await lookUp('agent.example.net');
    expect(requests('POST').at(-1)?.body).toEqual({ url: 'agent.example.net' });
  });

  it('shows the card again when the agent asks for something else by then', async () => {
    offered = { ...card, ways_in: [open] };
    const dialog = await lookUp();
    refuse = { path: 'POST /api/v1/external-agents', code: 'card_changed', message: 'The agent changed what it asks for.' };
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Add agent' }));
    expect((await within(dialog).findByRole('alert')).textContent).toContain('The agent changed');
    await waitFor(() => expect(requests('POST').filter((request) => request.path.endsWith('/preview'))).toHaveLength(2));
    // Nobody answers there any more: the sheet says so and stays usable.
    refuse = null;
    vi.stubGlobal('fetch', vi.fn(async (_: RequestInfo | URL, init?: RequestInit) => (init?.method === 'POST' && String(init.body).includes('terms')
      ? Response.json({ error: { code: 'card_changed', message: 'changed' } }, { status: 409 })
      : Response.json({ error: { code: 'agent_unreachable', message: 'This address is silent.' } }, { status: 503 }))));
    const again = within(dialog).getByRole('button', { name: 'Add agent' }) as HTMLButtonElement;
    await waitFor(() => expect(again.disabled).toBe(false));
    await fireEvent.click(again);
    await waitFor(() => expect(within(dialog).getByRole('alert').textContent).toContain('silent'));
    await waitFor(() => expect(again.disabled).toBe(false));
  });

  it('starts a chat only with an agent that is ready, and says what needs a look', async () => {
    agents = [{ ...ready, name: 'Parcels', status: 'review', review: 'way_in', problem: 'The agent asks for another way to authenticate.', card }];
    const view = render(ExternalAgents);
    expect(await screen.findByText('Needs review')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Start a chat/ })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Review Parcels' }));
    const dialog = await screen.findByRole('dialog', { name: 'Parcels' });
    expect(within(dialog).getByTestId('external-agent-problem').textContent).toContain('another way');
    view.unmount();

    agents = [ready];
    render(ExternalAgents);
    await fireEvent.click(await screen.findByRole('button', { name: 'Start a chat with Trains' }));
    expect(mocks.chat).toHaveBeenCalledWith({ agentId: 'fed_fxa_1', projectId: null });
  });

  it('renames without confirming anything again, and asks before it removes', async () => {
    agents = [ready];
    render(ExternalAgents);
    await fireEvent.click(await screen.findByRole('button', { name: 'Details of Trains' }));
    const dialog = await screen.findByRole('dialog', { name: 'Trains' });
    await fireEvent.input(within(dialog).getByLabelText('Your name for it'), { target: { value: 'Railway' } });
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(requests('PATCH')[0]?.body).toEqual({ name: 'Railway' }));
    expect(requests('PUT')).toEqual([]);

    await fireEvent.click(await screen.findByRole('button', { name: 'Details of Trains' }));
    mocks.confirm.mockResolvedValueOnce(false);
    await fireEvent.click(await screen.findByRole('button', { name: 'Remove' }));
    expect(requests('DELETE')).toEqual([]);
    await fireEvent.click(screen.getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(requests('DELETE')).toHaveLength(1));
  });
});
