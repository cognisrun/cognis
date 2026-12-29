import { fireEvent, render, screen } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';

import type { Notification } from '$lib/types/api';
import CredentialRequestForm from './CredentialRequestForm.svelte';

function request(payload: Record<string, unknown>): Notification {
  return {
    notification_id: 'credential-1',
    notification_type: 'credential_request',
    status: 'pending',
    payload,
  } as unknown as Notification;
}

const link = {
  connection_id: 'vault',
  item_id: 'item-1',
  item_name: 'Mail account',
  item_type: 'secure_note',
  field_names: ['notes'],
};

it('shows the linked item and decides without a value form', async () => {
  const decide = vi.fn().mockResolvedValue(true);
  render(CredentialRequestForm, {
    notification: request({ credential_id: 'mail', kind: 'text', label: 'Mail account', message: 'Needs a credential.', required_fields: [], link }),
    decide,
  });

  const summary = screen.getByTestId('credential-link-summary');
  expect(summary).toHaveTextContent('Mail account');
  expect(summary).toHaveTextContent('Secure note');
  expect(summary).toHaveTextContent('notes');
  expect(document.querySelectorAll('input, textarea')).toHaveLength(0);
  // Only the item summary and the two decisions: no generic title, kind, message or Cancel.
  expect(screen.queryByText('Credential required')).toBeNull();
  expect(screen.queryByText('text')).toBeNull();
  expect(screen.queryByText('Needs a credential.')).toBeNull();
  expect(screen.queryByRole('button', { name: /cancel/i })).toBeNull();
  expect(screen.getAllByRole('button').map((button) => button.textContent?.trim())).toEqual(['Approve', 'Deny']);

  await fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
  expect(decide).toHaveBeenCalledWith({ decision: 'approve' });
  await fireEvent.click(screen.getByRole('button', { name: 'Deny' }));
  expect(decide).toHaveBeenLastCalledWith({ decision: 'deny' });
});

it('keeps the value form for a request without a link', () => {
  render(CredentialRequestForm, {
    notification: request({ credential_id: 'token', kind: 'token', label: 'Service token', required_fields: ['token'] }),
    decide: vi.fn(),
  });

  expect(screen.queryByTestId('credential-link-summary')).toBeNull();
  expect(screen.getByRole('button', { name: 'Save and resume' })).toBeDisabled();
});
