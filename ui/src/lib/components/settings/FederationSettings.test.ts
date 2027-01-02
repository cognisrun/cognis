import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, ApiError } from '$lib/api/client';
import { confirmAction } from '$lib/stores/confirm';
import type { FederationStatus, FederationUnavailableReason, HealthResponse, Setting } from '$lib/types/api';
import FederationSettings from './FederationSettings.svelte';

vi.mock('$lib/stores/confirm', () => ({ confirmAction: vi.fn() }));

const ACTIVE: FederationStatus = {
  active: true,
  reason: null,
  mode: 'open',
  origin: 'https://cognis.example.org',
  trusted_instances: ['https://a.example.org'],
  blocked_instances: ['https://b.example.org'],
  access_keys_enabled: true
};

let server: FederationStatus;
const update = vi.fn();

beforeEach(() => {
  server = structuredClone(ACTIVE);
  vi.spyOn(api.system, 'federation').mockImplementation(async () => structuredClone(server));
  vi.spyOn(api.system, 'health').mockResolvedValue({ status: 'healthy', providers: {} } as HealthResponse);
  update.mockReset().mockImplementation(async (key: string, value: unknown) => {
    server = { ...server, [key.replace('federation.', '').replace('a2a.', '')]: value };
    return {} as Setting;
  });
  vi.spyOn(api.settings, 'update').mockImplementation(update);
  vi.mocked(confirmAction).mockReset().mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

async function open(): Promise<void> {
  render(FederationSettings);
  await screen.findByRole('group', { name: 'Who may connect' });
}

describe('federation settings', () => {
  it('says that federation is active and where others reach this instance', async () => {
    await open();
    expect(screen.getByRole('heading', { name: 'Federation is active' })).toBeInTheDocument();
    expect(screen.getByText('Other instances reach this one at https://cognis.example.org.')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Everyone' })).toBeChecked();
  });

  it.each<[FederationUnavailableReason, string, RegExp]>([
    ['federation_disabled', 'Federation is turned off', /choose who may connect/],
    ['no_public_https_origin', 'Not active: no public HTTPS address', /COGNIS_PUBLIC_BASE_URL.*restart Cognis/],
    ['federation_key_missing', 'Not active: no federation key', /COGNIS_FEDERATION_KEYS_PATH.*restart Cognis/],
    ['federation_key_invalid', 'Not active: the key file can’t be used', /Restore the original key file/],
    ['federation_ca_invalid', 'Not active: the certificate file can’t be used', /COGNIS_FEDERATION_CA_FILE/]
  ])('explains why federation is not active: %s', async (reason, title, action) => {
    server = { ...ACTIVE, active: false, reason, mode: reason === 'federation_disabled' ? 'off' : 'open', origin: null };
    await open();
    expect(screen.getByRole('heading', { name: title })).toBeInTheDocument();
    expect(screen.getByText(action)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('warns that shares pause before turning federation off, and keeps the choice on cancel', async () => {
    vi.mocked(confirmAction).mockResolvedValueOnce(false);
    await open();
    await fireEvent.click(screen.getByRole('radio', { name: 'Nobody' }));
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Everyone' })).toBeChecked());
    expect(vi.mocked(confirmAction).mock.calls[0][0].message).toMatch(/Shares .* pause\. They come back/);
    expect(update).not.toHaveBeenCalled();

    await fireEvent.click(screen.getByRole('radio', { name: 'Nobody' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith('federation.mode', 'off'));
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Nobody' })).toBeChecked());
  });

  it('warns before narrowing to trusted instances, but not before opening up again', async () => {
    await open();
    await fireEvent.click(screen.getByRole('radio', { name: 'Trusted only' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith('federation.mode', 'allowlist'));
    expect(vi.mocked(confirmAction).mock.calls[0][0].message).toMatch(/not on the trusted list pause\. They come back/);

    await waitFor(() => expect(screen.getByRole('radio', { name: 'Everyone' })).toBeEnabled());
    await fireEvent.click(screen.getByRole('radio', { name: 'Everyone' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith('federation.mode', 'open'));
    expect(confirmAction).toHaveBeenCalledTimes(1);
  });

  describe.each([
    ['Add trusted instance', 'federation.trusted_instances', 'https://a.example.org'],
    ['Add blocked instance', 'federation.blocked_instances', 'https://b.example.org']
  ])('%s', (name, key, existing) => {
    it('shows why the server refused an address at the field, and adds one typed without a scheme', async () => {
      await open();
      const form = within(screen.getByRole('form', { name }));
      const field = form.getByRole('textbox');
      const refusal = '"http://c.example.org" is not a valid instance address.';
      update.mockRejectedValueOnce(new ApiError(refusal, { status: 400, code: 'validation_error' }));

      // An explicit scheme is the server's to judge.
      await fireEvent.input(field, { target: { value: 'http://c.example.org' } });
      await fireEvent.click(form.getByRole('button', { name }));
      expect(await form.findByRole('alert')).toHaveTextContent(refusal);
      expect(update).toHaveBeenLastCalledWith(key, [existing, 'http://c.example.org']);
      expect(field).toHaveValue('http://c.example.org');
      expect(field).toHaveAccessibleDescription(refusal);

      await waitFor(() => expect(field).toBeEnabled());
      await fireEvent.input(field, { target: { value: ' c.example.org ' } });
      expect(form.queryByRole('alert')).not.toBeInTheDocument();
      await fireEvent.click(form.getByRole('button', { name }));
      expect(await screen.findByText('https://c.example.org')).toBeInTheDocument();
      expect(update).toHaveBeenLastCalledWith(key, [existing, 'https://c.example.org']);
      expect(field).toHaveValue('');
    });

    it('removes an address and keeps what was added elsewhere meanwhile', async () => {
      await open();
      const list = key.replace('federation.', '') as 'trusted_instances' | 'blocked_instances';
      server[list] = [existing, 'https://added-by-agent.example.org'];
      await fireEvent.click(screen.getByRole('button', { name: `Remove ${existing}` }));
      expect(await screen.findByText('https://added-by-agent.example.org')).toBeInTheDocument();
      expect(update).toHaveBeenCalledWith(key, ['https://added-by-agent.example.org']);
      expect(screen.queryByText(existing)).not.toBeInTheDocument();
    });
  });

  it('turns access keys off after a warning, whatever the mode is', async () => {
    server = { ...ACTIVE, active: false, reason: 'federation_disabled', mode: 'off' };
    await open();
    const keys = screen.getByRole('switch', { name: 'Allow access keys' });
    expect(keys).toBeChecked();
    expect(keys).toHaveAccessibleDescription(/does not depend on who may connect/);

    vi.mocked(confirmAction).mockResolvedValueOnce(false);
    await fireEvent.click(keys);
    await waitFor(() => expect(confirmAction).toHaveBeenCalledTimes(1));
    expect(update).not.toHaveBeenCalled();
    expect(keys).toBeChecked();

    await fireEvent.click(keys);
    await waitFor(() => expect(update).toHaveBeenCalledWith('a2a.access_keys_enabled', false));
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Allow access keys' })).not.toBeChecked());

    await fireEvent.click(screen.getByRole('switch', { name: 'Allow access keys' }));
    await waitFor(() => expect(update).toHaveBeenLastCalledWith('a2a.access_keys_enabled', true));
    expect(confirmAction).toHaveBeenCalledTimes(2);
  });

  it('can read the status again after a failure', async () => {
    vi.mocked(api.system.federation).mockRejectedValueOnce(new Error('Server unavailable'));
    render(FederationSettings);
    expect(await screen.findByRole('alert')).toHaveTextContent('Server unavailable');
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('heading', { name: 'Federation is active' })).toBeInTheDocument();
  });
});
