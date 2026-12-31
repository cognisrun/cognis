import { derived } from 'svelte/store';

import { isNativeHost } from '$lib/native/host';
import { workspaceHealth } from '$lib/system';

/**
 * Whether people can sign in here with their account on another instance
 * (docs/specs/08-federation.md, section 16.2). Only where the browser comes back: at the one
 * address that the other instance sends it to, in a page of its own. A native app opens other
 * servers in another browser, which does not have what this one keeps for the way back.
 */
export const homeLoginAvailable = derived(workspaceHealth, (current) => {
  const origin = current.health?.federation?.home_login_origin;
  return !current.error && !!origin && origin === window.location.origin && window.top === window && !isNativeHost();
});

/** How the browser came back from the home instance. */
export type HomeOutcome = 'return' | 'cancelled' | 'failed';

/** Read the outcome from the address and remove it there, so that a reload does not repeat it. */
export function takeHomeOutcome(): HomeOutcome | null {
  const url = new URL(window.location.href);
  const outcome = url.searchParams.get('home');
  if (outcome !== 'return' && outcome !== 'cancelled' && outcome !== 'failed') return null;
  url.searchParams.delete('home');
  window.history.replaceState(window.history.state, '', url);
  return outcome;
}
