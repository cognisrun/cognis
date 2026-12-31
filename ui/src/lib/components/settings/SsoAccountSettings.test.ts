import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const navigation = vi.hoisted(() => ({ goto: vi.fn() }));
vi.mock('$app/navigation', () => navigation);

import { api, ApiError } from '$lib/api/client';
import { auth } from '$lib/stores/auth';
import { resolveConfirm } from '$lib/stores/confirm';
import type { SsoIdentity, UserProfile } from '$lib/types/api';
import SsoAccountSettings from './SsoAccountSettings.svelte';

const ada: UserProfile = {
  email: 'ada@example.com', name: 'Ada', role: 'user', avatar_url: null, username: 'ada', username_locked_at: null,
  bio: null, federation_discoverable: true, federation_listed: false, short_handle: null, home_identity: null,
  has_password: true, profile_version: 1
};
const COMPANY: SsoIdentity = {
  provider: 'company', provider_name: 'Company ID', available: true, provider_email: 'ada@corp.example.com',
  linked_at: '2026-12-30T10:00:00Z', last_login_at: null
};
const realFetch = globalThis.fetch;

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

describe('single sign-on settings', () => {
  const location = window.location;
  const assign = vi.fn();

  beforeEach(() => {
    window.history.replaceState({}, '', '/settings?tab=account');
    vi.spyOn(api.auth, 'me').mockResolvedValue(ada);
    vi.spyOn(api.auth, 'ssoIdentities').mockResolvedValue([]);
    // jsdom has no layout to scroll.
    Element.prototype.scrollIntoView = vi.fn();
    offerProviders();
  });
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); assign.mockReset(); navigation.goto.mockReset(); });

  it('links a provider after the password and second factor', async () => {
    const start = vi.spyOn(api.auth, 'startSsoLink')
      .mockRejectedValueOnce(new ApiError('The password or the authentication code is not right.', { status: 403, code: 'wrong_credentials' }))
      .mockResolvedValueOnce({ authorization_url: 'https://github.com/login/oauth/authorize?x' });
    render(SsoAccountSettings);
    await fireEvent.click(await screen.findByRole('button', { name: 'Link GitHub' }));
    vi.stubGlobal('location', { ...location, href: location.href, origin: location.origin, assign });
    const proceed = screen.getByRole('button', { name: 'Continue to GitHub' });
    expect(proceed).toBeDisabled();
    await fireEvent.input(screen.getByLabelText('Your current password'), { target: { value: 'synthetic' } });
    await fireEvent.click(proceed);
    expect(await screen.findByRole('alert')).toHaveTextContent('The password or the authentication code is not right.');
    expect(assign).not.toHaveBeenCalled();

    await fireEvent.input(screen.getByLabelText(/^Authentication or recovery code/), { target: { value: '123456' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue to GitHub' }));
    await waitFor(() => expect(assign).toHaveBeenCalledExactlyOnceWith('https://github.com/login/oauth/authorize?x'));
    expect(start.mock.calls).toEqual([
      ['github', { current_password: 'synthetic', code: null }],
      ['github', { current_password: 'synthetic', code: '123456' }]
    ]);
  });

  it('finishes the link when the browser comes back, once', async () => {
    window.history.replaceState({}, '', '/settings?tab=account&sso=return&provider=company');
    const finish = vi.spyOn(api.auth, 'finishSsoLink').mockResolvedValue([COMPANY]);
    render(SsoAccountSettings);
    expect(await screen.findByText('ada@corp.example.com')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Linked. You can sign in with Company ID from now on.');
    expect(finish).toHaveBeenCalledOnce();
    expect(window.location.search).toBe('?tab=account');
    // A linked provider is not offered again.
    expect(screen.queryByRole('button', { name: 'Link Company ID' })).not.toBeInTheDocument();
  });

  it('says why nothing was linked', async () => {
    window.history.replaceState({}, '', '/settings?tab=account&sso=return&provider=company');
    const reason = 'This Company ID account is linked to another Cognis account.';
    vi.spyOn(api.auth, 'finishSsoLink').mockRejectedValue(new ApiError(reason, { status: 409, code: 'identity_taken' }));
    const { unmount } = render(SsoAccountSettings);
    expect(await screen.findByRole('alert')).toHaveTextContent(reason);
    expect(screen.getByRole('button', { name: 'Link Company ID' })).toBeEnabled();
    unmount();

    window.history.replaceState({}, '', '/settings?tab=account&sso=cancelled&provider=company');
    render(SsoAccountSettings);
    expect(await screen.findByRole('alert')).toHaveTextContent('You cancelled the sign-in at Company ID.');
  });

  it('unlinks after a question and leads to the sign-in', async () => {
    vi.mocked(api.auth.ssoIdentities).mockResolvedValue([COMPANY]);
    const unlinkSso = vi.spyOn(api.auth, 'unlinkSso').mockResolvedValue({ ok: true });
    const logout = vi.spyOn(auth, 'logout').mockResolvedValue();
    render(SsoAccountSettings);
    const unlink = await screen.findByRole('button', { name: 'Unlink' });
    await fireEvent.click(unlink);
    resolveConfirm(false);
    await waitFor(() => expect(unlink).toBeEnabled());
    expect(unlinkSso).not.toHaveBeenCalled();
    await fireEvent.click(unlink);
    resolveConfirm(true);
    await waitFor(() => expect(navigation.goto).toHaveBeenCalledWith('/login'));
    expect(unlinkSso).toHaveBeenCalledExactlyOnceWith('company');
    expect(logout).toHaveBeenCalledOnce();
  });

  it('keeps the only way into an account without a password', async () => {
    vi.mocked(api.auth.me).mockResolvedValue({ ...ada, has_password: false });
    vi.mocked(api.auth.ssoIdentities).mockResolvedValue([COMPANY]);
    render(SsoAccountSettings);
    expect(await screen.findByText('ada@corp.example.com')).toBeVisible();
    await waitFor(() => expect(screen.getByText(/has no password/)).toBeVisible());
    expect(screen.queryByRole('button', { name: 'Unlink' })).not.toBeInTheDocument();
    // Such an account is linked by its verified email when it signs in with another provider.
    expect(screen.queryByRole('button', { name: 'Link GitHub' })).not.toBeInTheDocument();
  });

  it('sends the Mac app to a browser to link', async () => {
    window.__cognisNative = { version: 1, generation: '00000000-0000-4000-8000-000000000000', server: window.location.origin };
    try {
      render(SsoAccountSettings);
      expect(await screen.findByText('To link another account, open Cognis in your browser.')).toBeVisible();
      expect(screen.queryByRole('button', { name: 'Link GitHub' })).not.toBeInTheDocument();
    } finally {
      delete window.__cognisNative;
    }
  });
});
