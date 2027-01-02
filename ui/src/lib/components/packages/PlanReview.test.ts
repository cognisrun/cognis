import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PackageOperationAction, PackagePlan, PackagePlanOperation } from '$lib/types/api';
import PlanReview from './PlanReview.svelte';
import PackagePlanCard from './PackagePlanCard.svelte';
import { adoptCandidates, groupOperations, kindLabel, readablePayload, resourceHref, resourceTitle } from '$lib/packages';
import { apiError, fixture } from '$lib/packages.fixtures';
import { packagePlanToolPresentation } from '$lib/tool-call-summary';

const { applyPlan, discardPlan, createPlan, plan: fetchPlan } = vi.hoisted(() => ({
  applyPlan: vi.fn(), discardPlan: vi.fn(), createPlan: vi.fn(), plan: vi.fn(),
}));
vi.mock('$lib/api/client', () => ({ api: { packages: { applyPlan, discardPlan, createPlan, plan: fetchPlan } } }));
vi.mock('$lib/stores/auth', async () => {
  const { readable } = await import('svelte/store');
  return { auth: readable({ user: { email: 'alice@example.org', role: 'user' } }) };
});

const newPlan = () => fixture((all) => all.plans.new);
const row = (text: string) => screen.getAllByTestId('plan-operation').find((item) => item.textContent?.includes(text))!;
const rowOf = (plan: PackagePlan, resourceKey: string) => row(plan.operations.find((item) => item.resource_key === resourceKey)!.title);

describe('plan review', () => {
  beforeEach(() => { applyPlan.mockReset(); discardPlan.mockReset(); fetchPlan.mockReset(); createPlan.mockReset(); });

  it('summarises a new setup and groups its operations by kind in plan order', () => {
    const plan = newPlan();
    render(PlanReview, { plan });
    const summary = screen.getByRole('region', { name: 'Review of changes' });
    expect(within(summary).getByRole('heading', { name: 'Set up' })).toBeInTheDocument();
    expect(within(summary).queryByText('cognis.journal')).not.toBeInTheDocument();
    expect(within(summary).getByText(plan.package_version)).toBeInTheDocument();
    expect(within(summary).getByText('alice@example.org')).toBeInTheDocument();
    expect(screen.getAllByRole('region').map((region) => region.getAttribute('aria-label'))).toEqual(
      ['Review of changes', 'Risks', 'Configuration', 'Data', 'Agent access', 'Workflows', 'Dashboards', 'Settings', 'Schedules']);
    expect(screen.queryByRole('button', { name: /unchanged/ })).not.toBeInTheDocument();
  });

  it('shows plan warnings', () => {
    render(PlanReview, { plan: { ...newPlan(), warnings: ['Workflow keeps its live tools.'] } });
    expect(screen.getByRole('status')).toHaveTextContent('Workflow keeps its live tools.');
  });

  it('collapses unchanged items into a count and lists them on request', async () => {
    const plan = fixture((all) => all.plans.update);
    const unchanged = plan.operations.filter((item) => item.action === 'noop');
    render(PlanReview, { plan });
    expect(screen.queryByText(unchanged[0].title)).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: `${unchanged.length} unchanged items` }));
    expect(screen.getByText(unchanged[0].title)).toBeInTheDocument();
  });

  it('expands a diff from → to', async () => {
    const plan = fixture((all) => all.plans.update);
    render(PlanReview, { plan });
    const changed = rowOf(plan, 'schedule.collect');
    await fireEvent.click(within(changed).getByRole('button', { name: /Show technical details/ }));
    const table = within(changed).getByRole('table');
    expect(within(table).getByText('/cron_expr')).toBeInTheDocument();
    expect(within(table).getByText('*/30 7-21 * * *')).toHaveClass('text-danger');
    expect(within(table).getByText('5 8-20 * * *')).toHaveClass('text-success');
  });

  it('renders the plain summary and keeps readable $new placeholders in technical details', async () => {
    const plan = newPlan();
    render(PlanReview, { plan });
    const workflow = rowOf(plan, 'workflow.collect');
    expect(workflow).toHaveTextContent('Add the steps the app will follow.');
    expect(workflow).not.toHaveTextContent('journal-collect-<new journal>');
    await fireEvent.click(within(workflow).getByRole('button', { name: /Show technical details/ }));
    const payload = within(workflow).getByLabelText(/Payload of/);
    expect(payload).toHaveTextContent('journal-collect-<new journal>');
    expect(payload).not.toHaveTextContent('$new');
  });

  it('shows kept operations with what the backend says about them', () => {
    const plan = fixture((all) => all.plans.remove);
    render(PlanReview, { plan });
    const inUse = rowOf(plan, 'grant[atlas]');
    expect(inUse).toHaveAttribute('data-action', 'kept');
    expect(within(inUse).getByTestId('operation-summary')).toHaveTextContent('Keep this access: the agent still uses a document from this setup.');
    expect(within(inUse).getByTestId('operation-reason')).toHaveTextContent('Still in use');
    expect(within(rowOf(plan, 'dashboard')).getByTestId('operation-reason')).toHaveTextContent('No longer managed');
  });

  it('says in one sentence what a removal moves to Trash and keeps the list under Details', async () => {
    const removal = fixture((all) => all.plans.remove);
    const plan: PackagePlan = {
      ...removal,
      operations: removal.operations.map((operation) => {
        if (operation.resource_key === 'dashboard') {
          return { ...operation, action: 'trash', detail: null, risk: 'deletes', summary: 'Moves to Trash. You can restore it from Trash for a while.' };
        }
        if (operation.resource_key === 'journal') return { ...operation, summary: 'Stays: still used by 1 document.' };
        return operation;
      }),
    };
    createPlan.mockResolvedValue({ ...plan, plan_id: 'pplan_next' });
    render(PlanReview, { plan: { ...plan, status: 'stale' } });

    expect(screen.getByTestId('trash-summary')).toHaveTextContent(
      '1 item moves to Trash, where you can restore it for a while; 1 item stays because something else uses or shares it.');
    const details = screen.getByTestId('trash-details');
    expect(details).not.toHaveAttribute('open');
    expect(within(details).getByText('Stays: still used by 1 document.')).toBeInTheDocument();
    expect(within(details).getAllByTestId('plan-operation').find((item) => item.dataset.action === 'trash')).toHaveTextContent('To Trash');
    // Planning a stale one again keeps the owner's choice to delete the data.
    await fireEvent.click(screen.getByRole('button', { name: 'Plan again' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).toMatchObject({ action: 'remove', trash_data: true });
  });

  it('says what happens to a hook, not to access', () => {
    const base = newPlan();
    const next = base.operations.length;
    const hook = (agent: string, index: number, action: PackageOperationAction, detail: string): PackagePlanOperation => ({
      ...base.operations[0], index, resource_key: `hook.learning[${agent}]`, kind: 'hook_assignment', action,
      resource_id: `system:self-improvement@${agent}`, title: `Learn reusable skills for ${agent}`, risk: null, detail,
    });
    const plan: PackagePlan = { ...base, operations: [...base.operations, hook('Penny', next, 'create', 'created'), hook('Forge', next + 1, 'adopt', 'observed')] };
    render(PlanReview, { plan });
    expect(within(rowOf(plan, 'hook.learning[Penny]')).getByTestId('operation-reason')).toHaveTextContent('Turned on by the app');
    expect(within(rowOf(plan, 'hook.learning[Forge]')).getByTestId('operation-reason')).toHaveTextContent('Already on');
  });

  it('names a schedule that is left alone because another one was selected', () => {
    const plan = fixture((all) => all.plans.adopt);
    render(PlanReview, { plan });
    const kept = screen.getAllByTestId('plan-operation').find((item) => item.dataset.action === 'kept')!;
    expect(within(kept).getByTestId('operation-reason')).toHaveTextContent('Not managed');
    const repair = row('Restore your approval to check for work before running.');
    expect(repair).toHaveTextContent(plan.operations.find((op) => op.resource_key === 'schedule.handler[brook]')!.title);
    expect(within(repair).getByTestId('operation-reason')).toHaveTextContent('check again before it runs');
  });

  it('lists risks by what they do', () => {
    const { unmount } = render(PlanReview, { plan: fixture((all) => all.plans.remove) });
    expect(within(screen.getByRole('region', { name: 'Risks' })).getByText('Deletes something')).toBeInTheDocument();
    unmount();
    render(PlanReview, { plan: fixture((all) => all.plans.adopt) });
    const risks = within(screen.getByRole('region', { name: 'Risks' }));
    expect(risks.getByText('Gives agents access')).toBeInTheDocument();
    expect(risks.getByText('Runs programs')).toBeInTheDocument();
  });

  it('keeps the derived setup in collapsed technical details', async () => {
    render(PlanReview, { plan: fixture((all) => all.plans.adopt) });
    const settings = screen.getByRole('button', { name: 'Technical details for this setup' });
    expect(settings).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('plan-config')).not.toBeInTheDocument();
    await fireEvent.click(settings);
    expect(screen.getByTestId('plan-config')).toHaveTextContent('"cron": "15 * * * *"');
  });

  it('applies with the reviewed plan hash, then shows the status of every operation and the app link', async () => {
    const plan = newPlan();
    const result = fixture((all) => all.apply.done);
    applyPlan.mockResolvedValue(result);
    const onApplied = vi.fn();
    render(PlanReview, { plan, onApplied });
    await fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() => expect(applyPlan).toHaveBeenCalledWith(plan.plan_id, plan.plan_hash));
    expect(await screen.findByText('Applied.')).toBeInTheDocument();
    // The new setup now has a configuration, but it is still the setup that was reviewed.
    expect(screen.getByRole('heading', { name: 'Set up' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
    expect(screen.getAllByTestId('operation-result')).toHaveLength(result.operation_results.length);
    expect(screen.getAllByTestId('operation-result').every((item) => item.textContent === 'Done')).toBe(true);
    expect(screen.getByRole('link', { name: 'Open app page' })).toHaveAttribute('href', `/apps/${result.configuration_id}`);
    expect(onApplied).toHaveBeenCalledWith(result);
  });

  it('matches results to operations by index, not by position', () => {
    const plan = fixture((all) => all.plans.applied);
    // The first operations never ran: only a later one has a result.
    plan.operation_results = plan.operation_results.filter((item) => item.index === 5);
    render(PlanReview, { plan });
    const results = screen.getAllByTestId('operation-result');
    expect(results).toHaveLength(1);
    expect(row(plan.operations[5].title)).toContainElement(results[0]);
  });

  it('shows a failed apply with the failing operation and a way to plan again for that configuration', async () => {
    const plan = fixture((all) => all.plans.failed);
    createPlan.mockResolvedValue({ ...plan, plan_id: 'pplan_next', status: 'pending', operation_results: [] });
    render(PlanReview, { plan });
    const failed = row('Something went wrong while saving the changes.');
    expect(within(failed).getByTestId('operation-result')).toHaveTextContent('Failed');
    expect(screen.getByText('Applying stopped at the first failure.', { exact: false })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Plan again' }));
    expect(createPlan).toHaveBeenCalledWith({
      package_id: plan.package_id, configuration_id: plan.configuration_id, action: 'configure', config: plan.config,
    });
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
  });

  it('shows a failed apply the server answers with 200 and a failed status', async () => {
    const plan = newPlan();
    const result = fixture((all) => all.apply.failed);
    applyPlan.mockResolvedValue(result);
    render(PlanReview, { plan });
    await fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(await screen.findByText('Applying stopped at the first failure.', { exact: false })).toBeInTheDocument();
    createPlan.mockResolvedValue({ ...plan, configuration_id: result.configuration_id });
    await fireEvent.click(screen.getByRole('button', { name: 'Plan again' }));
    // The setup exists now: planning again must change it, not create a second one.
    expect(createPlan).toHaveBeenCalledWith(expect.objectContaining({ configuration_id: result.configuration_id }));
  });

  it('does not plan a failed setup again as a new one when no configuration is known', () => {
    render(PlanReview, { plan: { ...fixture((all) => all.plans.failed), configuration_id: null } });
    expect(screen.queryByRole('button', { name: 'Plan again' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open the app in the Store' })).toHaveAttribute('href', '/store/cognis.journal');
  });

  it('explains a stale plan, then plans the same change again from the live state', async () => {
    const plan = fixture((all) => all.plans.update);
    applyPlan.mockRejectedValue(apiError(fixture((all) => all.errors.plan_stale)));
    createPlan.mockResolvedValue({ ...plan, plan_id: 'pplan_next', plan_hash: 'h'.repeat(64) });
    render(PlanReview, { plan });
    await fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(await screen.findByText(/Something changed since this plan was prepared/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Plan again' }));
    expect(createPlan).toHaveBeenCalledWith({ package_id: plan.package_id, configuration_id: plan.configuration_id, action: 'configure', config: plan.config });
    await fireEvent.click(await screen.findByRole('button', { name: 'Apply' }));
    expect(applyPlan).toHaveBeenLastCalledWith('pplan_next', 'h'.repeat(64));
  });

  it('shows a plan that was loaded as stale', () => {
    render(PlanReview, { plan: fixture((all) => all.plans.stale) });
    expect(screen.getByText(/Something changed since this plan was prepared/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
  });

  it('plans a stale adoption again through its host, which has the form with the inputs', async () => {
    const onReplan = vi.fn();
    render(PlanReview, { plan: fixture((all) => all.plans.stale), onReplan });
    await fireEvent.click(screen.getByRole('button', { name: 'Plan again' }));
    expect(onReplan).toHaveBeenCalledOnce();
    expect(createPlan).not.toHaveBeenCalled();
  });

  it('sends a stale adoption back to the package page when the host has no form to return to', () => {
    render(PlanReview, { plan: { ...fixture((all) => all.plans.adopt), status: 'stale' } });
    expect(screen.getByRole('link', { name: 'Open the app in the Store' })).toHaveAttribute('href', '/store/cognis.journal');
  });

  it('reloads a plan another session already applied', async () => {
    applyPlan.mockRejectedValue(apiError(fixture((all) => all.errors.plan_not_pending)));
    fetchPlan.mockResolvedValue(fixture((all) => all.plans.applied));
    render(PlanReview, { plan: newPlan() });
    await fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(await screen.findByText('Applied.')).toBeInTheDocument();
  });

  it('does not show server text for a server error', async () => {
    applyPlan.mockRejectedValue(Object.assign(new Error('relation "secret_table" failed with token abc'), { code: 'internal_error', status: 500 }));
    render(PlanReview, { plan: newPlan() });
    await fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The server could not complete the request (internal_error).');
    expect(alert).not.toHaveTextContent('secret_table');
  });

  it('discards a pending plan', async () => {
    discardPlan.mockResolvedValue({ ...newPlan(), status: 'discarded' });
    const onDiscarded = vi.fn();
    render(PlanReview, { plan: newPlan(), onDiscarded });
    await fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(await screen.findByText('This plan was discarded. Nothing was applied.')).toBeInTheDocument();
    expect(onDiscarded).toHaveBeenCalledOnce();
  });

  it('shows an expired plan without Apply', () => {
    render(PlanReview, { plan: { ...newPlan(), status: 'expired' } });
    expect(screen.getByText('This plan expired. Nothing was applied.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
  });

  it('disables Refresh while loading and shows the refreshed plan', async () => {
    let finish!: (plan: PackagePlan) => void;
    fetchPlan.mockReturnValue(new Promise<PackagePlan>((resolve) => { finish = resolve; }));
    render(PlanReview, { plan: { ...fixture((all) => all.plans.applied), status: 'applying' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeDisabled();
    finish(fixture((all) => all.plans.applied));
    expect(await screen.findByText('Applied.')).toBeInTheDocument();
  });
});

describe('package plan chat card', () => {
  beforeEach(() => { applyPlan.mockReset(); fetchPlan.mockReset(); });

  it('fetches the plan by id and offers Apply while it is pending', async () => {
    const plan = newPlan();
    fetchPlan.mockResolvedValue(plan);
    render(PackagePlanCard, { planId: plan.plan_id });
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
    expect(fetchPlan).toHaveBeenCalledWith(plan.plan_id);
  });

  it('shows an already applied plan with its results instead of Apply', async () => {
    const plan = fixture((all) => all.plans.applied);
    fetchPlan.mockResolvedValue(plan);
    render(PackagePlanCard, { planId: plan.plan_id });
    expect(await screen.findByText('Applied.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument();
    expect(screen.getAllByTestId('operation-result').length).toBe(plan.operation_results.length);
    expect(screen.getByRole('link', { name: 'Open app page' })).toHaveAttribute('href', `/apps/${plan.configuration_id}`);
  });

  it('offers a retry when the plan cannot be loaded', async () => {
    fetchPlan.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(newPlan());
    render(PackagePlanCard, { planId: 'pplan_x' });
    expect(await screen.findByRole('alert')).toHaveTextContent('The plan could not be loaded');
    await fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Apply' })).toBeInTheDocument();
  });
});

describe('package_plan tool result dispatch', () => {
  it('finds the plan id in the tool result, as JSON or inside text', () => {
    expect(packagePlanToolPresentation({ toolName: 'package_plan', arguments: { package_id: 'cognis.journal' }, result: '{"plan_id": "pplan_ab12", "status": "pending"}' }))
      .toEqual({ kind: 'package_plan', planId: 'pplan_ab12', summary: 'Plan for cognis.journal' });
    expect(packagePlanToolPresentation({ toolName: 'package_plan', result: 'Plan pplan_cd34 is ready for review.' })?.planId).toBe('pplan_cd34');
  });

  it('does not take over other tools, failed calls or a refused plan', () => {
    expect(packagePlanToolPresentation({ toolName: 'package_get', result: '{"plan_id": "pplan_ab12"}' })).toBeNull();
    expect(packagePlanToolPresentation({ toolName: 'package_plan', isError: true, result: 'pplan_ab12' })).toBeNull();
    expect(packagePlanToolPresentation({ toolName: 'package_plan', result: '{"error": "invalid_config", "message": "/timezone: is not a time zone"}' })).toBeNull();
  });
});

describe('plan presentation helpers', () => {
  it('counts noops and keeps the other operations in plan order', () => {
    const plan = fixture((all) => all.plans.update);
    const { groups, noopCount } = groupOperations(plan.operations);
    expect(noopCount).toBe(plan.operations.filter((item) => item.action === 'noop').length);
    expect(groups.flatMap((group) => group.operations).map((item) => item.action)).toEqual(['update']);
  });

  it('renders placeholders anywhere in a payload, also nested ones', () => {
    expect(readablePayload({ a: [{ id: { $new: 'journal', prefix: 'x-', suffix: '' } }], b: 'plain' })).toEqual({ a: [{ id: 'x-<new journal>' }], b: 'plain' });
    expect(readablePayload({ $new: 'journal', prefix: 'a-', suffix: { $new: 'schedule', prefix: '-b-', suffix: '' } })).toBe('a-<new journal>-b-<new schedule>');
  });

  it('reads adopt_ambiguous candidates per slot from the real error body', () => {
    const found = adoptCandidates(apiError(fixture((all) => all.errors.adopt_ambiguous)))!;
    expect(Object.keys(found)).toEqual(['collect']);
    expect(found.collect.map((item) => item.name)).toEqual(['Journal collect', 'Journal collect (copy)']);
    expect(adoptCandidates(new Error('other'))).toBeNull();
  });

  it('links only resources that have a page', () => {
    const configuration = fixture((all) => all.configuration);
    const kind = (name: string) => configuration.resources.find((item) => item.kind === name)!;
    const dashboard = configuration.resources.find((item) => item.key === 'dashboard')!;
    expect(resourceHref(dashboard)).toBe(`/library/deliverable/${dashboard.resource_id}`);
    expect(resourceHref(kind('duckdb_artifact'))).toMatch(/^\/library\/artifact\/art_/);
    expect(resourceHref(kind('schedule'))).toMatch(/^\/schedules\/sched_/);
    expect(resourceHref(kind('workflow'))).toBeNull();
    expect(resourceHref(kind('artifact_grant'))).toBeNull();
  });

  it('titles ledger resources by the names the backend gives them', () => {
    const detail = fixture((all) => all.package);
    const configuration = fixture((all) => all.configuration);
    const title = (key: string) => resourceTitle(configuration.resources.find((item) => item.key === key)!, detail.resources);
    expect(title('journal')).toBe('Journal data');
    expect(title('dashboard')).toBe('Journal');
    expect(title('workflow.handler')).toBe('Journal handler');
    expect(title('schedule.handler[atlas]')).toBe('Journal handler - atlas');
    expect(title('grant[brook]')).toBe('brook');
    expect(title('settings')).toBe('Settings');
  });

  it('falls back to the package title of a resource the backend could not name, keeping its instance', () => {
    const detail = fixture((all) => all.package);
    expect(resourceTitle({ key: 'schedule.handler[atlas]', title: 'schedule.handler[atlas]' }, detail.resources)).toBe('Handler (atlas)');
    expect(resourceTitle({ key: 'journal', title: 'journal' }, detail.resources)).toBe('Journal data');
  });

  it('names an agent by its display name wherever the resource is an agent\u2019s, and calls one it cannot name an agent, never its ID', () => {
    const detail = fixture((all) => all.package);
    const names = new Map([['atlas', 'Research helper']]);
    expect(resourceTitle({ key: 'grant[atlas]', title: 'atlas' }, detail.resources, names)).toBe('Research helper');
    expect(resourceTitle({ key: 'schedule.handler[atlas]', title: 'Journal handler - atlas' }, detail.resources, names))
      .toBe('Journal handler - Research helper');
    expect(resourceTitle({ key: 'schedule.handler[atlas]', title: 'schedule.handler[atlas]' }, detail.resources, names))
      .toBe('Handler (Research helper)');
    expect(resourceTitle({ key: 'grant[brook]', title: 'brook' }, detail.resources, names)).toBe('an agent');
    expect(resourceTitle({ key: 'schedule.handler[brook]', title: 'schedule.handler[brook]' }, detail.resources, names)).toBe('Handler (an agent)');
    // Before the names are known, the title is the one the server gave.
    expect(resourceTitle({ key: 'grant[brook]', title: 'brook' }, detail.resources)).toBe('brook');
  });

  it('leaves a title someone renamed alone, even when it contains the agent ID', () => {
    const detail = fixture((all) => all.package);
    const names = new Map([['art', 'Research helper']]);
    expect(resourceTitle({ key: 'schedule.handler[art]', title: 'Quarterly art review' }, detail.resources, names))
      .toBe('Quarterly art review');
    expect(resourceTitle({ key: 'schedule.handler[art]', title: 'Weekly start' }, detail.resources, names)).toBe('Weekly start');
  });

  it('calls resource kinds what people call them', () => {
    expect(['duckdb_artifact', 'rich_document', 'schedule', 'workflow', 'artifact_grant', 'duckdb_rows'].map((kind) => kindLabel(kind)))
      .toEqual(['Data', 'Dashboard', 'Schedule', 'Workflow', 'Agent access', 'Settings']);
    expect(kindLabel('workflow', 3)).toBe('Workflows');
  });
});
