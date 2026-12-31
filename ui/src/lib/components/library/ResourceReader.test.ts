import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { goto } from '$app/navigation';
import type { LibraryItem } from '$lib/library';
import { DOCUMENT_WATCH, type DocumentChange, type DocumentWatcher } from '$lib/components/rich/live-data';
import { CUSTOM_CHANNEL } from '$lib/rich-custom/protocol';
import ResourceReader from './ResourceReader.svelte';

const mocks = vi.hoisted(() => ({
  content: vi.fn(), context: vi.fn(), estimates: vi.fn(), create: vi.fn(), get: vi.fn(), cancel: vi.fn(),
  revisions: vi.fn(), item: vi.fn(), signedUrl: vi.fn(), textPreview: vi.fn(),
}));
vi.mock('$app/navigation', () => ({ beforeNavigate: vi.fn(), goto: vi.fn() }));
vi.mock('$lib/app-document-audio', () => ({ appDocumentAudioClient: mocks }));
vi.mock('$lib/api/client', () => ({ api: {
  library: { content: mocks.content, item: mocks.item },
  deliverables: { revisions: mocks.revisions },
  artifacts: { revisions: mocks.revisions, signedUrl: mocks.signedUrl, textPreview: mocks.textPreview },
} }));

function item(format: string): LibraryItem {
  return {
    id: 'dlv_11111111111111111111111111111111', kind: 'deliverable',
    title: `Library ${format} document`, format, owner_email: 'reader@test.local',
    agent_id: null, agent_name: null, project_id: null, project_name: null,
    conversation_id: null, conversation_title: null, task_id: null, task_title: null,
    lineage_id: null, revision: 1, created_at: '2026-10-25T00:00:00Z',
    updated_at: '2026-10-25T00:00:00Z', size_bytes: 100, status: 'active',
    origin: 'agent', is_readonly: false
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.revisions.mockResolvedValue({ revisions: [] });
  vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({
    matches: false, media: '', onchange: null, addEventListener: vi.fn(),
    removeEventListener: vi.fn(), addListener: vi.fn(), removeListener: vi.fn(),
    dispatchEvent: vi.fn()
  }));
  mocks.context.mockResolvedValue({
    supported: true, can_generate: true, can_cancel: true, detail: null, jobs: []
  });
  mocks.estimates.mockResolvedValue(['shorter', 'default', 'longer'].map(length => ({
    length, target_words: 100, seconds_min: 30, seconds_max: 60
  })));
});
afterEach(() => vi.unstubAllGlobals());

describe('Library reader audio toolbar', () => {
  it.each(['deliverable', 'artifact'] as const)('uses the shared revision picker in the toolbar menu for a Library %s', async kind => {
    const document = { ...item('markdown'), kind };
    mocks.content.mockResolvedValue({
      deliverable_id: document.id, title: document.title, format: 'markdown',
      content: '# Reader document', metadata: {}, revision: 2, latest_revision: 2, is_latest: true,
    });
    mocks.signedUrl.mockResolvedValue({ url: '/file.md' });
    mocks.textPreview.mockResolvedValue({ content: '# Reader document', rich_payload: null, truncated: false });
    mocks.revisions.mockResolvedValue({ revisions: [
      { deliverable_id: document.id, artifact_id: document.id, revision: 2, is_latest: true, created_at: null },
      { deliverable_id: 'older-revision', artifact_id: 'older-revision', revision: 1, is_latest: false, created_at: null },
    ] });
    const onRevision = vi.fn();
    mocks.item.mockResolvedValue({ ...document, id: 'older-revision', revision: 1 });
    render(ResourceReader, { item: { ...document, revision: 2 }, onRevision });
    // The floating toolbar keeps revisions in its ⋯ menu.
    await fireEvent.click((await screen.findAllByLabelText(/^More (document )?actions$/))[0]);
    const toggle = await screen.findByText('Revision 2 of 2');
    expect(toggle.closest('.chat-document-more, .compact-header-more')).not.toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Revision history' })).toBeNull();
    await fireEvent.click(toggle);
    const options = await screen.findAllByRole('option');
    await fireEvent.click(options[1]);
    await waitFor(() => expect(onRevision).toHaveBeenCalledWith(expect.objectContaining({ id: 'older-revision' })));
    expect(mocks.item).toHaveBeenCalledWith(kind, 'older-revision');
  });
  it('offers the deliverable private link in the same picker as public sharing', async () => {
    const document = item('markdown');
    mocks.content.mockResolvedValue({
      deliverable_id: document.id, format: 'markdown',
      title: document.title, content: '# Reader document', metadata: {},
    });
    render(ResourceReader, { item: document });
    await vi.dynamicImportSettled();
    await fireEvent.click(screen.getByRole('button', { name: 'Share link' }));
    await vi.dynamicImportSettled();
    const dialog = within(await screen.findByRole('dialog', { name: 'Share document' }));
    expect(dialog.getByLabelText('Link access and expiration')).toHaveValue('private');
    expect(dialog.getByRole('button', { name: 'Copy private link' })).toBeEnabled();
    expect(dialog.getByRole('option', { name: '7 days' })).toBeTruthy();
  });
  it.each(['markdown', 'plain', 'html', 'rich'])('provides one Listen control for %s', async format => {
    const document = item(format);
    mocks.content.mockResolvedValue({
      deliverable_id: document.id, title: document.title, format,
      content: 'Readable document contents.', rich_payload: { blocks: [] }
    });
    render(ResourceReader, { item: document });
    await screen.findByRole('button', { name: 'Listen to this document' });
    expect(screen.getAllByRole('button', { name: 'Listen to this document' })).toHaveLength(1);
    await fireEvent.click(screen.getByRole('button', { name: 'Listen to this document' }));
    await waitFor(() => expect(mocks.context).toHaveBeenCalledWith(document.id, expect.anything()));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Generate narration' })).toBeEnabled());
    await fireEvent.click(screen.getByRole('tab', { name: 'Podcast' }));
    expect(screen.getByRole('button', { name: 'Generate podcast' })).toBeEnabled();
    expect(mocks.create).not.toHaveBeenCalled();
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'Listen to this document' })).toHaveAttribute('aria-expanded', 'false');
  });
});

describe('Library reader revisions', () => {
  it('gives the revision it was opened with its data again after a newer one arrived', async () => {
    const [first, second] = [1, 2].map(n => 'dlv_' + String(n).repeat(32));
    const payload = {
      title: 'Bags', data_sources: { bags: { artifact: 'art_' + 'd'.repeat(32) } },
      blocks: [{ type: 'custom', title: 'Stock', source: '<p>stock</p>', data: { stock: { bind: '{{ data.bags.stock }}' } }, fallback: 'The stock.' }],
    };
    const revision = (id: string, n: number, latest: number) => ({ deliverable_id: id, revision: n, is_latest: n === latest, created_at: null });
    mocks.content.mockResolvedValue({ deliverable_id: first, title: 'Bags', format: 'rich', content: '', rich_payload: payload, metadata: {}, revision: 1, revision_count: 1, latest_revision: 1, is_latest: true });
    mocks.revisions.mockImplementation(async (id: string) => ({ revisions: id === first ? [revision(first, 1, 1)] : [revision(second, 2, 2), revision(first, 1, 2)] }));
    const watchers: ((event: DocumentChange) => void)[] = [];
    const watch: DocumentWatcher = (_view, _id, _mode, changed) => { watchers.push(changed); return () => { watchers.splice(watchers.indexOf(changed), 1); }; };
    vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
      if (String(input).includes('/definition')) return Response.json({ deliverable_id: second, rich_payload: payload });
      const id = /\/deliverables\/(dlv_[12]{32})\/data/.exec(String(input))?.[1];
      if (!id) return new Response('', { status: 404 });
      return Response.json({
        deliverable_id: id, params: {}, default_params: {}, source_vector: {}, options: {}, invalid_params: [], evaluated_at: '2026-11-26T10:00:00Z', evaluator_version: 'rich-data-2',
        blocks: { '$.blocks[0]': { status: 'fresh', fields: { data: { stock: id === first ? 640 : 999 } }, error: null, source_time: null } },
      });
    });
    // What the code of the view is told.
    const told: unknown[] = [];
    const connect = async (not?: HTMLElement) => {
      await waitFor(() => expect(screen.getByTestId('rich-custom-frame')).not.toBe(not), { timeout: 5000 });
      const frame = screen.getByTestId('rich-custom-frame') as HTMLIFrameElement;
      told.length = 0;
      vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(message => { told.push((message as { state?: { data: unknown } }).state?.data); });
      window.dispatchEvent(new MessageEvent('message', { data: { channel: CUSTOM_CHANNEL, type: 'ready' }, source: frame.contentWindow, origin: 'null' }));
      return frame;
    };
    render(ResourceReader, { props: { item: { ...item('rich'), id: first } }, context: new Map([[DOCUMENT_WATCH, watch]]) });
    const opened = await connect();
    await waitFor(() => expect(told.at(-1)).toEqual({ stock: 640 }));
    for (const changed of [...watchers]) changed({ head_id: second, heads: {} });
    const newer = await connect(opened);
    await waitFor(() => expect(told.at(-1)).toEqual({ stock: 999 }));

    await fireEvent.click((await screen.findAllByLabelText(/^More (document )?actions$/))[0]);
    await fireEvent.click(await screen.findByText('Revision 2 of 2'));
    await fireEvent.click(await screen.findByRole('option', { name: /Revision 1\b/ }));
    await connect(newer);
    await waitFor(() => expect(told.at(-1)).toEqual({ stock: 640 }));
    expect(told, 'its code hears nothing of the newer one').not.toContainEqual({ stock: 999 });
  }, 20_000);
});

describe('Library reader fullscreen and panels', () => {
  it('keeps a Close and Escape while a fullscreen Rich document is still loading', async () => {
    mocks.content.mockReturnValue(new Promise(() => {}));
    const onClose = vi.fn();
    render(ResourceReader, { item: item('rich'), fullscreen: true, onClose });
    const shell = await screen.findByTestId('resource-fullscreen-status');
    expect(within(shell).getByRole('status').textContent).toContain('Loading');
    await fireEvent.click(within(shell).getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(1);
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('shows the size of all revisions in Details when the document has them', async () => {
    mocks.signedUrl.mockResolvedValue({ url: '/file.md' });
    mocks.textPreview.mockResolvedValue({ content: '# Doc', rich_payload: null, truncated: false });
    // Shared with the reader, so Details loads no sharing controls.
    const file = { ...item('text/markdown'), kind: 'artifact' as const, is_readonly: true };
    const { unmount } = render(ResourceReader, { item: { ...file, revision_count: 12, lineage_original_bytes: 340 * 1024 * 1024 }, sidebarOpen: true });
    const row = await screen.findByTestId('document-sidebar-storage');
    expect(row).toHaveTextContent('All revisions');
    expect(row).toHaveTextContent('12 · 340 MB');
    unmount();
    render(ResourceReader, { item: { ...file, revision_count: null, lineage_original_bytes: null }, sidebarOpen: true });
    await screen.findByTestId('document-sidebar');
    expect(screen.queryByTestId('document-sidebar-storage')).toBeNull();
  });

  it.each([
    ['the entry document of an app', 'pcfg_1', true],
    ['any other document', undefined, false],
  ])('%s: App details in the ⋯ menu is %s', async (_name, configuration, shown) => {
    const document = { ...item('markdown'), app_configuration_id: configuration };
    mocks.content.mockResolvedValue({
      deliverable_id: document.id, title: document.title, format: 'markdown',
      content: '# Reader document', metadata: {}, revision: 1, latest_revision: 1, is_latest: true,
    });
    render(ResourceReader, { item: document });
    await fireEvent.click((await screen.findAllByLabelText(/^More (document )?actions$/))[0]);
    const entry = screen.queryByRole('button', { name: 'App details' });
    expect(entry !== null).toBe(shown);
    if (entry) {
      await fireEvent.click(entry);
      expect(goto).toHaveBeenCalledWith('/apps/pcfg_1');
    }
  });

  it('opens a document with Details collapsed and stores nothing for the default', async () => {
    localStorage.clear();
    mocks.signedUrl.mockResolvedValue({ url: '/file.md' });
    mocks.textPreview.mockResolvedValue({ content: '# Doc', rich_payload: null, truncated: false });
    render(ResourceReader, { item: { ...item('text/markdown'), kind: 'artifact' } });
    await screen.findByTestId('resource-reader');
    await new Promise(resolve => setTimeout(resolve, 50));
    expect(screen.queryByTestId('document-sidebar')).toBeNull();
    expect(localStorage.getItem('cognis.document.panels.v2')).toBeNull();
  });
});
