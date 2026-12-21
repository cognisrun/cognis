import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { closeQuickChat, quickChatRequest } from '$lib/chat/quick-chat';
import ContinueWithAgent from './ContinueWithAgent.svelte';

const { projectDetail, toast } = vi.hoisted(() => ({ projectDetail: vi.fn(), toast: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { projects: { detail: projectDetail } } }));
vi.mock('$lib/stores/toasts', () => ({ addToast: toast }));

const projectOf = (agents: { agent_id: string; is_owned_by_caller: boolean }[]) => ({ project_id: 'proj_a', name: 'Marketing', agents });
const open = () => fireEvent.click(screen.getByRole('button', { name: 'Continue with agent' }));

describe('continue with an agent', () => {
  beforeEach(() => {
    projectDetail.mockReset(); toast.mockReset(); closeQuickChat();
  });

  it('starts the chat in the setup’s project, which it cannot leave, and offers only the agents of the person that work in it', async () => {
    // Atlas and Brook work in the project; the project's third agent is someone else's.
    projectDetail.mockResolvedValue(projectOf([
      { agent_id: 'atlas', is_owned_by_caller: true }, { agent_id: 'brook', is_owned_by_caller: true }, { agent_id: 'cedar', is_owned_by_caller: false },
    ]));
    render(ContinueWithAgent, { packageId: 'cognis.journal', projectId: 'proj_a', brief: null, values: {} });
    await open();
    await waitFor(() => expect(get(quickChatRequest)).not.toBeNull());
    expect(get(quickChatRequest)).toMatchObject({
      projectId: 'proj_a', lockProject: true, agentIds: ['atlas', 'brook'], title: 'Continue with an agent',
    });
    expect(get(quickChatRequest)?.text).toContain('Project ID: proj_a');
  });

  it('does not open the composer, and says why, when the project cannot be read', async () => {
    projectDetail.mockRejectedValue(new Error('offline'));
    render(ContinueWithAgent, { packageId: 'cognis.journal', projectId: 'proj_a', brief: null, values: {} });
    await open();
    await waitFor(() => expect(toast).toHaveBeenCalledWith('This project is no longer available to you.', 'error'));
    expect(get(quickChatRequest)).toBeNull();
  });

  it('offers every agent outside a project when the setup has no project', async () => {
    render(ContinueWithAgent, { packageId: 'cognis.journal', brief: null, values: {} });
    await open();
    await waitFor(() => expect(get(quickChatRequest)).not.toBeNull());
    expect(projectDetail).not.toHaveBeenCalled();
    expect(get(quickChatRequest)).toMatchObject({ projectId: null, lockProject: false, agentIds: null });
  });
});
