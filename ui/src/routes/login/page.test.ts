import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { writable, type Writable } from 'svelte/store';
import { page } from '$app/stores';
import Login from './+page.svelte';

const mocks = vi.hoisted(() => ({
  bootstrap: vi.fn(),
  completeSso: vi.fn(),
  getSnapshot: vi.fn(),
  goto: vi.fn(),
  loadSsoMethod: vi.fn()
}));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('$app/stores', () => ({
  page: writable({ url: new URL('http://localhost/login?returnTo=%2Fchat') })
}));
vi.mock('$lib/stores/auth', () => ({ auth: mocks }));
vi.mock('$lib/auth/sso', async (original) => ({
  ...(await original<typeof import('$lib/auth/sso')>()),
  loadSsoMethod: mocks.loadSsoMethod
}));

function openedAt(address: string): void {
  (page as unknown as Writable<{ url: URL }>).set({ url: new URL(address, 'http://localhost') });
}

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  vi.resetAllMocks();
  mocks.getSnapshot.mockReturnValue({ status: 'anonymous' });
  mocks.loadSsoMethod.mockResolvedValue(null);
  openedAt('/login?returnTo=%2Fchat');
});
afterEach(cleanup);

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

describe('single sign-on', () => {
  const provider = { display_name: 'Example ID', login_url: '/api/auth/oidc/login' };

  it('offers the provider only when the server has one', async () => {
    mocks.bootstrap.mockResolvedValue(undefined);
    const first = render(Login);
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Continue with/ })).not.toBeInTheDocument();
    first.unmount();

    mocks.loadSsoMethod.mockResolvedValue(provider);
    render(Login);
    expect(await screen.findByRole('button', { name: 'Continue with Example ID' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument();
  });

  it('starts at the provider with the page to return to', async () => {
    mocks.bootstrap.mockResolvedValue(undefined);
    mocks.loadSsoMethod.mockResolvedValue(provider);
    const assign = vi.fn();
    const location = window.location;
    Object.defineProperty(window, 'location', { configurable: true, value: { ...location, assign } });
    try {
      render(Login);
      await fireEvent.click(await screen.findByRole('button', { name: 'Continue with Example ID' }));
      expect(assign).toHaveBeenCalledWith('/api/auth/oidc/login?returnTo=%2Fchat');
      // One attempt at a time: both ways to sign in wait for the navigation.
      expect(screen.getByRole('button', { name: 'Opening sign-in…' })).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Sign in' })).toBeDisabled();
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: location });
    }
  });

  it('completes the sign-in the server returned with', async () => {
    openedAt('/login?sso=complete&returnTo=%2Fchat%2Fabc');
    mocks.bootstrap.mockResolvedValue(undefined);
    mocks.completeSso.mockImplementation(async () => {
      mocks.getSnapshot.mockReturnValue({ status: 'authenticated' });
    });
    render(Login);
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/chat/abc', { replaceState: true }));
    expect(mocks.completeSso).toHaveBeenCalledOnce();
    expect(mocks.bootstrap.mock.invocationCallOrder[0]).toBeLessThan(mocks.completeSso.mock.invocationCallOrder[0]);
  });

  it('leaves a session the profile already has alone', async () => {
    openedAt('/login?sso=complete&returnTo=%2Fchat');
    mocks.bootstrap.mockResolvedValue(undefined);
    mocks.getSnapshot.mockReturnValue({ status: 'authenticated' });
    render(Login);
    await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/chat', { replaceState: true }));
    expect(mocks.completeSso).not.toHaveBeenCalled();
  });

  it('never completes a sign-in the address did not announce', async () => {
    mocks.bootstrap.mockResolvedValue(undefined);
    render(Login);
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(mocks.completeSso).not.toHaveBeenCalled();
  });

  it('says why a completion failed and keeps the form usable', async () => {
    openedAt('/login?sso=complete');
    mocks.bootstrap.mockResolvedValue(undefined);
    mocks.completeSso.mockRejectedValue(new Error('Single sign-on did not complete. Try again.'));
    mocks.loadSsoMethod.mockResolvedValue(provider);
    render(Login);
    expect(await screen.findByText('Single sign-on did not complete. Try again.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continue with Example ID' })).toBeEnabled();
    expect(mocks.goto).not.toHaveBeenCalled();
  });

  it('explains the reason the server returned', async () => {
    openedAt('/login?sso_error=not_provisioned');
    mocks.bootstrap.mockResolvedValue(undefined);
    render(Login);
    expect(await screen.findByText('There is no Cognis account for you yet. Ask an administrator for access.'))
      .toBeInTheDocument();
    expect(mocks.completeSso).not.toHaveBeenCalled();
  });

  it.each(['//evil.example/', '/\\evil.example', 'https://evil.example/'])(
    'continues on this site whatever the address asks for: %s', async (target) => {
      openedAt(`/login?returnTo=${encodeURIComponent(target)}`);
      mocks.bootstrap.mockResolvedValue(undefined);
      mocks.getSnapshot.mockReturnValue({ status: 'authenticated' });
      render(Login);
      await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/', { replaceState: true }));
    });
});
