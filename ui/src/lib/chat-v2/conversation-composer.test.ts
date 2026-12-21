import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { authenticatedFixtureResponse, loginFixtureAccount } from '../../test/verified-account';
import { auth } from '$lib/stores/auth';
import { documentCoordination, StaleDocumentError } from '$lib/document-coordination';
import { DocumentDrafts } from '$lib/offline/document-drafts';
import { ConversationComposer, conversationComposer } from './conversation-composer';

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
    // Its save needs the lost storage, so the input stays unsaved and the account unverified.
    composer.update(id, typed);
    await composer.drafts.settled();
    expect(owner.owner).toBeNull();
    // The view keeps editing the same composer while the account is verified again.
    expect(conversationComposer()).toBe(composer);
    composer.update(id, more);
    expect(seen.at(-1)).toBe(more.text);
    // Opening an input still needs a verified account.
    expect(() => composer.hydrate(id)).toThrow(StaleDocumentError);
    lost.mockRestore();
    // The app returns to the foreground: coordination recovers and the server confirms the same user.
    globalThis.fetch = async () => new Response(JSON.stringify(authenticatedFixtureResponse().user),
      { status: 200, headers: { 'Content-Type': 'application/json' } });
    window.dispatchEvent(new Event('online'));
    await vi.waitFor(() => expect(owner.owner).not.toBeNull());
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
