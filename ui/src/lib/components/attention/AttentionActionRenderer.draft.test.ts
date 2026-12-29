import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { AttentionActionDetail } from '$lib/types/api';
import AttentionActionRenderer from './AttentionActionRenderer.svelte';

const action = (): AttentionActionDetail => ({
  action_id: 'gate-1',
  kind: 'gate',
  title: 'Task decision required',
  status: 'pending',
  revision: 1,
  availability: 'actionable',
  can_resolve: true,
  has_action_form: true,
  display: {
    message: 'Post this reply?', tool_name: null, arguments_display: null, reasoning: null, risk: null,
    questions: [], required_fields: [], credential_id: null, credential_kind: null, credential_label: null,
    credential_scope: null, authorization_url: null, user_code: null, callback_mode: null, executor_name: null,
    mcp_server_id: null,
    draft: { text: 'Original reply', format: 'markdown', editable: true, sha256: 'sha-1' },
  },
  allowed_actions: [
    { action: 'continue', label: 'Post', intent: 'primary', input: 'feedback', edit: true },
    { action: 'cancel', label: 'Discard', intent: 'secondary', input: 'feedback' },
  ],
} as unknown as AttentionActionDetail);

describe('AttentionActionRenderer gate draft', () => {
  afterEach(cleanup);

  it('shows the draft and posts exactly the edited text bound to the shown draft', async () => {
    const onSubmit = vi.fn();
    render(AttentionActionRenderer, { action: action(), onSubmit });
    expect(screen.getByTestId('gate-draft').textContent).toContain('Original reply');

    await fireEvent.click(screen.getByRole('button', { name: 'Edit draft' }));
    await fireEvent.input(screen.getByRole('textbox', { name: 'Draft' }), { target: { value: 'Edited  reply\n' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Post' }));
    expect(onSubmit).toHaveBeenLastCalledWith({ action: 'continue', draft_sha256: 'sha-1', draft_text: 'Edited  reply\n' });

    await fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(onSubmit).toHaveBeenLastCalledWith({ action: 'cancel', draft_sha256: 'sha-1' });
  });
});
