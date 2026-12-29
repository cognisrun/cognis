import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  canAttemptPwaAuxiliaryWindow,
  installPromptAvailable,
  isIosStandalonePwa,
} from './pwa';

vi.mock('$app/environment', () => ({ browser: true, building: false, dev: true, version: 'v-current' }));

type PwaModule = typeof import('./pwa');

function workerWithVersion(version: string): ServiceWorker & { postMessage: ReturnType<typeof vi.fn> } {
  return {
    postMessage: vi.fn((message: { type?: string }, transfer?: Transferable[]) => {
      if (message.type !== 'GET_VERSION') return;
      const port = transfer?.[0] as MessagePort | undefined;
      port?.start?.();
      port?.postMessage({ type: 'VERSION', version });
    }),
  } as unknown as ServiceWorker & { postMessage: ReturnType<typeof vi.fn> };
}

function installSynchronousMessageChannelMock(): void {
  class TestMessagePort {
    peer: TestMessagePort | null = null;
    onmessage: ((event: MessageEvent) => void) | null = null;

    postMessage(data: unknown): void {
      this.peer?.onmessage?.({ data } as MessageEvent);
    }

    start(): void {}

    close(): void {}
  }

  class TestMessageChannel {
    port1 = new TestMessagePort();
    port2 = new TestMessagePort();

    constructor() {
      this.port1.peer = this.port2;
      this.port2.peer = this.port1;
    }
  }

  vi.stubGlobal('MessageChannel', TestMessageChannel);
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('pwa stores', () => {
  it('installPromptAvailable defaults to false', () => {
    expect(get(installPromptAvailable)).toBe(false);
  });

  it('allows auxiliary windows outside iOS standalone PWAs', () => {
    Object.defineProperty(globalThis.navigator, 'userAgent', {
      configurable: true,
      value: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 Chrome/120 Safari/537.36',
    });
    Object.defineProperty(globalThis.navigator, 'standalone', {
      configurable: true,
      value: true,
    });

    expect(isIosStandalonePwa()).toBe(false);
    expect(canAttemptPwaAuxiliaryWindow()).toBe(true);
  });

  it('blocks auxiliary windows in iOS standalone PWAs', () => {
    Object.defineProperty(globalThis.navigator, 'userAgent', {
      configurable: true,
      value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1',
    });
    Object.defineProperty(globalThis.navigator, 'standalone', {
      configurable: true,
      value: true,
    });

    expect(isIosStandalonePwa()).toBe(true);
    expect(canAttemptPwaAuxiliaryWindow()).toBe(false);
  });

  it('blocks auxiliary windows in iPadOS standalone PWAs with desktop user agents', () => {
    Object.defineProperty(globalThis.navigator, 'userAgent', {
      configurable: true,
      value: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15) AppleWebKit/605.1.15 Version/17.0 Safari/605.1.15',
    });
    Object.defineProperty(globalThis.navigator, 'platform', {
      configurable: true,
      value: 'MacIntel',
    });
    Object.defineProperty(globalThis.navigator, 'maxTouchPoints', {
      configurable: true,
      value: 5,
    });
    Object.defineProperty(globalThis.navigator, 'standalone', {
      configurable: true,
      value: true,
    });

    expect(isIosStandalonePwa()).toBe(true);
    expect(canAttemptPwaAuxiliaryWindow()).toBe(false);
  });
});

describe('service worker update boundaries', () => {
  const MINUTE = 60_000;

  let pwa: PwaModule;
  let reloadApp: ReturnType<typeof vi.fn>;
  let visibility: DocumentVisibilityState;
  let serviceWorker: {
    controller: ServiceWorker | null;
    register: ReturnType<typeof vi.fn>;
    getRegistration: ReturnType<typeof vi.fn>;
    addEventListener: (event: string, handler: (event?: MessageEvent) => void) => void;
    removeEventListener: ReturnType<typeof vi.fn>;
  };
  let swListeners: Map<string, Array<(event?: MessageEvent) => void>>;
  let registration: {
    waiting: ServiceWorker | null;
    installing: ServiceWorker | null;
    addEventListener: (event: string, handler: () => void) => void;
    update: ReturnType<typeof vi.fn>;
    unregister: ReturnType<typeof vi.fn>;
  };
  let updateFound: () => void;
  const newWorker = () => workerWithVersion('v2');

  function setVisibility(state: DocumentVisibilityState): void {
    visibility = state;
    document.dispatchEvent(new Event('visibilitychange'));
  }

  /** The browser installs a new build: updatefound, then the worker reaches `installed`. */
  function deliverUpdate(worker: ServiceWorker & { postMessage: ReturnType<typeof vi.fn> }) {
    let stateChange = () => {};
    (worker as unknown as { addEventListener: unknown }).addEventListener = (_: string, handler: () => void) => {
      stateChange = handler;
    };
    registration.installing = worker;
    updateFound();
    registration.installing = null;
    registration.waiting = worker;
    stateChange();
    return worker;
  }

  /** The waiting worker took control after SKIP_WAITING. */
  function activate(worker: ServiceWorker): void {
    serviceWorker.controller = worker;
    registration.waiting = null;
    for (const handler of swListeners.get('controllerchange') ?? []) handler();
  }

  async function boot(waiting: ServiceWorker | null = null): Promise<void> {
    registration.waiting = waiting;
    await pwa.registerServiceWorker();
    await vi.advanceTimersByTimeAsync(0);
  }

  // Each test imports a fresh module; drop the page listeners the previous one installed.
  const installedListeners: Array<() => void> = [];
  afterEach(() => {
    for (const remove of installedListeners.splice(0)) remove();
  });

  beforeEach(async () => {
    vi.useFakeTimers();
    vi.resetModules();
    for (const target of [window, document] as EventTarget[]) {
      const add = target.addEventListener.bind(target);
      vi.spyOn(target, 'addEventListener').mockImplementation((
        type: string,
        listener: EventListenerOrEventListenerObject | null,
        options?: boolean | AddEventListenerOptions,
      ) => {
        installedListeners.push(() => target.removeEventListener(type, listener, options));
        add(type, listener, options);
      });
    }
    installSynchronousMessageChannelMock();
    document.body.innerHTML = '';
    sessionStorage.clear();
    window.history.replaceState(null, '', '/chat/conv_example');
    visibility = 'visible';
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility });
    reloadApp = vi.fn().mockResolvedValue('leaving');
    vi.stubGlobal('__cognisReloadApp', reloadApp);

    swListeners = new Map();
    registration = {
      waiting: null,
      installing: null,
      addEventListener: (event, handler) => {
        if (event === 'updatefound') updateFound = handler;
      },
      update: vi.fn().mockResolvedValue(undefined),
      unregister: vi.fn().mockResolvedValue(true),
    };
    serviceWorker = {
      controller: workerWithVersion('v1'),
      register: vi.fn(async () => registration),
      getRegistration: vi.fn(async () => registration),
      addEventListener: (event, handler) => {
        swListeners.set(event, [...(swListeners.get(event) ?? []), handler]);
      },
      removeEventListener: vi.fn(),
    };
    Object.defineProperty(globalThis.navigator, 'serviceWorker', { configurable: true, value: serviceWorker });

    pwa = await import('./pwa');
  });

  it('does not reload when an update arrives while the app is briefly in the background', async () => {
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);

    setVisibility('hidden');
    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(MINUTE);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(5 * MINUTE);

    expect(get(pwa.updatePending)).toBe(true);
    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    expect(reloadApp).not.toHaveBeenCalled();
    expect(registration.update).toHaveBeenCalled();
  });

  it('does not reload a visible window when the new worker was activated by another window', async () => {
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);

    expect(pwa.handleServiceWorkerClientMessage({ type: 'COGNIS_SW_ACTIVATED', version: 'v2' })).toBe(true);
    setVisibility('hidden');
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(5 * MINUTE);

    expect(get(pwa.updatePending)).toBe(true);
    expect(reloadApp).not.toHaveBeenCalled();
  });

  it('ignores the activation notice when this page already runs the activated build', async () => {
    await boot();

    expect(pwa.handleServiceWorkerClientMessage({ type: 'COGNIS_SW_ACTIVATED', version: 'v-current' })).toBe(true);
    await vi.advanceTimersByTimeAsync(10 * MINUTE);

    expect(get(pwa.updatePending)).toBe(false);
    expect(reloadApp).not.toHaveBeenCalled();
  });

  it('applies the pending update when the app returns after more than 30 minutes', async () => {
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);

    setVisibility('hidden');
    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(31 * MINUTE);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(0);

    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    expect(reloadApp).not.toHaveBeenCalled();
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(reloadApp).toHaveBeenCalledOnce();
    expect(registration.unregister).not.toHaveBeenCalled();
  });

  it('applies an update found by the check that a long-hidden return starts, before any input', async () => {
    await boot();
    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(40 * MINUTE);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(3_000);

    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(0);
    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
  });

  it('keeps the old build once the user interacts after a long-hidden return', async () => {
    await boot();
    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(40 * MINUTE);
    setVisibility('visible');
    window.dispatchEvent(new Event('pointerdown'));

    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(MINUTE);
    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    expect(reloadApp).not.toHaveBeenCalled();
  });

  it('never applies after a long-hidden return while the composer has text', async () => {
    document.body.innerHTML = '<textarea aria-label="Message">half-written reply</textarea>';
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);

    setVisibility('hidden');
    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(45 * MINUTE);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(10 * MINUTE);

    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    expect(reloadApp).not.toHaveBeenCalled();
  });

  it('silently applies on the dashboard after two idle minutes without a draft', async () => {
    window.history.replaceState(null, '', '/');
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    window.dispatchEvent(new Event('pointerdown'));

    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(MINUTE);
    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });

    await vi.advanceTimersByTimeAsync(MINUTE + 15_000);
    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(reloadApp).toHaveBeenCalledOnce();
  });

  it('does not apply on an idle dashboard while composer text, a sheet or a recording is present', async () => {
    window.history.replaceState(null, '', '/');
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    const worker = deliverUpdate(newWorker());

    for (const markup of [
      '<textarea>draft</textarea>',
      '<div role="dialog" aria-modal="true"></div>',
      '<span data-update-hold></span>',
      '<div contenteditable="true">note</div>',
    ]) {
      document.body.innerHTML = markup;
      await vi.advanceTimersByTimeAsync(5 * MINUTE);
      expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    }
    expect(reloadApp).not.toHaveBeenCalled();

    document.body.innerHTML = '<textarea></textarea>';
    await vi.advanceTimersByTimeAsync(15_000);
    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
  });

  it('applies an update that is already waiting on a cold start', async () => {
    const worker = workerWithVersion('v2');
    await boot(worker);

    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(reloadApp).toHaveBeenCalledOnce();
  });

  it('does not treat the first install as an update', async () => {
    serviceWorker.controller = null;
    const worker = workerWithVersion('v2');
    await boot(worker);
    await vi.advanceTimersByTimeAsync(10 * MINUTE);

    expect(get(pwa.updatePending)).toBe(false);
    expect(reloadApp).not.toHaveBeenCalled();
  });

  it('reloads once even when the activation notice arrives while the draft-saving reload is under way', async () => {
    reloadApp.mockReturnValue(new Promise(() => {}));
    const worker = workerWithVersion('v2');
    await boot(worker);
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(reloadApp).toHaveBeenCalledOnce();

    pwa.handleServiceWorkerClientMessage({ type: 'COGNIS_SW_ACTIVATED', version: 'v2' });
    await vi.advanceTimersByTimeAsync(MINUTE);
    expect(reloadApp).toHaveBeenCalledOnce();
  });

  it('keeps running without unregistering (which would drop Web Push) when activation times out', async () => {
    const worker = workerWithVersion('v2');
    await boot(worker);
    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });

    await vi.advanceTimersByTimeAsync(5_000);
    expect(reloadApp).not.toHaveBeenCalled();
    expect(registration.unregister).not.toHaveBeenCalled();
    expect(get(pwa.updatePending)).toBe(true);
  });

  it('does not reload when the user starts typing while the new worker takes over', async () => {
    const worker = workerWithVersion('v2');
    await boot(worker);
    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });

    document.body.innerHTML = '<textarea>typed during activation</textarea>';
    window.dispatchEvent(new Event('keydown'));
    activate(worker);
    await vi.advanceTimersByTimeAsync(10 * MINUTE);

    expect(reloadApp).not.toHaveBeenCalled();
  });

  it('does not apply over unsaved choices in an open form', async () => {
    window.history.replaceState(null, '', '/');
    document.body.innerHTML = `<form>
      <select><option selected>None</option><option>Agent</option></select>
      <input type="checkbox">
    </form>`;
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    const worker = deliverUpdate(newWorker());

    document.querySelector('select')!.selectedIndex = 1;
    await vi.advanceTimersByTimeAsync(5 * MINUTE);
    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });

    document.querySelector('select')!.selectedIndex = 0;
    document.querySelector<HTMLInputElement>('input[type="checkbox"]')!.checked = true;
    await vi.advanceTimersByTimeAsync(5 * MINUTE);
    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
  });

  it('is not held back by open dashboard windows, a saved draft or a search', async () => {
    document.body.innerHTML = `<div role="dialog" aria-modal="false"></div>
      <textarea data-draft-persisted="true">half-written reply</textarea><input type="search">`;
    document.querySelector('input')!.value = 'invoice';
    const worker = workerWithVersion('v2');
    await boot(worker);
    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
  });

  it('offers an update that has waited, can be put away, and applies on request over an open sheet', async () => {
    document.body.innerHTML = '<div role="dialog" aria-modal="true"></div><textarea data-draft-persisted="true">draft</textarea>';
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(9 * MINUTE);
    expect(get(pwa.updateOffered)).toBe(false);
    await vi.advanceTimersByTimeAsync(2 * MINUTE);
    expect(get(pwa.updateOffered)).toBe(true);
    expect(reloadApp).not.toHaveBeenCalled();

    pwa.snoozeUpdateOffer();
    expect(get(pwa.updateOffered)).toBe(false);
    await vi.advanceTimersByTimeAsync(4 * 60 * MINUTE + MINUTE);
    expect(get(pwa.updateOffered)).toBe(true);

    reloadApp.mockResolvedValue('leaving');
    const outcome = pwa.applyUpdateNow();
    await vi.advanceTimersByTimeAsync(0);
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(await outcome).toBe('leaving');
    expect(reloadApp).toHaveBeenCalledOnce();
  });

  it('asks before a requested update drops text that only the page has', async () => {
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    const worker = deliverUpdate(newWorker());
    document.body.innerHTML = '<input value="a filled form"><textarea>unsaved note</textarea>';
    expect(await pwa.applyUpdateNow()).toBe('unsaved');
    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });

    // Values nobody typed here are no reason to ask; typed ones are.
    document.querySelector('textarea')!.value = '';
    expect(pwa.updateWouldLoseInput()).toBe(false);
    document.querySelector('input')!.dispatchEvent(new Event('input', { bubbles: true }));
    expect(pwa.updateWouldLoseInput()).toBe(true);

    reloadApp.mockResolvedValue('leaving');
    const outcome = pwa.applyUpdateNow(true);
    await vi.advanceTimersByTimeAsync(0);
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(await outcome).toBe('leaving');
  });

  it('asks again when text appears while the new worker takes over', async () => {
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    const worker = deliverUpdate(newWorker());
    const outcome = pwa.applyUpdateNow();
    await vi.advanceTimersByTimeAsync(0);
    document.body.innerHTML = '<textarea>typed meanwhile</textarea>';
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(await outcome).toBe('unsaved');
    expect(reloadApp).not.toHaveBeenCalled();
    expect(get(pwa.updatePending)).toBe(true);

    expect(await pwa.applyUpdateNow(true)).toBe('leaving');
    expect(reloadApp).toHaveBeenCalledOnce();
  });

  it('does not reload an idle dashboard under an open window, only one that is minimized', async () => {
    window.history.replaceState(null, '', '/');
    document.body.innerHTML = '<div role="dialog" aria-modal="false" data-minimized="false"></div>';
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(10 * MINUTE);
    expect(worker.postMessage).not.toHaveBeenCalledWith({ type: 'SKIP_WAITING' });

    document.querySelector('div')!.dataset.minimized = 'true';
    await vi.advanceTimersByTimeAsync(15_000);
    expect(worker.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
  });

  it('tries an automatic reload that stayed once, and a tap still works after it', async () => {
    reloadApp.mockResolvedValue('draft');
    const worker = workerWithVersion('v2');
    await boot(worker);
    activate(worker);
    await vi.advanceTimersByTimeAsync(MINUTE);
    expect(reloadApp).toHaveBeenCalledOnce();
    expect(get(pwa.updatePending)).toBe(true);

    // Nothing changed, so an idle dashboard leaves it alone too.
    window.history.replaceState(null, '', '/');
    await vi.advanceTimersByTimeAsync(10 * MINUTE);
    setVisibility('hidden');
    await vi.advanceTimersByTimeAsync(MINUTE);
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(10 * MINUTE);
    expect(reloadApp).toHaveBeenCalledOnce();

    reloadApp.mockImplementation(async () => { expect(document.documentElement.inert).toBe(true); return 'leaving'; });
    expect(await pwa.applyUpdateNow()).toBe('leaving');
    expect(document.documentElement.inert).toBe(false);
  });

  it('keeps offering when a requested reload could not save the draft', async () => {
    await boot();
    await vi.advanceTimersByTimeAsync(MINUTE);
    const worker = deliverUpdate(newWorker());
    await vi.advanceTimersByTimeAsync(11 * MINUTE);
    reloadApp.mockResolvedValue('draft');
    const outcome = pwa.applyUpdateNow();
    await vi.advanceTimersByTimeAsync(0);
    activate(worker);
    await vi.advanceTimersByTimeAsync(0);
    expect(await outcome).toBe('failed');
    expect(get(pwa.updatePending)).toBe(true);
    expect(get(pwa.updateOffered)).toBe(true);
  });

  it('ignores the activation message of earlier builds', async () => {
    await boot();
    expect(pwa.handleServiceWorkerClientMessage({ type: 'COGNIS_SW_UPDATED', version: 'v2' })).toBe(false);
    expect(get(pwa.updatePending)).toBe(false);
  });
});
