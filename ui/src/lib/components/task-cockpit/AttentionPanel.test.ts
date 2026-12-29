import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import ConfirmDialog from '$lib/components/ui/ConfirmDialog.svelte';
import AttentionPanel from './AttentionPanel.svelte';

afterEach(cleanup);

describe('AttentionPanel', () => {
  it('renders one weighted gate decision and forwards the optional instruction', async () => {
    const onGate = vi.fn();
    render(AttentionPanel, {
      pause: {
        pause_type: 'gate',
        step_name: 'review',
        question: 'Approve this release?',
        options: [
          { action: 'approve', label: 'Approve' },
          { action: 'reject', label: 'Reject' }
        ]
      },
      onGate,
      onQuestion: vi.fn()
    });

    expect(screen.getAllByTestId('task-attention')).toHaveLength(1);
    await fireEvent.input(screen.getByPlaceholderText('Add guidance for the next attempt.'), {
      target: { value: 'Add the rollback note.' }
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(onGate).toHaveBeenCalledWith('approve', 'Add the rollback note.');
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument();
  });

  it('names the task and the app it came from, with the raw error behind Details', () => {
    render(AttentionPanel, {
      pause: {
        pause_type: 'gate',
        step_name: 'execute_outcome_gate',
        question: "The 'execute' step didn't succeed. Retry it or cancel the task.",
        options: [{ action: 'retry', label: 'Retry step' }],
        detail: 'package_apply rejected the patch at $.pages[0]'
      },
      work: {
        task_id: 'task-release',
        title: 'Release new photos',
        origin: { type: 'app', id: 'pcfg-journal', label: 'Journal' }
      },
      onGate: vi.fn(),
      onQuestion: vi.fn()
    });

    const work = screen.getByTestId('task-attention-work');
    expect(within(work).getByRole('link', { name: 'Release new photos' })).toHaveAttribute(
      'href',
      '/tasks/task-release'
    );
    expect(within(work).getByRole('link', { name: 'Journal' })).toHaveAttribute(
      'href',
      '/apps/pcfg-journal'
    );
    const detail = screen.getByTestId('task-attention-detail');
    expect(detail.tagName).toBe('DETAILS');
    expect(detail).not.toHaveAttribute('open');
    expect(within(detail).getByText('package_apply rejected the patch at $.pages[0]')).toBeInTheDocument();
  });

  it('shows the documents the gate reviews with a link to open them', () => {
    render(AttentionPanel, {
      pause: {
        pause_type: 'gate',
        step_name: 'approve',
        question: 'Apply the prepared changes?',
        options: [{ action: 'continue', label: 'Approve' }],
        context: {
          review: {
            summary: 'Five changes are ready.',
            deliverable_id: 'dlv_report',
            deliverable_title: 'Weekly report'
          },
          has_changes: { summary: 'Selected the then branch.', deliverable_id: null }
        }
      },
      onGate: vi.fn(),
      onQuestion: vi.fn()
    });

    const evidence = screen.getAllByTestId('task-attention-evidence');
    expect(evidence).toHaveLength(1);
    expect(within(evidence[0]).getByText('Weekly report')).toBeInTheDocument();
    expect(within(evidence[0]).getByText('Five changes are ready.')).toBeInTheDocument();
    expect(within(evidence[0]).getByRole('link', { name: 'Open report' })).toHaveAttribute(
      'href',
      '/library/deliverable/dlv_report'
    );
  });

  it('preserves revise-first gate labels and their action pairs', async () => {
    const onGate = vi.fn();
    render(AttentionPanel, {
      pause: {
        pause_type: 'gate',
        step_name: 'review',
        question: 'Choose the next action.',
        options: [
          { action: 'revise(plan)', label: 'Revise the plan' },
          { action: 'continue', label: 'Accept the evidence' }
        ]
      },
      onGate,
      onQuestion: vi.fn()
    });

    expect(screen.queryByRole('button', { name: 'Approve & continue' })).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Revise the plan' }));
    expect(onGate).toHaveBeenCalledWith('revise(plan)', '');
    await fireEvent.click(screen.getByRole('button', { name: 'Accept the evidence' }));
    expect(onGate).toHaveBeenLastCalledWith('continue', '');
  });

  it('does not invent actions when no gate options are returned', () => {
    render(AttentionPanel, {
      pause: { pause_type: 'gate', question: 'Review the task.', options: [] },
      onGate: vi.fn(),
      onQuestion: vi.fn()
    });

    expect(screen.queryByRole('button', { name: 'Approve & continue' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reject / revise' })).not.toBeInTheDocument();
  });

  it('confirms cancellation without sending it to a replaced or unmounted pause', async () => {
    render(ConfirmDialog);
    let delivered = '';
    const onGate = (action: string) => { delivered = action; };
    const pause = {
      pause_id: 'gate-a',
      pause_type: 'gate',
      step_name: 'review',
      options: [{ label: 'Cancel task', action: 'cancel' }]
    };
    const view = render(AttentionPanel, { pause, onGate, onQuestion: vi.fn() });
    const instruction = screen.getByLabelText('Optional instruction');
    await fireEvent.input(instruction, { target: { value: 'Keep this instruction' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Cancel task' }));
    let dialog = await screen.findByRole('dialog', { name: 'Cancel task?' });
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Keep task' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(delivered).toBe('');
    expect(instruction).toHaveValue('Keep this instruction');

    await fireEvent.click(screen.getByRole('button', { name: 'Cancel task' }));
    dialog = await screen.findByRole('dialog', { name: 'Cancel task?' });
    await view.rerender({ pause: { ...pause, pause_id: 'gate-b' }, onGate, onQuestion: vi.fn() });
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel task' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(delivered).toBe('');

    await fireEvent.click(screen.getByRole('button', { name: 'Cancel task' }));
    dialog = await screen.findByRole('dialog', { name: 'Cancel task?' });
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel task' }));
    await waitFor(() => expect(delivered).toBe('cancel'));

    delivered = '';
    await fireEvent.click(screen.getByRole('button', { name: 'Cancel task' }));
    dialog = await screen.findByRole('dialog', { name: 'Cancel task?' });
    await view.unmount();
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel task' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(delivered).toBe('');
  });

  it('shows a gate draft and sends the edited text only with an edit option that changed it', async () => {
    const onGate = vi.fn();
    const draft = 'Line one\nLine two';
    render(AttentionPanel, {
      pause: {
        pause_id: 'gate-d',
        pause_type: 'gate',
        step_name: 'review',
        question: 'Post this reply?',
        options: [
          { action: 'continue', label: 'Post', edit: true },
          { action: 'cancel', label: 'Discard' }
        ],
        draft: { text: draft, format: 'markdown', editable: true, sha256: 'sha-d' }
      },
      onGate,
      onQuestion: vi.fn()
    });

    expect(screen.getByTestId('gate-draft').textContent).toContain('Line two');
    await fireEvent.click(screen.getByRole('button', { name: 'Post' }));
    expect(onGate).toHaveBeenLastCalledWith('continue', '', { draft_sha256: 'sha-d' });

    await fireEvent.click(screen.getByRole('button', { name: 'Edit draft' }));
    const edited = 'Příliš žluťoučký\r\nkůň 🐎\n';
    await fireEvent.input(screen.getByRole('textbox', { name: 'Draft' }), { target: { value: edited } });
    expect(screen.getByText('Edited')).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Post' }));
    expect(onGate).toHaveBeenLastCalledWith('continue', '', { draft_sha256: 'sha-d', draft_text: edited.replace(/\r\n/g, '\n') });
  });
});
