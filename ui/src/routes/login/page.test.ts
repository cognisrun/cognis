import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { writable } from 'svelte/store';
import { api } from '$lib/api/client';
import { receiveNativeSignIn } from '$lib/auth/sso';
import { workspaceHealth } from '$lib/system';
import Login from './+page.svelte';

const mocks = vi.hoisted(() => ({
  bootstrap: vi.fn(),
  getSnapshot: vi.fn(),
  finishHomeLogin: vi.fn(),
  finishSso: vi.fn(),
  completeMfa: vi.fn(),
  goto: vi.fn()
}));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('$app/stores', () => ({
  page: writable({ url: new URL('http://localhost/login?returnTo=%2Fchat') })
}));
vi.mock('$lib/stores/auth', () => ({ auth: mocks }));

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => { resolve = done; });
  return { promise, resolve };
}

/** The address where this instance lets people sign in with their home instance. */
async function offerAt(origin: string | null): Promise<void> {
  vi.spyOn(api.system, 'health').mockResolvedValue({
    status: 'healthy', providers: {}, federation: { active: true, reason: null, home_login_origin: origin }
  });
  await workspaceHealth.refresh();
}

beforeEach(async () => {
  vi.resetAllMocks();
  mocks.getSnapshot.mockReturnValue({ status: 'anonymous' });
  window.history.replaceState({}, '', '/login?returnTo=%2Fchat');
  await offerAt(null);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); delete window.__cognisNative; });

describe('login session restoration', () => {
  it('hides sign-in until session verification confirms anonymous access', async () => {
    const bootstrap = deferred();
    mocks.bootstrap.mockReturnValue(bootstrap.promise);
    render(Login);
    await waitFor(() => expect(mocks.bootstrap).toHaveBeenCalledOnce());
    expect(screen.getByText('Loading workspace')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument();
    bootstrap.resolve();
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(mocks.goto).not.toHaveBeenCalled();
  });

  it('keeps the loader through the authenticated redirect', async () => {
    const bootstrap = deferred();
    const navigation = deferred();
    mocks.bootstrap.mockReturnValue(bootstrap.promise);
    mocks.getSnapshot.mockReturnValue({ status: 'authenticated' });
    mocks.goto.mockReturnValue(navigation.promise);
    render(Login);
    bootstrap.resolve();
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/chat', { replaceState: true }));
    expect(screen.getByText('Loading workspace')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument();
    navigation.resolve();
  });

  it('shows a usable sign-in form if bootstrap rejects', async () => {
    mocks.bootstrap.mockRejectedValue(new Error('Unable to restore session'));
    render(Login);
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.getByText('Unable to restore session')).toBeInTheDocument();
    expect(screen.queryByText('Loading workspace')).not.toBeInTheDocument();
  });
});

describe('sign-in with the home Cognis', () => {
  const OFFER = { name: 'Sign in with your home Cognis' };
  const FAILED = 'That sign-in did not work.';

  it('is offered only where the browser comes back', async () => {
    const origin = window.location.origin;
    for (const [address, offered] of [[null, false], ['https://elsewhere.example.org', false], [origin, true]] as const) {
      await offerAt(address);
      const { unmount } = render(Login);
      expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
      expect(screen.queryByRole('button', OFFER) !== null).toBe(offered);
      unmount();
    }
    // A native app opens other servers in another browser.
    window.__cognisNative = { version: 1, generation: '00000000-0000-4000-8000-000000000000', server: origin };
    await offerAt(origin);
    render(Login);
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('button', OFFER)).not.toBeInTheDocument();
  });

  it('opens the home Cognis that was typed and remembers where to go', async () => {
    const location = window.location;
    const assign = vi.fn();
    await offerAt(location.origin);
    const start = vi.spyOn(api.auth, 'startHomeLogin').mockResolvedValue({ authorization_url: 'https://k.example.org/there' });
    render(Login);
    await fireEvent.click(await screen.findByRole('button', OFFER));
    vi.stubGlobal('location', { ...location, assign });
    await fireEvent.input(screen.getByLabelText('Your home Cognis'), { target: { value: '@karel@k.example.org' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(assign).toHaveBeenCalledExactlyOnceWith('https://k.example.org/there'));
    expect(start).toHaveBeenCalledExactlyOnceWith({ home: '@karel@k.example.org', return_to: '/chat' });
  });

  it('finishes the sign-in once, and not again after a reload', async () => {
    window.history.replaceState({}, '', '/login?home=return&returnTo=%2Fchat');
    mocks.finishHomeLogin.mockResolvedValue(null);
    render(Login);
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/chat', { replaceState: true }));
    expect(mocks.finishHomeLogin).toHaveBeenCalledOnce();
    expect(window.location.search).toBe('?returnTo=%2Fchat');
  });

  it('asks for the second factor of the account here', async () => {
    window.history.replaceState({}, '', '/login?home=return');
    mocks.finishHomeLogin.mockResolvedValue({ status: 'mfa_required', method: 'totp', challenge_token: 'challenge', expires_in: 300 });
    mocks.completeMfa.mockResolvedValue({});
    render(Login);
    await fireEvent.input(await screen.findByLabelText('Authentication code'), { target: { value: '123456' } });
    expect(mocks.goto).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByRole('button', { name: 'Verify' }));
    await waitFor(() => expect(mocks.completeMfa).toHaveBeenCalledWith('challenge', '123456', false));
    expect(mocks.goto).toHaveBeenCalledWith('/chat', { replaceState: true });
  });

  it.each([
    ['return', FAILED],
    ['cancelled', 'You cancelled the sign-in on your home Cognis.'],
    ['failed', 'This sign-in has ended, or it began in another browser. Start again.']
  ])('says how it ended and keeps both ways open: %s', async (outcome, message) => {
    window.history.replaceState({}, '', `/login?home=${outcome}`);
    mocks.finishHomeLogin.mockRejectedValue(new Error(FAILED));
    render(Login);
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(mocks.finishHomeLogin).toHaveBeenCalledTimes(outcome === 'return' ? 1 : 0);
    expect(screen.getByLabelText('Your home Cognis')).toBeEnabled();
    await fireEvent.click(screen.getByRole('button', { name: 'Use your password' }));
    expect(screen.getByLabelText('Password')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('single sign-on', () => {
  const COMPANY = { name: 'Continue with Company ID' };
  const realFetch = globalThis.fetch;

  /** The identity providers this server names at `/api/auth/methods`. */
  function offerProviders(): void {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/api/auth/methods')) {
        return new Response(JSON.stringify({ sso: [
          { id: 'company', name: 'Company ID', type: 'oidc' },
          { id: 'github', name: 'GitHub', type: 'github' }
        ] }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return realFetch(input, init);
    }));
  }

  async function sha256(text: string): Promise<string> {
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)));
    return btoa(String.fromCharCode(...digest)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  it('sends the browser to the provider and remembers where to go', async () => {
    offerProviders();
    const location = window.location;
    const assign = vi.fn();
    render(Login);
    expect(await screen.findByRole('button', { name: 'Continue with GitHub' })).toBeInTheDocument();
    vi.stubGlobal('location', { ...location, assign });
    await fireEvent.click(screen.getByRole('button', COMPANY));
    expect(assign).toHaveBeenCalledExactlyOnceWith('/api/auth/sso/company/start?return_to=%2Fchat');
  });

  it('finishes the sign-in once it came back, and not again after a reload', async () => {
    offerProviders();
    window.history.replaceState({}, '', '/login?sso=return&provider=company&returnTo=%2Fchat');
    mocks.finishSso.mockResolvedValue(null);
    render(Login);
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/chat', { replaceState: true }));
    expect(mocks.finishSso).toHaveBeenCalledExactlyOnceWith();
    expect(window.location.search).toBe('?returnTo=%2Fchat');
  });

  it.each([
    ['/login?sso=failed&provider=company&reason=unavailable', 'Company ID is not available right now. Try again in a moment.'],
    ['/login?sso=cancelled&provider=company', 'You cancelled the sign-in at Company ID.'],
    ['/login?sso=failed&reason=%3Cscript%3E', 'Single sign-on did not work. Try again.']
  ])('says how a sign-in at the provider ended: %s', async (address, message) => {
    offerProviders();
    window.history.replaceState({}, '', address);
    render(Login);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(mocks.finishSso).not.toHaveBeenCalled();
    expect(screen.getByRole('button', COMPANY)).toBeEnabled();
  });

  it('shows why the server refused the account', async () => {
    offerProviders();
    window.history.replaceState({}, '', '/login?sso=return&provider=company');
    const refusal = 'Your Cognis account has a password. Sign in with it, then link Company ID in Settings, Account.';
    mocks.finishSso.mockRejectedValue(new Error(refusal));
    render(Login);
    expect(await screen.findByText(refusal)).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toBeEnabled();
  });

  it('lets the Mac app sign in and finishes with the secret only this page knows', async () => {
    offerProviders();
    const postMessage = vi.fn();
    window.__cognisNative = { version: 1, generation: '00000000-0000-4000-8000-000000000000', server: window.location.origin };
    vi.stubGlobal('webkit', { messageHandlers: { cognis: { postMessage } } });
    mocks.finishSso.mockResolvedValue(null);
    render(Login);
    await fireEvent.click(await screen.findByRole('button', COMPANY));
    await waitFor(() => expect(postMessage).toHaveBeenCalledOnce());
    const message = postMessage.mock.calls[0][0];
    expect(message.type).toBe('sign-in');
    expect(message.payload.provider).toBe('company');
    expect(message.payload.challenge).toMatch(/^[A-Za-z0-9_-]{43}$/);

    // An answer for another provider is not this one's.
    receiveNativeSignIn({ provider: 'github', result: 'elsewhere' });
    receiveNativeSignIn({ provider: 'company', result: 'sealed-result' });
    await waitFor(() => expect(mocks.finishSso).toHaveBeenCalledOnce());
    const [{ result, secret }] = mocks.finishSso.mock.calls[0];
    expect(result).toBe('sealed-result');
    expect(await sha256(secret)).toBe(message.payload.challenge);
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/chat', { replaceState: true }));
  });

  it('tells the person when they cancel in the Mac app', async () => {
    offerProviders();
    window.__cognisNative = { version: 1, generation: '00000000-0000-4000-8000-000000000000', server: window.location.origin };
    const postMessage = vi.fn();
    vi.stubGlobal('webkit', { messageHandlers: { cognis: { postMessage } } });
    render(Login);
    await fireEvent.click(await screen.findByRole('button', COMPANY));
    await waitFor(() => expect(postMessage).toHaveBeenCalledOnce());
    receiveNativeSignIn({ provider: 'company', error: 'cancelled' });
    expect(await screen.findByText('You cancelled the sign-in.')).toBeInTheDocument();
    expect(mocks.finishSso).not.toHaveBeenCalled();
  });
});
