import type { CredentialMetadata, CredentialStoreConnection, CredentialStoreServerInfo } from '$lib/types/api';

export function connection(overrides: Partial<CredentialStoreConnection> = {}): CredentialStoreConnection {
  return {
    connection_id: 'cs_1',
    name: 'Personal vault',
    provider: 'bitwarden',
    server: 'bitwarden_eu',
    base_url: null,
    credential_id: 'vault_account_1',
    credential_label: 'Personal account',
    enabled: true,
    revision: 1,
    link_count: 0,
    last_ok_at: null,
    last_error_code: null,
    last_error_at: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    replica_state: 'idle',
    read_only: true,
    new_items_collection_id: null,
    operators: [],
    ...overrides
  };
}

export const servers: CredentialStoreServerInfo[] = [
  { id: 'bitwarden_us', label: 'Bitwarden (US)', verified: false, requires_base_url: false },
  { id: 'bitwarden_eu', label: 'Bitwarden (EU)', verified: false, requires_base_url: false },
  { id: 'custom', label: 'Vaultwarden (custom server)', verified: true, requires_base_url: true }
];

export function credential(overrides: Partial<CredentialMetadata> = {}): CredentialMetadata {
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
    ...overrides
  };
}
