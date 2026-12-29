import { describe, expect, it } from 'vitest';

import {
  builtInCredentials,
  credentialIdFromName,
  describeReference,
  hasOpenChoice,
  parseEntries,
  parseStoredReference,
  preferredField,
  serializeEntries,
  secretUsableByAgent,
  usableSecrets,
  withPrefix
} from './stored-values';
import type { CredentialMetadata, CredentialStoreConnection, SecretMetadata } from './types/api';

function credential(values: Partial<CredentialMetadata>): CredentialMetadata {
  return {
    credential_id: 'weather', kind: 'token', label: 'Weather API', metadata: {}, field_names: ['token'],
    source: 'builtin', connection_id: null, scope: 'user', agent_id: null, description: null, version: 1,
    status: 'active', last_verified_at: null, expires_at: null, revoked_at: null, created_at: null,
    updated_at: null, ...values
  };
}

function secret(name: string, values: Partial<SecretMetadata> = {}): SecretMetadata {
  return { name, scope: 'user', agent_id: null, description: null, ...values };
}

describe('stored values', () => {
  it.each([
    ['plain', null],
    ['costs $5', null],
    ['$secret:api-key', { kind: 'secret', name: 'api-key', field: null, prefix: '' }],
    ['$credential:mail.password', { kind: 'credential', name: 'mail', field: 'password', prefix: '' }],
    ['Bearer $credential:mail.fields.API key.v2', { kind: 'credential', name: 'mail', field: 'fields.API key.v2', prefix: 'Bearer ' }],
    ['$credential:mail', null]
  ])('reads %s', (value, expected) => {
    expect(parseStoredReference(value)).toEqual(expected);
  });

  it('keeps a saved configuration exactly as it was', () => {
    const saved = {
      PLAIN: '42', MASKED: '***', OLD: '$secret:api-key', NEW: '$credential:mail.password',
      Authorization: 'Bearer $credential:mail.token'
    };

    const entries = parseEntries(saved);

    expect(entries.map((entry) => entry.type)).toEqual(['literal', 'literal', 'stored', 'stored', 'stored']);
    expect(serializeEntries(entries)).toEqual(saved);
    expect(hasOpenChoice(entries)).toBe(false);
    expect(hasOpenChoice([{ key: 'A', value: '', type: 'stored' }])).toBe(true);
  });

  it.each([
    ['Bearer', 'Bearer $credential:mail.token'],
    [' Token token= ', 'Token token=$credential:mail.token'],
    ['', '$credential:mail.token']
  ])('puts %s in front of a credential', (text, expected) => {
    expect(withPrefix('Basic $credential:mail.token', text)).toBe(expected);
  });

  it('has no text in front of an older secret, which the server would not resolve', () => {
    expect(withPrefix('$secret:api-key', 'Bearer')).toBe('$secret:api-key');
  });

  it('offers only what a server of the owner can use', () => {
    const usable = credential({ credential_id: 'usable' });
    expect(builtInCredentials([
      usable,
      credential({ credential_id: 'vault', source: 'vaultwarden' }),
      credential({ credential_id: 'agent', scope: 'agent', agent_id: 'agent-1' }),
      credential({ credential_id: 'revoked', status: 'revoked' }),
      credential({ credential_id: 'account', kind: 'bitwarden_account', field_names: ['master_password'] }),
      credential({ credential_id: 'codes', field_names: ['otp'] })
    ])).toEqual([usable]);

    const secrets = [secret('mine'), secret('both'), secret('both', { scope: 'system' }),
      secret('system', { scope: 'system' }), secret('agent', { agent_id: 'agent-1' })];
    expect(usableSecrets(secrets, 'all').map((item) => item.name)).toEqual(['mine', 'both', 'system']);
    expect(usableSecrets(secrets, 'system').map((item) => item.name)).toEqual(['both', 'system']);
    expect(usableSecrets(secrets, 'none')).toEqual([]);
  });

  it('does not offer a revoked secret, which has no value', () => {
    const secrets = [
      secret('revoked', { revoked: true }), secret('active', { revoked: false }),
      // The user's own record decides although the system has a value under the same name.
      secret('hidden', { scope: 'system' }), secret('hidden', { revoked: true })
    ];
    expect(usableSecrets(secrets, 'all').map((item) => item.name)).toEqual(['active']);
    expect(usableSecrets(secrets, 'system').map((item) => item.name)).toEqual(['hidden']);
  });

  it('decides for an agent by the record the controller finds first', () => {
    const secrets = [
      secret('key', { scope: 'agent', agent_id: 'research', revoked: true }), secret('key'),
      secret('gone', { revoked: true }), secret('gone', { scope: 'system' }),
      secret('own', { scope: 'agent', agent_id: 'research' }), secret('stray', { agent_id: 'research' })
    ];
    expect(secretUsableByAgent(secrets, 'stray', 'research')).toBe(false);
    expect(secretUsableByAgent(secrets, 'key', 'writer')).toBe(true);
    expect(secretUsableByAgent(secrets, 'key', 'research')).toBe(false);
    expect(secretUsableByAgent(secrets, 'gone', 'writer')).toBe(false);
    expect(secretUsableByAgent(secrets, 'own', 'research')).toBe(true);
    expect(secretUsableByAgent(secrets, 'own', 'writer')).toBe(false);
  });

  it('never suggests a one-time code', () => {
    expect(preferredField(['otp', 'username'])).toBe('username');
    expect(preferredField(['notes', 'otp', 'password', 'username'])).toBe('password');
  });

  it('describes a value by its name and place', () => {
    const lists = {
      credentials: [credential({ source: 'vaultwarden', connection_id: 'home', field_names: ['password'] })],
      connections: [{ connection_id: 'home', name: 'Family vault' } as CredentialStoreConnection]
    };
    expect(describeReference('Bearer $credential:weather.password', lists))
      .toEqual({ title: 'Weather API · Password', place: 'Family vault' });
    expect(describeReference('$credential:gone.token', lists)).toEqual({ title: 'gone · Token', place: 'Cognis' });
    expect(describeReference('$secret:api-key', lists)).toEqual({ title: 'api-key', place: 'Cognis' });
    expect(describeReference('***', lists)).toBeNull();
  });

  it.each([['Weather API key', 'weather-api-key'], ['Účet: Pošta.cz', 'ucet-posta-cz'], ['???', '']])(
    'makes an ID from %s', (name, id) => { expect(credentialIdFromName(name)).toBe(id); });
});
