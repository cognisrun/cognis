import { describe, expect, it } from 'vitest';
import { highlighted, localItems, looksLikeSentence, matches, offersQuickChat, quickChatItem, sharedItems, shouldOpenWindow, type PaletteItem } from './model';
import type { IncomingItem } from '$lib/types/api';
import { ALL_SETTINGS_TABS, USER_SETTINGS_TABS } from '$lib/settings-navigation';
import { navigationItems } from '$lib/navigation';

const item: PaletteItem = { kind: 'conversation', id: 'chat-palette', title: 'Command palette',
  project_id: 'project-cognis', agent_id: 'laforge', status: 'active', format: null,
  updated_at: '', href: '/chat/chat-palette' };
describe('palette navigation policy', () => {
  it.each([
    [null, false, false],
    [{ projectId: null }, false, true],
    [{ projectId: 'project-cognis' }, false, true],
    [{ projectId: 'other-project' }, false, false],
    [{ projectId: null }, true, false],
    [{ projectId: 'project-cognis' }, true, false],
  ])('resolves dashboard context %j and redirect %s', (scope, force, expected) => {
    expect(shouldOpenWindow(item, scope, force)).toBe(expected);
  });
  it('never opens settings/actions in workspace windows', () => {
    for (const kind of ['setting', 'action', 'page', 'agent', 'project'] as const)
      expect(shouldOpenWindow({ ...item, kind }, { projectId: null }, false)).toBe(false);
  });
});
describe('documents of other instances', () => {
  const shared = (item_id: string, title: string, kind: IncomingItem['kind'] = 'document') => ({
    item_id, title, kind, owner: { handle: '@alice@a.example.org' },
  }) as IncomingItem;
  it('finds them by title, says whose they are, and opens them by their item', () => {
    const found = sharedItems([shared('fit_1', 'Family tree'), shared('fit_2', 'Garden'), shared('fit_3', 'Family chat', 'channel')], 'family');
    expect(found.map(({ kind, id, status, href }) => [kind, id, status, href])).toEqual([
      ['shared', 'fit_1', '@alice@a.example.org', '/library/shared/fit_1'],
    ]);
    expect(shouldOpenWindow(found[0], { projectId: null }, false)).toBe(true);
    expect(sharedItems([shared('fit_1', 'Family tree')], ' ')).toEqual([]);
  });
});
describe('new conversation from a typed sentence', () => {
  it.each([
    ['release notes', false],
    ['Command palette design', false],
    ['please summarise the release notes', true],
    ['what changed?', true],
    ['ok?', false],
  ])('treats %j as a sentence: %s', (query, expected) => {
    expect(looksLikeSentence(query)).toBe(expected);
  });
  it.each([
    ['jlkfjalksjfalksjh', [], true],
    ['backup', [{ title: 'Backup report' }], true],
    ['ok', [], true],
    ['  Backup Report ', [{ title: 'Backup report' }], false],
    ['   ', [], false],
    ['', [], false],
  ])('offers a new conversation for %j among %j: %s', (query, found, expected) => {
    expect(offersQuickChat(query, found)).toBe(expected);
  });
  it('names the action after the text', () => {
    expect(quickChatItem('  what changed in the release? ')).toMatchObject({
      kind: 'action', id: 'quick-chat', title: 'New conversation: what changed in the release?',
    });
  });
});
describe('local discovery and safe highlighting', () => {
  it('uses the shell navigation registry for app destinations without turning them into windows', () => {
    for (const destination of navigationItems) {
      const page = localItems(destination.label, false, false)
        .find(row => row.kind === 'page' && row.href === destination.href);
      expect(page?.title).toBe(destination.label);
    }
    expect(localItems('home', false).some(row => row.kind === 'page' && row.href === '/')).toBe(true);
    expect(localItems('', false).some(row => row.kind === 'page')).toBe(false);
  });
  it('reuses settings role visibility and supports aliases', () => {
    expect(localItems('usage', true, true, false).some((row) => row.href === '/usage')).toBe(false);
    expect(localItems('usage', true, true, true).some((row) => row.href === '/usage')).toBe(true);
    expect(localItems('routes', true).some((row) => row.href === '/settings?tab=routing')).toBe(true);
    expect(localItems('routes', false).some((row) => row.href === '/settings?tab=routing')).toBe(true);
    expect(localItems('users', false)).toHaveLength(0);
    expect(localItems('models', false).some((row) => row.id === 'providers')).toBe(true);
    expect(localItems('new chat', false)[0]?.kind).toBe('action');
    expect(localItems('new chat', false, false)).toHaveLength(0);
    for (const admin of [true, false]) {
      expect(localItems('', admin).some((row) => row.kind === 'setting')).toBe(false);
      const visible = ALL_SETTINGS_TABS.filter((tab) =>
        localItems(tab, admin).some((row) => row.kind === 'setting' && row.id === tab));
      expect(new Set(visible)).toEqual(new Set(admin ? ALL_SETTINGS_TABS : USER_SETTINGS_TABS));
    }
  });
  it('matches and highlights accent-insensitively without HTML injection', () => {
    expect(matches('Náklady — přístavba.xlsx', 'naklady pristavba')).toBe(true);
    expect(highlighted('Náklady <img>', 'naklady')).toEqual([
      { text: 'Náklady', match: true }, { text: ' <img>', match: false },
    ]);
    expect(highlighted('Budget budget', 'budget').filter((part) => part.match)).toHaveLength(2);
    expect(highlighted('😀 Náklady', 'naklady').map((part) => part.text).join('')).toBe('😀 Náklady');
  });
});
