import { ApiError } from '$lib/api/client';
import { formatRelativeTime } from '$lib/time';
import type {
  CredentialMetadata,
  CredentialStoreConnection,
  CredentialStoreServerInfo
} from '$lib/types/api';

/** The part of an agent the vault UI needs: who it is, whether it is the user's own, what it may use. */
export interface VaultAgent {
  agent_id: string;
  name: string;
  is_system?: boolean;
  is_shared_with_me?: boolean;
  allowed_credentials?: string[];
}

export interface ConnectionState {
  label: string;
  /** A key of `statusPresentation`, which owns the colour and icon. */
  status: 'ready' | 'degraded' | 'failed' | 'idle' | 'disabled';
}

/** What a failed connection says, by the typed code the backend persists or returns from a test. */
const CONNECTION_ERROR_MESSAGES: Record<string, string> = {
  auth_failed: 'The vault rejected the sign-in. Check the account details.',
  unreachable: 'The vault server could not be reached.',
  tls_error: 'The secure connection to the vault failed. Check the server address.',
  unsupported_kdf: 'The vault account uses a key setting that is not supported.',
  protocol_error: 'The vault sent an unexpected reply. Try again later.',
  rate_limited: 'The vault is limiting sign-ins. Try again in a few minutes.',
  account_missing: 'The vault account is missing. Choose or add an account.',
  account_invalid: 'The vault account details are incomplete. Replace them.',
  snapshot_expired: 'The saved vault copy is too old. Reconnect to refresh it.'
};

/** What a failed request says, by the API error code. */
const REQUEST_ERROR_MESSAGES: Record<string, string> = {
  credential_store_has_links: 'Credentials were linked to this vault just now. Open it again to review them.',
  credential_store_operator_not_allowed: 'Only your own agents can link vault items.',
  credential_store_mode_not_supported: 'Operators can only link vault items.',
  name_conflict: 'A connection with this name already exists.',
  credential_inactive: 'The vault account is revoked or expired. Choose another account.',
  invalid_credential: 'Choose a vault account for this connection.',
  validation_error: 'Check the name, the server address (https only) and the account.',
  not_found: 'This vault connection no longer exists.',
  vault_runtime_unavailable: 'Vault connections are not available right now.',
  rate_limited: 'Too many connection tests. Wait a moment and try again.',
  credential_invalid_payload: 'The account needs an email, client ID, client secret and master password.',
  credential_invalid_scope: 'A vault account can only belong to you.',
  credential_kind_user_only: 'Only you can manage a vault account.'
};

export function connectionErrorMessage(code: string | null | undefined): string {
  return (code && CONNECTION_ERROR_MESSAGES[code]) || 'The connection failed.';
}

/** A short, safe sentence for a failed operation; never the response text. */
export function requestErrorMessage(error: unknown, operation: string): string {
  if (error instanceof ApiError) {
    const known = REQUEST_ERROR_MESSAGES[error.code];
    if (known) return known;
    if (error.status === 401) return 'Your session has expired. Sign in again.';
    if (error.status === 403) return `You are not allowed to ${operation}.`;
  }
  return `Unable to ${operation}.`;
}

export function connectionState(connection: CredentialStoreConnection, now = new Date()): ConnectionState {
  if (!connection.enabled) return { label: 'Off', status: 'disabled' };
  switch (connection.replica_state) {
    case 'ready':
      return { label: 'Connected', status: 'ready' };
    case 'unlocking':
      return { label: 'Connecting', status: 'idle' };
    case 'stale':
      return { label: 'Offline, using last sync', status: 'degraded' };
    case 'error':
      return { label: connectionErrorMessage(connection.last_error_code), status: 'failed' };
    default:
      return connection.last_ok_at
        ? { label: `Connected ${formatRelativeTime(connection.last_ok_at, now)}`, status: 'ready' }
        : { label: 'Not used yet', status: 'idle' };
  }
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** "12 linked · 2 operators · changes allowed"; empty for a read-only vault nothing uses. */
export function connectionSummary(connection: CredentialStoreConnection): string {
  const parts: string[] = [];
  if (connection.link_count > 0) parts.push(`${connection.link_count} linked`);
  if (connection.operators.length > 0) parts.push(plural(connection.operators.length, 'operator', 'operators'));
  if (!connection.read_only) parts.push('changes allowed');
  return parts.join(' · ');
}

export function serverLabel(
  connection: Pick<CredentialStoreConnection, 'server' | 'base_url'>,
  servers: CredentialStoreServerInfo[]
): string {
  const label = servers.find((server) => server.id === connection.server)?.label ?? connection.server;
  return connection.base_url ? `${label} · ${connection.base_url}` : label;
}

export function testResultText(result: { ok: boolean; item_count: number | null; collection_count: number | null; error_code: string | null }): string {
  if (!result.ok) return connectionErrorMessage(result.error_code);
  return `Connected: ${plural(result.item_count ?? 0, 'item', 'items')}, ${plural(result.collection_count ?? 0, 'collection', 'collections')}.`;
}

export function isVaultAccount(credential: CredentialMetadata): boolean {
  return credential.kind === 'bitwarden_account';
}

/** The user's own agents, which are the only ones that can be vault operators. */
export function ownAgents(agents: VaultAgent[]): VaultAgent[] {
  return agents.filter((agent) => !agent.is_system && !agent.is_shared_with_me);
}

/** Names of the agents that may use a credential. */
export function credentialUsers(credentialId: string, agents: VaultAgent[]): string[] {
  return agents
    .filter((agent) => agent.allowed_credentials?.includes(credentialId))
    .map((agent) => agent.name);
}

/** The name of the vault a linked credential belongs to, when its connection is still there. */
export function linkedConnectionName(
  credential: CredentialMetadata,
  connections: CredentialStoreConnection[]
): string | null {
  if (credential.source !== 'vaultwarden' || !credential.connection_id) return null;
  return connections.find((candidate) => candidate.connection_id === credential.connection_id)?.name ?? null;
}

/** Title and text for a credential that could not be deleted or revoked. */
export function credentialRemovalError(
  credential: CredentialMetadata,
  error: ApiError,
  connections: CredentialStoreConnection[]
): { title: string; message: string } {
  if (error.code !== 'credential_in_use_by_store') {
    return { title: 'Unable to delete credential', message: error.message };
  }
  const names = connections
    .filter((connection) => connection.credential_id === credential.credential_id)
    .map((connection) => connection.name);
  const using = names.length > 0 ? `the vault connection ${names.join(', ')}` : 'a vault connection';
  return {
    title: 'Vault account in use',
    message: `${credential.label} signs in to ${using}. Delete that connection, or switch it to another account, first.`
  };
}

/** An ID for a new vault account that no existing credential uses. */
export function newAccountCredentialId(existing: CredentialMetadata[], random: () => string = randomSuffix): string {
  const taken = new Set(existing.map((credential) => credential.credential_id));
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const candidate = `vault_account_${random()}`;
    if (!taken.has(candidate)) return candidate;
  }
  throw new Error('Unable to generate a unique vault account ID');
}

function randomSuffix(): string {
  const bytes = new Uint8Array(4);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

/** Agent permissions as the settings page loads them; `allowed_credentials` is a list of IDs. */
export function allowedCredentialsOf(permissions: Record<string, unknown> | null | undefined): string[] {
  const allowed = permissions?.allowed_credentials;
  return Array.isArray(allowed) ? allowed.filter((id): id is string => typeof id === 'string') : [];
}
