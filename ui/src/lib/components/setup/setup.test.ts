import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { beforeEach, expect, it, vi } from 'vitest';

import { inbox } from '$lib/stores/inbox';
import type { Agent, InboxItem, SetupView } from '$lib/types/api';
import InboxList from '$lib/components/InboxList.svelte';
import StepAssistant from './StepAssistant.svelte';
import SetupSettings from './SetupSettings.svelte';
import StepModels from './StepModels.svelte';
import StepStarters from './StepStarters.svelte';

const api = vi.hoisted(() => ({
  llmProviders: { list: vi.fn() },
  modelPlans: { list: vi.fn() },
  executor: { list: vi.fn() },
  doctor: { latest: vi.fn(), run: vi.fn() },
  packages: { list: vi.fn() },
  skills: { list: vi.fn() },
  agents: { detail: vi.fn(), update: vi.fn(), listAll: vi.fn() },
  setup: { get: vi.fn(), update: vi.fn(), startChat: vi.fn() },
  inbox: { fixStatus: vi.fn(), requestFix: vi.fn() },
}));
vi.mock('$lib/api/client', () => ({ api, asApiError: (error: Error) => error }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const plans = (system: string[]) => ({
  system_grades: system, plans: [], personal_plans: [], current: [], personal_current: [],
  recommended: null, personal_recommended: null,
});

beforeEach(() => {
  vi.clearAllMocks();
  api.llmProviders.list.mockResolvedValue({ items: [] });
  api.executor.list.mockResolvedValue([]);
  api.doctor.latest.mockRejectedValue(Object.assign(new Error('Not found'), { status: 404 }));
});

it('lets a person who is not an administrator continue on the instance’s models', async () => {
  api.modelPlans.list.mockResolvedValue(plans(['cognis/smart']));
  render(StepModels, { isAdmin: false, onContinue: vi.fn(), onNeedExecutor: vi.fn() });

  expect(await screen.findByRole('radio', { name: /Use this instance’s models/ })).toBeChecked();
  expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled();
  expect(screen.queryByRole('radio', { name: /Claude subscription/ })).not.toBeInTheDocument();
});

it('asks for an own subscription when the instance has no models', async () => {
  api.modelPlans.list.mockResolvedValue(plans([]));
  render(StepModels, { isAdmin: false, onContinue: vi.fn(), onNeedExecutor: vi.fn() });

  expect(await screen.findByRole('radio', { name: /Claude subscription/ })).toBeChecked();
  expect(screen.queryByRole('radio', { name: /instance’s models/ })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
});

it('holds an administrator on an instance without model grades', async () => {
  api.modelPlans.list.mockResolvedValue({
    ...plans([]),
    current: ['fast', 'standard', 'smart', 'frontier'].map((grade) => ({ grade, route_id: null, targets: [] })),
  });
  render(StepModels, { isAdmin: true, onContinue: vi.fn(), onNeedExecutor: vi.fn() });

  await screen.findByRole('radio', { name: /Claude subscription/ });
  expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: 'Check models' })).not.toBeInTheDocument();
});

const view = {
  state: { version: 1, status: 'in_progress', run_id: 'r', current_step: 'assistant', agent_id: 'ari', starters: null, timezone: null, language: null, kickoff_conversation_id: null, completed_at: null },
  main_assistant: { agent_id: 'ari', name: 'Ari' },
  starters: [
    { starter_id: 'journal', title: 'Journal and tasks', summary: 'Reminders.', apps: [{ package_id: 'cognis.journal', name: 'Journal' }], integrations: [], default: true },
    { starter_id: 'research', title: 'Research', summary: 'Nothing to install.', apps: [], integrations: [], default: false },
  ],
} as SetupView;
const ari = { agent_id: 'ari', name: 'Ari', display_name: 'Ari', agent_type: 'primary', status: 'active', tools: {}, skills: {} } as unknown as Agent;

it('lets the assistant manage Cognis only when the person turns it on', async () => {
  api.packages.list.mockResolvedValue([]);
  api.skills.list.mockResolvedValue([]);
  api.agents.detail.mockResolvedValue(ari);
  api.setup.update.mockResolvedValue(view);
  const onContinue = vi.fn(async () => {});
  render(StepAssistant, { view, onContinue, onBack: vi.fn(), onNeedExecutor: vi.fn() });

  const toggle = await screen.findByRole('switch', { name: 'Let my assistant manage Cognis' });
  expect(toggle).not.toBeChecked();
  await fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
  await waitFor(() => expect(onContinue).toHaveBeenCalled());
  expect(api.agents.update).not.toHaveBeenCalled();

  await fireEvent.click(toggle);
  await fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
  await waitFor(() => expect(api.agents.update).toHaveBeenCalled());
  expect(api.agents.update.mock.calls[0][1].tools.opt_in_builtin_tools).toContain('manage_agents');
});

it('replaces a stored language that is not a language tag', async () => {
  vi.spyOn(navigator, 'language', 'get').mockReturnValue('en-US');
  api.packages.list.mockResolvedValue([]);
  api.skills.list.mockResolvedValue([]);
  api.agents.detail.mockResolvedValue(ari);
  api.setup.update.mockResolvedValue(view);
  const stored = { ...view, state: { ...view.state, language: 'Czech, please' } };
  render(StepAssistant, { view: stored, onContinue: vi.fn(async () => {}), onBack: vi.fn(), onNeedExecutor: vi.fn() });

  const picker = await screen.findByRole('combobox', { name: 'Language' });
  expect(picker).toHaveValue('en');
  await fireEvent.click(screen.getByRole('button', { name: 'Continue' }));

  await waitFor(() => expect(api.setup.update).toHaveBeenCalled());
  expect(api.setup.update.mock.calls[0][0].language).toBe('en');
});

it('starts the first chat with the default starters', async () => {
  api.packages.list.mockResolvedValue([]);
  api.setup.update.mockResolvedValue(view);
  api.setup.startChat.mockResolvedValue({ conversation_id: 'conv_1' });
  const onStarted = vi.fn(async () => {});
  render(StepStarters, { view, onStarted, onBack: vi.fn() });

  expect(screen.getByRole('checkbox', { name: /Journal and tasks/ })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: /Research/ })).not.toBeChecked();
  await fireEvent.click(screen.getByRole('button', { name: 'Start chat' }));

  await waitFor(() => expect(onStarted).toHaveBeenCalledWith('conv_1'));
  expect(api.setup.update).toHaveBeenCalledWith({ action: 'step', step: 'chat', starters: ['journal'] });
});

it('sends a system notice to the assistant for the occurrence shown', async () => {
  api.inbox.fixStatus.mockResolvedValue({ agent_id: 'ari', agent_name: 'Ari', conversation_id: null, state: 'none' });
  api.inbox.requestFix.mockResolvedValue({ agent_id: 'ari', agent_name: 'Ari', conversation_id: 'conv_1', state: 'working' });
  inbox.set({
    items: [{
      notification_id: 'n1', kind: 'doctor.check_failed', title: 'Check failed: Smart', body: 'Did not answer.',
      href: '/settings?tab=setup', created_at: '2027-01-01T10:00:00Z', read_at: null, severity: 'warning', occurrence: 3, fix_available: true,
    } as InboxItem],
    unreadCount: 1, loading: false, error: null, cursor: null, unreadOnly: false, initialized: true,
  });
  render(InboxList);

  await fireEvent.click(await screen.findByRole('button', { name: 'Ask Ari to fix it' }));

  await waitFor(() => expect(api.inbox.requestFix).toHaveBeenCalled());
  expect(api.inbox.requestFix.mock.calls[0][0]).toBe('n1');
  expect(api.inbox.requestFix.mock.calls[0][1].occurrence).toBe(3);
  expect(screen.getByRole('img', { name: 'Warning' })).toBeInTheDocument();
});

it('lets the person turn management on and off again from Settings', async () => {
  api.setup.get.mockResolvedValue(view);
  api.agents.listAll.mockResolvedValue([ari]);
  api.agents.detail.mockResolvedValue(ari);
  api.skills.list.mockResolvedValue([]);
  render(SetupSettings);

  const toggle = await screen.findByRole('switch', { name: 'Let my assistant manage Cognis' });
  await waitFor(() => expect(toggle).toBeEnabled());
  expect(toggle).not.toBeChecked();
  await fireEvent.click(toggle);

  await waitFor(() => expect(api.agents.update).toHaveBeenCalled());
  expect(api.agents.update.mock.calls[0][1].tools.opt_in_builtin_tools).toContain('manage_agents');
});
