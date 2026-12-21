import { get, writable } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const session = vi.hoisted(() => ({ email: 'alice@example.com' as string | null }));
vi.mock('$lib/stores/auth', () => {
  const store = writable({});
  return { auth: { subscribe: store.subscribe, getSnapshot: () => ({ user: session.email ? { email: session.email } : null }) } };
});

const { RECENT_STORED_LIMIT, recentHref, recentItems, recordRecentItem } = await import('./recent-items');

const doc = (n: number) => `dlv_${n.toString(16).padStart(32, '0')}`;

beforeEach(() => {
  window.localStorage.clear();
  // The module keeps the loaded account's list; visiting another account and coming back reloads it empty.
  session.email = 'reset@example.com';
  get(recentItems);
  session.email = 'alice@example.com';
  get(recentItems);
});

describe('recent documents and apps', () => {
  it('remembers documents and apps by one canonical link each and ignores other pages', () => {
    expect(recentHref(`/library/deliverable/${doc(1)}`)).toBe(`/d/${doc(1)}`);
    expect(recentHref('/apps/pcfg_journal')).toBe('/apps/pcfg_journal');
    expect(recentHref('/chat/conv_1')).toBeNull();
    expect(recentHref('https://elsewhere.example.org/apps/pcfg_journal')).toBeNull();
  });

  it('lists the newest open first and moves a reopened item to the front', () => {
    recordRecentItem(`/d/${doc(1)}`, 100);
    recordRecentItem('/apps/pcfg_journal', 200);
    recordRecentItem(`/library/deliverable/${doc(1)}`, 300);

    expect(get(recentItems)).toEqual([
      { href: `/d/${doc(1)}`, at: 300 },
      { href: '/apps/pcfg_journal', at: 200 },
    ]);
  });

  it('keeps a bounded list', () => {
    for (let n = 1; n <= RECENT_STORED_LIMIT + 5; n += 1) recordRecentItem(`/d/${doc(n)}`, n);

    const list = get(recentItems);
    expect(list).toHaveLength(RECENT_STORED_LIMIT);
    expect(list[0].at).toBe(RECENT_STORED_LIMIT + 5);
  });

  it('keeps each account\'s list apart and survives a reload', () => {
    recordRecentItem(`/d/${doc(1)}`, 100);
    session.email = 'bob@example.com';
    expect(get(recentItems)).toEqual([]);
    recordRecentItem(`/d/${doc(2)}`, 200);
    session.email = 'alice@example.com';

    expect(get(recentItems)).toEqual([{ href: `/d/${doc(1)}`, at: 100 }]);
    expect(JSON.parse(window.localStorage.getItem('cognis.dashboard.recent.v1:bob@example.com')!)).toEqual([{ href: `/d/${doc(2)}`, at: 200 }]);
  });
});
