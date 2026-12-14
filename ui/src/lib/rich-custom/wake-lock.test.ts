import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class FakeSentinel extends EventTarget {
  released = false;
  async release() {
    if (this.released) return;
    this.released = true;
    this.dispatchEvent(new Event('release'));
  }
}

let visibility: DocumentVisibilityState = 'visible';
let sentinels: FakeSentinel[] = [];
const held = () => sentinels.filter(sentinel => !sentinel.released).length;

function setVisibility(value: DocumentVisibilityState) {
  visibility = value;
  // A browser releases the lock itself when the page is hidden.
  if (value === 'hidden') for (const sentinel of sentinels) void sentinel.release();
  document.dispatchEvent(new Event('visibilitychange'));
}

async function load() {
  vi.resetModules();
  return import('./wake-lock');
}

beforeEach(() => {
  visibility = 'visible';
  sentinels = [];
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
  vi.stubGlobal('isSecureContext', true);
  Object.defineProperty(navigator, 'wakeLock', {
    configurable: true,
    value: { request: vi.fn(async () => { const sentinel = new FakeSentinel(); sentinels.push(sentinel); return sentinel; }) },
  });
});

afterEach(() => {
  delete (navigator as unknown as Record<string, unknown>).wakeLock;
  delete window.__cognisNative;
  delete window.webkit;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('viewer screen wake lock', () => {
  it('holds one lock while any view wants it and releases it when the last one stops', async () => {
    const { keepAwake, releaseKeepAwake } = await load();
    const timer = {}, other = {};
    expect(await keepAwake(timer, true)).toBe(true);
    expect(await keepAwake(other, true)).toBe(true);
    expect(await keepAwake(timer, true)).toBe(true);
    expect(held()).toBe(1);
    expect(await keepAwake(timer, false)).toBe(false);
    expect(held()).toBe(1);
    releaseKeepAwake(other);
    await vi.waitFor(() => expect(held()).toBe(0));
  });

  it('requests the lock again when the page becomes visible, and not after the view stopped', async () => {
    const { keepAwake } = await load();
    const timer = {};
    await keepAwake(timer, true);
    setVisibility('hidden');
    expect(held()).toBe(0);
    setVisibility('visible');
    await vi.waitFor(() => expect(held()).toBe(1));
    expect(sentinels).toHaveLength(2);
    await keepAwake(timer, false);
    setVisibility('hidden');
    setVisibility('visible');
    await Promise.resolve();
    expect(held()).toBe(0);
    expect(sentinels).toHaveLength(2);
  });

  it('gives back a lock granted after the last view stopped or the page was hidden', async () => {
    const request = navigator.wakeLock.request as ReturnType<typeof vi.fn>;
    const grant: (() => void)[] = [];
    request.mockImplementation(() => new Promise(resolve => grant.push(() => {
      const sentinel = new FakeSentinel(); sentinels.push(sentinel); resolve(sentinel);
    })));
    const { keepAwake } = await load();
    const timer = {};
    const started = keepAwake(timer, true);
    await vi.waitFor(() => expect(grant).toHaveLength(1));
    const stopped = keepAwake(timer, false);
    grant[0]();
    expect(await started).toBe(false);
    expect(await stopped).toBe(false);
    expect(held()).toBe(0);

    const again = keepAwake(timer, true);
    await vi.waitFor(() => expect(grant).toHaveLength(2));
    visibility = 'hidden';
    grant[1]();
    expect(await again).toBe(false);
    expect(held()).toBe(0);
    await keepAwake(timer, false);
  });

  it('answers false when the browser refuses or cannot keep the screen awake', async () => {
    (navigator.wakeLock.request as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new DOMException('Battery saver', 'NotAllowedError'));
    let wakeLock = await load();
    const timer = {};
    expect(await wakeLock.keepAwake(timer, true)).toBe(false);
    await wakeLock.keepAwake(timer, false);
    delete (navigator as unknown as Record<string, unknown>).wakeLock;
    wakeLock = await load();
    expect(wakeLock.canKeepAwake()).toBe(false);
    expect(await wakeLock.keepAwake({}, true)).toBe(false);
  });

  it('tells the Mac app whether any view wants the display awake, and leaves visibility to it', async () => {
    const posted: { type: string; payload: unknown }[] = [];
    window.__cognisNative = { version: 1, generation: '00000000-0000-4000-8000-000000000000', server: `${location.origin}/` };
    window.webkit = { messageHandlers: { cognis: { postMessage: value => posted.push(value as { type: string; payload: unknown }) } } };
    const { keepAwake } = await load();
    const { receiveNativeVisibility } = await import('$lib/native/host');
    receiveNativeVisibility(true, true);
    const timer = {}, other = {};
    expect(await keepAwake(timer, true)).toBe(true);
    expect(await keepAwake(other, true)).toBe(true);
    // Hiding and showing the window is the app's to handle; the page sends nothing.
    receiveNativeVisibility(false, false);
    await Promise.resolve();
    expect(await keepAwake(other, true)).toBe(false);
    receiveNativeVisibility(true, false);
    await keepAwake(timer, false);
    await keepAwake(other, false);
    expect(posted.map(message => [message.type, message.payload])).toEqual([
      ['keep-awake', { on: true }], ['keep-awake', { on: false }],
    ]);
    expect(navigator.wakeLock.request).not.toHaveBeenCalled();
  });
});
