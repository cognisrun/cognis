import type {
  CredentialMetadata,
  CredentialStoreConnection,
  SecretMetadata
} from '$lib/types/api';

const SECRET_PREFIX = '$secret:';
const CREDENTIAL_PREFIX = '$credential:';
/** A one-time code is only valid for seconds, so a saved configuration cannot use it. */
const ONE_TIME_FIELD = 'otp';
const PREFERRED_FIELDS = ['password', 'token', 'value', 'api_key'];
const FIELD_LABELS: Record<string, string> = {
  password: 'Password',
  username: 'Username',
  token: 'Token',
  value: 'Value',
  notes: 'Notes',
  private_key: 'Private key',
  public_key: 'Public key'
};
/** Kinds that hold a text value and are not reserved for their owner. */
const USABLE_KINDS = new Set(['token', 'text', 'username_password', 'totp_seed']);

/**
 * A reference to a stored value, as a configuration holds it. The server owns the grammar and
 * checks it; this only splits a reference for display.
 */
export interface StoredReference {
  kind: 'secret' | 'credential';
  /** Secret name or credential ID. */
  name: string;
  field: string | null;
  /** Literal text in front of a credential reference, such as `Bearer `. */
  prefix: string;
}

/** One configured value of an MCP server: a literal, or the reference to a stored value. */
export interface ConfigEntry {
  key: string;
  value: string;
  type: 'literal' | 'stored';
}

/** Everything a person can choose from. The page that loaded the lists owns them. */
export interface StoredValueCatalog {
  credentials: CredentialMetadata[];
  connections: CredentialStoreConnection[];
  secrets: SecretMetadata[];
  /** Take over a list that a choice changed: a linked item or a newly saved value. */
  update: (change: Partial<Pick<StoredValueCatalog, 'credentials' | 'secrets'>>) => void;
}

/** Which older saved secrets a setting can name; `system` ones serve every user. */
export type SecretUse = 'all' | 'system' | 'none';

export function parseStoredReference(value: string): StoredReference | null {
  if (value.startsWith(SECRET_PREFIX)) {
    return { kind: 'secret', name: value.slice(SECRET_PREFIX.length), field: null, prefix: '' };
  }
  const start = value.indexOf(CREDENTIAL_PREFIX);
  if (start < 0) return null;
  const rest = value.slice(start + CREDENTIAL_PREFIX.length);
  const dot = rest.indexOf('.');
  if (dot < 1 || dot === rest.length - 1) return null;
  return {
    kind: 'credential', name: rest.slice(0, dot), field: rest.slice(dot + 1), prefix: value.slice(0, start)
  };
}

export function secretReference(name: string): string {
  return `${SECRET_PREFIX}${name}`;
}

export function credentialReference(credentialId: string, field: string, prefix = ''): string {
  return `${prefix}${CREDENTIAL_PREFIX}${credentialId}.${field}`;
}

/** The same reference with other text in front: `Bearer` is followed by a space, `token=` is not. */
export function withPrefix(value: string, text: string): string {
  const reference = parseStoredReference(value);
  if (reference?.kind !== 'credential' || !reference.field) return value;
  const prefix = text.trim();
  return credentialReference(reference.name, reference.field, /\w$/.test(prefix) ? `${prefix} ` : prefix);
}

export function parseEntries(values: Record<string, string> | null | undefined): ConfigEntry[] {
  return Object.entries(values ?? {}).map(([key, value]) => ({
    key, value, type: parseStoredReference(value) ? 'stored' : 'literal'
  }));
}

export function serializeEntries(entries: ConfigEntry[]): Record<string, string> {
  return Object.fromEntries(
    entries
      .filter((entry) => entry.key.trim() && entry.value.trim())
      .map((entry) => [entry.key.trim(), entry.value.trim()])
  );
}

/** Whether a row still waits for the person to choose its stored value. */
export function hasOpenChoice(entries: ConfigEntry[]): boolean {
  return entries.some((entry) => entry.type === 'stored' && !entry.value);
}

export function usableFields(names: string[]): string[] {
  return names.filter((name) => name !== ONE_TIME_FIELD);
}

export function preferredField(names: string[]): string {
  const fields = usableFields(names);
  return PREFERRED_FIELDS.find((name) => fields.includes(name)) ?? fields[0] ?? '';
}

export function fieldLabel(field: string): string {
  return FIELD_LABELS[field] ?? field.replace(/^fields\./, '');
}

/** Credentials Cognis itself keeps that a server of their owner can use. */
export function builtInCredentials(credentials: CredentialMetadata[]): CredentialMetadata[] {
  return credentials.filter((item) =>
    item.source === 'builtin' && item.scope === 'user' && item.status === 'active'
    && USABLE_KINDS.has(item.kind) && usableFields(item.field_names).length > 0);
}

/** The order in which the controller looks a secret up by its name, after the agent's own. */
const SECRET_SCOPE_ORDER = ['user', 'system', 'global'];

/**
 * Whether `name` has a value for an agent. The first record in the lookup order decides, so a
 * revoked one hides the same name in a later scope.
 */
export function secretUsableByAgent(secrets: SecretMetadata[], name: string, agentId: string): boolean {
  const records = secrets.filter((secret) => secret.name === name);
  const first = records.find((secret) => secret.scope === 'agent' && secret.agent_id === agentId)
    ?? SECRET_SCOPE_ORDER.map((scope) =>
      records.find((secret) => secret.scope === scope && !secret.agent_id)).find(Boolean);
  return first !== undefined && !first.revoked;
}

/** Older saved secrets a setting can name, one per name; an agent's own cannot serve a server. */
export function usableSecrets(secrets: SecretMetadata[], use: SecretUse): SecretMetadata[] {
  if (use === 'none') return [];
  const names = new Map<string, SecretMetadata>();
  for (const secret of secrets) {
    if (secret.agent_id || secret.scope === 'agent' || (use === 'system' && secret.scope !== 'system')) continue;
    const known = names.get(secret.name);
    if (!known || SECRET_SCOPE_ORDER.indexOf(secret.scope) < SECRET_SCOPE_ORDER.indexOf(known.scope)) {
      names.set(secret.name, secret);
    }
  }
  // The first record decides, so a revoked one hides the same name in a later scope.
  return [...names.values()].filter((secret) => !secret.revoked);
}

/** What a reference stands for, in the names the person gave: the value and where it is kept. */
export function describeReference(
  value: string, { credentials, connections }: Pick<StoredValueCatalog, 'credentials' | 'connections'>
): { title: string; place: string } | null {
  const reference = parseStoredReference(value);
  if (!reference) return null;
  if (reference.kind === 'secret') return { title: reference.name, place: 'Cognis' };
  const credential = credentials.find((item) => item.credential_id === reference.name);
  const connection = connections.find((item) => item.connection_id === credential?.connection_id);
  const vault = credential && credential.source !== 'builtin';
  return {
    title: `${credential?.label ?? reference.name} · ${fieldLabel(reference.field ?? '')}`,
    place: vault ? connection?.name ?? 'Vault' : 'Cognis'
  };
}

/** A credential ID from a name; a dot would separate the field and is not allowed in an ID. */
export function credentialIdFromName(name: string): string {
  return name.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60);
}
