import { get } from 'svelte/store';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { desktopLists, DESKTOP_LISTS_QUERY } from './desktop-lists';

function stubMatchMedia(matches: boolean) {
  const listeners = new Set<() => void>();
  const query = {
    matches,
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
  };
  vi.stubGlobal('matchMedia', vi.fn(() => query));
  return {
    listeners,
    set(next: boolean) { query.matches = next; for (const listener of [...listeners]) listener(); },
  };
}

afterEach(() => vi.unstubAllGlobals());

describe('desktop dashboard lists', () => {
  it('is off where the browser cannot tell the layout', () => {
    vi.stubGlobal('matchMedia', undefined);

    expect(get(desktopLists)).toBe(false);
  });

  it('follows the two-column layout while subscribed and stops listening after', () => {
    const media = stubMatchMedia(false);
    const seen: boolean[] = [];

    const stop = desktopLists.subscribe((value) => seen.push(value));
    media.set(true);
    media.set(false);
    stop();

    expect(seen).toEqual([false, true, false]);
    expect(media.listeners.size).toBe(0);
    expect(window.matchMedia).toHaveBeenCalledWith(DESKTOP_LISTS_QUERY);
  });
});
