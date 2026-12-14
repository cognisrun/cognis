import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '$lib/types/api';
import ContinueWithAgent from './ContinueWithAgent.svelte';

const { listAll, projectDetail, projectList, start, go } = vi.hoisted(() => ({
  listAll: vi.fn(), projectDetail: vi.fn(), projectList: vi.fn(), start: vi.fn(), go: vi.fn(),
}));
vi.mock('$lib/api/client', () => ({ api: { agents: { listAll }, projects: { detail: projectDetail, list: projectList } } }));
vi.mock('$lib/chat/start-conversation', () => ({ newStartAttempt: () => ({}), startSeededConversation: start }));
vi.mock('$app/navigation', () => ({ goto: go }));

const agent = (id: string, name: string) => ({
  agent_id: id, name, display_name: name, agent_type: 'primary', status: 'active', agent_profiles: {}, default_agent_profile_id: null,
}) as unknown as Agent;
const projectOf = (agents: { agent_id: string; is_owned_by_caller: boolean }[]) => ({ project_id: 'proj_a', name: 'Marketing', agents });

describe('continue with an agent', () => {
  beforeEach(() => {
    listAll.mockReset(); projectDetail.mockReset(); projectList.mockReset(); start.mockReset(); go.mockReset();
    listAll.mockResolvedValue([agent('atlas', 'Atlas'), agent('brook', 'Brook'), agent('dune', 'Dune')]);
    projectList.mockResolvedValue([{ project_id: 'proj_a', name: 'Marketing', status: 'active', caller_role: 'member' }]);
    start.mockResolvedValue('conv_1');
  });

  const agentSelect = () => screen.getAllByRole('combobox')[0];
  const names = () => Array.from(agentSelect().querySelectorAll('option')).map((option) => option.textContent).filter((text) => !/Select an agent|No active primary agents/.test(text ?? ''));

  it('starts the chat in the setup’s project, shows it read-only and offers only the agents that work in it', async () => {
    // Atlas and Brook work in the project; the project's third agent is someone else's; Dune works elsewhere.
    projectDetail.mockResolvedValue(projectOf([
      { agent_id: 'atlas', is_owned_by_caller: true }, { agent_id: 'brook', is_owned_by_caller: true }, { agent_id: 'cedar', is_owned_by_caller: false },
    ]));
    render(ContinueWithAgent, { packageId: 'cognis.journal', projectId: 'proj_a', brief: null, values: {} });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue with agent' }));
    expect(await screen.findByTestId('new-chat-project')).toHaveTextContent('Marketing');
    // The project is a line of text: there is nothing to change.
    expect(screen.getAllByRole('combobox')).toHaveLength(agentSelect() ? 2 : 0);
    expect(screen.queryByRole('combobox', { name: /project/i })).not.toBeInTheDocument();
    await waitFor(() => expect(names()).toEqual(['Atlas', 'Brook']));

    await fireEvent.click(screen.getByRole('button', { name: 'Start and send' }));
    await waitFor(() => expect(start).toHaveBeenCalledOnce());
    expect(start.mock.calls[0][0]).toMatchObject({ projectId: 'proj_a', agentId: 'atlas' });
    expect(start.mock.calls[0][1].message).toContain('Project ID: proj_a');
    expect(go).toHaveBeenCalledWith('/chat/conv_1');
  });

  it('ignores the late answer of a cancelled opening, so the chat starts in the project of the opening that stands', async () => {
    let finishMarketing!: (value: unknown) => void;
    projectDetail.mockImplementation((id: string) => (id === 'proj_a'
      ? new Promise((resolve) => { finishMarketing = resolve; })
      : Promise.resolve({ project_id: 'proj_b', name: 'Design', agents: [{ agent_id: 'brook', is_owned_by_caller: true }] })));
    const view = render(ContinueWithAgent, { packageId: 'cognis.journal', projectId: 'proj_a', brief: null, values: {} });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue with agent' }));
    await screen.findByRole('button', { name: 'Start and send' });
    // Cancel while Marketing is still loading, switch the setup to Design, and open the handoff again.
    await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await view.rerender({ packageId: 'cognis.journal', projectId: 'proj_b', brief: null, values: {} });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue with agent' }));
    expect(await screen.findByTestId('new-chat-project')).toHaveTextContent('Design');
    await waitFor(() => expect(names()).toEqual(['Brook']));

    // Marketing answers last: it must not replace Design's project or agents.
    finishMarketing({ project_id: 'proj_a', name: 'Marketing', agents: [{ agent_id: 'atlas', is_owned_by_caller: true }] });
    // A macrotask yield: every promise continuation of the late answer has run when it returns.
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByTestId('new-chat-project')).toHaveTextContent('Design');
    expect(names()).toEqual(['Brook']);
    await fireEvent.click(screen.getByRole('button', { name: 'Start and send' }));
    await waitFor(() => expect(start).toHaveBeenCalledOnce());
    expect(start.mock.calls[0][0]).toMatchObject({ projectId: 'proj_b', agentId: 'brook' });
    expect(start.mock.calls[0][1].message).toContain('Project ID: proj_b');
  });

  it('offers no agent, and cannot start, when the project cannot be read', async () => {
    projectDetail.mockRejectedValue(new Error('offline'));
    render(ContinueWithAgent, { packageId: 'cognis.journal', projectId: 'proj_a', brief: null, values: {} });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue with agent' }));
    expect(await screen.findByText('This project is no longer available to you.')).toBeInTheDocument();
    expect(names()).toEqual([]);
    expect(screen.getByRole('button', { name: 'Start and send' })).toBeDisabled();
    expect(start).not.toHaveBeenCalled();
  });

  it('keeps offering every agent and the project choice when the setup has no project', async () => {
    render(ContinueWithAgent, { packageId: 'cognis.journal', brief: null, values: {} });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue with agent' }));
    await waitFor(() => expect(names()).toEqual(['Atlas', 'Brook', 'Dune']));
    expect(projectDetail).not.toHaveBeenCalled();
    expect(screen.getAllByRole('combobox')).toHaveLength(3);
  });
});
