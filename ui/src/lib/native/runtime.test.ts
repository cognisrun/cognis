import { afterEach, describe, expect, it, vi } from 'vitest';
import { get, writable } from 'svelte/store';
import type { AuthState } from '$lib/stores/auth';

const stores = vi.hoisted(() => ({ callbacks: [] as Array<() => void> }));
vi.mock('./notifications', () => ({ installResidentNotifications: () => ({ review: vi.fn(), stop: vi.fn() }) }));
vi.mock('./catalogue', () => ({ installAgentCatalogue: () => () => {}, nativeAgents: writable([]), nativeAgentsReady: writable(false) }));
const authStore = writable<AuthState>({ status: 'anonymous', initialized: true, user: null, expiresAt: null, error: null });
const socket = writable({ status: 'idle' });
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (...args: Parameters<typeof authStore.subscribe>) => authStore.subscribe(...args) } }));
vi.mock('$lib/ws/client', () => ({ wsState: { subscribe: (...args: Parameters<typeof socket.subscribe>) => socket.subscribe(...args) }, wsClient: { reconnectNow: vi.fn() } }));
import { installNativeRuntime } from './runtime';
import { wsClient } from '$lib/ws/client';
import { nativeComposerFocus, forwardNativeReference } from './host';
import { nativeAgentsReady } from './catalogue';

const generation = '8d6feafb-2aac-4b41-ac82-42b2314563bb';
afterEach(() => {
  stores.callbacks.forEach((stop) => stop());
  stores.callbacks.length = 0;
  nativeAgentsReady.set(false);
  delete window.__cognisNative;
  delete window.webkit;
  authStore.set({ status: 'anonymous', initialized: true, user: null, expiresAt: null, error: null });
  vi.useRealTimers();
  document.getElementById('appearance-test-palette')?.remove();
  delete document.documentElement.dataset.resolvedTheme;
});

describe('native runtime lifecycle', () => {
  it('only cancels SPA links whose unsupported-route reply can traverse the actual receiver', () => {
    window.__cognisNative = { version: 1, generation, server: window.location.origin, surface: 'pinned' };
    const send = vi.fn();
    window.webkit = { messageHandlers: { cognis: { postMessage: send } } };
    const navigate = vi.fn().mockResolvedValue(undefined);
    stores.callbacks.push(installNativeRuntime(navigate));
    for (const path of ['/settings?tab=appearance', '/chat?search=release_notes']) {
      expect(forwardNativeReference(new URL(path, window.location.origin))).toBe(true);
      const request = send.mock.calls.at(-1)?.[0];
      expect(request.type).toBe('open-reference');
      // The native parser's unsupported-route reply goes back to this document.
      window.__cognisNativeReceive?.({ version: 1, generation, type: 'navigate', path: request.payload.path });
      expect(navigate).toHaveBeenLastCalledWith(path);
    }
    for (const path of ['/chat?search=release+notes', '/chat?search=release.notes',
      '/chat?search=src%2Fmain', '/chat?search=src%5cmain', '/chat?search=' + 'a'.repeat(512)]) {
      expect(forwardNativeReference(new URL(path, window.location.origin))).toBe(false);
    }
  });
  it('reports the agents ready only once the catalogue has loaded', async () => {
    vi.useFakeTimers();
    window.__cognisNative = { version: 1, generation, server: window.location.origin };
    const send = vi.fn();
    window.webkit = { messageHandlers: { cognis: { postMessage: send } } };
    stores.callbacks.push(installNativeRuntime(vi.fn().mockResolvedValue(undefined)));
    authStore.set({ status: 'authenticated', user: { email: 'alice@example.com' } } as AuthState);
    const latest = () => send.mock.calls.map(([message]) => message)
      .filter((message) => message.type === 'snapshot').at(-1).payload.agentsReady;
    await vi.advanceTimersByTimeAsync(0);
    expect(latest()).toBe(false);
    nativeAgentsReady.set(true);
    await vi.advanceTimersByTimeAsync(0);
    expect(latest()).toBe(true);
  });
  it('accepts composer focus only on the pinned surface and current generation', () => {
    window.__cognisNative = { version: 1, generation, server: window.location.origin, surface: 'pinned' };
    stores.callbacks.push(installNativeRuntime(vi.fn().mockResolvedValue(undefined)));
    const command = { version: 1, generation, type: 'focus-composer', agentId: 'agent_a', request: generation };
    window.__cognisNativeReceive?.({ ...command, generation: 'prior-generation' });
    expect(get(nativeComposerFocus)).toBeNull();
    window.__cognisNativeReceive?.({ ...command, agentId: '../agent_a' });
    expect(get(nativeComposerFocus)).toBeNull();
    window.__cognisNativeReceive?.(command);
    expect(get(nativeComposerFocus)).toEqual({ agentId: 'agent_a', request: generation });
    nativeComposerFocus.set(null);
    window.__cognisNative.surface = 'main';
    window.__cognisNativeReceive?.(command);
    expect(get(nativeComposerFocus)).toBeNull();
  });
  it('publishes literal chrome appearance on resolved-theme changes and deduplicates unchanged updates', async () => {
    window.__cognisNative = { version: 1, generation, server: window.location.origin };
    const send = vi.fn();
    window.webkit = { messageHandlers: { cognis: { postMessage: send } } };
    const style = document.createElement('style');
    style.id = 'appearance-test-palette';
    style.textContent = ':root { --app-chrome-bg: #edf2f5; color-scheme: light; } :root[data-resolved-theme="dark"] { --app-chrome-bg: #07111a; color-scheme: dark; }';
    document.head.appendChild(style);
    const stop = installNativeRuntime(vi.fn().mockResolvedValue(undefined));
    stores.callbacks.push(stop);
    expect(send).toHaveBeenCalledWith(expect.objectContaining({
      type: 'appearance', payload: { theme: 'light', background: '#edf2f5' }
    }));
    document.documentElement.dataset.resolvedTheme = 'dark';
    await Promise.resolve();
    expect(send).toHaveBeenCalledWith(expect.objectContaining({
      type: 'appearance', payload: { theme: 'dark', background: '#07111a' }
    }));
    const count = send.mock.calls.filter(([message]) => message.type === 'appearance').length;
    document.documentElement.dataset.resolvedTheme = 'dark';
    await Promise.resolve();
    expect(send.mock.calls.filter(([message]) => message.type === 'appearance')).toHaveLength(count);
    stop();
    document.documentElement.dataset.resolvedTheme = 'light';
    await Promise.resolve();
    expect(send.mock.calls.filter(([message]) => message.type === 'appearance')).toHaveLength(count);
  });
  it('gives the title bar the top colour of the document, after the app appearance', async () => {
    window.__cognisNative = { version: 1, generation, server: window.location.origin };
    const send = vi.fn();
    window.webkit = { messageHandlers: { cognis: { postMessage: send } } };
    const style = document.createElement('style');
    style.id = 'appearance-test-palette';
    style.textContent = ':root { --app-chrome-bg: #edf2f5; color-scheme: light; } :root[data-resolved-theme="dark"] { --app-chrome-bg: #07111a; color-scheme: dark; }';
    document.head.appendChild(style);
    const html = document.documentElement;
    const titleBar = () => send.mock.calls.map(([message]) => message)
      .filter(message => message.type === 'appearance' || message.type === 'top-chrome')
      .map(message => `${message.type} ${message.payload.background}`);
    const stop = installNativeRuntime(vi.fn().mockResolvedValue(undefined));
    stores.callbacks.push(stop);
    // The appearance paints the title bar with the app colour.
    expect(titleBar()).toEqual(['appearance #edf2f5']);
    // An app band opens: the title bar takes the colour at its top edge.
    html.style.setProperty('--app-top-chrome-bg', '#c2410c');
    await Promise.resolve();
    // The app appearance changes underneath: it repaints the title bar, so the band colour follows it again.
    html.dataset.resolvedTheme = 'dark';
    await Promise.resolve();
    // The band closes: the app colour.
    html.style.removeProperty('--app-top-chrome-bg');
    await Promise.resolve();
    expect(titleBar()).toEqual(['appearance #edf2f5', 'top-chrome #c2410c', 'appearance #07111a', 'top-chrome #c2410c', 'top-chrome #07111a']);
    stop();
    delete html.dataset.resolvedTheme;
  });
  it('publishes updated literal chrome for a same-mode family change', async () => {
    window.__cognisNative = { version: 1, generation, server: window.location.origin };
    const send = vi.fn();
    window.webkit = { messageHandlers: { cognis: { postMessage: send } } };
    const style = document.createElement('style');
    style.id = 'appearance-test-palette';
    style.textContent = ':root { --app-chrome-bg: #edf2f5; color-scheme: light; } :root[data-theme-family="paper"] { --app-chrome-bg: #eeeadd; }';
    document.head.appendChild(style);
    document.documentElement.dataset.themeFamily = 'porcelain';
    const stop = installNativeRuntime(vi.fn().mockResolvedValue(undefined));
    stores.callbacks.push(stop);
    document.documentElement.dataset.themeFamily = 'paper';
    await Promise.resolve();
    expect(send).toHaveBeenLastCalledWith(expect.objectContaining({
      type: 'appearance', payload: { theme: 'light', background: '#eeeadd' }
    }));
    stop();
    delete document.documentElement.dataset.themeFamily;
  });

  it('fences commands by generation and removes listeners on unmount', async () => {
    vi.useFakeTimers();
    window.__cognisNative = { version: 1, generation, server: window.location.origin };
    const send = vi.fn();
    window.webkit = { messageHandlers: { cognis: { postMessage: send } } };
    const navigate = vi.fn().mockResolvedValue(undefined);
    const stop = installNativeRuntime(navigate);
    stores.callbacks.push(stop);
    window.__cognisNativeReceive?.({ version: 1, generation: 'old', type: 'navigate', path: '/chat/new' });
    window.__cognisNativeReceive?.({ version: 2, generation, type: 'navigate', path: '/chat/new' });
    expect(navigate).not.toHaveBeenCalled();
    window.__cognisNativeReceive?.({ version: 1, generation, type: 'navigate', path: '/chat/new' });
    expect(navigate).toHaveBeenCalledExactlyOnceWith('/chat/new');
    stop();
    expect(window.__cognisNativeReceive).toBeUndefined();
    const count = send.mock.calls.length;
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    await vi.runAllTimersAsync();
    expect(send).toHaveBeenCalledTimes(count);
  });

  it('publishes an immediate empty lifecycle fence on sign-out', () => {
    vi.useFakeTimers();
    window.__cognisNative = { version: 1, generation, server: window.location.origin };
    const send = vi.fn();
    window.webkit = { messageHandlers: { cognis: { postMessage: send } } };
    const stop = installNativeRuntime(vi.fn().mockResolvedValue(undefined));
    stores.callbacks.push(stop);
    const state: AuthState = { status: 'authenticated', initialized: true,
      user: { email: 'mac-companion@cognis.test' } as AuthState['user'], expiresAt: null, error: null };
    authStore.set(state);
    send.mockClear();
    authStore.set({ ...state, status: 'anonymous', user: null });
    expect(send).toHaveBeenCalledWith(expect.objectContaining({
      type: 'snapshot', payload: expect.objectContaining({ authenticated: false, agents: [] })
    }));
  });
  it('uses the existing socket owner on wake and rejects stale/offline wake commands', () => {
    vi.useFakeTimers();
    window.__cognisNative = { version: 1, generation, server: window.location.origin };
    window.webkit = { messageHandlers: { cognis: { postMessage: vi.fn() } } };
    const state: AuthState = { status: 'authenticated', initialized: true,
      user: { email: 'mac-companion@cognis.test' } as AuthState['user'], expiresAt: null, error: null };
    authStore.set(state);
    const navigate = vi.fn().mockResolvedValue(undefined);
    stores.callbacks.push(installNativeRuntime(navigate));
    vi.mocked(wsClient.reconnectNow).mockClear();
    window.__cognisNativeReceive?.({ version: 1, generation, type: 'resume' });
    expect(wsClient.reconnectNow).toHaveBeenCalledOnce();
    expect(navigate).not.toHaveBeenCalled();
    window.__cognisNativeReceive?.({ version: 1, generation: 'prior-generation', type: 'resume' });
    authStore.set({ ...state, offline: true });
    window.__cognisNativeReceive?.({ version: 1, generation, type: 'resume' });
    expect(wsClient.reconnectNow).toHaveBeenCalledOnce();
  });
});
