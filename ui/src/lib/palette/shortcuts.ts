type NumberKey = Pick<KeyboardEvent, 'code' | 'key' | 'metaKey' | 'ctrlKey' | 'shiftKey' | 'altKey'>;

/** Cmd/Ctrl+Shift+K opens the quick composer next to Cmd/Ctrl+K for Spotlight; no browser or macOS binding uses it. */
export function isQuickChatShortcut(event: NumberKey): boolean {
  return (event.metaKey || event.ctrlKey) && event.shiftKey && !event.altKey
    && (event.code === 'KeyK' || event.key.toLowerCase() === 'k');
}

/** The shortcut as shown in hints: ⌘⇧K on Apple platforms, Ctrl+Shift+K elsewhere. */
export function quickChatShortcutLabel(): string {
  const apple = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);
  return apple ? '⌘⇧K' : 'Ctrl+Shift+K';
}

/** Control+Shift avoids browser tabs and Mac screenshots; code handles shifted digits. */
export function numberedResultIndex(event: NumberKey): number | null {
  if (!event.ctrlKey || event.metaKey || !event.shiftKey || event.altKey) return null;
  const digit = /^Digit([1-9])$/.exec(event.code)?.[1] ?? /^[1-9]$/.exec(event.key)?.[0];
  return digit ? Number(digit) - 1 : null;
}
