import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PackageConfigurationDetail, PackageDetail } from '$lib/types/api';
import { apiError, fixture } from '$lib/packages.fixtures';
import PlanFlow from './PlanFlow.svelte';

const { createPlan, applyPlan, libraryList, libraryItem, projectList, projectDetail } = vi.hoisted(() => ({
  createPlan: vi.fn(), applyPlan: vi.fn(), libraryList: vi.fn(), libraryItem: vi.fn(), projectList: vi.fn(), projectDetail: vi.fn(),
}));
vi.mock('$lib/api/client', () => ({
  api: {
    packages: { createPlan, applyPlan },
    agents: { listAll: vi.fn().mockResolvedValue([]) },
    projects: { list: projectList, detail: projectDetail },
    library: { list: libraryList, item: libraryItem },
  },
}));
vi.mock('$lib/stores/auth', async () => {
  const { readable } = await import('svelte/store');
  return { auth: readable({ user: { email: 'alice@example.org', role: 'user' } }) };
});

const detail = (): PackageDetail => fixture((all) => all.package);
const configuration = (): PackageConfigurationDetail => fixture((all) => all.configuration);
const pickJournal = async () => {
  await fireEvent.click(screen.getByRole('button', { name: 'Choose file' }));
  await fireEvent.click(await screen.findByRole('button', { name: /main\.duckdb/ }));
};

describe('plan flow', () => {
  beforeEach(() => {
    createPlan.mockReset(); applyPlan.mockReset(); libraryItem.mockReset(); projectList.mockReset(); projectDetail.mockReset();
    projectList.mockResolvedValue([]);
    projectDetail.mockResolvedValue({ project_id: 'proj_a', name: 'Marketing', caller_role: 'member', status: 'active', agents: [] });
    libraryList.mockResolvedValue({ items: [{ id: 'art_1', title: 'main.duckdb' }], next_cursor: null });
    libraryItem.mockResolvedValue({ id: 'art_1', title: 'main.duckdb' });
  });

  it('plans a removal exactly once and keeps the reviewed plan while it is open', async () => {
    createPlan.mockResolvedValue(fixture((all) => all.plans.remove));
    render(PlanFlow, { kind: 'remove', detail: detail(), configuration: configuration(), onClose: vi.fn() });
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(createPlan).toHaveBeenCalledOnce();
    expect(createPlan).toHaveBeenCalledWith({ package_id: 'cognis.journal', configuration_id: configuration().id, action: 'remove' });
  });

  it('moves the app data to Trash only when the owner ticks it, and plans the removal again', async () => {
    createPlan.mockResolvedValue(fixture((all) => all.plans.remove));
    render(PlanFlow, { kind: 'remove', detail: detail(), configuration: configuration(), onClose: vi.fn() });
    const box = screen.getByRole('checkbox', { name: 'Also delete app data (moved to Trash)' });
    expect(box).not.toBeChecked();
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
    expect(createPlan).toHaveBeenCalledWith({ package_id: 'cognis.journal', configuration_id: configuration().id, action: 'remove' });

    await fireEvent.click(box);
    await waitFor(() => expect(createPlan).toHaveBeenCalledTimes(2));
    expect(createPlan).toHaveBeenLastCalledWith({
      package_id: 'cognis.journal', configuration_id: configuration().id, action: 'remove', trash_data: true,
    });
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
  });

  it('does not plan again after a failed removal plan until the owner retries', async () => {
    createPlan.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(fixture((all) => all.plans.remove));
    render(PlanFlow, { kind: 'remove', detail: detail(), configuration: configuration(), onClose: vi.fn() });
    expect(await screen.findByRole('alert')).toHaveTextContent('Planning the removal failed');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(createPlan).toHaveBeenCalledOnce();
    await fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
  });

  it('opens Settings with the saved configuration, create-only fields locked, even from reactive state', async () => {
    const saved = configuration();
    createPlan.mockResolvedValue(fixture((all) => all.plans.update));
    render(PlanFlow, { kind: 'settings', detail: detail(), configuration: new Proxy(saved, {}), onClose: vi.fn() });
    expect(screen.getAllByLabelText(/^Schedule/)[0]).toHaveValue((saved.config.collector as { cron: string }).cron);
    expect(screen.getByLabelText(/^Time zone/)).toBeDisabled();
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    // Blank text values are left out; the server fills their defaults.
    const { triage_rules: _blank, ...config } = saved.config;
    await waitFor(() => expect(createPlan).toHaveBeenCalledWith({ package_id: 'cognis.journal', configuration_id: saved.id, action: 'configure', config: { ...config, capture_agents: [] } }));
  });

  it('returns a stale adoption to its form with the chosen inputs, so ambiguity can be resolved again', async () => {
    const adopting = detail();
    const ambiguous = fixture((all) => all.errors.adopt_ambiguous);
    const copy = (ambiguous.body.error.details as { candidates: { collect: { schedule_id: string; name: string }[] } }).candidates.collect[1];
    createPlan.mockResolvedValueOnce(fixture((all) => all.plans.adopt))
      .mockRejectedValueOnce(apiError(ambiguous))
      .mockResolvedValueOnce({ ...fixture((all) => all.plans.adopt), plan_id: 'pplan_next' });
    applyPlan.mockRejectedValue(apiError(fixture((all) => all.errors.plan_stale)));
    render(PlanFlow, { kind: 'adopt', detail: adopting, onClose: vi.fn() });
    await pickJournal();
    await fireEvent.click(screen.getByRole('button', { name: 'Review adoption' }));
    await fireEvent.click(await screen.findByRole('button', { name: 'Apply' }));
    await fireEvent.click(await screen.findByRole('button', { name: 'Plan again' }));
    expect(createPlan).toHaveBeenCalledOnce();
    expect(await screen.findByRole('button', { name: 'Review adoption' })).toBeEnabled();
    expect(screen.getByText('main.duckdb')).toBeInTheDocument();

    // The server now finds two matching schedules: pick one for the slot.
    await fireEvent.click(screen.getByRole('button', { name: 'Review adoption' }));
    await fireEvent.click(await screen.findByRole('radio', { name: new RegExp(copy.name.replace(/[()]/g, '\\$&')) }));
    await fireEvent.click(screen.getByRole('button', { name: 'Review adoption' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledTimes(3));
    expect(createPlan).toHaveBeenLastCalledWith({
      package_id: 'cognis.journal', action: 'adopt', adopt: { journal: 'art_1', select: { collect: copy.schedule_id } },
    });
  });

  it('does not offer to adopt again after a failed adoption', async () => {
    createPlan.mockResolvedValue(fixture((all) => all.plans.adopt));
    applyPlan.mockResolvedValue(fixture((all) => all.apply.failed));
    render(PlanFlow, { kind: 'adopt', detail: detail(), onClose: vi.fn() });
    await pickJournal();
    await fireEvent.click(screen.getByRole('button', { name: 'Review adoption' }));
    await fireEvent.click(await screen.findByRole('button', { name: 'Apply' }));
    expect(await screen.findByRole('link', { name: 'Open the app in the Store' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Plan again' })).not.toBeInTheDocument();
  });

  it('plans a stale change again with the same entries instead of going back to defaults', async () => {
    const reviewed = fixture((all) => all.plans.update);
    createPlan.mockResolvedValueOnce(reviewed).mockResolvedValueOnce({ ...reviewed, plan_id: 'pplan_next', plan_hash: 'h'.repeat(64) });
    applyPlan.mockRejectedValue(apiError(fixture((all) => all.errors.plan_stale)));
    render(PlanFlow, { kind: 'settings', detail: detail(), configuration: configuration(), onClose: vi.fn() });
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    await fireEvent.click(await screen.findByRole('button', { name: 'Apply' }));
    await fireEvent.click(await screen.findByRole('button', { name: 'Plan again' }));
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
    expect(createPlan).toHaveBeenCalledTimes(2);
    expect(createPlan).toHaveBeenLastCalledWith(createPlan.mock.calls[0][0]);
  });

  it('adopts into the project the setup started from', async () => {
    createPlan.mockResolvedValue(fixture((all) => all.plans.adopt));
    render(PlanFlow, { kind: 'adopt', detail: detail(), projectId: 'proj_a', onClose: vi.fn() });
    expect(await screen.findByTestId('project-choice')).toHaveTextContent('Marketing');
    await pickJournal();
    await fireEvent.click(screen.getByRole('button', { name: 'Review adoption' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan).toHaveBeenCalledWith({ package_id: 'cognis.journal', action: 'adopt', project_id: 'proj_a', adopt: { journal: 'art_1' } });
  });

  it('keeps the project picker still while an adoption is being planned', async () => {
    projectList.mockResolvedValue([
      { project_id: 'proj_a', name: 'Marketing', caller_role: 'member', status: 'active' }, { project_id: 'proj_c', name: 'Design', caller_role: 'manager', status: 'active' },
    ]);
    let finish!: (value: unknown) => void;
    createPlan.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(PlanFlow, { kind: 'adopt', detail: detail(), onClose: vi.fn() });
    const select = await screen.findByRole('combobox', { name: 'Project' });
    await fireEvent.change(select, { target: { value: 'proj_a' } });
    await pickJournal();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Review adoption' })).toBeEnabled());
    await fireEvent.click(screen.getByRole('button', { name: 'Review adoption' }));
    expect(await screen.findByRole('button', { name: 'Planning…' })).toBeDisabled();
    expect(select).toBeDisabled();
    finish(fixture((all) => all.plans.adopt));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).toMatchObject({ project_id: 'proj_a' });
  });

  it('shows the message the server gives when the document cannot be adopted into the project', async () => {
    createPlan.mockRejectedValue(apiError(fixture((all) => all.errors.adopt_invalid)));
    const { body } = fixture((all) => all.errors.adopt_invalid);
    render(PlanFlow, { kind: 'adopt', detail: detail(), projectId: 'proj_a', onClose: vi.fn() });
    await pickJournal();
    await fireEvent.click(screen.getByRole('button', { name: 'Review adoption' }));
    expect(await screen.findByText(body.error.message)).toBeInTheDocument();
    expect(screen.queryByText(/Planning failed/)).not.toBeInTheDocument();
  });

  it('plans a project setup again in the same project, and an app that exists again without naming a project', async () => {
    const stale = { ...fixture((all) => all.plans.stale), configuration_id: null, project_id: 'proj_a', action: 'configure' as const };
    createPlan.mockResolvedValue({ ...stale, status: 'pending', plan_id: 'pplan_again' });
    // The review of a stale project setup plans it again with the project; once the app exists it plans for the app alone.
    const { default: PlanReview } = await import('./PlanReview.svelte');
    const first = render(PlanReview, { plan: stale, request: { package_id: 'cognis.journal', action: 'configure', project_id: 'proj_a', config: stale.config } });
    await fireEvent.click(await screen.findByRole('button', { name: 'Plan again' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).toMatchObject({ project_id: 'proj_a' });
    expect(createPlan.mock.calls[0][0]).not.toHaveProperty('configuration_id');
    first.unmount();

    createPlan.mockClear();
    const failed = { ...fixture((all) => all.plans.failed), project_id: 'proj_a', action: 'configure' as const };
    render(PlanReview, { plan: failed, request: { package_id: 'cognis.journal', action: 'configure', project_id: 'proj_a', config: failed.config } });
    await fireEvent.click(await screen.findByRole('button', { name: 'Plan again' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).toMatchObject({ configuration_id: failed.configuration_id });
    expect(createPlan.mock.calls[0][0]).not.toHaveProperty('project_id');
  });
});
