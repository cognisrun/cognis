import type { CredentialRequestLink } from '$lib/types/api';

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

export function credentialItemTypeLabel(itemType: string): string {
  return ITEM_TYPE_LABELS[itemType] ?? itemType.replaceAll('_', ' ');
}

/** Name shown for a credential source; `builtin` is the default and has no badge. */
export function credentialSourceLabel(source: string): string | null {
  if (source === 'builtin') return null;
  if (source === 'vaultwarden') return 'Vaultwarden';
  return source;
}
