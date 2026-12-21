import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import MakeAppDialog from './MakeAppDialog.svelte';
import PlanReview from './PlanReview.svelte';
import { adoptionSummary } from '$lib/packages';
import { fixture } from '$lib/packages.fixtures';

const { previewApp, makeApp, applyPlan, discardPlan, createPlan, plan } = vi.hoisted(() => ({
  previewApp: vi.fn(), makeApp: vi.fn(), applyPlan: vi.fn(), discardPlan: vi.fn(), createPlan: vi.fn(), plan: vi.fn(),
}));
vi.mock('$lib/api/client', () => ({ api: { packages: { previewApp, makeApp, applyPlan, discardPlan, createPlan, plan } } }));
vi.mock('$lib/stores/auth', async () => {
  const { readable } = await import('svelte/store');
  return { auth: readable({ user: { email: 'alice@example.org', role: 'user' } }) };
});

const preview = () => fixture((all) => all.make_app.preview);
const made = () => fixture((all) => all.make_app.result);
// The summary sentence the spec sets for this flow, for the recorded app.
const SENTENCE = 'Káva becomes an app. It keeps your document, its data (coffee.json), 1 workflow and 1 schedule. Nothing is copied or deleted.';

describe('the sentence an app made from a document is reviewed by', () => {
  it('names the data files and counts workflows and schedules', () => {
    expect(adoptionSummary('Káva', [{ kind: 'rich_document', title: 'Káva' }])).toBe(
      'Káva becomes an app. It keeps your document. Nothing is copied or deleted.');
    expect(adoptionSummary('Káva', [
      { kind: 'rich_document', title: 'Káva' }, { kind: 'data_artifact', title: 'coffee.json' }, { kind: 'schedule', title: 'Daily' },
    ])).toBe('Káva becomes an app. It keeps your document, its data (coffee.json) and 1 schedule. Nothing is copied or deleted.');
    expect(adoptionSummary('Káva', [{ kind: 'schedule', title: 'A' }, { kind: 'schedule', title: 'B' }], true)).toBe(
      'Káva gets a new version. It keeps your document and 2 schedules. Nothing is copied or deleted.');
  });
});

describe('plan review of an app made from a document', () => {
  beforeEach(() => { applyPlan.mockReset(); });

  it('reads as a sentence with one button; kinds and IDs wait under Details', async () => {
    const result = made();
    render(PlanReview, { plan: result.plan });
    expect(screen.getByRole('heading', { name: 'Make this an app' })).toBeInTheDocument();
    expect(screen.getByTestId('adoption-summary')).toHaveTextContent(SENTENCE);
    expect(screen.getByText(`Version ${result.plan.package_version} · alice@example.org`)).not.toBeVisible();
    const objects = screen.getAllByTestId('adopted-object');
    expect(objects).toHaveLength(result.adopts.length);
    for (const object of objects) expect(object).not.toBeVisible();
    await fireEvent.click(screen.getByText('Details'));
    expect(objects.map((item) => [item.dataset.kind, item.textContent])).toEqual(
      result.adopts.map((item) => [item.kind, expect.stringContaining(item.id)]));
    expect(within(objects[1]).getByText('Data file')).toBeVisible();
    expect(within(objects[1]).getByText('coffee.json')).toBeVisible();
    expect(screen.queryAllByTestId('plan-operation')).toHaveLength(0);

    applyPlan.mockResolvedValue({ plan_id: result.plan.plan_id, status: 'applied', configuration_id: 'pcfg_1', applied_by_agent_id: null, operation_results: [] });
    await fireEvent.click(screen.getByRole('button', { name: 'Make it an app' }));
    expect(applyPlan).toHaveBeenCalledWith(result.plan.plan_id, result.plan.plan_hash);
  });
});

describe('Make this an app', () => {
  beforeEach(() => {
    previewApp.mockReset(); makeApp.mockReset(); applyPlan.mockReset(); discardPlan.mockReset();
    previewApp.mockResolvedValue(preview());
  });

  it('applies exactly the plan of what it showed', async () => {
    const result = made();
    makeApp.mockResolvedValue(result);
    applyPlan.mockResolvedValue({ plan_id: result.plan.plan_id, status: 'applied', configuration_id: 'pcfg_1', applied_by_agent_id: null, operation_results: [] });
    const onMade = vi.fn();
    render(MakeAppDialog, { documentId: result.document_id, onClose: vi.fn(), onMade });

    expect(await screen.findByTestId('make-app-summary')).toHaveTextContent(SENTENCE);
    // Uncertain writers are under Details and not adopted unless ticked.
    for (const box of screen.getAllByTestId('make-app-optional')) {
      expect(box).not.toBeVisible();
      expect(box).not.toBeChecked();
    }
    await fireEvent.click(screen.getByRole('button', { name: 'Make it an app' }));

    await waitFor(() => expect(onMade).toHaveBeenCalledWith('pcfg_1'));
    expect(makeApp).toHaveBeenCalledWith({ document_id: result.document_id, include: [] });
    expect(applyPlan).toHaveBeenCalledWith(result.plan.plan_id, result.plan.plan_hash);
    expect(screen.getByRole('link', { name: 'App details' })).toHaveAttribute('href', '/apps/pcfg_1');
  });

  it('adopts an offered writer only when it is ticked, and says so', async () => {
    const shown = preview();
    const extra = shown.optional[0];
    render(MakeAppDialog, { documentId: shown.document_id, onClose: vi.fn() });
    await screen.findByTestId('make-app-summary');
    await fireEvent.click(screen.getByText('Details'));
    await fireEvent.click(screen.getAllByTestId('make-app-optional')[0]);
    // The first offered writer is the workflow that only mentions coffee.json.
    expect(extra.kind).toBe('workflow');
    expect(screen.getByTestId('make-app-summary')).toHaveTextContent('2 workflows and 1 schedule');
    expect(screen.getByTestId('make-app-summary')).toHaveTextContent(adoptionSummary(shown.name, [...shown.adopts, extra]));
    makeApp.mockRejectedValue(Object.assign(new Error('Nope.'), { code: 'consent_required', status: 403 }));
    await fireEvent.click(screen.getByRole('button', { name: 'Make it an app' }));
    await waitFor(() => expect(makeApp).toHaveBeenCalledWith({ document_id: shown.document_id, include: [extra.id] }));
  });

  it('says what to do when only some items could be added', async () => {
    const result = made();
    makeApp.mockResolvedValue(result);
    applyPlan.mockResolvedValue({
      plan_id: result.plan.plan_id, status: 'failed', configuration_id: 'pcfg_2', applied_by_agent_id: null,
      operation_results: [{
        index: 3, status: 'failed', resource_id: null, detail: null, error: 'Daily coffee changed since your review.',
        error_code: 'changed_since_review', started_at: null, finished_at: null,
      }],
    });
    render(MakeAppDialog, { documentId: result.document_id, onClose: vi.fn() });
    await screen.findByTestId('make-app-summary');
    await fireEvent.click(screen.getByRole('button', { name: 'Make it an app' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Daily coffee changed since your review. Open the app to see what it has.');
    expect(screen.getByRole('link', { name: 'App details' })).toHaveAttribute('href', '/apps/pcfg_2');
    expect(screen.queryByRole('button', { name: 'Make it an app' })).not.toBeInTheDocument();
  });

  it('applies nothing when the plan adopts anything other than what it showed', async () => {
    const result = made();
    // The plan also adopts a schedule the person was not shown.
    result.plan.operations = [...result.plan.operations, { ...result.plan.operations[3], index: 4, resource_id: 'sched_' + 'f'.repeat(32) }];
    makeApp.mockResolvedValue(result);
    discardPlan.mockResolvedValue({ ...result.plan, status: 'discarded' });
    render(MakeAppDialog, { documentId: result.document_id, onClose: vi.fn() });
    await screen.findByTestId('make-app-summary');
    await fireEvent.click(screen.getByRole('button', { name: 'Make it an app' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Something changed since you looked. Check it again.');
    expect(discardPlan).toHaveBeenCalledWith(result.plan.plan_id);
    expect(applyPlan).not.toHaveBeenCalled();
  });
});
