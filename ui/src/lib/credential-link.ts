import type { CredentialRequestLink, CredentialRequestVault } from '$lib/types/api';

const ITEM_TYPE_LABELS: Record<string, string> = {
  login: 'Login',
  secure_note: 'Secure note',
  ssh_key: 'SSH key'
};

/** The Vaultwarden item a credential request payload asks to link, or null when it has none. */
export function credentialLinkOf(payload: Record<string, unknown> | null | undefined): CredentialRequestLink | null {
  const link = payload?.link;
  if (!link || typeof link !== 'object' || Array.isArray(link)) return null;
  const values = link as Record<string, unknown>;
  const { connection_id, item_id, item_name, item_type, field_names } = values;
  if (
    typeof connection_id !== 'string'
    || typeof item_id !== 'string'
    || typeof item_name !== 'string'
    || typeof item_type !== 'string'
  ) return null;
  return {
    connection_id,
    item_id,
    item_name,
    item_type,
    field_names: Array.isArray(field_names)
      ? field_names.filter((name): name is string => typeof name === 'string')
      : []
  };
}

/** Where in the user's vault a credential request saves the value, or null when Cognis keeps it. */
export function credentialVaultOf(payload: Record<string, unknown> | null | undefined): CredentialRequestVault | null {
  const vault = payload?.vault;
  if (!vault || typeof vault !== 'object' || Array.isArray(vault)) return null;
  const { action, store_name, item_name, collection_name, browser_use } = vault as Record<string, unknown>;
  if (
    (action !== 'create' && action !== 'update')
    || typeof store_name !== 'string'
    || typeof item_name !== 'string'
    || typeof browser_use !== 'string'
  ) return null;
  return {
    action,
    store_name,
    item_name,
    collection_name: typeof collection_name === 'string' ? collection_name : null,
    browser_use
  };
}

/** How a form asks for one field of a vault item: only a user name is shown while it is typed. */
export function vaultFieldInput(field: string): 'text' | 'password' | 'multiline' {
  if (field === 'username') return 'text';
  return field === 'notes' || field === 'text' ? 'multiline' : 'password';
}

/** "API key" for `fields.API key`, "Password" for `password`. */
export function credentialFieldLabel(field: string): string {
  const name = field.startsWith('fields.') ? field.slice('fields.'.length) : field.replaceAll('_', ' ');
  return name.charAt(0).toUpperCase() + name.slice(1);
}

export function credentialItemTypeLabel(itemType: string): string {
  return ITEM_TYPE_LABELS[itemType] ?? itemType.replaceAll('_', ' ');
}

/** Name shown for a credential source; `builtin` is the default and has no badge. */
export function credentialSourceLabel(source: string): string | null {
  if (source === 'builtin') return null;
  if (source === 'vaultwarden') return 'Vaultwarden';
  return source;
}
