import { readable } from 'svelte/store';

/** Where the dashboard has two columns (Tailwind `lg`): its lists scroll in place from the start. */
export const DESKTOP_LISTS_QUERY = '(min-width: 1024px)';

/**
 * Whether the dashboard lists are on a desktop layout. There a list card has a fixed height and its rows scroll
 * inside it at once, with no "Show more". Below it (a tablet, a phone) a list starts short and "Show more"
 * expands it once, because a scroll area inside a scrolling page is worse than a tap there. False without
 * `matchMedia`, so the short list is the default.
 */
export const desktopLists = readable(false, (set) => {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
  const query = window.matchMedia(DESKTOP_LISTS_QUERY);
  const update = () => set(query.matches);
  update();
  query.addEventListener('change', update);
  return () => query.removeEventListener('change', update);
});
