import { fireEvent, render, screen } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';

import type { AttentionActionDetail } from '$lib/types/api';
import AttentionActionRenderer from './AttentionActionRenderer.svelte';

function credentialAction(): AttentionActionDetail {
  return {
    action_id: 'credential-1',
    kind: 'credential_request',
    status: 'pending',
    availability: 'actionable',
    title: 'Credential required',
    source: {
      notification_id: 'credential-1',
      conversation_id: 'conversation-1',
      managed_origin_conversation_id: null,
      task_id: null,
      step_name: null,
      step_run_id: null,
      session_id: null,
    },
    can_resolve: true,
    has_action_form: true,
    expires_at: null,
    revision: 1,
    convergence_id: 'credential-1:1',
    display: {
      message: 'Enter the token.',
      tool_name: null,
      arguments_display: null,
      reasoning: null,
      risk: null,
      questions: [],
      required_fields: ['token'],
      credential_id: 'service-token',
      credential_kind: 'token',
      credential_label: 'Service token',
      credential_scope: 'user',
      credential_link: null,
      credential_vault: null,
      authorization_url: null,
      user_code: null,
      callback_mode: null,
      executor_name: null,
      mcp_server_id: null,
    },
    allowed_actions: [
      { action: 'approve', label: 'Save and resume', intent: 'primary', input: 'credential' },
      { action: 'cancel', label: 'Cancel request', intent: 'secondary', input: 'none' },
    ],
  };
}

it('renders credential fields without network behavior and submits only entered values', async () => {
  const onSubmit = vi.fn();
  render(AttentionActionRenderer, { action: credentialAction(), onSubmit });

  const submit = screen.getByRole('button', { name: 'Save and resume' });
  expect(submit).toBeDisabled();
  expect(screen.queryByTestId('credential-site-notice')).toBeNull();
  await fireEvent.input(screen.getByLabelText('Token'), { target: { value: 'secret-value' } });
  expect(submit).toBeEnabled();
  await fireEvent.click(submit);

  expect(onSubmit).toHaveBeenCalledWith({
    action: 'approve',
    response_fields: { token: 'secret-value' },
  });
});

it('says where in the vault a value goes and hides it while it is typed', async () => {
  const onSubmit = vi.fn();
  const action = credentialAction();
  action.display.message = null;
  action.display.required_fields = ['username', 'fields.API key'];
  action.display.credential_vault = {
    action: 'update', store_name: 'Home', item_name: 'Mail', collection_name: null,
    browser_use: 'In the browser, Cognis enters it only on a.example.com, b.example.net.'
  };
  render(AttentionActionRenderer, { action, onSubmit });

  const summary = screen.getByTestId('credential-vault-summary');
  expect(summary).toHaveTextContent('Mail');
  expect(summary).toHaveTextContent('Home');
  expect(summary).toHaveTextContent('Replaces the current value in your vault');
  expect(summary).toHaveTextContent('only on a.example.com, b.example.net.');
  expect(screen.queryByText(/encrypted credential storage/)).toBeNull();
  expect(screen.getByLabelText('Username')).toHaveAttribute('type', 'text');
  expect(screen.getByLabelText('API key')).toHaveAttribute('type', 'password');
  await fireEvent.input(screen.getByLabelText('Username'), { target: { value: 'alice' } });
  await fireEvent.input(screen.getByLabelText('API key'), { target: { value: 'new-key' } });
  await fireEvent.click(screen.getByRole('button', { name: 'Save and resume' }));
  expect(onSubmit).toHaveBeenCalledWith({
    action: 'approve', response_fields: { username: 'alice', 'fields.API key': 'new-key' }
  });
});

it('shows the linked item and offers only approve and deny, with no value fields', async () => {
  const onSubmit = vi.fn();
  const action = credentialAction();
  action.display.message = 'Needed to read the weekly invoices.';
  action.display.required_fields = [];
  action.display.credential_link = {
    connection_id: 'vault',
    item_id: 'item-1',
    item_name: 'Mail account',
    item_type: 'login',
    field_names: ['password', 'username'],
  };
  action.allowed_actions = [
    { action: 'approve', label: 'Approve', intent: 'primary', input: 'none' },
    { action: 'deny', label: 'Deny', intent: 'danger', input: 'none' },
  ];
  render(AttentionActionRenderer, { action, onSubmit });

  // Only the item summary is shown: the agent's free-text reason is not.
  expect(screen.queryByText('Needed to read the weekly invoices.')).toBeNull();
  const summary = screen.getByTestId('credential-link-summary');
  expect(summary).toHaveTextContent('Mail account');
  expect(summary).toHaveTextContent('Login');
  expect(summary).toHaveTextContent('password, username');
  expect(document.querySelectorAll('input, textarea')).toHaveLength(0);

  await fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
  expect(onSubmit).toHaveBeenCalledWith({ action: 'approve' });
});

it('says from where to where the value moves a stored credential', () => {
  const action = credentialAction();
  action.display.credential_site = { sites: ['example.org'], previous: ['example.com'] };
  render(AttentionActionRenderer, { action, onSubmit: vi.fn() });

  const notice = screen.getByTestId('credential-site-notice');
  expect(notice).toHaveTextContent('This changes the site of a stored credential');
  expect(notice).toHaveTextContent('From example.com To example.org');
});
