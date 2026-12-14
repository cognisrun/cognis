/**
 * The viewer's one screen wake lock, shared by the custom views that asked for it.
 *
 * Each view is an owner; the screen is kept awake while any owner wants it and the
 * document is visible. A browser drops its lock when the page is hidden, so it is
 * requested again when the page becomes visible. The Apple companion's WKWebView
 * refuses the web API there, so the native host keeps the display awake instead: this
 * module tells it whether any view wants it, and the host holds it only while its window
 * is visible, without needing this page to answer when the window hides or returns.
 */
import { get } from 'svelte/store';
import { isNativeHost, nativeVisibility, postNative } from '$lib/native/host';

const owners = new Set<object>();
let sentinel: WakeLockSentinel | null = null;
let nativeWanted = false;
let applied: Promise<boolean> = Promise.resolve(false);
let stopVisibility: (() => void) | null = null;

/** Whether this viewer can keep the screen awake at all. */
export function canKeepAwake(): boolean {
  return isNativeHost() || (typeof navigator !== 'undefined' && 'wakeLock' in navigator && window.isSecureContext);
}

function visible(): boolean {
  return isNativeHost() ? get(nativeVisibility).visible : document.visibilityState === 'visible';
}

async function apply(): Promise<boolean> {
  if (isNativeHost()) {
    const wanted = owners.size > 0;
    if (wanted !== nativeWanted) nativeWanted = postNative('keep-awake', { on: wanted }) && wanted;
    return nativeWanted && visible();
  }
  const want = owners.size > 0 && visible();
  if (!want) {
    const held = sentinel;
    sentinel = null;
    await held?.release().catch(() => undefined);
    return false;
  }
  if (sentinel && !sentinel.released) return true;
  try {
    const lock = await navigator.wakeLock.request('screen');
    // The last owner may have left, or the page hidden, while the request was pending.
    if (owners.size === 0 || !visible()) {
      await lock.release().catch(() => undefined);
      return false;
    }
    sentinel = lock;
    lock.addEventListener('release', () => { if (sentinel === lock) sentinel = null; });
    return true;
  } catch {
    // Battery saver, a denied permission or an unsupported browser: the view is told false.
    return false;
  }
}

/** Requests run one at a time, so a release never overtakes the request it follows. */
function sync(): Promise<boolean> {
  applied = applied.then(apply, apply);
  return applied;
}

function watchVisibility(): void {
  if (stopVisibility) return;
  // In the native host this changes nothing: the host follows its own window.
  const changed = () => void sync();
  document.addEventListener('visibilitychange', changed);
  stopVisibility = () => document.removeEventListener('visibilitychange', changed);
}

/**
 * Keep the screen awake for `owner`, or stop. Resolves whether the screen is kept awake
 * for it now: false when unsupported, refused or hidden (it is requested again on return).
 */
export async function keepAwake(owner: object, on: boolean): Promise<boolean> {
  if (on) {
    if (!canKeepAwake()) return false;
    owners.add(owner);
    watchVisibility();
  } else {
    if (!owners.delete(owner)) return false;
    if (owners.size === 0) { stopVisibility?.(); stopVisibility = null; }
  }
  const held = await sync();
  return on && owners.has(owner) && held;
}

/** The owner's view closed: stop keeping the screen awake for it. */
export function releaseKeepAwake(owner: object): void {
  void keepAwake(owner, false);
}
