/**
 * The one owner of the keys Rich documents (apps) answer to: the person's profile (`standard` or
 * `vim`, a server-side user preference) plus the shortcuts the document declares. Item lists, the
 * item detail and the document itself resolve every key event here and act on the command.
 *
 * Keys act only while focus is inside the document and never in text fields; ⌘/Ctrl combinations
 * are left to the browser, the app and the chat composer. The reserved and built-in key lists are
 * mirrored by the publish-time validation in `cognis/models/rich_keymap.py`.
 */

import { writable } from 'svelte/store';

export type KeymapProfile = 'standard' | 'vim';

/**
 * The person's profile. The signed-in app keeps it in step with the `display.keymap` preference;
 * a public or exported view stays on the standard keys.
 */
export const keymapProfile = writable<KeymapProfile>('standard');

export type KeyCommand =
  | 'next' | 'previous' | 'extendNext' | 'extendPrevious' | 'first' | 'last'
  | 'select' | 'selectRange' | 'clear'
  | 'done' | 'snooze' | 'today' | 'thisWeek' | 'priority' | 'ask' | 'work' | 'reply'
  | 'moveUp' | 'moveDown' | 'moveTo' | 'open' | 'back' | 'new' | 'undo' | 'search' | 'shortcuts';

/** A key as `KeyboardEvent.key`, with `Alt+` for Option; `Shift` only shows in the letter case. */
type Binding = readonly [keys: readonly string[], command: KeyCommand];

const STANDARD: readonly Binding[] = [
  [['j'], 'next'], [['ArrowDown'], 'next'], [['k'], 'previous'], [['ArrowUp'], 'previous'],
  [['J'], 'extendNext'], [['K'], 'extendPrevious'], [['Home'], 'first'], [['End'], 'last'],
  [['x'], 'select'], [['Escape'], 'clear'],
  [['e'], 'done'], [['s'], 'snooze'], [['t'], 'today'], [['w'], 'thisWeek'], [['p'], 'priority'], [['a'], 'ask'],
  [['d'], 'work'], [['r'], 'reply'], [['Alt+ArrowUp'], 'moveUp'], [['Alt+ArrowDown'], 'moveDown'], [['m'], 'moveTo'],
  [['Enter'], 'open'], [['n'], 'new'], [['z'], 'undo'], [['/'], 'search'], [['?'], 'shortcuts'],
];

// Vim adds its motions; nothing standard sits on h, l, g, G, V or u, so no action is displaced.
const VIM: readonly Binding[] = [
  ...STANDARD,
  [['h'], 'back'], [['l'], 'open'], [['g', 'g'], 'first'], [['G'], 'last'],
  [['V'], 'selectRange'], [['u'], 'undo'],
];

export const PROFILES: Record<KeymapProfile, readonly Binding[]> = { standard: STANDARD, vim: VIM };

/** A shortcut the document declares (`payload.shortcuts`), as the server validated it. */
export interface DeclaredShortcut {
  key: string;
  label: string;
  run?: string;
  slot?: string;
  page?: string;
  param?: string;
  value?: string | number | boolean;
  override?: boolean;
}

export type KeyMatch =
  | { kind: 'command'; command: KeyCommand }
  | { kind: 'shortcut'; shortcut: DeclaredShortcut };

const SEQUENCE_MS = 1000;

/** The key token of an event, or null for keys left to the browser, the OS and text fields. */
export function keyToken(event: KeyboardEvent): string | null {
  if (event.metaKey || event.ctrlKey || event.isComposing) return null;
  const target = event.target;
  if (target instanceof Element && target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) return null;
  if (event.key === 'Shift' || event.key === 'Alt' || event.key === 'Dead') return null;
  if (event.altKey) return event.key.startsWith('Arrow') ? `Alt+${event.key}` : null;
  return event.key;
}

/**
 * Resolves key events for one document. Every listener on the way up asks about the same event and
 * gets the same answer, so a two-key sequence (`gg`) advances once per key press.
 */
export function createKeyResolver(profile: () => KeymapProfile, declared: () => readonly DeclaredShortcut[] = () => []) {
  const answers = new WeakMap<Event, KeyMatch | null>();
  let pending: string[] = [];
  let pendingAt = 0;

  function lookup(sequence: readonly string[]): { match: KeyMatch | null; prefix: boolean } {
    const shortcuts = declared();
    const bindings = PROFILES[profile()];
    const same = (keys: readonly string[]) => keys.length === sequence.length && keys.every((key, index) => key === sequence[index]);
    const starts = (keys: readonly string[]) => keys.length > sequence.length && sequence.every((key, index) => key === keys[index]);
    // A declared shortcut wins over the built-in key only when it says override.
    const own = shortcuts.find((shortcut) => sequence.length === 1 && shortcut.key === sequence[0]);
    const builtIn = bindings.find(([keys]) => same(keys));
    if (own && (own.override || !builtIn)) return { match: { kind: 'shortcut', shortcut: own }, prefix: false };
    if (builtIn) return { match: { kind: 'command', command: builtIn[1] }, prefix: false };
    return { match: null, prefix: bindings.some(([keys]) => starts(keys)) };
  }

  function resolve(event: KeyboardEvent): KeyMatch | null {
    if (answers.has(event)) return answers.get(event)!;
    const token = keyToken(event);
    let answer: KeyMatch | null = null;
    if (token) {
      const now = Date.now();
      if (now - pendingAt > SEQUENCE_MS) pending = [];
      const sequence = [...pending, token];
      const found = lookup(sequence);
      if (found.prefix) { pending = sequence; pendingAt = now; }
      else {
        pending = [];
        // An unfinished sequence followed by another key starts over from that key.
        answer = found.match ?? (sequence.length > 1 ? lookup([token]).match : null);
        if (!answer && sequence.length > 1 && lookup([token]).prefix) { pending = [token]; pendingAt = now; }
      }
    }
    answers.set(event, answer);
    return answer;
  }

  return { resolve };
}
export type KeyResolver = ReturnType<typeof createKeyResolver>;

/** How a key reads on a key cap. */
export function keyLabel(key: string): string {
  const names: Record<string, string> = {
    ArrowDown: '↓', ArrowUp: '↑', Enter: '↵', Escape: 'Esc', Home: 'Home', End: 'End',
    'Alt+ArrowUp': '⌥↑', 'Alt+ArrowDown': '⌥↓', J: '⇧J', K: '⇧K', G: '⇧G', V: '⇧V',
  };
  return names[key] ?? key;
}

const LABELS: Record<'cs' | 'en', Record<KeyCommand, string>> = {
  en: {
    next: 'Next', previous: 'Previous', extendNext: 'Extend selection down', extendPrevious: 'Extend selection up',
    first: 'First', last: 'Last', select: 'Select', selectRange: 'Select a range', clear: 'Clear selection',
    done: 'Done', snooze: 'Snooze', today: 'Plan for today', thisWeek: 'Plan for this week', priority: 'Set priority', ask: 'Ask',
    work: 'Start work', reply: 'Reply', moveUp: 'Move up', moveDown: 'Move down', moveTo: 'Move to…', open: 'Open detail',
    back: 'Back, close detail, collapse group', new: 'New', undo: 'Undo', search: 'Search or filter', shortcuts: 'Keyboard shortcuts',
  },
  cs: {
    next: 'Další', previous: 'Předchozí', extendNext: 'Rozšířit výběr dolů', extendPrevious: 'Rozšířit výběr nahoru',
    first: 'První', last: 'Poslední', select: 'Vybrat', selectRange: 'Vybrat rozsah', clear: 'Zrušit výběr',
    done: 'Hotovo', snooze: 'Odložit', today: 'Naplánovat na dnes', thisWeek: 'Naplánovat na tento týden', priority: 'Nastavit prioritu', ask: 'Zeptat se',
    work: 'Začít práci', reply: 'Odpovědět', moveUp: 'Posunout výš', moveDown: 'Posunout níž', moveTo: 'Přesunout do…', open: 'Otevřít detail',
    back: 'Zpět, zavřít detail, sbalit skupinu', new: 'Nová', undo: 'Vrátit', search: 'Hledat nebo filtrovat', shortcuts: 'Klávesové zkratky',
  },
};

/** The command's name in the document language. */
export function commandLabel(command: KeyCommand, language: 'cs' | 'en'): string {
  return LABELS[language][command];
}

export interface ShortcutRow { keys: string[]; label: string; declared?: boolean }

/** Every key of a profile (sequences and alternatives joined) plus the document's own shortcuts. */
export function shortcutRows(profile: KeymapProfile, language: 'cs' | 'en', declared: readonly DeclaredShortcut[] = []): ShortcutRow[] {
  const overridden = new Set(declared.filter((shortcut) => shortcut.override).map((shortcut) => shortcut.key));
  const rows = new Map<KeyCommand, string[]>();
  for (const [keys, command] of PROFILES[profile]) {
    if (keys.length === 1 && overridden.has(keys[0])) continue;
    rows.set(command, [...(rows.get(command) ?? []), keys.map(keyLabel).join(' ')]);
  }
  return [
    ...declared.map((shortcut) => ({ keys: [keyLabel(shortcut.key)], label: shortcut.label, declared: true })),
    ...[...rows].map(([command, keys]) => ({ keys, label: commandLabel(command, language) })),
  ];
}

/** The first key of a command in a profile, for hint rows. */
export function keyOf(profile: KeymapProfile, command: KeyCommand): string | null {
  const binding = PROFILES[profile].find(([, bound]) => bound === command);
  return binding ? binding[0].map(keyLabel).join('') : null;
}
