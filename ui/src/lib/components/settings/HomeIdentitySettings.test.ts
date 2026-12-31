import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const navigation = vi.hoisted(() => ({ goto: vi.fn() }));
vi.mock('$app/navigation', () => navigation);

import { api, ApiError } from '$lib/api/client';
import { auth } from '$lib/stores/auth';
import { resolveConfirm } from '$lib/stores/confirm';
import { workspaceHealth } from '$lib/system';
import type { UserProfile } from '$lib/types/api';
import HomeIdentitySettings from './HomeIdentitySettings.svelte';

const HANDLE = '@karel@k.example.org';
const LINK = { name: 'Link your home Cognis' };
const karel: UserProfile = {
  email: 'karel@example.com', name: 'Karel', role: 'user', avatar_url: null, username: 'karel', username_locked_at: null,
  bio: null, federation_discoverable: true, federation_listed: false, short_handle: null, home_identity: null,
  has_password: true, profile_version: 1
};

async function offerAt(origin: string | null): Promise<void> {
  vi.spyOn(api.system, 'health').mockResolvedValue({
    status: 'healthy', providers: {}, federation: { active: true, reason: null, home_login_origin: origin }
  });
  await workspaceHealth.refresh();
}

describe('home identity settings', () => {
  const location = window.location;
  const assign = vi.fn();

  beforeEach(async () => {
    window.history.replaceState({}, '', '/settings?tab=account');
    vi.spyOn(api.auth, 'me').mockResolvedValue(karel);
    // jsdom has no layout to scroll.
    Element.prototype.scrollIntoView = vi.fn();
    await offerAt(location.origin);
  });
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); assign.mockReset(); navigation.goto.mockReset(); });

  it('sends the person to their home Cognis once the password is right', async () => {
    const start = vi.spyOn(api.auth, 'startHomeLink')
      .mockRejectedValueOnce(new ApiError('The password or the authentication code is not right.', { status: 403, code: 'wrong_credentials' }))
      .mockResolvedValueOnce({ authorization_url: 'https://k.example.org/api/auth/home-login/authorize?x' });
    render(HomeIdentitySettings);
    await fireEvent.click(await screen.findByRole('button', LINK));
    vi.stubGlobal('location', { ...location, href: location.href, origin: location.origin, assign });
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
    await fireEvent.input(screen.getByLabelText('Your handle there'), { target: { value: ` ${HANDLE} ` } });
    await fireEvent.input(screen.getByLabelText('Your current password here'), { target: { value: 'synthetic' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The password or the authentication code is not right.');
    expect(assign).not.toHaveBeenCalled();

    await fireEvent.input(screen.getByLabelText(/^Authentication or recovery code/), { target: { value: '123456' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(assign).toHaveBeenCalledExactlyOnceWith('https://k.example.org/api/auth/home-login/authorize?x'));
    expect(start.mock.calls).toEqual([
      [{ home: HANDLE, current_password: 'synthetic', code: null }],
      [{ home: HANDLE, current_password: 'synthetic', code: '123456' }]
    ]);
  });

  it('finishes the linking when the browser comes back, once', async () => {
    window.history.replaceState({}, '', '/settings?tab=account&home=return');
    // It is linked, whatever happens to other requests then.
    vi.mocked(api.auth.me).mockRejectedValue(new ApiError('Unavailable', { status: 503 }));
    const finish = vi.spyOn(api.auth, 'finishHomeLink').mockResolvedValue({ home_identity: HANDLE });
    render(HomeIdentitySettings);
    expect(await screen.findByText(HANDLE)).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Linked.');
    expect(finish).toHaveBeenCalledOnce();
    expect(window.location.search).toBe('?tab=account');
  });

  it('says why nothing was linked and lets the person start again', async () => {
    window.history.replaceState({}, '', '/settings?tab=account&home=return');
    const reason = `${HANDLE} is linked to another account here.`;
    vi.spyOn(api.auth, 'finishHomeLink').mockRejectedValue(new ApiError(reason, { status: 409, code: 'home_identity_taken' }));
    const { unmount } = render(HomeIdentitySettings);
    expect(await screen.findByRole('alert')).toHaveTextContent(reason);
    expect(screen.getByRole('button', LINK)).toBeEnabled();
    unmount();

    // The reason stays, also when nothing else can be read.
    window.history.replaceState({}, '', '/settings?tab=account&home=return');
    vi.mocked(api.auth.me).mockRejectedValueOnce(new ApiError('Unavailable', { status: 503 }));
    const again = render(HomeIdentitySettings);
    expect(await screen.findByRole('alert')).toHaveTextContent(reason);
    again.unmount();

    window.history.replaceState({}, '', '/settings?tab=account&home=cancelled');
    render(HomeIdentitySettings);
    expect(await screen.findByRole('alert')).toHaveTextContent('nothing was linked');
    expect(window.location.search).toBe('?tab=account');
  });

  it('unlinks after a question and leads to the sign-in', async () => {
    vi.mocked(api.auth.me).mockResolvedValue({ ...karel, home_identity: HANDLE });
    const update = vi.spyOn(api.auth, 'updateProfile').mockResolvedValue(karel);
    const logout = vi.spyOn(auth, 'logout').mockResolvedValue();
    render(HomeIdentitySettings);
    const unlink = await screen.findByRole('button', { name: 'Unlink' });
    await fireEvent.click(unlink);
    resolveConfirm(false);
    await waitFor(() => expect(unlink).toBeEnabled());
    expect(update).not.toHaveBeenCalled();
    await fireEvent.click(unlink);
    resolveConfirm(true);
    await waitFor(() => expect(navigation.goto).toHaveBeenCalledWith('/login'));
    expect(update).toHaveBeenCalledExactlyOnceWith({ home_identity: null });
    expect(logout).toHaveBeenCalledOnce();
  });

  it('is hidden where it cannot be used, but always shows a linked identity', async () => {
    for (const origin of [null, 'https://elsewhere.example.org']) {
      await offerAt(origin);
      const { unmount } = render(HomeIdentitySettings);
      await waitFor(() => expect(screen.queryByText('Home Cognis')).not.toBeVisible());
      unmount();
    }
    await offerAt(null);
    vi.mocked(api.auth.me).mockResolvedValue({ ...karel, home_identity: HANDLE });
    render(HomeIdentitySettings);
    expect(await screen.findByText(HANDLE)).toBeVisible();
    expect(screen.getByText(/turned off here/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Unlink' })).toBeEnabled();
  });
});
