import { render, screen, within } from '@testing-library/svelte';
import { flushSync } from 'svelte';
import { writable, type Writable } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { page } from '$app/stores';
import BottomTabBar from './BottomTabBar.svelte';

vi.mock('$app/stores', () => ({ page: writable({ url: new URL('https://app.invalid/') }) }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const testPage = page as unknown as Writable<{ url: URL }>;

function visit(path: string): HTMLElement {
  testPage.set({ url: new URL(path, 'https://app.invalid') });
  flushSync();
  return screen.getByRole('navigation', { name: 'Primary' });
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
});

describe('mobile bottom bar', () => {
  it('switches between Chat, Apps, Tasks, Projects and Dashboard, with Settings left to the menu', () => {
    render(BottomTabBar);
    const bar = visit('/');
    const links = within(bar).getAllByRole('link');
    expect(links.map((link) => link.textContent?.trim())).toEqual(['Chat', 'Apps', 'Tasks', 'Projects', 'Dashboard']);
    expect(links.map((link) => link.getAttribute('href'))).toEqual(['/chat', '/apps', '/tasks', '/projects', '/']);
  });

  it.each([
    ['/apps', 'Apps'],
    ['/apps/pcfg_1', 'Apps'],
    ['/store/pkg_1', 'Apps'],
    ['/d/dlv_entry1?from=apps', 'Apps'],
    ['/chat/conv_1', 'Chat'],
    ['/tasks', 'Tasks'],
    ['/projects/p1', 'Projects'],
    ['/', 'Dashboard']
  ])('marks only %s as %s', (path, label) => {
    render(BottomTabBar);
    const bar = visit(path);
    const current = within(bar).getAllByRole('link').filter((link) => link.getAttribute('aria-current') === 'page');
    expect(current.map((link) => link.textContent?.trim())).toEqual([label]);
  });

  it('does not claim a plain document for Apps', () => {
    render(BottomTabBar);
    const bar = visit('/d/dlv_report');
    expect(within(bar).queryByRole('link', { current: 'page' })).toBeNull();
  });
});
