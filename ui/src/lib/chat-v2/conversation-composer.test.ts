import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { authenticatedFixtureResponse, loginFixtureAccount } from '../../test/verified-account';
import { auth } from '$lib/stores/auth';
import { documentCoordination, StaleDocumentError } from '$lib/document-coordination';
import { DocumentDrafts } from '$lib/offline/document-drafts';
import { ConversationComposer, conversationComposer } from './conversation-composer';
import { hydrateComposer } from './composer-hydration';

beforeEach(async () => { localStorage.clear(); await loginFixtureAccount(); });
afterEach(async () => { await auth.clear(); });

it('does not persist empty hydration, reopening, or upload progress as an edit', async () => {
  const composer = conversationComposer(), id = crypto.randomUUID();
  const initial = composer.hydrate(id);
  composer.update(id, initial.input);
  composer.update(id, { ...initial.input, input_revision: crypto.randomUUID() });
  expect(composer.hydrate(id)).toEqual(initial);
  await composer.drafts.settled();
  expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`)).toBeNull();
});

it('shares the complete input synchronously and only clears the submitted revision', async () => {
  const composer = conversationComposer(), id = crypto.randomUUID();
  const input = { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text: 'draft',
    chat_mode: 'plan' as const, attachments: [{ artifact_id: crypto.randomUUID(), kind: 'file' as const,
      filename: 'input.txt', mime_type: 'text/plain', size_bytes: 1 }] };
  let seen = composer.hydrate(id).input;
  const stop = composer.subscribe(id, (next) => { seen = next; });
  composer.update(id, input);
  expect(seen).toEqual(input);
  expect(composer.hydrate(id).input).toEqual(input);
  composer.consumed(id, crypto.randomUUID());
  expect(seen).toEqual(input);
  composer.consumed(id, input.input_revision);
  expect(seen.text).toBe('');
  expect(seen.attachments).toEqual([]);
  expect(seen.input_revision).not.toBe(input.input_revision);
  stop();
  await composer.drafts.settled();
});

it('keeps the attachments a send left out as the next input, also with no view open', async () => {
  const composer = conversationComposer(), id = crypto.randomUUID();
  const held = [{ artifact_id: crypto.randomUUID(), kind: 'file' as const, filename: 'held.txt',
    mime_type: 'text/plain', size_bytes: 1 }];
  const input = { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text: 'sent', attachments: held };
  composer.update(id, input);
  const pinned = await composer.drafts.persistComposite(`cognis-chat-draft:${id}`, input);
  const next = { input_revision: crypto.randomUUID(), text: '', attachments: held, chat_mode: null };
  expect(await composer.drafts.consumeComposite(pinned!, () => true, next)).toBe(true);
  // The same write stores the sent draft as consumed and the held attachments as the next input.
  expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`))
    .toMatchObject({ consumed: true, input_revision: input.input_revision, next });
  expect(hydrateComposer(new DocumentDrafts(), id).input).toEqual(next);
  composer.consumed(id, input.input_revision, next);
  expect(composer.hydrate(id).input).toEqual(next);
  expect(await composer.flush()).toBe(true);
  // An edit of the kept input saves over the consumed draft.
  composer.update(id, { ...next, input_revision: crypto.randomUUID(), text: 'more' });
  expect(await composer.flush()).toBe(true);
  expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`))
    .toMatchObject({ consumed: false, text: 'more', attachments: held });
});

it('adopts clean external edits but preserves genuinely divergent local input', async () => {
  const lease = documentCoordination().capture(), id = crypto.randomUUID();
  const first = conversationComposer(), second = new ConversationComposer(lease);
  const original = first.hydrate(id).input;
  second.hydrate(id);
  first.update(id, { ...original, input_revision: crypto.randomUUID(), text: 'external edit' });
  await first.drafts.settled();
  const key = documentCoordination().storageName(`composer-v3:cognis-chat-draft:${id}`);
  window.dispatchEvent(new StorageEvent('storage', { storageArea: localStorage, key }));
  expect(second.hydrate(id).input.text).toBe('external edit');
  second.update(id, { ...second.hydrate(id).input, input_revision: crypto.randomUUID(), text: 'local edit' });
  window.dispatchEvent(new StorageEvent('storage', { storageArea: localStorage, key }));
  expect(second.hydrate(id).input.text).toBe('local edit');
  await second.drafts.settled();
});

it('saves its input again without a conflict after storage lost the newest saves', async () => {
  const composer = conversationComposer(), id = crypto.randomUUID();
  const key = documentCoordination().storageName(`composer-v3:cognis-chat-draft:${id}`);
  const conflicts: boolean[] = [];
  const stop = composer.subscribe(id, (_input, conflict) => { conflicts.push(conflict); });
  const edit = (text: string) => composer.update(id, { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text });
  edit('first');
  await composer.drafts.settled();
  const flushed = localStorage.getItem(key)!;
  edit('second');
  await composer.drafts.settled();
  localStorage.setItem(key, flushed);
  edit('third');
  await composer.drafts.settled();
  expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`)?.text).toBe('third');
  expect(conflicts).not.toContain(true);
  expect(await composer.flush()).toBe(true);
  stop();
});

for (const choice of ['keep', 'other', 'edit'] as const) {
  it(`resolves another window's newer draft in one step (${choice})`, async () => {
    const composer = conversationComposer(), id = crypto.randomUUID();
    const edit = (text: string) => composer.update(id, { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text });
    let seen = composer.hydrate(id).input, conflict = false;
    const stop = composer.subscribe(id, (input, next) => { seen = input; conflict = next; });
    edit('this window');
    await composer.drafts.settled();
    // Another window saves its text; this one does not hear about it.
    const other = new DocumentDrafts();
    other.readComposite(`cognis-chat-draft:${id}`);
    await other.writeComposite(`cognis-chat-draft:${id}`, { ...seen, input_revision: crypto.randomUUID(), text: 'other window' });
    edit('this window, edited');
    await composer.drafts.settled();
    expect(conflict).toBe(true);
    expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`)?.text).toBe('other window');

    if (choice === 'keep') composer.keepLocal(id);
    else if (choice === 'other') composer.useOther(id);
    else edit('this window, edited again');
    await vi.waitFor(() => expect(conflict).toBe(false));
    await composer.drafts.settled();
    const expected = { keep: 'this window, edited', other: 'other window', edit: 'this window, edited again' }[choice];
    expect(seen.text).toBe(expected);
    expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`)?.text).toBe(expected);
    expect(await composer.flush()).toBe(true);
    stop();
  });
}

it('drops queued saves of this input once the user takes the other window\'s draft', async () => {
  const composer = conversationComposer(), id = crypto.randomUUID();
  const edit = (text: string) => composer.update(id, { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text });
  let conflict = false;
  composer.hydrate(id);
  const stop = composer.subscribe(id, (_input, next) => { conflict = next; });
  edit('this window');
  await composer.drafts.settled();
  const other = new DocumentDrafts();
  other.readComposite(`cognis-chat-draft:${id}`);
  await other.writeComposite(`cognis-chat-draft:${id}`, { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text: 'other window' });
  edit('this window, edited');
  await composer.drafts.settled();
  expect(conflict).toBe(true);
  edit('typed just before choosing');
  composer.useOther(id);
  await composer.drafts.settled();
  expect(composer.hydrate(id).input.text).toBe('other window');
  expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`)?.text).toBe('other window');
  stop();
});

// A view that went away while its send was consumed leaves the sent input on screen. Sending it
// again finds it sent, clears it and raises no conflict, so it cannot be queued a second time.
it('clears an input the stored draft shows as already sent instead of reporting a conflict', async () => {
  const composer = conversationComposer(), id = crypto.randomUUID();
  composer.update(id, { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text: 'sent once' });
  await composer.drafts.settled();
  let seen = composer.hydrate(id).input, conflict = false;
  const stop = composer.subscribe(id, (input, next) => { seen = input; conflict = next; });
  const submitted = await composer.drafts.persistComposite(`cognis-chat-draft:${id}`, seen);
  expect(await composer.drafts.consumeComposite(submitted!, () => true)).toBe(true);
  expect(await composer.drafts.persistComposite(`cognis-chat-draft:${id}`, seen)).toBeNull();
  composer.conflicted(id);
  expect(conflict).toBe(false);
  expect(seen.text).toBe('');
  stop();
});

it('after revocation reports a saved draft as saved and an unsaved one as lost', async () => {
  const owner = documentCoordination(), account = auth.getSnapshot().user!.email;
  const saved = conversationComposer(), savedId = crypto.randomUUID();
  saved.update(savedId, { ...saved.hydrate(savedId).input, input_revision: crypto.randomUUID(), text: 'Saved draft' });
  await saved.drafts.settled();
  await owner.beginLogin();
  expect(await saved.flush()).toBe(true);

  await owner.verified(account);
  const unsaved = conversationComposer(), unsavedId = crypto.randomUUID();
  const setItem = Storage.prototype.setItem;
  Storage.prototype.setItem = () => { throw new DOMException('Storage unavailable', 'QuotaExceededError'); };
  try {
    unsaved.update(unsavedId, { ...unsaved.hydrate(unsavedId).input, input_revision: crypto.randomUUID(), text: 'Unsaved draft' });
    await unsaved.drafts.settled();
  } finally {
    Storage.prototype.setItem = setItem;
  }
  await owner.beginLogin();
  expect(await unsaved.flush()).toBe(false);
});

it('keeps the composer and its unsaved input when storage drops and the same account is verified again', async () => {
  const owner = documentCoordination();
  const composer = conversationComposer(), id = crypto.randomUUID();
  const typed = { ...composer.hydrate(id).input, input_revision: crypto.randomUUID(), text: 'Typed as the app was suspended' };
  const open = indexedDB.open.bind(indexedDB);
  const lost = vi.spyOn(indexedDB, 'open').mockImplementation((name: string, version?: number) => {
    if (name === 'cognis-profile-intent-v1') throw new DOMException('Connection to Indexed Database server lost.', 'UnknownError');
    return open(name, version);
  });
  const fetch = globalThis.fetch;
  const seen: string[] = [];
  const stop = composer.subscribe(id, input => { seen.push(input.text); });
  const more = { ...typed, input_revision: crypto.randomUUID(), text: 'Typed as the app was suspended, and more' };
  try {
    // Its save waits until the account is confirmed again; the account stays shown meanwhile.
    composer.update(id, typed);
    await vi.waitFor(() => expect(owner.provisional).toBe(true));
    expect(owner.owner).not.toBeNull();
    // The view keeps editing the same composer while the account is verified again.
    expect(conversationComposer()).toBe(composer);
    composer.update(id, more);
    expect(seen.at(-1)).toBe(more.text);
    expect(composer.hydrate(id).input.text).toBe(more.text);
    expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`)?.text).not.toBe(more.text);
    lost.mockRestore();
    // The app returns to the foreground: coordination recovers and the server confirms the same user.
    globalThis.fetch = async () => new Response(JSON.stringify(authenticatedFixtureResponse().user),
      { status: 200, headers: { 'Content-Type': 'application/json' } });
    window.dispatchEvent(new Event('online'));
    await vi.waitFor(() => expect(owner.provisional).toBe(false));
    // Saved once the account is verified again, without another edit.
    await vi.waitFor(() => expect(new DocumentDrafts().readComposite(`cognis-chat-draft:${id}`)?.text).toBe(more.text));
  } finally {
    lost.mockRestore();
    globalThis.fetch = fetch;
    stop();
  }
  expect(conversationComposer()).toBe(composer);
  expect(seen.at(-1)).toBe(more.text);
  expect(composer.hydrate(id).input.text).toBe(more.text);
  expect(await composer.flush()).toBe(true);
});

it('cancels the composer of a switched account quietly without restoring its mutation authority', async () => {
  const owner = documentCoordination();
  const stale = conversationComposer(), id = crypto.randomUUID();
  const input = stale.hydrate(id).input;
  let deliveries = 0;
  const stop = stale.subscribe(id, () => { deliveries++; });
  await owner.beginLogin();
  expect(() => stale.subscribe(id, () => { deliveries++; })).not.toThrow();
  await owner.verified('other@example.com');
  const current = conversationComposer();
  expect(current).not.toBe(stale);
  current.hydrate(id);
  current.update(id, { ...input, input_revision: crypto.randomUUID(), text: 'New verified input' });
  expect(deliveries).toBe(1);
  expect(() => stale.hydrate(id)).toThrow('The account or server changed');
  // Views write from effects: a cancelled write must not throw into the screen or reach the new owner.
  expect(() => stale.update(id, { ...input, input_revision: crypto.randomUUID(), text: 'Late stale input' })).not.toThrow();
  expect(() => stale.consumed(id, input.input_revision)).not.toThrow();
  expect(deliveries).toBe(1);
  expect(current.hydrate(id).input.text).toBe('New verified input');
  stop();
  await current.drafts.settled();
});
