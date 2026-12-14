import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import type { StoreAudience, StoreAudienceChange, StoreCapability, StoreGrowthItem, StoreProduct, StoreUpdatePreview } from '$lib/types/api';
import UpdatePanel from './UpdatePanel.svelte';

const { notesApp, notesWithGrownUpdate } = storeFixtures(packagesSource());

const { update } = vi.hoisted(() => ({ update: vi.fn() }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return { ApiError, api: { store: { update } } };
});
const { ApiError } = await import('$lib/api/client');

const USER = { type: 'user' as const, id: null };
const change = (outcome: StoreAudienceChange['outcome'], version = '1.1.0', from = '1.0.0'): StoreAudienceChange => ({
  audience: USER, version: outcome === 'pending' ? from : version, pending_version: outcome === 'pending' ? version : null, outcome,
});
const result = (...changes: StoreAudienceChange[]) => ({ package_id: 'local.alice.notes', version: '1.1.0', changes });

const cap = (code: StoreCapability['code'], label: string, detail: string[] = [], technical: string[] = []): StoreCapability => ({ code, label, detail, technical });
const preview = (to_version: string, patch: Partial<StoreUpdatePreview> = {}): StoreUpdatePreview => ({ to_version, needs_ok: false, becomes_executable: false, items: [], ...patch });
const added = (code: StoreCapability['code'], items: string[] = [], new_capability = items.length === 0): StoreGrowthItem => ({ code, new_capability, items });
const audience = (label: string, version: string, patch: Partial<StoreAudience> = {}): StoreAudience => ({
  audience: label === 'You' ? USER : { type: 'project', id: `proj_${label.toLowerCase()}` }, label, version, pending_version: null, can_manage: true, update: null, ...patch,
});
/** A product whose releases (newest first) are given by version, capabilities and whether they run programs. */
function releases(audiences: StoreAudience[], list: [string, StoreCapability[], boolean][]): StoreProduct {
  const versions = list.map(([version, capabilities, executable], index) => ({
    version, released_at: '2026-12-01', notes_md: '', capabilities, capabilities_grew: index < list.length - 1, withdrawn: false, executable, release_digest: null, install_blocked: null, requires_cognis: null,
  }));
  return { ...notesApp(), latest_version: versions[0].version, capabilities: versions[0].capabilities, versions, audiences, got: null, can_install: [] };
}
/** 1.1.0 is out and can do exactly what 1.0.0 could: the server says no OK is needed. */
function sameCapabilities(): StoreProduct {
  const grown = notesWithGrownUpdate({ pending: false });
  const before = grown.versions[1].capabilities;
  return {
    ...grown, capabilities: before, versions: grown.versions.map((entry) => ({ ...entry, capabilities: before, capabilities_grew: false })),
    audiences: [{ ...grown.audiences[0], update: preview('1.1.0') }],
  };
}

describe('updating an app', () => {
  // A block, so the mock itself is not returned: a function returned from beforeEach runs as a cleanup.
  beforeEach(() => { update.mockReset(); });

  it('shows what the server says changes and waits for the OK while an update is pending', async () => {
    update.mockResolvedValue(result(change('accepted')));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: notesWithGrownUpdate({ pending: true }), onChanged });
    const panel = screen.getByTestId('update-needs-ok');
    expect(screen.getByRole('heading', { name: 'Update needs your OK' })).toBeInTheDocument();
    const now = within(panel).getByRole('list', { name: 'What it can do now, from 1.0.0' });
    const after = within(panel).getByRole('list', { name: 'What it can do after the update, from 1.0.0' });
    expect(now).not.toHaveTextContent('Creates documents');
    // What is new is said in words, not only by colour.
    expect(after).toHaveTextContent('Creates documents');
    expect(after).toHaveTextContent('New');
    expect(after).toHaveTextContent('api.example.org, cdn.example.org (new)');
    expect(update).not.toHaveBeenCalled();

    await fireEvent.click(within(panel).getByRole('button', { name: 'Accept' }));
    // The accept names the audiences that were shown, with the release each started from.
    expect(update).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { version: '1.1.0', accept: true, expected: [{ audience: USER, from_version: '1.0.0' }] });
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('You: now on 1.1.0.'));
  });

  it('says plainly that the update changed when there is nothing to accept any more, and reads the app again', async () => {
    update.mockRejectedValue(new ApiError('The update waiting for your OK changed. Look again.', { code: 'pending_changed', status: 409 }));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: notesWithGrownUpdate({ pending: true }), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('The update changed while you were looking, so nothing was changed. The page shows what is waiting now.'));
  });

  it('asks again with the same words when a refusal is not about a change', async () => {
    update.mockRejectedValue(new ApiError('Only you can get this app for yourself.', { code: 'consent_required', status: 403 }));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: notesWithGrownUpdate({ pending: true }), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Only you can get this app for yourself. Your agent cannot do it for you.');
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('shows what changes before a newer release that can do more, and takes the press as the OK for what was shown', async () => {
    update.mockResolvedValueOnce(result(change('pending'))).mockResolvedValueOnce(result(change('accepted')));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: notesWithGrownUpdate({ pending: false }), onChanged });
    expect(screen.getByTestId('update-needs-ok')).toHaveTextContent('Version 1.1.0 can do more than 1.0.0');
    await fireEvent.click(screen.getByRole('button', { name: 'Accept and update' }));
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(update.mock.calls).toEqual([
      ['local.alice.notes', { version: '1.1.0' }],
      ['local.alice.notes', { version: '1.1.0', accept: true, expected: [{ audience: USER, from_version: '1.0.0' }] }],
    ]);
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('You: now on 1.1.0.'));
  });

  it('binds "Accept and update" to the audiences already waiting for the same release as well', async () => {
    update.mockResolvedValueOnce(result(change('pending'))).mockResolvedValueOnce(result(change('accepted')));
    const base = [cap('runs_agents', 'Lets your agents work on it')];
    const documents = cap('creates_documents', 'Creates documents');
    render(UpdatePanel, {
      product: releases(
        [
          audience('You', '1.0.0', { pending_version: '1.1.0', update: preview('1.1.0', { needs_ok: true, items: [added('creates_documents')] }) }),
          audience('Marketing', '1.0.0', { update: preview('1.1.0', { needs_ok: true, items: [added('creates_documents')] }) }),
        ],
        [['1.1.0', [...base, documents], false], ['1.0.0', base, false]],
      ),
      onChanged: vi.fn(),
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Accept and update' }));
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(update.mock.calls[1][1].expected).toEqual([
      { audience: { type: 'project', id: 'proj_marketing' }, from_version: '1.0.0' },
      { audience: USER, from_version: '1.0.0' },
    ]);
  });

  it('shows what changes for each release the audiences start from, and one Accept covers them all', async () => {
    update.mockResolvedValue(result(change('accepted', '1.2.0')));
    const base = [cap('creates_schedules', 'Runs on a schedule')];
    const documents = cap('creates_documents', 'Creates documents');
    const access = cap('grants_access', 'Shares what it makes');
    const product = releases(
      [
        audience('You', '1.0.0', { pending_version: '1.2.0', update: preview('1.2.0', { needs_ok: true, items: [added('creates_documents'), added('grants_access')] }) }),
        audience('Marketing', '1.1.0', { pending_version: '1.2.0', update: preview('1.2.0', { needs_ok: true, items: [added('grants_access')] }) }),
      ],
      [['1.2.0', [...base, documents, access], false], ['1.1.0', [...base, documents], false], ['1.0.0', base, false]],
    );
    render(UpdatePanel, { product, onChanged: vi.fn() });
    const fromFirst = screen.getByRole('list', { name: 'What it can do after the update, from 1.0.0' });
    const fromSecond = screen.getByRole('list', { name: 'What it can do after the update, from 1.1.0' });
    // Starting from 1.0.0 both are new; starting from 1.1.0 only the sharing is.
    expect(within(fromFirst).getAllByText('New')).toHaveLength(2);
    expect(within(fromSecond).getAllByText('New')).toHaveLength(1);
    expect(fromSecond).toHaveTextContent('Shares what it makes');
    expect(screen.getAllByTestId('update-needs-ok')).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Accept' })).toHaveLength(1);
    await fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    expect(update).toHaveBeenCalledExactlyOnceWith('local.alice.notes', {
      version: '1.2.0', accept: true,
      expected: [{ audience: USER, from_version: '1.0.0' }, { audience: { type: 'project', id: 'proj_marketing' }, from_version: '1.1.0' }],
    });
  });

  it('orders the releases the audiences start from as numbers: 1.9.0 before 1.10.0', () => {
    const base = [cap('creates_schedules', 'Runs on a schedule')];
    const more = cap('creates_documents', 'Creates documents');
    render(UpdatePanel, {
      product: releases(
        [
          audience('You', '1.10.0', { pending_version: '1.11.0', update: preview('1.11.0', { needs_ok: true, items: [added('creates_documents')] }) }),
          audience('Marketing', '1.9.0', { pending_version: '1.11.0', update: preview('1.11.0', { needs_ok: true, items: [added('creates_documents')] }) }),
        ],
        [['1.11.0', [...base, more], false], ['1.10.0', base, false], ['1.9.0', base, false]],
      ),
      onChanged: vi.fn(),
    });
    const lists = screen.getAllByRole('list', { name: /^What it can do after the update, from/ }).map((list) => list.getAttribute('aria-label'));
    expect(lists).toEqual(['What it can do after the update, from 1.9.0', 'What it can do after the update, from 1.10.0']);
  });

  it('names a release that now runs its own programs and whom to trust, though no capability row changed', () => {
    const base = [cap('runs_agents', 'Lets your agents work on it')];
    render(UpdatePanel, {
      product: releases([audience('You', '1.0.0', { update: preview('1.1.0', { needs_ok: true, becomes_executable: true }) })], [['1.1.0', base, true], ['1.0.0', base, false]]),
      onChanged: vi.fn(),
    });
    expect(screen.getByTestId('update-needs-ok')).toBeInTheDocument();
    expect(screen.getByTestId('update-runs-programs')).toHaveTextContent('This version runs its own programs on your agents’ computer. Accept it only if you trust Alice.');
  });

  it('marks a capability whose programs changed although its plain words did not', () => {
    const before = [cap('runs_program_tools', 'Runs its own small programs', ['Record'], ['notes_record'])];
    const after = [cap('runs_program_tools', 'Runs its own small programs', ['Record'], ['notes_record', 'notes_export'])];
    render(UpdatePanel, {
      product: releases([audience('You', '1.0.0', { update: preview('1.1.0', { needs_ok: true, items: [{ code: 'runs_program_tools', new_capability: false, items: [] }] }) })], [['1.1.0', after, true], ['1.0.0', before, true]]),
      onChanged: vi.fn(),
    });
    const list = screen.getByRole('list', { name: 'What it can do after the update, from 1.0.0' });
    expect(within(list).getByText('Changed')).toBeInTheDocument();
    expect(list).not.toHaveTextContent('notes_export');
  });

  it('does not call another tool in an area the audience already has a change', () => {
    // The server found nothing new: the update needs no OK, whatever tool IDs differ.
    const before = [cap('uses_tools', 'Uses your tools', ['Documents and files'], ['builtin:artifact_read'])];
    const after = [cap('uses_tools', 'Uses your tools', ['Documents and files'], ['builtin:artifact_read', 'builtin:artifact_write'])];
    render(UpdatePanel, {
      product: releases([audience('You', '1.0.0', { update: preview('1.1.0') })], [['1.1.0', after, false], ['1.0.0', before, false]]),
      onChanged: vi.fn(),
    });
    expect(screen.queryByTestId('update-needs-ok')).not.toBeInTheDocument();
    expect(screen.getByTestId('update-available')).toBeInTheDocument();
  });

  it('says it cannot show what changed when the release the audience has is not one the person can see', () => {
    const base = [cap('runs_agents', 'Lets your agents work on it')];
    const { unmount } = render(UpdatePanel, {
      // 1.0.0 is not listed: the server tells that an OK is needed, not what changed.
      product: releases([audience('You', '1.0.0', { update: preview('1.1.0', { needs_ok: true }) })], [['1.1.0', base, false]]),
      onChanged: vi.fn(),
    });
    const panel = screen.getByTestId('update-needs-ok');
    expect(panel).toHaveTextContent('Version 1.1.0 needs your OK. Can’t show what changed from 1.0.0.');
    expect(panel).not.toHaveTextContent('can do the same');
    unmount();
    // The same without an OK: the ready panel must not claim the release can do the same either.
    render(UpdatePanel, {
      product: releases([audience('You', '1.0.0', { update: preview('1.1.0') })], [['1.1.0', base, false]]),
      onChanged: vi.fn(),
    });
    const ready = screen.getByTestId('update-available');
    expect(ready).toHaveTextContent('Version 1.1.0 is ready. Can’t show what changed from 1.0.0.');
    expect(ready).not.toHaveTextContent('can do the same');
  });

  it('says it cannot show what changed when only one of several starting releases is hidden', () => {
    const base = [cap('runs_agents', 'Lets your agents work on it')];
    render(UpdatePanel, {
      product: releases(
        [audience('You', '1.0.0', { update: preview('1.2.0') }), audience('Marketing', '1.1.0', { update: preview('1.2.0') })],
        // 1.0.0 is not listed for the person; 1.1.0 is.
        [['1.2.0', base, false], ['1.1.0', base, false]],
      ),
      onChanged: vi.fn(),
    });
    const ready = screen.getByTestId('update-available');
    expect(ready).toHaveTextContent('Can’t show what changed from 1.0.0.');
    expect(ready).not.toHaveTextContent('can do the same');
  });

  it('sends only the audiences that were shown at the press, whatever the page shows by the second request', async () => {
    const base = [cap('runs_agents', 'Lets your agents work on it')];
    const documents = cap('creates_documents', 'Creates documents');
    const needsOk = () => preview('1.1.0', { needs_ok: true, items: [added('creates_documents')] });
    const listed: [string, StoreCapability[], boolean][] = [['1.1.0', [...base, documents], false], ['1.0.0', base, false]];
    const onChanged = vi.fn();
    const { rerender } = render(UpdatePanel, { product: releases([audience('You', '1.0.0', { update: needsOk() })], listed), onChanged });
    update.mockImplementationOnce(async () => {
      // Another tab added Marketing and the page refreshed while the first request was running.
      await rerender({ product: releases([audience('You', '1.0.0', { update: needsOk() }), audience('Marketing', '1.0.0', { update: needsOk() })], listed), onChanged });
      return result(change('pending'));
    }).mockResolvedValueOnce(result(change('accepted')));
    await fireEvent.click(screen.getByRole('button', { name: 'Accept and update' }));
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(update.mock.calls[1]).toEqual(['local.alice.notes', { version: '1.1.0', accept: true, expected: [{ audience: USER, from_version: '1.0.0' }] }]);
  });

  it('updates at once when the newer release can do the same', async () => {
    update.mockResolvedValue(result(change('updated')));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: sameCapabilities(), onChanged });
    expect(screen.queryByTestId('update-needs-ok')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Update available' })).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Update to 1.1.0' }));
    expect(update).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { version: '1.1.0' });
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('You: now on 1.1.0.'));
  });

  it('points to the OK when a plain update turned out to need one', async () => {
    update.mockResolvedValue(result(change('pending')));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: sameCapabilities(), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Update to 1.1.0' }));
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('This update can do more than before, so it needs your OK. Look at what changes below.'));
  });

  it('does not offer to accept an update that was taken back, and lets the person update to what is available', async () => {
    update.mockResolvedValue(result(change('updated', '1.2.0')));
    const base = [cap('runs_agents', 'Lets your agents work on it')];
    // 1.1.0 is waiting for the OK but the server no longer previews it; 1.2.0 is out.
    render(UpdatePanel, {
      product: releases([audience('You', '1.0.0', { pending_version: '1.1.0', update: preview('1.2.0') })], [['1.2.0', base, false], ['1.0.0', base, false]]),
      onChanged: vi.fn(),
    });
    expect(screen.getByTestId('update-gone')).toHaveTextContent('The update that was waiting for your OK was taken back. You stays on the version you have.');
    expect(screen.queryByRole('button', { name: 'Accept' })).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Update to 1.2.0' }));
    expect(update).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { version: '1.2.0' });
  });

  it('says nothing was updated when no audience could receive the release', async () => {
    update.mockResolvedValue(result({ audience: USER, version: '1.0.0', pending_version: null, outcome: 'unchanged' }));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: sameCapabilities(), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Update to 1.1.0' }));
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('Nothing was updated. This version is not available where you have the app.'));
  });

  it('says the version is gone when the server no longer finds it, and reads the app again', async () => {
    update.mockRejectedValue(new ApiError('This app is not available.', { code: 'package_not_found', status: 404 }));
    const onChanged = vi.fn();
    render(UpdatePanel, { product: sameCapabilities(), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Update to 1.1.0' }));
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('This version is no longer available. The page shows what is available now.'));
  });

  it('shows nothing when there is no release to move to, or when the person cannot change where it is', () => {
    const base = notesApp({ latest_version: '1.1.0' });
    const current = { ...base, audiences: [audience('You', '1.1.0')] };
    const { unmount } = render(UpdatePanel, { product: current, onChanged: vi.fn() });
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
    unmount();
    render(UpdatePanel, { product: { ...current, audiences: [audience('You', '1.0.0', { can_manage: false })] }, onChanged: vi.fn() });
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
  });
});
