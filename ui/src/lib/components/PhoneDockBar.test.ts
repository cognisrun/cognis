import { render, screen } from '@testing-library/svelte';
import { afterEach, expect, it, vi } from 'vitest';

import { auth } from '$lib/stores/auth';
import { mainAssistantId } from '$lib/stores/main-assistant';
import PhoneDockBar from './PhoneDockBar.svelte';

const api = vi.hoisted(() => ({
  setup: { get: vi.fn() },
  packages: { configurations: vi.fn() },
  agents: { listAll: vi.fn() },
  userPreferences: { dockOpenItems: vi.fn().mockResolvedValue({ items: [] }), dockOpenItemChange: vi.fn() },
}));
vi.mock('$lib/api/client', () => ({ api, asApiError: (error: Error) => error }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), afterNavigate: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('$app/stores', async () => {
  const { readable } = await import('svelte/store');
  return { page: readable({ url: new URL('http://localhost/library') }) };
});
vi.mock('$lib/ws/client', async (actual) => ({
  ...await actual<typeof import('$lib/ws/client')>(),
  wsClient: { subscribe: () => () => undefined, send: vi.fn() },
}));

afterEach(() => {
  mainAssistantId.set(null);
  window.innerWidth = 1024;
});

it('shows the main assistant on a phone that opened straight into a page', async () => {
  window.innerWidth = 390;
  vi.spyOn(auth, 'subscribe').mockImplementation((run) => {
    run({ status: 'authenticated', user: { email: 'alice@example.com' } } as never);
    return () => undefined;
  });
  api.setup.get.mockResolvedValue({ main_assistant: { agent_id: 'ari', name: 'Ari' } });
  api.packages.configurations.mockResolvedValue([]);
  api.agents.listAll.mockResolvedValue([
    { agent_id: 'ari', name: 'Ari', display_name: 'Ari', agent_type: 'primary', status: 'active' },
  ]);

  render(PhoneDockBar);

  expect(await screen.findByTestId('workspace-dock-agent-ari')).toBeInTheDocument();
});
