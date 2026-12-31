import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, ApiError } from '$lib/api/client';
import { auth } from '$lib/stores/auth';
import { workspaceHealth } from '$lib/system';
import type { HealthResponse, ShortHandleCheck, UserProfile } from '$lib/types/api';
import ProfileSettings from './ProfileSettings.svelte';

const alice: UserProfile = {
  email: 'alice@example.com', name: 'Alice', role: 'user', avatar_url: null, username: 'alice', username_locked_at: null,
  bio: null, federation_discoverable: true, federation_listed: false, short_handle: null, home_identity: null,
  has_password: true, profile_version: 1
};

const check: ShortHandleCheck = {
  short_handle: '@alice@example.org', state: 'not_found', points_to: null,
  url: 'https://example.org/.well-known/webfinger?resource=acct%3Aalice%40example.org',
  answer: { subject: 'acct:alice@cognis.example.org' },
  forward_to: 'https://cognis.example.org/.well-known/webfinger'
};

function health(active: boolean): HealthResponse {
  return { status: 'healthy', providers: {}, federation: { active, reason: active ? null : 'federation_key_missing' } };
}

describe('profile settings', () => {
  beforeEach(() => {
    vi.spyOn(api.auth, 'me').mockResolvedValue(alice);
    vi.spyOn(auth, 'updateUser').mockImplementation(() => {});
    vi.spyOn(api.system, 'health').mockResolvedValue(health(false));
  });
  afterEach(() => vi.restoreAllMocks());

  it('saves only what changed and shows the saved profile', async () => {
    const saved = { ...alice, username: 'alice.e', bio: 'Synthetic person', profile_version: 2 };
    const update = vi.spyOn(api.auth, 'updateProfile').mockResolvedValue(saved);
    render(ProfileSettings);
    const username = await screen.findByLabelText('Username');
    expect(username).toHaveValue('alice');
    expect(screen.queryByRole('button', { name: 'Save profile' })).not.toBeInTheDocument();

    await fireEvent.input(username, { target: { value: 'Alice.E' } });
    await fireEvent.input(screen.getByLabelText('Bio'), { target: { value: 'Synthetic person ' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));

    expect(await screen.findByText('Profile saved.')).toBeInTheDocument();
    expect(update).toHaveBeenCalledExactlyOnceWith({ username: 'Alice.E', bio: 'Synthetic person' });
    expect(username).toHaveValue('alice.e');
    expect(auth.updateUser).toHaveBeenCalledWith(saved);
    expect(screen.queryByRole('button', { name: 'Save profile' })).not.toBeInTheDocument();
  });

  it('keeps the edit and says why a username was refused', async () => {
    vi.spyOn(api.auth, 'updateProfile').mockRejectedValue(new ApiError('This username is already taken.', { status: 409, code: 'username_taken' }));
    render(ProfileSettings);
    const username = await screen.findByLabelText('Username');
    await fireEvent.input(username, { target: { value: 'bob' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This username is already taken.');
    expect(username).toHaveValue('bob');
    expect(auth.updateUser).not.toHaveBeenCalled();
  });

  it('explains a username that can no longer change and still saves the rest', async () => {
    const locked = { ...alice, username_locked_at: '2026-12-26T10:00:00Z' };
    vi.mocked(api.auth.me).mockResolvedValue(locked);
    const update = vi.spyOn(api.auth, 'updateProfile').mockResolvedValue({ ...locked, name: 'Alice E' });
    render(ProfileSettings);
    const username = await screen.findByLabelText('Username');
    expect(username).toBeDisabled();
    expect(username).toHaveAccessibleDescription(/can no longer be changed/);
    await fireEvent.input(screen.getByLabelText('Display name'), { target: { value: 'Alice E' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ name: 'Alice E' }));
  });

  it('offers discoverability only while federation is active here', async () => {
    const name = 'People on other Cognis servers can find me';
    vi.spyOn(api.federation, 'blocks').mockResolvedValue([]);
    const update = vi.spyOn(api.auth, 'updateProfile').mockResolvedValue({ ...alice, federation_discoverable: false });
    await workspaceHealth.refresh();
    render(ProfileSettings);
    await screen.findByLabelText('Username');
    expect(screen.queryByRole('checkbox', { name })).not.toBeInTheDocument();

    vi.mocked(api.system.health).mockResolvedValue(health(true));
    await workspaceHealth.refresh();
    await fireEvent.click(await screen.findByRole('checkbox', { name }));
    await fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ federation_discoverable: false }));

    // A state that cannot be read counts as not active.
    vi.mocked(api.system.health).mockRejectedValue(new Error('Server unavailable'));
    await workspaceHealth.refresh();
    await waitFor(() => expect(screen.queryByRole('checkbox', { name })).not.toBeInTheDocument());
  });

  it('offers the listing and a short handle only while federation is active here', async () => {
    const listing = 'List me on servers that this one trusts';
    const saved = { ...alice, federation_listed: true, short_handle: '@alice@example.org', username_locked_at: '2026-12-27T10:00:00Z' };
    const update = vi.spyOn(api.auth, 'updateProfile').mockResolvedValue(saved);
    const ask = vi.spyOn(api.auth, 'checkShortHandle').mockResolvedValue(check);
    await workspaceHealth.refresh();
    render(ProfileSettings);
    await screen.findByLabelText('Username');
    expect(screen.queryByRole('checkbox', { name: listing })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Short handle')).not.toBeInTheDocument();

    vi.mocked(api.system.health).mockResolvedValue(health(true));
    await workspaceHealth.refresh();
    const listed = await screen.findByRole('checkbox', { name: listing });
    expect(listed).not.toBeChecked();
    const handle = screen.getByLabelText('Short handle');
    expect(handle).toHaveAccessibleDescription(/username can no longer change once you save one/);
    // Without a saved short handle there is no domain to ask.
    expect(ask).not.toHaveBeenCalled();
    await fireEvent.click(listed);
    await fireEvent.input(handle, { target: { value: ' Alice@Example.org ' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ federation_listed: true, short_handle: 'Alice@Example.org' }));
    expect(await screen.findByText('Point example.org to you to use this name.')).toBeInTheDocument();
    expect(handle).toHaveValue('@alice@example.org');
  });

  it('says what the domain must serve, checks again and lets the short handle go', async () => {
    const claimed = { ...alice, short_handle: '@alice@example.org' };
    vi.mocked(api.auth.me).mockResolvedValue(claimed);
    vi.mocked(api.system.health).mockResolvedValue(health(true));
    await workspaceHealth.refresh();
    const ask = vi.spyOn(api.auth, 'checkShortHandle').mockResolvedValueOnce(check).mockResolvedValueOnce({ ...check, state: 'works' });
    const update = vi.spyOn(api.auth, 'updateProfile').mockResolvedValue(alice);
    render(ProfileSettings);
    await fireEvent.click(await screen.findByText('What example.org must serve'));
    expect(screen.getByText(check.url)).toBeVisible();
    expect(screen.getByText(/"subject": "acct:alice@cognis.example.org"/)).toBeVisible();
    expect(screen.getByText(check.forward_to!)).toBeVisible();
    await fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(await screen.findByText(/^Works\./)).toBeInTheDocument();
    expect(ask).toHaveBeenCalledTimes(2);
    expect(screen.queryByText('What example.org must serve')).not.toBeInTheDocument();

    await fireEvent.input(screen.getByLabelText('Short handle'), { target: { value: '' } });
    // What was checked is not what is in the field any more.
    expect(screen.queryByTestId('short-handle-status')).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Save profile' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ short_handle: null }));
    expect(screen.queryByTestId('short-handle-status')).not.toBeInTheDocument();
  });

  it.each([
    [{ state: 'elsewhere', points_to: '@ben@a.example.org' }, 'example.org points to @ben@a.example.org, not to you.', true],
    [{ state: 'unreachable' }, 'example.org did not answer.', true],
    [{ state: 'hidden' }, 'Let people on other servers find you first. Then this name can be checked.', false],
    [{ state: 'not_allowed' }, 'This server may not connect to example.org. Your administrator can allow it.', false]
  ] as const)('explains a short handle that does not work: %o', async (result, message, setup) => {
    vi.mocked(api.auth.me).mockResolvedValue({ ...alice, short_handle: '@alice@example.org' });
    vi.mocked(api.system.health).mockResolvedValue(health(true));
    await workspaceHealth.refresh();
    vi.spyOn(api.auth, 'checkShortHandle').mockResolvedValue({ ...check, ...result });
    render(ProfileSettings);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.queryByText('What example.org must serve') !== null).toBe(setup);
    expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled();
  });

  it('can load again after a failure', async () => {
    vi.mocked(api.auth.me).mockRejectedValueOnce(new Error('Server unavailable'));
    render(ProfileSettings);
    expect(await screen.findByRole('alert')).toHaveTextContent('Server unavailable');
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByLabelText('Username')).toHaveValue('alice');
  });
});
