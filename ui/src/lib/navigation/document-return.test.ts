import { beforeEach, describe, expect, it, vi } from 'vitest';

const goto = vi.fn();
vi.mock('$app/navigation', () => ({ goto: (...args: unknown[]) => goto(...args) }));

const { leaveDocument, recordDocumentReturn } = await import('./document-return');

const at = (path: string) => ({ url: new URL(path, 'https://cognis.example.org') });
const app = { app_configuration_id: 'pcfg_journal' };
const file = { app_configuration_id: null };

/** Opens `path` as a new history entry, as the router does, then records it. */
function open(type: string, from: string | null, path: string): void {
  history.pushState({ 'sveltekit:history': history.length }, '', path);
  recordDocumentReturn({ type, from: from ? at(from) : null, to: at(path) });
}

describe('closing a document page', () => {
  let go: ReturnType<typeof vi.spyOn>;
  beforeEach(() => {
    goto.mockReset();
    history.replaceState(null, '', '/');
    go = vi.spyOn(history, 'go').mockImplementation(() => {});
    go.mockClear();
  });

  it('steps back to the page a link opened it from', () => {
    for (const origin of ['/apps', '/chat/conv_1', '/library?lib_kind=deliverable', '/d/dlv_my_day', '/projects/p1?tab=apps']) {
      go.mockClear();
      open('link', origin, '/d/dlv_entry');
      leaveDocument(app);
      expect(go).toHaveBeenCalledWith(-1);
      expect(goto).not.toHaveBeenCalled();
    }
  });

  it('steps over the Rich pages the reader turned since', () => {
    open('link', '/apps', '/d/dlv_entry');
    history.pushState({ ...history.state, richIndex: 2 }, '', '/d/dlv_entry#week');
    leaveDocument(app);
    expect(go).toHaveBeenCalledWith(-3);
  });

  it('keeps the origin across a reload of the document', () => {
    open('link', '/chat/conv_1', '/library/deliverable/dlv_report');
    recordDocumentReturn({ type: 'enter', from: null, to: at('/library/deliverable/dlv_report') });
    leaveDocument(file);
    expect(go).toHaveBeenCalledWith(-1);
  });

  it('goes to the origin when the entry before it may not be the origin', () => {
    open('goto', '/store/cognis.journal', '/d/dlv_entry');
    leaveDocument(app);
    expect(goto).toHaveBeenCalledWith('/store/cognis.journal', { replaceState: true });
    expect(go).not.toHaveBeenCalled();
  });

  it('keeps the origin through a move inside the same document', () => {
    open('link', '/apps', '/d/dlv_entry');
    open('link', '/d/dlv_entry', '/d/dlv_entry?rev=2');
    leaveDocument(app);
    expect(goto).toHaveBeenCalledWith('/apps', { replaceState: true });
  });

  it('treats a share link that forwarded to the document as a direct open', () => {
    open('goto', '/s/share-token', '/d/dlv_entry');
    leaveDocument(app);
    expect(goto).toHaveBeenLastCalledWith('/apps', { replaceState: true });
  });

  it('falls back to Apps for an app and to the Library for other documents when opened directly', () => {
    // The fallback replaces the closed document's entry: Back must not reopen it.
    open('enter', null, '/d/dlv_entry');
    leaveDocument(app);
    expect(goto).toHaveBeenLastCalledWith('/apps', { replaceState: true });
    open('enter', null, '/library/artifact/art_notes');
    leaveDocument(file);
    expect(goto).toHaveBeenLastCalledWith('/library', { replaceState: true });
    expect(go).not.toHaveBeenCalled();
  });
});
