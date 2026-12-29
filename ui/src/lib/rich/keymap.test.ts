import { describe, expect, it } from 'vitest';
import { createKeyResolver, shortcutRows, type DeclaredShortcut, type KeymapProfile } from './keymap';

const press = (key: string, init: KeyboardEventInit = {}, target: EventTarget = document.body) => {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, ...init });
  Object.defineProperty(event, 'target', { value: target });
  return event;
};

function resolver(profile: KeymapProfile, declared: DeclaredShortcut[] = []) {
  return createKeyResolver(() => profile, () => declared);
}

describe('rich keymap', () => {
  it('maps the standard keys and leaves h, l and gg to the vim profile', () => {
    const standard = resolver('standard');
    expect(standard.resolve(press('x'))).toEqual({ kind: 'command', command: 'select' });
    expect(standard.resolve(press('e'))).toEqual({ kind: 'command', command: 'done' });
    expect(standard.resolve(press('l'))).toBeNull();
    const vim = resolver('vim');
    expect(vim.resolve(press('l'))).toEqual({ kind: 'command', command: 'open' });
    expect(vim.resolve(press('h'))).toEqual({ kind: 'command', command: 'back' });
    expect(vim.resolve(press('u'))).toEqual({ kind: 'command', command: 'undo' });
    // Snooze stays on s in Vim too.
    expect(vim.resolve(press('s'))).toEqual({ kind: 'command', command: 'snooze' });
  });

  it('completes gg over two presses and answers every listener of one press alike', () => {
    const vim = resolver('vim');
    const first = press('g');
    expect(vim.resolve(first)).toBeNull();
    expect(vim.resolve(first)).toBeNull();
    const second = press('g');
    expect(vim.resolve(second)).toEqual({ kind: 'command', command: 'first' });
    expect(vim.resolve(second)).toEqual({ kind: 'command', command: 'first' });
    expect(vim.resolve(press('G', { shiftKey: true }))).toEqual({ kind: 'command', command: 'last' });
    // A g followed by another key acts as that key.
    vim.resolve(press('g'));
    expect(vim.resolve(press('j'))).toEqual({ kind: 'command', command: 'next' });
  });

  it('leaves text fields and modifier combinations alone', () => {
    const keys = resolver('standard');
    const field = document.createElement('input');
    expect(keys.resolve(press('e', {}, field))).toBeNull();
    expect(keys.resolve(press('e', { metaKey: true }))).toBeNull();
    expect(keys.resolve(press('e', { ctrlKey: true }))).toBeNull();
    expect(keys.resolve(press('ArrowUp', { altKey: true }))).toEqual({ kind: 'command', command: 'moveUp' });
  });

  it('runs a document shortcut on a free key, and on a standard key only with override', () => {
    const archive = { key: 'b', label: 'Archive', run: 'archive' };
    const mine = { key: 'e', label: 'Mine', page: 'mine', override: true };
    const keys = resolver('standard', [archive, mine]);
    expect(keys.resolve(press('b'))).toEqual({ kind: 'shortcut', shortcut: archive });
    expect(keys.resolve(press('e'))).toEqual({ kind: 'shortcut', shortcut: mine });
    // Without override the standard key wins (publishing rejects such a declaration anyway).
    expect(resolver('standard', [{ key: 'e', label: 'Mine', page: 'mine' }]).resolve(press('e')))
      .toEqual({ kind: 'command', command: 'done' });
  });

  it('lists the document shortcuts first, then the profile keys', () => {
    const rows = shortcutRows('vim', 'en', [{ key: 'b', label: 'Archive', run: 'archive' }]);
    expect(rows[0]).toEqual({ keys: ['b'], label: 'Archive', declared: true });
    expect(rows.find((row) => row.label === 'First')?.keys).toEqual(['Home', 'g g']);
    expect(rows.find((row) => row.label === 'Open detail')?.keys).toEqual(['↵', 'l']);
  });
});
