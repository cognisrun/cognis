import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fixture, packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import AppView from './AppView.svelte';

vi.mock('$lib/projects/icon-catalog', () => ({ projectIconCatalog: [] }));
const { configuration, detail, catalog, listAll, projectDetail, session } = vi.hoisted(() => ({
  configuration: vi.fn(), detail: vi.fn(), catalog: vi.fn(), listAll: vi.fn(), projectDetail: vi.fn(), session: { role: 'user' },
}));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: 'owner@example.com', role: session.role } }); return () => {}; } } }));
vi.mock('$lib/api/client', () => ({
  api: { packages: { configuration, detail }, store: { catalog }, agents: { listAll }, projects: { detail: projectDetail } },
}));

const { teamDetail, followupDetail } = storeFixtures(packagesSource());

describe('app detail', () => {
  beforeEach(() => {
    session.role = 'user';
    configuration.mockReset(); detail.mockReset(); catalog.mockReset(); listAll.mockReset(); projectDetail.mockReset();
    detail.mockResolvedValue(fixture((all) => all.package));
    catalog.mockResolvedValue({ listings: [], categories: [], featured: null });
    listAll.mockResolvedValue([]);
    projectDetail.mockResolvedValue({
      project_id: 'proj_marketing', name: 'Marketing',
      agents: [{ agent_id: 'atlas', agent_name: 'atlas', agent_display_name: 'Research helper' }, { agent_id: 'brook', agent_name: 'Inbox helper', agent_display_name: null }],
    });
  });

  describe('for a colleague’s project app, which the person can read but not change', () => {
    it('shows health and what it set up, says who manages it, and offers no change', async () => {
      configuration.mockResolvedValue(teamDetail);
      render(AppView, { configurationId: teamDetail.id });
      expect(await screen.findByRole('heading', { level: 1, name: 'Team Journal' })).toBeInTheDocument();
      expect(screen.getByTestId('managed-by')).toHaveTextContent('Managed by Alice Novak');
      expect(await screen.findByTestId('app-project')).toHaveTextContent('Marketing');
      const card = screen.getByTestId('health-card');
      expect(within(card).getAllByTestId('health-issue')).toHaveLength(2);
      expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled();
      // Settings, Remove, plan again and every repair action belong to the person who set the app up.
      for (const name of ['Settings', 'Remove', 'Plan again', 'Review settings']) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
      // The task and the schedules are the owner's: no link leads to something the reader cannot open.
      expect(within(card).queryByRole('link', { name: 'Open task' })).not.toBeInTheDocument();
      expect(within(card).queryByRole('link', { name: 'Open schedule' })).not.toBeInTheDocument();
      const resources = screen.getByRole('list', { name: 'What it set up' });
      expect(resources.querySelectorAll('a[href^="/schedules/"]')).toHaveLength(0);
      expect(within(resources).getAllByText('Schedule')).not.toHaveLength(0);
      // The project's agents are named for people who do not own them; a colleague's other agent is just "an agent".
      expect(await within(resources).findByText('Research helper')).toBeInTheDocument();
      expect(resources).toHaveTextContent('Inbox helper');
      expect(resources).toHaveTextContent('an agent');
      expect(resources).not.toHaveTextContent(/\b(atlas|brook|cedar)\b/);
    });

    it('offers no change to a reader even when the app needs attention', async () => {
      configuration.mockResolvedValue({ ...teamDetail, status: 'needs_attention', status_detail: 'The last change did not finish.', health: { status: 'error', issues: [] } });
      render(AppView, { configurationId: teamDetail.id });
      expect(await screen.findByTestId('needs-attention')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Review settings' })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Settings' })).not.toBeInTheDocument();
    });
  });

  describe('for an app the person manages', () => {
    it('offers Settings, Remove and plan again, and does not say who manages it', async () => {
      configuration.mockResolvedValue(followupDetail);
      render(AppView, { configurationId: followupDetail.id });
      expect(await screen.findByRole('heading', { level: 1, name: 'Follow-up Journal' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Settings' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Remove' })).toBeInTheDocument();
      expect(screen.getAllByRole('button', { name: 'Plan again' }).length).toBeGreaterThan(0);
      expect(screen.queryByTestId('managed-by')).not.toBeInTheDocument();
      expect(projectDetail).not.toHaveBeenCalled();
      // The person's own schedules open.
      expect(screen.getByRole('list', { name: 'What it set up' }).querySelectorAll('a[href^="/schedules/"]').length).toBeGreaterThan(0);
    });

    it('still offers nothing to a viewer account', async () => {
      session.role = 'viewer';
      configuration.mockResolvedValue(followupDetail);
      render(AppView, { configurationId: followupDetail.id });
      await screen.findByRole('heading', { level: 1, name: 'Follow-up Journal' });
      expect(screen.queryByRole('button', { name: 'Settings' })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Plan again' })).not.toBeInTheDocument();
    });
  });

  it('names the owner by email when the account has no name', async () => {
    configuration.mockResolvedValue({ ...teamDetail, owner_name: null });
    render(AppView, { configurationId: teamDetail.id });
    expect(await screen.findByTestId('managed-by')).toHaveTextContent('Managed by alice@example.org');
  });

  it('uses the project’s agent names when the person’s own agent list fails, and an agent otherwise, never an ID', async () => {
    listAll.mockRejectedValue(new Error('offline'));
    configuration.mockResolvedValue(teamDetail);
    render(AppView, { configurationId: teamDetail.id });
    const resources = await screen.findByRole('list', { name: 'What it set up' });
    await within(resources).findByText('Research helper');
    expect(resources).toHaveTextContent('Inbox helper');
    expect(resources).toHaveTextContent('an agent');
    expect(resources).not.toHaveTextContent(/\b(atlas|brook|cedar)\b/);
  });

  it('says an agent, never its ID, when neither the person’s agents nor the project can be read', async () => {
    listAll.mockRejectedValue(new Error('offline'));
    projectDetail.mockRejectedValue(new Error('offline'));
    configuration.mockResolvedValue(teamDetail);
    render(AppView, { configurationId: teamDetail.id });
    const resources = await screen.findByRole('list', { name: 'What it set up' });
    await waitFor(() => expect(resources).not.toHaveTextContent(/\b(atlas|brook|cedar)\b/));
    expect(resources).toHaveTextContent('an agent');
  });

  it('never shows an agent ID while the names are still loading', async () => {
    listAll.mockReturnValue(new Promise(() => {}));
    projectDetail.mockReturnValue(new Promise(() => {}));
    configuration.mockResolvedValue(teamDetail);
    render(AppView, { configurationId: teamDetail.id });
    const resources = await screen.findByRole('list', { name: 'What it set up' });
    expect(resources).not.toHaveTextContent(/\b(atlas|brook|cedar)\b/);
    expect(resources).toHaveTextContent('an agent');
  });

  it('keeps the project’s agent names after Check again', async () => {
    configuration.mockResolvedValue(teamDetail);
    render(AppView, { configurationId: teamDetail.id });
    const resources = await screen.findByRole('list', { name: 'What it set up' });
    await within(resources).findByText('Research helper');
    await fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(configuration).toHaveBeenCalledTimes(2));
    expect(within(resources).getByText('Research helper')).toBeInTheDocument();
  });

  it('keeps working when the project cannot be read: no chip, no names, no error', async () => {
    projectDetail.mockRejectedValue(new Error('gone'));
    configuration.mockResolvedValue(teamDetail);
    render(AppView, { configurationId: teamDetail.id });
    expect(await screen.findByRole('heading', { level: 1, name: 'Team Journal' })).toBeInTheDocument();
    expect(screen.queryByTestId('app-project')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
