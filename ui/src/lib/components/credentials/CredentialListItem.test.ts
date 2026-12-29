import { fireEvent, render, screen } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';

import type { CredentialMetadata } from '$lib/types/api';
import CredentialListItem from './CredentialListItem.svelte';

function credential(overrides: Partial<CredentialMetadata> = {}): CredentialMetadata {
  return {
    credential_id: 'mail',
    kind: 'username_password',
    label: 'Mail account',
    metadata: {},
    field_names: ['password', 'username'],
    source: 'builtin',
    scope: 'user',
    agent_id: null,
    description: null,
    version: 1,
    status: 'active',
    last_verified_at: null,
    expires_at: null,
    revoked_at: null,
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

it('marks a linked credential with its source and keeps the delete action', async () => {
  const onDelete = vi.fn();
  const linked = credential({ source: 'vaultwarden' });
  render(CredentialListItem, { credential: linked, onDelete });

  expect(screen.getByText('Vaultwarden')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /edit|change|update/i })).toBeNull();
  await fireEvent.click(screen.getByRole('button', { name: 'Delete credential Mail account' }));
  expect(onDelete).toHaveBeenCalledWith(linked);
});

it('shows no source badge for a credential stored in Cognis', () => {
  render(CredentialListItem, { credential: credential(), onDelete: vi.fn() });

  expect(screen.queryByText('Vaultwarden')).toBeNull();
  expect(screen.getByText('Mail account')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Delete credential Mail account' })).toBeInTheDocument();
});

it('names the vault and the agents that may use a linked credential', () => {
  render(CredentialListItem, {
    credential: credential({ source: 'vaultwarden' }),
    connectionName: 'Home vault',
    usedBy: ['Alice', 'Bob'],
    onDelete: vi.fn()
  });

  expect(screen.getByText('Home vault')).toBeInTheDocument();
  expect(screen.getByTestId('credential-used-by')).toHaveTextContent('Used by: Alice, Bob');
});

it('says when no agent may use a linked credential yet', () => {
  render(CredentialListItem, { credential: credential({ source: 'vaultwarden' }), usedBy: [], onDelete: vi.fn() });

  expect(screen.getByTestId('credential-used-by')).toHaveTextContent('No agent yet');
});

it('adds no usage line to a credential that does not ask for one', () => {
  render(CredentialListItem, { credential: credential(), onDelete: vi.fn() });

  expect(screen.queryByTestId('credential-used-by')).toBeNull();
});
