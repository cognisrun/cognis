import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const goto = vi.fn();
vi.mock('$app/navigation', () => ({ goto: (...args: unknown[]) => goto(...args) }));
const revisionLookup = vi.fn();
vi.mock('$lib/document-links', () => ({
  documentRevisionRef: async (id: string, rev: string | null) =>
    (await revisionLookup(id, rev)) ?? `${id}_rev${rev ?? 'latest'}`,
}));

const { getDashboardLauncher, openHrefInWorkspace, registerDashboardLauncher } = await import('./launcher');
import type { DashboardLaunchInput } from './launcher';

const input: DashboardLaunchInput = {
  kind: 'artifact', id: 'art_exact_revision', title: 'Report',
  project_id: null, href: '/library/artifact/art_exact_revision',
};

describe('opening a document of another instance from the dashboard', () => {
  it('opens it in a window by the item that it was shared as', async () => {
    const open = vi.fn();
    const stop = registerDashboardLauncher({ projectId: null, open });
    try {
      await openHrefInWorkspace('/library/shared/fit_1');
      expect(open).toHaveBeenCalledWith(expect.objectContaining({ kind: 'shared', id: 'fit_1', href: '/library/shared/fit_1' }));
    } finally {
      stop();
    }
  });
});

describe('opening a project from the dashboard', () => {
  it('navigates to the project page instead of opening a window over the dashboard', async () => {
    const open = vi.fn();
    const stop = registerDashboardLauncher({ projectId: null, open });
    goto.mockClear();
    try {
      await openHrefInWorkspace('/projects/project-one?tab=overview');
      expect(open).not.toHaveBeenCalled();
      expect(goto).toHaveBeenCalledWith('/projects/project-one?tab=overview');
    } finally {
      stop();
    }
  });
});

describe('dashboard launcher lifecycle', () => {
  it('preserves typed input and scope, then rejects retained handles after cleanup', async () => {
    const open = vi.fn().mockResolvedValue(undefined);
    const stop = registerDashboardLauncher({ projectId: null, open });
    const launcher = getDashboardLauncher()!;
    expect(launcher.projectId).toBeNull();
    await launcher.open(input);
    expect(open).toHaveBeenCalledWith(input);
    stop();
    expect(getDashboardLauncher()).toBeNull();
    await expect(launcher.open(input)).rejects.toThrow('no longer active');
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('does not let obsolete cleanup clear a newer mounted scope', async () => {
    const oldOpen = vi.fn();
    const stopOld = registerDashboardLauncher({ projectId: null, open: oldOpen });
    const old = getDashboardLauncher()!;
    const stopNew = registerDashboardLauncher({ projectId: 'project-active', open: vi.fn() });
    stopOld();
    expect(getDashboardLauncher()?.projectId).toBe('project-active');
    await expect(old.open(input)).rejects.toThrow('no longer active');
    expect(oldOpen).not.toHaveBeenCalled();
    stopNew();
    expect(getDashboardLauncher()).toBeNull();
  });
});

describe('links launched in a mounted workspace', () => {
  afterEach(() => { document.body.innerHTML = ''; goto.mockReset(); });

  function link(html: string): HTMLAnchorElement {
    document.body.innerHTML = html;
    return document.querySelector('a')!;
  }

  /** Clicks like a person; returns whether the browser would still follow the link. */
  function click(anchor: HTMLAnchorElement, init: MouseEventInit = {}): boolean {
    return anchor.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, button: 0, ...init }));
  }

  it('opens an app tile in a window with the newest revision instead of leaving', async () => {
    const open = vi.fn().mockResolvedValue(undefined);
    const stop = registerDashboardLauncher({ projectId: 'project-a', open });
    const followed = click(link('<a data-workspace-launch href="/d/dlv_journal">Journal</a>'));
    expect(followed).toBe(false);
    await vi.waitFor(() => expect(open).toHaveBeenCalledWith({
      kind: 'deliverable', id: 'dlv_journal_revlatest', title: 'Document', project_id: 'project-a', href: '/d/dlv_journal',
    }));
    stop();
  });

  it('opens entity links inside a window as windows', async () => {
    const open = vi.fn().mockResolvedValue(undefined);
    const stop = registerDashboardLauncher({ projectId: null, open });
    expect(click(link('<div data-workspace-window><a href="/library/artifact/art_notes">Notes</a></div>'))).toBe(false);
    await vi.waitFor(() => expect(open).toHaveBeenCalledWith(expect.objectContaining({ kind: 'artifact', id: 'art_notes' })));
    expect(click(link('<div data-workspace-window><a href="/chat/conv_1">Chat</a></div>'))).toBe(false);
    await vi.waitFor(() => expect(open).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'conversation', id: 'conv_1' })));
    stop();
  });

  it('leaves full-page, modified, unmarked and swallowed clicks alone', () => {
    const open = vi.fn();
    const stop = registerDashboardLauncher({ projectId: null, open });
    expect(click(link('<div data-workspace-window><a data-full-page href="/chat/conv_1">Open full page</a></div>'))).toBe(true);
    expect(click(link('<a data-workspace-launch href="/d/dlv_journal">Journal</a>'), { metaKey: true })).toBe(true);
    expect(click(link('<a href="/d/dlv_journal">Journal</a>'))).toBe(true);
    expect(click(link('<a data-workspace-launch href="/apps/pcfg_journal">Journal</a>'))).toBe(true);
    const swallowed = link('<div><a data-workspace-launch href="/d/dlv_journal">Journal</a></div>');
    swallowed.parentElement!.addEventListener('click', (event) => { event.preventDefault(); event.stopPropagation(); }, true);
    click(swallowed);
    expect(open).not.toHaveBeenCalled();
    stop();
    expect(click(link('<a data-workspace-launch href="/d/dlv_journal">Journal</a>'))).toBe(true);
  });

  it('follows the link when the workspace cannot open it', async () => {
    const stop = registerDashboardLauncher({ projectId: null, open: vi.fn().mockRejectedValue(new Error('gone')) });
    click(link('<a data-workspace-launch href="/d/dlv_journal">Journal</a>'));
    await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/d/dlv_journal'));
    stop();
  });

  it('keeps a Rich page fragment in the window and in the full-page fallback', async () => {
    history.replaceState(null, '', '/');
    const open = vi.fn().mockResolvedValue(undefined);
    let stop = registerDashboardLauncher({ projectId: null, open });
    click(link('<div data-workspace-window><a href="/d/dlv_report#week">Week</a></div>'));
    await vi.waitFor(() => expect(open).toHaveBeenCalledWith(expect.objectContaining({ id: 'dlv_report_revlatest', href: '/d/dlv_report#week' })));
    await vi.waitFor(() => expect(location.hash).toBe('#week'));
    stop();
    history.replaceState(null, '', '/');
    stop = registerDashboardLauncher({ projectId: null, open: vi.fn().mockRejectedValue(new Error('gone')) });
    click(link('<div data-workspace-window><a href="/d/dlv_report#week">Week</a></div>'));
    await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/d/dlv_report#week'));
    stop();
  });

  describe('opening an address from code (a button, a notification)', () => {
    beforeEach(() => history.replaceState(null, '', '/'));

    it('opens what a window shows in the workspace and navigates for any other page', async () => {
      const open = vi.fn().mockResolvedValue(undefined);
      const stop = registerDashboardLauncher({ projectId: null, open });

      await openHrefInWorkspace('/tasks/task_9');
      await openHrefInWorkspace('/chat/conv_4');
      await openHrefInWorkspace('/settings?tab=providers');

      expect(open.mock.calls.map(([launched]) => [launched.kind, launched.id])).toEqual([['task', 'task_9'], ['conversation', 'conv_4']]);
      expect(goto.mock.calls).toEqual([['/settings?tab=providers']]);
      stop();
    });

    it('navigates when no workspace is mounted', async () => {
      await openHrefInWorkspace('/tasks/task_9');

      expect(goto).toHaveBeenCalledWith('/tasks/task_9');
    });
  });

  describe('a launch whose document lookup is slow', () => {
    let release: () => void = () => {};
    beforeEach(() => {
      history.replaceState(null, '', '/');
      revisionLookup.mockReset();
      revisionLookup.mockImplementationOnce((id: string) => new Promise<string>((resolve) => { release = () => resolve(`${id}_slow`); }));
    });
    afterEach(() => { revisionLookup.mockReset(); });

    it('does nothing once the person navigated elsewhere', async () => {
      const open = vi.fn().mockResolvedValue(undefined);
      const stop = registerDashboardLauncher({ projectId: null, open });
      click(link('<a data-workspace-launch href="/d/dlv_journal">Journal</a>'));
      await vi.waitFor(() => expect(revisionLookup).toHaveBeenCalled());
      history.pushState(null, '', '/tasks');
      release();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(open).not.toHaveBeenCalled();
      expect(goto).not.toHaveBeenCalled();
      stop();
    });

    it('does not fall back to the old link when its workspace went away', async () => {
      const open = vi.fn().mockResolvedValue(undefined);
      const stop = registerDashboardLauncher({ projectId: null, open });
      click(link('<a data-workspace-launch href="/d/dlv_journal">Journal</a>'));
      await vi.waitFor(() => expect(revisionLookup).toHaveBeenCalled());
      stop();
      release();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(open).not.toHaveBeenCalled();
      expect(goto).not.toHaveBeenCalled();
    });

    it('gives way to a newer launch', async () => {
      const open = vi.fn().mockResolvedValue(undefined);
      const stop = registerDashboardLauncher({ projectId: null, open });
      click(link('<a data-workspace-launch href="/d/dlv_journal">Journal</a>'));
      await vi.waitFor(() => expect(revisionLookup).toHaveBeenCalled());
      click(link('<a data-workspace-launch href="/d/dlv_notes">Notes</a>'));
      await vi.waitFor(() => expect(open).toHaveBeenCalledWith(expect.objectContaining({ id: 'dlv_notes_revlatest' })));
      release();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(open).toHaveBeenCalledTimes(1);
      stop();
    });
  });
});
