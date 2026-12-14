import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import { fixture } from '$lib/packages.fixtures';
import { FOLLOWUP_ISSUES } from '$lib/store.fixtures';
import HealthCard from './HealthCard.svelte';

const TASK_ISSUE = FOLLOWUP_ISSUES.find((issue) => issue.code === 'task_failed')!;

const failed = () => fixture((all) => all.configuration_failed).health;

describe('health card', () => {
  it('says so when nothing is wrong', () => {
    render(HealthCard, { health: { status: 'ok', issues: [] }, canChange: true, onCheck: vi.fn(), onPlanAgain: vi.fn() });
    expect(screen.getByTestId('health-card')).toHaveTextContent('No problems found');
    expect(screen.getByText('Healthy')).toBeInTheDocument();
  });

  it('opens the failed task and schedule of an issue', () => {
    render(HealthCard, { health: { status: 'error', issues: [TASK_ISSUE] }, canChange: true, onCheck: vi.fn(), onPlanAgain: vi.fn() });
    const issue = screen.getByTestId('health-issue');
    expect(within(issue).getByRole('link', { name: 'Open task' })).toHaveAttribute('href', `/tasks/${TASK_ISSUE.task_id}`);
    expect(within(issue).getByRole('link', { name: 'Open schedule' })).toHaveAttribute('href', `/schedules/${TASK_ISSUE.schedule_id}`);
    expect(within(issue).queryByRole('button', { name: 'Plan again' })).not.toBeInTheDocument();
  });

  it('offers Plan again for a failed apply, only to someone who may change the app', async () => {
    const onPlanAgain = vi.fn();
    const view = render(HealthCard, { health: failed(), canChange: true, onCheck: vi.fn(), onPlanAgain });
    await fireEvent.click(screen.getByRole('button', { name: 'Plan again' }));
    expect(onPlanAgain).toHaveBeenCalledOnce();
    view.unmount();
    render(HealthCard, { health: failed(), canChange: false, onCheck: vi.fn(), onPlanAgain });
    expect(screen.queryByRole('button', { name: 'Plan again' })).not.toBeInTheDocument();
  });

  it('checks again on request and shows that it is checking', async () => {
    const onCheck = vi.fn();
    const view = render(HealthCard, { health: failed(), canChange: true, onCheck, onPlanAgain: vi.fn() });
    await fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(onCheck).toHaveBeenCalledOnce();
    await view.rerender({ checking: true });
    expect(screen.getByRole('button', { name: 'Checking…' })).toBeDisabled();
  });

  it('keeps the issues and says so when the last check failed', () => {
    render(HealthCard, { health: failed(), canChange: true, error: 'The health could not be checked: offline', onCheck: vi.fn(), onPlanAgain: vi.fn() });
    expect(screen.getByRole('alert')).toHaveTextContent('could not be checked');
    expect(screen.getByTestId('health-issue')).toBeInTheDocument();
  });

  it('colours and labels each issue by its severity, whatever its code', () => {
    render(HealthCard, { health: { status: 'error', issues: FOLLOWUP_ISSUES }, canChange: true, onCheck: vi.fn(), onPlanAgain: vi.fn() });
    expect(screen.getAllByTestId('health-severity').map((node) => node.textContent?.trim())).toEqual(['×Error', '×Error', '!Warning']);
    // The same code can carry another severity: the label follows the severity.
    const first = { ...FOLLOWUP_ISSUES[1], severity: 'warning' as const };
    cleanup();
    render(HealthCard, { health: { status: 'warning', issues: [first] }, canChange: true, onCheck: vi.fn(), onPlanAgain: vi.fn() });
    expect(screen.getByTestId('health-severity')).toHaveTextContent('Warning');
  });
});
