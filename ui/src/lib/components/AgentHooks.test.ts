import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, waitFor } from '@testing-library/svelte';
import { writable } from 'svelte/store';
import AgentHooks from './AgentHooks.svelte';
import { addToast } from '$lib/stores/toasts';

const mocks = vi.hoisted(() => ({
  list: vi.fn(), assignments: vi.fn(), assign: vi.fn(), unassign: vi.fn()
}));
vi.mock('$lib/api/client', () => ({
  api: { hooks: mocks }, asApiError: (error: Error) => error
}));
vi.mock('$lib/stores/auth', () => ({ auth: writable({ user: { role: 'user' } }) }));
vi.mock('$lib/stores/toasts', () => ({ addToast: vi.fn() }));

const recall = {
  hook_id: 'system:recall-reminder', name: 'Recall relevant memories', bundled: true,
  description: 'Consider memory search.', trigger: 'user_message', idle_seconds: 1500, mode: 'inject'
};
const memory = {
  hook_id: 'system:memory-consolidation', name: 'Consolidate useful memories', bundled: true,
  description: 'Keeps durable knowledge.', trigger: 'conversation_idle', idle_seconds: 1500,
  mode: 'fork', combinable: true
};
const capture = {
  hook_id: 'app:cognis.journal:capture', name: 'Capture open loops', bundled: false,
  package_id: 'cognis.journal', package_version: '1.5.0', description: 'Writes open loops.',
  trigger: 'conversation_idle', idle_seconds: 1500, mode: 'fork', combinable: true
};

describe('AgentHooks', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mocks.list.mockResolvedValue({ items: [recall, memory, capture] });
    mocks.assignments.mockResolvedValue({ items: [] });
    mocks.assign.mockImplementation(async (_agent, assignment) => assignment);
    mocks.unassign.mockResolvedValue({ ok: true });
  });
  it('lists every hook by when it runs, with its source', async () => {
    const view = render(AgentHooks, { agentId: 'hook-owner-agent' });
    await view.findByText('When a chat goes quiet');
    expect(view.getByText('While the agent works')).toBeTruthy();
    expect(view.getByText(/run together in one background pass/)).toBeTruthy();
    expect(view.getByText('App · After 25 min idle')).toBeTruthy();
    for (const name of ['Recall relevant memories', 'Consolidate useful memories', 'Capture open loops']) {
      expect(view.getByRole('switch', { name })).not.toBeChecked();
    }
  });
  it('turns a hook on and off with its switch through agent-scoped APIs', async () => {
    const view = render(AgentHooks, { agentId: 'hook-owner-agent' });
    await fireEvent.click(await view.findByRole('switch', { name: 'Capture open loops' }));
    await waitFor(() => expect(mocks.assign).toHaveBeenCalledWith('hook-owner-agent', {
      hook_id: 'app:cognis.journal:capture', enabled: true, parameters: {}, run_separately: false
    }));
    expect(addToast).toHaveBeenLastCalledWith('Hook turned on.', 'success');
    await waitFor(() => expect(view.getByRole('switch', { name: 'Capture open loops' })).toBeChecked());
    await fireEvent.click(view.getByRole('switch', { name: 'Capture open loops' }));
    await waitFor(() => expect(mocks.assign).toHaveBeenLastCalledWith('hook-owner-agent', {
      hook_id: 'app:cognis.journal:capture', enabled: false, parameters: {}, run_separately: false
    }));
    expect(addToast).toHaveBeenLastCalledWith('Hook turned off.', 'success');
  });
  it('lets an idle hook run on its own and keeps its parameters', async () => {
    mocks.assignments.mockResolvedValue({ items: [{
      hook_id: 'system:memory-consolidation', enabled: true, parameters: { limit: 2 }, run_separately: false
    }] });
    const view = render(AgentHooks, { agentId: 'hook-owner-agent' });
    await fireEvent.click(await view.findByRole('button', { name: 'Options for Consolidate useful memories' }));
    await fireEvent.click(view.getByRole('switch', { name: /Run on its own/ }));
    await waitFor(() => expect(mocks.assign).toHaveBeenCalledWith('hook-owner-agent', {
      hook_id: 'system:memory-consolidation', enabled: true, parameters: { limit: 2 }, run_separately: true
    }));
    expect(await view.findByText('Bundled · After 25 min idle · Runs on its own')).toBeTruthy();
  });
  it('reports a refused switch without claiming it and restores its state', async () => {
    let rejectSave!: (error: Error) => void;
    mocks.assign.mockImplementation(() => new Promise((_resolve, reject) => { rejectSave = reject; }));
    const view = render(AgentHooks, { agentId: 'hook-owner-agent' });
    const toggle = await view.findByRole('switch', { name: 'Recall relevant memories' });
    await fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(toggle).toBeDisabled();
    rejectSave(new Error('Memory is disabled'));
    await waitFor(() => expect(view.getByRole('alert').textContent).toContain('Memory is disabled'));
    expect(toggle).not.toBeChecked();
    expect(toggle).toBeEnabled();
    expect(addToast).not.toHaveBeenCalled();
  });
  it('confirms parameter saves without claiming success for invalid JSON', async () => {
    mocks.assignments.mockResolvedValue({ items: [{
      hook_id: 'system:recall-reminder', enabled: true, parameters: {}
    }] });
    const view = render(AgentHooks, { agentId: 'hook-owner-agent' });
    await fireEvent.click(await view.findByRole('button', { name: 'Options for Recall relevant memories' }));
    expect(view.queryByRole('switch', { name: /Run on its own/ })).toBeNull();
    const input = view.getByRole('textbox', { name: 'Parameter overrides (JSON object)' });
    await fireEvent.input(input, { target: { value: '[]' } });
    await fireEvent.click(view.getByRole('button', { name: 'Save parameters' }));
    expect(addToast).not.toHaveBeenCalled();
    expect(mocks.assign).not.toHaveBeenCalled();
    await fireEvent.input(input, { target: { value: '{"limit":2}' } });
    await fireEvent.click(view.getByRole('button', { name: 'Save parameters' }));
    await waitFor(() => expect(addToast).toHaveBeenCalledWith('Hook parameters saved.', 'success'));
  });
  it('removes an assignment whose app was removed', async () => {
    mocks.assignments.mockResolvedValue({ items: [{
      hook_id: 'app:example.notes:digest', enabled: true, parameters: {}
    }] });
    const view = render(AgentHooks, { agentId: 'hook-owner-agent' });
    await view.findByText('app:example.notes:digest');
    await fireEvent.click(view.getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(mocks.unassign).toHaveBeenCalledWith(
      'hook-owner-agent', 'app:example.notes:digest'
    ));
    expect(addToast).toHaveBeenLastCalledWith('Hook removed.', 'success');
    await waitFor(() => expect(view.queryByText('app:example.notes:digest')).toBeNull());
  });
});
