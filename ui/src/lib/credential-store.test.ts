import { describe, expect, it } from 'vitest';

import { ApiError } from './api/client';
import {
  connectionState,
  connectionSummary,
  credentialRemovalError,
  credentialUsers,
  linkedConnectionName,
  newAccountCredentialId,
  ownAgents,
  testResultText
} from './credential-store';
import { connection, credential } from './credential-store.fixtures';

const NOW = new Date('2026-01-01T12:00:00Z');

describe('connection state', () => {
  it.each([
    [{ replica_state: 'ready' }, 'Connected', 'ready'],
    [{ replica_state: 'unlocking' }, 'Connecting', 'idle'],
    [{ replica_state: 'stale' }, 'Offline, using last sync', 'degraded'],
    [{ replica_state: 'idle', last_ok_at: '2026-01-01T11:00:00Z' }, 'Connected 1 hour ago', 'ready'],
    [{ replica_state: 'idle' }, 'Not used yet', 'idle'],
    [{ replica_state: 'ready', enabled: false }, 'Off', 'disabled']
  ] as const)('maps %j to %s', (patch, label, status) => {
    expect(connectionState(connection(patch), NOW)).toEqual({ label, status });
  });

  it('says what a failed connection needs, never the raw code', () => {
    const state = connectionState(connection({ replica_state: 'error', last_error_code: 'auth_failed' }), NOW);
    expect(state).toEqual({ label: 'The vault rejected the sign-in. Check the account details.', status: 'failed' });
    expect(connectionState(connection({ replica_state: 'error', last_error_code: 'odd' }), NOW).label).toBe('The connection failed.');
  });

  it('summarises links and operators', () => {
    expect(connectionSummary(connection())).toBe('');
    expect(connectionSummary(connection({
      link_count: 12,
      operators: [{ agent_id: 'a', mode: 'read' }, { agent_id: 'b', mode: 'read' }]
    }))).toBe('12 linked · 2 operators');
  });

  it('words a test result as counts or a readable error', () => {
    expect(testResultText({ ok: true, item_count: 1, collection_count: 2, error_code: null })).toBe('Connected: 1 item, 2 collections.');
    expect(testResultText({ ok: false, item_count: null, collection_count: null, error_code: 'unreachable' })).toBe('The vault server could not be reached.');
  });
});

describe('agents and credentials', () => {
  const agents = [
    { agent_id: 'a', name: 'Alice', allowed_credentials: ['mail', 'bank'] },
    { agent_id: 'b', name: 'Bob', allowed_credentials: ['mail'] },
    { agent_id: 's', name: 'System', is_system: true },
    { agent_id: 'x', name: 'Shared', is_shared_with_me: true }
  ];

  it('lists the agents that may use a credential', () => {
    expect(credentialUsers('mail', agents)).toEqual(['Alice', 'Bob']);
    expect(credentialUsers('none', agents)).toEqual([]);
  });

  it('offers only the user’s own agents as operators', () => {
    expect(ownAgents(agents).map((agent) => agent.agent_id)).toEqual(['a', 'b']);
  });

  it('explains that a vault account in use must be freed from its connection first', () => {
    const account = credential({ credential_id: 'vault_account_1', kind: 'bitwarden_account', label: 'Personal account' });
    const inUse = new ApiError('Credential is used by credential store connections: Personal vault', {
      code: 'credential_in_use_by_store',
      status: 409
    });
    expect(credentialRemovalError(account, inUse, [connection()])).toEqual({
      title: 'Vault account in use',
      message: 'Personal account signs in to the vault connection Personal vault. Delete that connection, or switch it to another account, first.'
    });
    const other = new ApiError('Credential not found', { code: 'not_found', status: 404 });
    expect(credentialRemovalError(account, other, [])).toEqual({
      title: 'Unable to delete credential',
      message: 'Credential not found'
    });
  });

  it('names the vault a linked credential points at, among several', () => {
    const vaults = [connection(), connection({ connection_id: 'cs_2', name: 'Work vault' })];
    expect(linkedConnectionName(credential({ source: 'vaultwarden', connection_id: 'cs_2' }), vaults)).toBe('Work vault');
    // A deleted connection, or a built-in credential, names no vault.
    expect(linkedConnectionName(credential({ source: 'vaultwarden', connection_id: 'cs_gone' }), vaults)).toBeNull();
    expect(linkedConnectionName(credential(), vaults)).toBeNull();
  });

  it('generates an account ID that no credential uses', () => {
    const suffixes = ['aa', 'bb'];
    expect(newAccountCredentialId([credential({ credential_id: 'vault_account_aa' })], () => suffixes.shift() as string))
      .toBe('vault_account_bb');
  });
});
