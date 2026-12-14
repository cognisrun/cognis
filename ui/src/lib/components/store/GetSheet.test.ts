import { fireEvent, render, screen } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import GetSheet from './GetSheet.svelte';

const { notesApp, officialProduct } = storeFixtures(packagesSource());

const { install } = vi.hoisted(() => ({ install: vi.fn() }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return { ApiError, api: { store: { install } } };
});
const { ApiError } = await import('$lib/api/client');

const props = (patch = {}) => ({ open: true, product: notesApp(), onClose: vi.fn(), onGot: vi.fn(), onStale: vi.fn(), ...patch });

describe('getting an app', () => {
  beforeEach(() => {
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
    install.mockReset();
  });

  it('says what an app that runs programs can do and whom to trust, then gets it for the person', async () => {
    const got = notesApp({ got: { version: '1.0.0', pending_version: null } });
    install.mockResolvedValue(got);
    const shown = props();
    render(GetSheet, shown);
    expect(screen.getByTestId('get-trust')).toHaveTextContent('This app runs its own programs on your agents’ computer. Get it only if you trust Alice.');
    const abilities = screen.getByRole('list', { name: 'What it can do after you get it' });
    expect(abilities).toHaveTextContent('Runs its own small programs');
    expect(abilities).toHaveTextContent('api.example.org');
    expect(abilities).not.toHaveTextContent('notes_record');

    await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
    expect(install).toHaveBeenCalledOnce();
    expect(install).toHaveBeenCalledWith('local.alice.notes', { version: '1.0.0', audience: { type: 'user' }, release_digest: notesApp().versions[0].release_digest });
    expect(shown.onGot).toHaveBeenCalledWith(got);
  });

  it('binds Get to the release it showed by sending that release’s digest', async () => {
    const offered = officialProduct('acme.notes');
    install.mockResolvedValue({ ...offered, got: { version: '1.0.0', pending_version: null } });
    render(GetSheet, props({ product: offered }));
    await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
    expect(install).toHaveBeenCalledExactlyOnceWith('acme.notes', {
      version: '1.0.0', audience: { type: 'user' }, release_digest: offered.versions[0].release_digest,
    });
    expect(offered.versions[0].release_digest).toMatch(/^[0-9a-f]{64}$/);
  });

  it('says the app changed when the store’s release is no longer the one shown, and reads it again', async () => {
    install.mockRejectedValue(new ApiError('The release changed.', { code: 'pending_changed', status: 409 }));
    const shown = props({ product: officialProduct('acme.notes') });
    render(GetSheet, shown);
    await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This app changed while you were looking, so nothing was added.');
    expect(shown.onGot).not.toHaveBeenCalled();
    expect(shown.onStale).toHaveBeenCalledOnce();
  });

  it.each([
    ['not_offered', 'Cognis Store no longer offers this version.', true],
    ['store_unavailable', 'Cognis Store isn’t available right now. Try again later.', false],
    ['requires_newer_cognis', 'This version needs a newer Cognis than the one you have.', true],
    ['validation_failed', 'This version of the app can’t be used with this Cognis. Ask its publisher for a newer version.', false],
  ])('explains %s in plain words', async (code, message, refetch) => {
    install.mockRejectedValue(new ApiError('Refused.', { code, status: 409 }));
    const shown = props({ product: officialProduct('acme.notes') });
    render(GetSheet, shown);
    await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(shown.onStale).toHaveBeenCalledTimes(refetch ? 1 : 0);
  });

  it('shows no trust line for an app that runs no programs of its own', () => {
    render(GetSheet, props({ product: notesApp({ executable: false, capabilities: [{ code: 'runs_agents', label: 'Lets your agents work on it', detail: [], technical: [] }] }) }));
    expect(screen.queryByTestId('get-trust')).not.toBeInTheDocument();
    expect(screen.getByRole('list', { name: 'What it can do after you get it' })).toHaveTextContent('Lets your agents work on it');
  });

  it('keeps the trust line and does not call a program-running app instructions only when no capability is listed', () => {
    render(GetSheet, props({ product: notesApp({ capabilities: [] }) }));
    expect(screen.getByTestId('get-trust')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'What it can do' })).toBeInTheDocument();
    expect(screen.queryByText(/only adds instructions/)).not.toBeInTheDocument();
  });

  it('explains a refusal in plain words and lets the person try again', async () => {
    install.mockRejectedValueOnce(new ApiError('Only you can get this app for yourself. Open the store to get it.', { code: 'consent_required', status: 403 }));
    const shown = props();
    render(GetSheet, shown);
    await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Only you can get this app for yourself. Your agent cannot do it for you.');
    expect(shown.onGot).not.toHaveBeenCalled();
    install.mockResolvedValueOnce(notesApp());
    await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
    expect(shown.onGot).toHaveBeenCalledOnce();
  });

  it('reads the app again when it is already there', async () => {
    install.mockRejectedValue(new ApiError('This app is already installed here.', { code: 'already_installed', status: 409 }));
    const shown = props();
    render(GetSheet, shown);
    await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This app is already there.');
    expect(shown.onStale).toHaveBeenCalledOnce();
  });

  it('gets the app once however often the button is pressed', async () => {
    let finish!: (value: unknown) => void;
    install.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(GetSheet, props());
    const button = screen.getByRole('button', { name: 'Get' });
    await fireEvent.click(button);
    await fireEvent.click(screen.getByRole('button', { name: 'Getting…' }));
    expect(install).toHaveBeenCalledOnce();
    finish(notesApp());
  });
});
