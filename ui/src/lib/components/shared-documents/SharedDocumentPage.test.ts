import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, ApiError } from '$lib/api/client';
import DashboardSharedDocument from '$lib/components/dashboard/DashboardSharedDocument.svelte';
import WorkspaceLayer from '$lib/components/dashboard/WorkspaceLayer.svelte';
import { serializeWorkspaceWindows, WorkspaceManager } from '$lib/dashboard/workspace';
import type { CognisWebSocketEvent, IncomingItem } from '$lib/types/api';
import { wsClient } from '$lib/ws/client';
import SharedDocumentPage from './SharedDocumentPage.svelte';
import SharedDocumentWindowHarness from './SharedDocumentWindowHarness.svelte';

const request = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/client', async importOriginal => ({
  ...await importOriginal<typeof import('$lib/api/client')>(), request,
}));
/** What the router asks before it leaves the page. */
const router = vi.hoisted(() => ({ leaving: (_: { cancel: () => void }) => {} }));
vi.mock('$app/navigation', async importOriginal => ({
  ...await importOriginal<typeof import('$app/navigation')>(), beforeNavigate: (callback: typeof router.leaving) => { router.leaving = callback; },
}));
const item: IncomingItem = {
  item_id: 'fit_1', kind: 'document', title: 'Harvest', status: 'accepted', available: true, capabilities: [],
  owner: { target_ref: 'fpr_1', handle: '@alice@a.example.org', display_name: 'Alice', instance: 'a.example.org', short_handle: null, bio: null, avatar_url: null },
  local_conversation_id: null, starred: false, custom_views_allowed: false, agent_id: null, created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
};
const document = { content_ref: `art_${'0'.repeat(32)}`, revision: 1, latest_revision: 1, is_latest: true, format: 'text', mime_type: 'text/plain', title: 'notes.txt', content: 'Water the beans.', rich_payload: null };
const resolved = {
  subject_id: 's', source_token: 't', source: { kind: 'document', content_ref: document.content_ref }, context: { kind: 'standalone' },
  content_digest: '0'.repeat(64), lineage_id: null, revision: 1, latest_content_ref: null, format: 'text', title: 'notes.txt', availability: 'available',
  canonical_text: null, permitted_locator_kinds: ['whole', 'text'],
  capabilities: { read: true, comment: false, act: false, moderate: false, dispatch: false, disclose: false },
};
let answers: Record<string, () => unknown>;
/** A route without the revision that it is about. */
const part = (path: unknown) => String(path).split('?')[0]!;
beforeEach(() => {
  localStorage.clear();
  answers = { '': () => item, '/document/source': () => document, '/document/sources/resolve': () => resolved };
  request.mockReset().mockImplementation(async (path: string) => answers[part(path).replace('/api/v1/federation/items/fit_1', '')]!());
});
afterEach(() => vi.unstubAllGlobals());
/** From here on the screen has room for something beside the document. */
const widen = () => vi.stubGlobal('matchMedia', (media: string) => ({
  matches: media.includes('min-width'), media, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false,
}));
const show = (props = {}) => render(SharedDocumentPage, { itemId: 'fit_1', onRevision: vi.fn(), ...props });
const refuse = (status: number, code: string) => () => { throw new ApiError('Refused', { status, code }); };

it('shows the document with its origin, and removes it as soon as an answer says that access ended', async () => {
  show();
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  expect(screen.getByTestId('shared-document-origin')).toHaveTextContent('Shared by Alice @alice@a.example.org');
  answers['/document/sources/resolve'] = refuse(410, 'no_longer_shared');
  answers[''] = () => ({ ...item, status: 'revoked', available: false });
  await fireEvent.focus(window);
  expect(await screen.findByRole('heading', { name: 'No longer shared' })).toBeVisible();
  expect(screen.queryByText('Water the beans.')).toBeNull();
});

it('has only the content of a file of an answer, and removes it when the access ended', async () => {
  const file = { ...item, item_id: 'a2ar_1.dlv_2' };
  answers[''] = () => file;
  request.mockImplementation(async (path: string) => answers[path.replace('/api/v1/federation/items/a2ar_1.dlv_2', '')]!());
  show({ itemId: file.item_id });
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  for (const name of [/favorites/, /^(?:Show )?comments/i, /listen|audio/i]) expect(screen.queryByRole('button', { name })).toBeNull();
  await fireEvent.focus(window);
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3));
  expect(screen.getByText('Water the beans.')).toBeVisible();
  expect(request.mock.calls.map(([path]) => path).filter(path => path.includes('/sources/'))).toEqual([]);
  answers[''] = () => ({ ...file, status: 'revoked', available: false });
  await fireEvent.focus(window);
  expect(await screen.findByRole('heading', { name: 'No longer shared' })).toBeVisible();
  expect(screen.queryByText('Water the beans.')).toBeNull();
});

it.each([
  ['the item says so', { '': () => ({ ...item, available: false }) }],
  ['the owner does not answer', { '/document/source': refuse(503, 'temporarily_unavailable') }],
])('says that it is not available right now when %s, and tries again', async (_name, change) => {
  Object.assign(answers, change);
  show();
  expect(await screen.findByRole('heading', { name: 'Not available right now' })).toBeVisible();
  answers[''] = () => item;
  answers['/document/source'] = () => document;
  await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(await screen.findByText('Water the beans.')).toBeVisible();
});

it('asks for acceptance before anything of the document is read', async () => {
  answers[''] = () => ({ ...item, status: 'pending' });
  answers['/accept'] = () => { answers[''] = () => item; return item; };
  show();
  const accept = await screen.findByRole('button', { name: 'Accept' });
  expect(request).not.toHaveBeenCalledWith(expect.stringContaining('/document/'), expect.anything());
  await fireEvent.click(accept);
  expect(await screen.findByText('Water the beans.')).toBeVisible();
});

it('shows a new revision of a document that is not followed on return to it', async () => {
  const rich = (text: string) => ({ ...document, content_ref: `dlv_${text.length.toString().repeat(32)}`.slice(0, 36), format: 'rich', content: null,
    rich_payload: { title: 'Notes', blocks: [{ type: 'markdown', content: text }] } });
  const serve = (text: string) => {
    answers['/document/source'] = () => rich(text);
    // Comments are about the revision on the page, and the answer names the one that is current now.
    answers['/document/sources/resolve'] = () => ({ ...resolved, format: 'rich', source: { kind: 'document', content_ref: rich('One.').content_ref }, latest_content_ref: rich(text).content_ref });
  };
  serve('One.');
  show();
  expect(await screen.findByText('One.')).toBeVisible();
  await waitFor(() => expect(request).toHaveBeenCalledWith(expect.stringContaining(`/sources/resolve?revision=${rich('One.').content_ref}`), expect.anything()));
  serve('Another one.');
  await fireEvent.focus(window);
  expect(await screen.findByText('Another one.')).toBeVisible();
  expect(screen.queryByText('One.')).toBeNull();
});

it('tells the title to the window that it is in, and stars the item for the person alone', async () => {
  const onTitle = vi.fn();
  answers[''] = () => item;
  show({ windowed: true, onTitle });
  const star = await screen.findByRole('button', { name: 'Add to favorites' });
  expect(screen.queryByTestId('document-return')).toBeNull();
  expect(onTitle).toHaveBeenLastCalledWith('notes.txt');
  const update = vi.spyOn(api.federation, 'updateItem').mockResolvedValue({ ...item, starred: true });
  await fireEvent.click(star);
  expect(update).toHaveBeenCalledWith('fit_1', { starred: true });
  expect(await screen.findByRole('button', { name: 'Remove from favorites' })).toHaveAttribute('aria-pressed', 'true');
});

it('is read once in a window that changes when it gets the title', async () => {
  render(SharedDocumentWindowHarness);
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  expect(screen.getByTestId('window-title')).toHaveTextContent('notes.txt');
  expect(request.mock.calls.filter(([path]) => String(path).endsWith('/document/source'))).toHaveLength(1);
});

const REPLIES = '/document/threads/fth_1/entries';
const entry = (id: string, body: string) => ({
  entry_id: id, entry_version_id: `${id}_1`, version: 1, thread_id: 'fth_1', body, audience: 'internal', reply_to_entry_id: null, created_at: '2026-01-01T00:00:00Z',
  author: { kind: 'federated_user', label: 'Carol', handle: '@carol@b.example.org', is_self: false }, delivery: [],
});
/** The answer to a request for the discussions, with one that has these comments. */
const discussion = (version: number, ...bodies: string[]) => () => ({ next_cursor: null, items: [{
  thread_id: 'fth_1', subject_id: 's', version, state: 'open', hidden: false, audience: 'internal', entries: bodies.map((body, index) => entry(`fbe_${index + 1}`, body)),
  anchor: { schema_version: 1, anchor_id: 'fba_1', source: resolved.source, content_digest: resolved.content_digest, locator: { kind: 'whole' } },
}] });
/** Open the document in a dashboard window with its list of discussions. */
async function openDiscussion(threads: () => unknown = discussion(1, 'When do we plant?')) {
  let proofs = 0;
  answers['/document/sources/resolve'] = () => ({ ...resolved, source_token: `t${++proofs}`, capabilities: { ...resolved.capabilities, comment: true } });
  answers['/document/threads'] = threads;
  const { component } = render(DashboardSharedDocument, { itemId: 'fit_1', windowKey: 'shared:fit_1', manager: { updateMetadata: vi.fn() } as never });
  await fireEvent.click((await screen.findAllByRole('button', { name: /^Comments/ }))[0]!);
  expect(await screen.findByText('When do we plant?')).toBeVisible();
  return component;
}
/** Write a reply in the discussion of the document. */
async function writeReply() {
  const component = await openDiscussion();
  await fireEvent.click(await screen.findByRole('button', { name: 'Reply' }));
  await fireEvent.input(screen.getByPlaceholderText('Reply…'), { target: { value: 'In May.' } });
  return component;
}
const sendReply = () => fireEvent.click(screen.getByRole('button', { name: 'Reply' }));
const sentReplies = () => request.mock.calls.filter(([path]) => String(path).endsWith(REPLIES)).map(([, options]) => JSON.parse(options.body));

it('keeps the open discussions on return to the page, and shows what was written meanwhile', async () => {
  await openDiscussion();
  answers['/document/threads'] = discussion(2, 'When do we plant?', 'In May.');
  await fireEvent.focus(window);
  expect(await screen.findByText('In May.')).toBeVisible();
  expect(screen.getByText('When do we plant?')).toBeVisible();
});

it('shows a new comment while the reader keeps looking at the open discussions', async () => {
  const listeners: ((event: CognisWebSocketEvent) => void)[] = [];
  vi.spyOn(wsClient, 'subscribe').mockImplementation(listener => { listeners.push(listener); return () => {}; });
  const watch = vi.spyOn(wsClient, 'watchSharedDocument').mockReturnValue(() => {});
  await openDiscussion();
  answers['/document/threads'] = discussion(2, 'When do we plant?', 'In May.');
  const news = { type: 'document_changed' as const, lineage_id: 'l', head_id: document.content_ref, heads: {} };
  const tell = (more: object) => { for (const listener of listeners) for (const [view] of watch.mock.calls) listener({ ...news, view_id: view, ...more }); };
  tell({});
  expect(request.mock.calls.filter(([path]) => part(path).endsWith('/document/threads'))).toHaveLength(1);
  tell({ comments_changed: true });
  expect(await screen.findByText('In May.')).toBeVisible();
  expect(screen.getByText('When do we plant?')).toBeVisible();
});

it('offers the discussions while the page is open once the reader may take part in them', async () => {
  const listeners: ((event: CognisWebSocketEvent) => void)[] = [];
  vi.spyOn(wsClient, 'subscribe').mockImplementation(listener => { listeners.push(listener); return () => {}; });
  const watch = vi.spyOn(wsClient, 'watchSharedDocument').mockReturnValue(() => {});
  answers['/document/threads'] = discussion(1, 'When do we plant?');
  show();
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  await waitFor(() => expect(request.mock.calls.some(([path]) => part(path).endsWith('/sources/resolve'))).toBe(true));
  expect(screen.queryByRole('button', { name: /^Comments/ })).toBeNull();
  answers['/document/sources/resolve'] = () => ({ ...resolved, capabilities: { ...resolved.capabilities, comment: true } });
  for (const [view] of [...watch.mock.calls]) for (const listener of [...listeners]) listener({ type: 'document_changed', view_id: view, lineage_id: 'l', head_id: document.content_ref, heads: {}, comments_changed: true });
  await fireEvent.click((await screen.findAllByRole('button', { name: /^Comments/ }))[0]!);
  expect(await screen.findByText('When do we plant?')).toBeVisible();
});

it('has the discussions and the details beside the document on a wide screen', async () => {
  widen();
  answers['/document/sources/resolve'] = () => ({ ...resolved, capabilities: { ...resolved.capabilities, comment: true } });
  answers['/document/threads'] = discussion(1, 'When do we plant?');
  show();
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  expect(screen.queryByTestId('document-sidebar')).toBeNull();
  await fireEvent.click((await screen.findAllByRole('button', { name: /^Comments/ }))[0]!);
  const panel = await screen.findByTestId('document-sidebar');
  expect(within(panel).getByRole('tab', { name: /^Comments/ })).toHaveAttribute('aria-selected', 'true');
  expect(await within(panel).findByText('When do we plant?')).toBeVisible();
  // Not a second time over the document.
  expect(screen.getAllByText('When do we plant?')).toHaveLength(1);
  await fireEvent.click(within(panel).getByRole('tab', { name: 'Details' }));
  expect(within(panel).getByText('Revision 1')).toBeVisible();
  expect(within(panel).queryByText('When do we plant?')).toBeNull();
});

it('has no tab for discussions that the reader may not take part in', async () => {
  widen();
  show();
  await fireEvent.click(await screen.findByText('Show details'));
  const panel = await screen.findByTestId('document-sidebar');
  expect(within(panel).getByText('Revision 1')).toBeVisible();
  expect(within(panel).queryByRole('tab')).toBeNull();
});

it('opens the next document with the details as the reader left them, like a document of this instance', async () => {
  widen();
  const first = show();
  await fireEvent.click(await screen.findByText('Show details'));
  expect(await screen.findByTestId('document-sidebar')).toBeVisible();
  first.unmount();
  const second = show();
  await fireEvent.click(within(await screen.findByTestId('document-sidebar')).getByTestId('document-sidebar-close'));
  expect(screen.queryByTestId('document-sidebar')).toBeNull();
  second.unmount();
  show();
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  expect(screen.queryByTestId('document-sidebar')).toBeNull();
});

it('opens in a window that was saved without a side panel, and the window keeps the panel from then on', async () => {
  widen();
  const space = { x: 0, y: 0, width: 1400, height: 800 };
  const saved = JSON.stringify({ version: 1, windows: [{
    kind: 'shared', entityId: 'fit_1', title: 'notes.txt', canonicalHref: '/library/shared/fit_1',
    rect: { x: 40, y: 40, width: 700, height: 600 }, minimized: false, zOrder: 1, switcherOrder: 1,
  }] });
  const manager = new WorkspaceManager('desktop', space);
  manager.hydrate(saved);
  const before = render(WorkspaceLayer, { manager, deviceClass: 'desktop' });
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  expect(screen.queryByTestId('document-sidebar')).toBeNull();
  await fireEvent.click(screen.getByRole('button', { name: 'Open document sidebar' }));
  expect(await screen.findByTestId('document-sidebar')).toBeVisible();
  before.unmount();
  const later = new WorkspaceManager('desktop', space);
  later.hydrate(serializeWorkspaceWindows(manager.snapshot()));
  render(WorkspaceLayer, { manager: later, deviceClass: 'desktop' });
  expect(await screen.findByTestId('document-sidebar')).toBeVisible();
  // It is the window's own choice, not the one for pages.
  expect(localStorage.getItem('cognis.document.panels.v2')).toBeNull();
});

it('asks before the page is left with something that was not sent', async () => {
  const ask = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const cancel = vi.fn();
  await openDiscussion();
  router.leaving({ cancel });
  expect(ask).not.toHaveBeenCalled();
  await fireEvent.click(screen.getByRole('button', { name: 'Reply' }));
  await fireEvent.input(screen.getByPlaceholderText('Reply…'), { target: { value: 'In May.' } });
  router.leaving({ cancel });
  expect(cancel).toHaveBeenCalledOnce();
  ask.mockReturnValue(true);
  router.leaving({ cancel });
  expect(ask).toHaveBeenCalledTimes(2);
  expect(cancel).toHaveBeenCalledOnce();
});

it('repeats a reply unchanged after a lost answer, also when the discussion went on', async () => {
  await writeReply();
  answers[REPLIES] = refuse(503, 'temporarily_unavailable');
  await sendReply();
  expect(await screen.findByText('Refused')).toBeVisible();
  // It was stored all the same, and somebody answered.
  answers['/document/threads'] = discussion(3, 'When do we plant?', 'In May.', 'Thank you.');
  await fireEvent.focus(window);
  expect(await screen.findByText('Thank you.')).toBeVisible();
  answers[REPLIES] = () => entry('fbe_2', 'In May.');
  await sendReply();
  await waitFor(() => expect(screen.queryByPlaceholderText('Reply…')).toBeNull());
  const [first, second] = sentReplies();
  expect(first).toMatchObject({ expected_thread_version: 1, reply_to_entry_id: 'fbe_1', body: 'In May.' });
  expect(second).toEqual(first);
});

it('does not take a reply for refused that was stored while it was repeated', async () => {
  await writeReply();
  answers[REPLIES] = refuse(503, 'temporarily_unavailable');
  await sendReply();
  expect(await screen.findByText('Refused')).toBeVisible();
  answers[REPLIES] = () => { answers[REPLIES] = () => entry('fbe_2', 'In May.'); return refuse(409, 'version_conflict')(); };
  await sendReply();
  await waitFor(() => expect(screen.queryByPlaceholderText('Reply…')).toBeNull());
  const keys = sentReplies().map(reply => reply.creation_key);
  expect(keys).toHaveLength(3);
  expect(new Set(keys).size).toBe(1);
});

it('shows what is new before a reply that was refused for it is sent again', async () => {
  await writeReply();
  answers[REPLIES] = refuse(409, 'version_conflict');
  answers['/document/threads'] = discussion(2, 'When do we plant?', 'It is still cold.');
  await sendReply();
  expect(await screen.findByText(/something new in this discussion/)).toBeVisible();
  expect(screen.getByText('It is still cold.')).toBeVisible();
  answers[REPLIES] = () => entry('fbe_3', 'In May.');
  await sendReply();
  await waitFor(() => expect(screen.queryByPlaceholderText('Reply…')).toBeNull());
  const [first, second] = sentReplies();
  expect(second).toMatchObject({ expected_thread_version: 2, reply_to_entry_id: 'fbe_2', body: 'In May.' });
  expect(second.creation_key).not.toBe(first.creation_key);
});

it('does not offer a reply again that was saved, when only the comments cannot be read after it', async () => {
  await writeReply();
  answers[REPLIES] = () => { answers['/document/threads'] = refuse(503, 'temporarily_unavailable'); return entry('fbe_2', 'In May.'); };
  await sendReply();
  expect(await screen.findByText(/This was saved/)).toBeVisible();
  expect(screen.queryByPlaceholderText('Reply…')).toBeNull();
  expect(sentReplies()).toHaveLength(1);
});

it('keeps a written reply while its discussion is not shown', async () => {
  const window = await writeReply();
  await fireEvent.click(screen.getByRole('button', { name: 'Resolved 0' }));
  expect(screen.queryByPlaceholderText('Reply…')).toBeNull();
  expect(window.canPark()).toBe(false);
  await fireEvent.click(screen.getByRole('button', { name: 'Open 1' }));
  expect(screen.getByPlaceholderText('Reply…')).toHaveValue('In May.');
  await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(window.canPark()).toBe(true);
});

it('keeps what is written in another view while a reply is under way', async () => {
  await writeReply();
  let arrive = (_: unknown) => {};
  answers[REPLIES] = () => new Promise(resolve => { arrive = resolve; });
  await sendReply();
  await fireEvent.click(screen.getByRole('button', { name: 'Resolved 0' }));
  await fireEvent.click(screen.getByRole('button', { name: 'Open 1' }));
  await fireEvent.input(screen.getByPlaceholderText('Reply…'), { target: { value: 'Or in June.' } });
  answers['/document/threads'] = discussion(2, 'When do we plant?', 'In May.');
  arrive(entry('fbe_2', 'In May.'));
  expect(await screen.findByText('In May.')).toBeVisible();
  expect(screen.getByPlaceholderText('Reply…')).toHaveValue('Or in June.');
});

it('keeps a written reply in reach when its discussion is resolved', async () => {
  const parked = await writeReply();
  const open = discussion(2, 'When do we plant?')();
  answers['/document/threads'] = () => ({ ...open, items: open.items.map(thread => ({ ...thread, state: 'resolved' })) });
  await fireEvent.focus(window);
  await fireEvent.click(await screen.findByRole('button', { name: 'Resolved 1' }));
  expect(screen.getByText('In May.')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Reply' })).toBeNull();
  expect(parked.canPark()).toBe(false);
  await fireEvent.click(screen.getByRole('button', { name: 'Discard draft' }));
  expect(screen.queryByText('In May.')).toBeNull();
  expect(parked.canPark()).toBe(true);
});

it('keeps written replies in reach until they are discarded when their discussions were removed', async () => {
  const both = (first: () => { items: object[] }) => () => ({ next_cursor: null, items: [...first().items, { ...first().items[0], thread_id: 'fth_2', entries: [entry('fbe_9', 'And the peas?')] }] });
  const parked = await openDiscussion(both(discussion(1, 'When do we plant?')));
  for (const text of ['In May.', 'In April.']) {
    await fireEvent.click(screen.getAllByRole('button', { name: 'Reply' })[text === 'In May.' ? 0 : 1]!);
    await fireEvent.input(screen.getAllByPlaceholderText('Reply…').at(-1)!, { target: { value: text } });
  }
  answers['/document/threads'] = () => ({ next_cursor: null, items: [] });
  for (let visit = 0; visit < 2; visit++) {
    await fireEvent.focus(window);
    expect(await screen.findAllByText(/The discussion was removed/)).toHaveLength(2);
    for (const text of ['In May.', 'In April.']) expect(screen.getByText(text)).toBeVisible();
  }
  expect(parked.canPark()).toBe(false);
  for (const left of [1, 0]) {
    await fireEvent.click(screen.getAllByRole('button', { name: 'Discard draft' })[0]!);
    expect(screen.queryAllByText(/The discussion was removed/)).toHaveLength(left);
  }
  expect(parked.canPark()).toBe(true);
});

it('opens the history of the document, and asks everything about the revision that is shown', async () => {
  const older = `art_${'1'.repeat(32)}`;
  answers['/document/source'] = () => ({ ...document, revision: 2, latest_revision: 2 });
  answers['/document/revisions'] = () => ({ items: [
    { content_ref: document.content_ref, revision: 2, title: 'notes.txt', author: 'Alice', created_at: null, is_latest: true },
    { content_ref: older, revision: 1, title: 'notes.txt', author: 'Garden helper', created_at: null, is_latest: false },
  ] });
  const onRevision = vi.fn();
  const { rerender } = show({ onRevision });
  await fireEvent.click(await screen.findByText('Revision 2 of 2'));
  const [current, first] = await screen.findAllByRole('option');
  expect(first).toHaveTextContent('Garden helper');
  await fireEvent.click(first!);
  expect(onRevision).toHaveBeenLastCalledWith(older);
  await fireEvent.click(current!);
  expect(onRevision).toHaveBeenCalledOnce();
  // Everything about it names it, so nothing of the current revision gets in between.
  request.mockClear().mockImplementation(async (path: string) => {
    const [route, query] = path.replace('/api/v1/federation/items/fit_1', '').split('?');
    if (route && query !== `revision=${older}`) throw new Error(`Without the revision: ${path}`);
    return route === '/document/source' ? { ...document, content_ref: older, content: 'Water the peas.', latest_revision: 2, is_latest: false } : answers[route!]!();
  });
  await rerender({ itemId: 'fit_1', onRevision, revision: older });
  expect(await screen.findByText('Water the peas.')).toBeVisible();
  await waitFor(() => expect(request).toHaveBeenCalledWith(`/api/v1/federation/items/fit_1/document/sources/resolve?revision=${older}`, expect.anything()));
  expect(await screen.findByText('Revision 1 of 2')).toBeInTheDocument();
});

it('reads the document again for a newer revision than the one that it was opened with', async () => {
  const newer = `art_${'2'.repeat(32)}`;
  answers['/document/source'] = () => ({ ...document, revision: 2, latest_revision: 2 });
  answers['/document/revisions'] = () => ({ items: [
    { content_ref: newer, revision: 3, title: 'notes.txt', author: 'Alice', created_at: null, is_latest: true },
    { content_ref: document.content_ref, revision: 2, title: 'notes.txt', author: 'Alice', created_at: null, is_latest: false },
  ] });
  const onRevision = vi.fn();
  show({ onRevision });
  await fireEvent.click(await screen.findByText('Revision 2 of 2'));
  answers['/document/source'] = () => ({ ...document, content_ref: newer, content: 'Water the kale.', revision: 3, latest_revision: 3 });
  await fireEvent.click((await screen.findAllByRole('option'))[0]!);
  expect(await screen.findByText('Water the kale.')).toBeVisible();
  expect(onRevision).not.toHaveBeenCalled();
});

it('offers the current revision when the one that is asked for was removed', async () => {
  request.mockImplementation(async (path: string) => path.includes('?revision=') ? refuse(404, 'revision_not_found')() : item);
  const onRevision = vi.fn();
  show({ onRevision, revision: `art_${'1'.repeat(32)}` });
  expect(await screen.findByRole('heading', { name: 'Revision not available' })).toBeVisible();
  await fireEvent.click(screen.getByRole('button', { name: 'Open the current one' }));
  expect(onRevision).toHaveBeenLastCalledWith(null);
});

/** Open the discussions of a live document, which moves on to its second revision. The comments of that one can be read only from `ready` on. */
async function openPlan(ready: Promise<void> | null) {
  const listeners: ((event: CognisWebSocketEvent) => void)[] = [];
  vi.spyOn(wsClient, 'subscribe').mockImplementation(listener => { listeners.push(listener); return () => {}; });
  const watch = vi.spyOn(wsClient, 'watchSharedDocument').mockReturnValue(() => {});
  const rich = (digit: string, text: string) => ({ ...document, content_ref: `dlv_${digit.repeat(32)}`, format: 'rich', title: 'Plan', content: null,
    rich_payload: { type: 'report', title: 'Plan', data_sources: { d: { artifact_id: `art_${'3'.repeat(32)}` } }, blocks: [{ type: 'markdown', content: text }] } });
  const [first, second] = [rich('1', 'Beans.'), rich('2', 'Kale.')];
  const about = (digit: string) => ({ ...resolved, format: 'rich', source_token: `proof-${digit}`, content_digest: digit.repeat(64), source: { kind: 'document', content_ref: `dlv_${digit.repeat(32)}` }, capabilities: { ...resolved.capabilities, comment: true } });
  let current = first;
  answers['/document/source'] = () => first;
  answers['/document/definition'] = () => ({ deliverable_id: current.content_ref, rich_payload: current.rich_payload });
  answers['/document/data'] = () => ({ deliverable_id: current.content_ref, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {}, media_manifest: {},
    evaluated_at: '2026-01-01T00:00:00Z', evaluator_version: 'rich-data-2' });
  answers['/document/revisions'] = () => ({ items: [] });
  const usual = request.getMockImplementation()!;
  request.mockImplementation(async (path: string, options: unknown) => {
    if (part(path).endsWith('/sources/resolve')) return path.endsWith(second.content_ref) ? (ready ?? new Promise(() => {})).then(() => about('2')) : about('1');
    return usual(path, options);
  });
  answers['/document/threads'] = () => ({ next_cursor: null, items: [] });
  show();
  await fireEvent.click((await screen.findAllByRole('button', { name: /^Comments/ }))[0]!);
  await screen.findByRole('button', { name: 'Comment on document' });
  return { first, second, moveOn: async () => {
    current = second;
    for (const [view] of [...watch.mock.calls]) for (const listener of [...listeners]) listener({ type: 'document_changed', view_id: view, lineage_id: 'l', head_id: second.content_ref, heads: { l: second.content_ref } } as CognisWebSocketEvent);
    expect(await screen.findByText('Kale.')).toBeVisible();
  } };
}
const discussionsRead = (of: { content_ref: string }) => waitFor(() => expect(request.mock.calls.some(([path]) => path.endsWith(`/document/threads?revision=${of.content_ref}`))).toBe(true));
/** Send what was written, and return the request. */
async function sendComment(text: string) {
  answers['/document/threads'] = () => ({ thread_id: 'fth_1', next_cursor: null, items: [] });
  await fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  const [path, options] = await waitFor(() => { const call = request.mock.calls.find(([, options]) => options?.method === 'POST' && String(options.body).includes(text)); expect(call).toBeDefined(); return call!; });
  return { path, anchor: JSON.parse(options.body).anchor };
}

it('keeps the list of discussions open when the document moves on', async () => {
  const { second, moveOn } = await openPlan(Promise.resolve());
  await moveOn();
  await discussionsRead(second);
  expect(screen.getByRole('button', { name: 'Comment on document' })).toBeVisible();
});

it.each(['while the comments of the next one are read', 'after the page has moved on'])('stores a comment for the revision on which it was begun %s', async when => {
  const settled = when.startsWith('after');
  const { first, second, moveOn } = await openPlan(settled ? Promise.resolve() : null);
  await fireEvent.click(screen.getByRole('button', { name: 'Comment on document' }));
  await fireEvent.input(screen.getByRole('textbox', { name: 'Comment' }), { target: { value: 'Why beans?' } });
  await moveOn();
  if (settled) await discussionsRead(second);
  // The input stays open with what was written.
  expect(screen.getByRole('textbox', { name: 'Comment' })).toHaveValue('Why beans?');
  const sent = await sendComment('Why beans?');
  expect(sent.path).toBe(`/api/v1/federation/items/fit_1/document/threads?revision=${first.content_ref}`);
  expect(sent.anchor).toMatchObject({ source_token: 'proof-1', content_digest: '1'.repeat(64) });
});

it('begins a comment about the revision that the page shows, also when its comments are not read yet', async () => {
  let arrive = () => {};
  const { second, moveOn } = await openPlan(new Promise(resolve => { arrive = resolve; }));
  await moveOn();
  await fireEvent.click(screen.getByRole('button', { name: 'Comment on document' }));
  expect(screen.queryByRole('textbox', { name: 'Comment' })).toBeNull();
  arrive();
  await fireEvent.input(await screen.findByRole('textbox', { name: 'Comment' }), { target: { value: 'Why kale?' } });
  const sent = await sendComment('Why kale?');
  expect(sent.path).toBe(`/api/v1/federation/items/fit_1/document/threads?revision=${second.content_ref}`);
  expect(sent.anchor).toMatchObject({ source_token: 'proof-2', content_digest: '2'.repeat(64) });
});

it('does not open the input for a comment after the reader has closed the discussions', async () => {
  let arrive = () => {};
  const { second, moveOn } = await openPlan(new Promise(resolve => { arrive = resolve; }));
  await moveOn();
  await fireEvent.click(screen.getByRole('button', { name: 'Comment on document' }));
  await fireEvent.click(screen.getAllByRole('button', { name: 'Close comments' })[0]!);
  arrive();
  await discussionsRead(second);
  expect(screen.queryByRole('textbox', { name: 'Comment' })).toBeNull();
});

it('reads the page again for a removed revision only when the reader returns to it', async () => {
  answers['/document/sources/resolve'] = refuse(404, 'revision_not_found');
  show();
  expect(await screen.findByText('Water the beans.')).toBeVisible();
  const reads = (of: string) => request.mock.calls.filter(([path]) => part(path).endsWith(of)).length;
  await waitFor(() => expect(reads('/sources/resolve')).toBe(1));
  await new Promise(resolve => setTimeout(resolve, 50));
  expect([reads('/document/source'), reads('/sources/resolve')]).toEqual([1, 1]);
  answers['/document/source'] = () => ({ ...document, content_ref: `art_${'2'.repeat(32)}`, content: 'Water the kale.' });
  await fireEvent.focus(window);
  expect(await screen.findByText('Water the kale.')).toBeVisible();
});

it('names an item that is unknown or belongs to somebody else', async () => {
  answers[''] = refuse(404, 'not_found');
  show();
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Document not found' })).toBeVisible());
});
