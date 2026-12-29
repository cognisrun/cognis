/** Who has an item now, as a row declares it (`holder_column`, `holder_kind_column`, `waiting_on_column`). */
export interface Holder { name: string; kind: string; waitingOn: string }

/**
 * What the owner chip says: the holder, its kind (`person`, `agent` or what the list wrote), and who it
 * waits on only when that is someone else. Null when nobody holds the item.
 */
export function holderLine(holder: Holder | null): { holder: string; kind: string; waitingOn: string } | null {
  const name = holder?.name.trim() ?? '';
  if (!holder || !name) return null;
  const waitingOn = holder.waitingOn.trim();
  return {
    holder: name,
    kind: holder.kind.trim().toLowerCase(),
    waitingOn: waitingOn && waitingOn.toLowerCase() !== name.toLowerCase() ? waitingOn : '',
  };
}

/** One or two capital letters of a name for an avatar. */
export function initials(name: string): string {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((part) => [...part][0]?.toUpperCase() ?? '').join('') || '?';
}
