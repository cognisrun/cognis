import { fireEvent, render, screen } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';

import type { Notification } from '$lib/types/api';
import CredentialRequestForm from './CredentialRequestForm.svelte';

function request(
  payload: Record<string, unknown>,
  credential_site: Notification['credential_site'] = null,
): Notification {
  return {
    notification_id: 'credential-1',
    notification_type: 'credential_request',
    status: 'pending',
    payload,
    credential_site,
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
  expect(screen.queryByTestId('credential-site-notice')).toBeNull();
  expect(screen.getByRole('button', { name: 'Save and resume' })).toBeDisabled();
});

const login = { credential_id: 'shop', kind: 'username_password', label: 'Shop', message: 'Your login for example.com.' };

it('names every site that the typed value will be bound to', () => {
  render(CredentialRequestForm, {
    notification: request(
      // The first letter is Cyrillic: the card shows the form the server made, not what the agent wrote.
      { ...login, metadata: { domain: '\u0430pple.example' } },
      { sites: ['xn--pple-43d.example', 'https://login.example.org:8443'], previous: null },
    ),
    decide: vi.fn(),
  });

  const notice = screen.getByTestId('credential-site-notice');
  expect(notice).toHaveTextContent('What you enter is for this site');
  expect(notice).toHaveTextContent('xn--pple-43d.example');
  expect(notice).toHaveTextContent('https://login.example.org:8443');
  expect(notice).not.toHaveTextContent('stored credential');
  expect(document.body.textContent).not.toContain('\u0430pple');
});

it.each([
  { previous: ['example.com'], sites: ['example.org'], says: 'From example.com To example.org' },
  { previous: ['example.com'], sites: [], says: 'From example.com To no site' },
  { previous: [], sites: ['example.org'], says: 'From no site To example.org' },
])('says from where to where a stored credential moves: $says', ({ previous, sites, says }) => {
  render(CredentialRequestForm, {
    notification: request(login, { sites, previous }),
    decide: vi.fn(),
  });

  const notice = screen.getByTestId('credential-site-notice');
  expect(notice).toHaveTextContent('This changes the site of a stored credential');
  expect(notice).toHaveTextContent(says);
});

it('shows where in the vault a new item goes and sends the typed fields', async () => {
  const decide = vi.fn().mockResolvedValue(true);
  render(CredentialRequestForm, {
    notification: request({
      credential_id: 'weather',
      kind: 'vault_item',
      label: 'Weather',
      message: 'Cognis saves this as a new item in the vault Home.',
      description: null,
      required_fields: ['username', 'password'],
      vault: { action: 'create', store_name: 'Home', item_name: 'Weather', collection_name: 'Agents', browser_use: 'In the browser, Cognis enters it only on weather.example.com.' },
    }),
    decide,
  });

  const summary = screen.getByTestId('credential-vault-summary');
  expect(summary).toHaveTextContent('New vault item');
  expect(summary).toHaveTextContent('Home · Agents');
  expect(summary).toHaveTextContent('In the browser, Cognis enters it only on weather.example.com.');
  // One statement of where the value goes, and it is not Cognis.
  expect(screen.queryByText(/encrypted credential storage/)).toBeNull();
  expect(screen.queryByText('Cognis saves this as a new item in the vault Home.')).toBeNull();
  expect(screen.queryByText('vault_item')).toBeNull();
  expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password');
  await fireEvent.input(screen.getByLabelText('Username'), { target: { value: 'alice' } });
  await fireEvent.input(screen.getByLabelText('Password'), { target: { value: 'typed' } });
  await fireEvent.click(screen.getByRole('button', { name: 'Save and resume' }));

  const sent = decide.mock.calls[0][0];
  expect(sent.credential).toMatchObject({ kind: 'vault_item', payload: { username: 'alice', password: 'typed' } });
});

it('keeps the line breaks of a note', async () => {
  render(CredentialRequestForm, {
    notification: request({
      credential_id: 'door', kind: 'vault_item', label: 'Door', required_fields: ['text'],
      vault: { action: 'create', store_name: 'Home', item_name: 'Door', collection_name: null, browser_use: 'It names no website, so the browser can enter it on any page.' },
    }),
    decide: vi.fn(),
  });

  expect(screen.getByLabelText('Text').tagName).toBe('TEXTAREA');
});
