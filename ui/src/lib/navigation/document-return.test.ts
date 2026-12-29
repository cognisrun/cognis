import { beforeEach, describe, expect, it, vi } from 'vitest';

const goto = vi.fn();
vi.mock('$app/navigation', () => ({ goto: (...args: unknown[]) => goto(...args) }));

const { documentReturn, isDashboardContext, keepDashboardContext, leaveDocument, recordDocumentReturn } = await import('./document-return');

const at = (path: string) => ({ url: new URL(path, 'https://cognis.example.org') });
const app = { app_configuration_id: 'pcfg_journal' };
const file = { app_configuration_id: null };

/** Opens `path` as a new history entry, as the router does, then records it. */
function open(type: string, from: string | null, path: string, phone = false): void {
  history.pushState({ 'sveltekit:history': history.length }, '', path);
  recordDocumentReturn({ type, from: from ? at(from) : null, to: at(path) }, phone);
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

describe('the dashboard context of a page', () => {
  const contextOf = (path: string) => {
    let origin: Parameters<typeof isDashboardContext>[1] = null;
    documentReturn.subscribe((value: typeof origin) => { origin = value; })();
    return isDashboardContext(at(path).url, origin);
  };
  beforeEach(() => history.replaceState(null, '', '/'));

  it('is the dashboards and the pages opened from them, never the Chat app or a direct open', () => {
    open('link', '/', '/chat/c1');
    expect(contextOf('/chat/c1')).toBe(true);
    open('link', '/projects/p1?tab=work', '/tasks/t1');
    expect(contextOf('/tasks/t1')).toBe(true);
    open('link', '/chat', '/chat/c2');
    expect(contextOf('/chat/c2')).toBe(false);
    open('link', '/apps', '/d/dlv_entry');
    expect(contextOf('/d/dlv_entry')).toBe(false);
    open('enter', null, '/chat/c3');
    expect(contextOf('/chat/c3')).toBe(false);
    expect(contextOf('/')).toBe(true);
    expect(contextOf('/projects/p1')).toBe(true);
    expect(contextOf('/projects')).toBe(false);
  });

  it('stays when the dock switches from one open item to another, which the Chat app would not', () => {
    open('link', '/', '/chat/c1');
    open('goto', '/chat/c1', '/chat/c2');
    expect(contextOf('/chat/c2')).toBe(false);
    open('link', '/', '/chat/c1');
    keepDashboardContext();
    open('goto', '/chat/c1', '/chat/c2');
    expect(contextOf('/chat/c2')).toBe(true);
    keepDashboardContext();
    open('goto', '/chat/c2', '/d/dlv_entry');
    expect(contextOf('/d/dlv_entry')).toBe(true);
  });

  it('on a phone keeps whatever a page of it opens (a link in a chat, a search result), with no mark and however late', () => {
    open('link', '/', '/chat/c1', true);
    open('link', '/chat/c1', '/d/dlv_report', true);
    expect(contextOf('/d/dlv_report')).toBe(true);
    open('goto', '/d/dlv_report', '/chat/c2', true);
    expect(contextOf('/chat/c2')).toBe(true);
    // The Chat app's pages are not the dashboard's, on a phone either; a larger screen keeps the chat as the origin.
    open('link', '/chat/c2', '/chat', true);
    open('link', '/chat', '/chat/c3', true);
    open('link', '/chat/c3', '/d/dlv_report', true);
    expect(contextOf('/d/dlv_report')).toBe(false);
    open('link', '/', '/chat/c1');
    open('link', '/chat/c1', '/d/dlv_report');
    expect(contextOf('/d/dlv_report')).toBe(false);
  });

  it('does not carry an unused mark to a later navigation', () => {
    vi.useFakeTimers();
    open('link', '/', '/chat/c1');
    keepDashboardContext();
    vi.advanceTimersByTime(5000);
    open('goto', '/chat/c1', '/chat/c2');
    vi.useRealTimers();
    expect(contextOf('/chat/c2')).toBe(false);
  });
});

describe('the origin of a chat page', () => {
  const current = () => {
    let origin: unknown = null;
    documentReturn.subscribe((value: unknown) => { origin = value; })();
    return origin;
  };
  /** A new history entry at `index`, as the router makes it after Back freed that index. */
  function openAt(index: number, from: string | null, path: string): void {
    history.pushState({ 'sveltekit:history': index }, '', path);
    recordDocumentReturn({ type: 'link', from: from ? at(from) : null, to: at(path) });
  }
  beforeEach(() => { sessionStorage.clear(); history.replaceState(null, '', '/'); });

  it('is not taken from an earlier page that had the same history index', () => {
    openAt(2, '/', '/chat/a');
    expect(current()).toEqual({ href: '/', previous: true });
    // Back to the dashboard, then the Chat app: the conversation list opens another chat at the freed index.
    openAt(2, '/chat', '/chat/b');
    expect(current()).toBeNull();
  });
});
