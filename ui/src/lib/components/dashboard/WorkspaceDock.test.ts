import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';

const goto = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto: (...args: unknown[]) => goto(...args) }));

import { WorkspaceManager, serializeWorkspaceWindows } from '$lib/dashboard/workspace';
import type { DockLauncher } from '$lib/dashboard/dock';
import type { ActivityAvatarState } from '$lib/conversation-activity';
import type { Agent, Conversation, PackageConfigurationSummary, Project } from '$lib/types/api';
import WorkspaceDock from './WorkspaceDock.svelte';

const safe = { x: 12, y: 12, width: 1000, height: 700 };

beforeAll(() => {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as typeof ResizeObserver;
});

function managerWithTwoWindows(): WorkspaceManager {
  const manager = new WorkspaceManager('desktop', safe);
  manager.open({
    kind: 'conversation',
    entityId: 'conversation-1',
    title: 'First conversation',
    canonicalHref: '/chat/conversation-1',
  });
  manager.open({
    kind: 'task',
    entityId: 'task-1',
    title: 'Second task',
    canonicalHref: '/tasks/task-1',
  });
  return manager;
}

describe('WorkspaceDock', () => {
  it('shows the active item and dashboard control for one ordinary visible window', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({
      kind: 'conversation',
      entityId: 'conversation-1',
      title: 'Conversation',
      canonicalHref: '/chat/conversation-1',
    });

    const onTopChange = vi.fn();
    render(WorkspaceDock, { windows: get(manager), manager, onTopChange });

    expect(screen.getByTestId('workspace-dock-dashboard')).toHaveAccessibleName('Show dashboard');
    expect(screen.getByTestId('workspace-dock-item-conversation:conversation-1')).toHaveAttribute('data-active', 'true');
    expect(screen.getByTestId('workspace-dock-restore-conversation:conversation-1')).toHaveAttribute(
      'aria-current',
      'true',
    );
    expect(screen.getByTestId('dock-focus-indicator')).toBeInTheDocument();
    expect(onTopChange).toHaveBeenCalledWith(0);
  });

  it('shows the switcher for one minimized window', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({
      kind: 'conversation',
      entityId: 'conversation-1',
      title: 'Conversation',
      canonicalHref: '/chat/conversation-1',
    });
    manager.minimize('conversation:conversation-1');

    render(WorkspaceDock, { windows: get(manager), manager });

    expect(screen.getByTestId('workspace-dock')).toBeInTheDocument();
    expect(screen.getByTestId('workspace-dock-item-conversation:conversation-1')).toHaveAttribute('data-minimized', 'true');
  });

  it('shows all windows and highlights the active top visible window', () => {
    const manager = managerWithTwoWindows();
    const windows = get(manager);

    render(WorkspaceDock, { windows, manager });

    expect(screen.getByRole('navigation', { name: 'Workspace windows' })).toBeInTheDocument();
    expect(screen.getByTestId('workspace-dock-restore-conversation:conversation-1')).toBeInTheDocument();
    expect(screen.getByTestId('workspace-dock-restore-task:task-1')).toHaveAttribute('aria-current', 'true');
    expect(screen.getByTestId('workspace-dock-item-task:task-1')).toHaveAttribute('data-active', 'true');
    expect(screen.getByTestId('workspace-dock-item-conversation:conversation-1')).toHaveAttribute('data-active', 'false');
  });

  it('focuses a visible window, minimizes the focused window, and restores a minimized window', async () => {
    const manager = managerWithTwoWindows();
    const firstKey = 'conversation:conversation-1';
    const secondKey = 'task:task-1';
    const { rerender } = render(WorkspaceDock, { windows: get(manager), manager });

    await fireEvent.click(screen.getByTestId(`workspace-dock-restore-${firstKey}`));
    expect(manager.focusedTopVisibleKey()).toBe(firstKey);

    await rerender({ windows: get(manager), manager });
    await fireEvent.click(screen.getByTestId(`workspace-dock-restore-${firstKey}`));
    expect(get(manager).find((window) => window.key === firstKey)?.minimized).toBe(true);

    manager.minimize(secondKey);
    await rerender({ windows: get(manager), manager });
    expect(screen.getByTestId(`workspace-dock-item-${secondKey}`)).toHaveAttribute('data-minimized', 'true');

    await fireEvent.click(screen.getByTestId(`workspace-dock-restore-${secondKey}`));
    expect(get(manager).find((window) => window.key === secondKey)?.minimized).toBe(false);
    expect(manager.focusedTopVisibleKey()).toBe(secondKey);
  });

  it('keeps DOM item order stable when focus changes through switcher clicks', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (const entityId of ['a', 'b', 'c']) {
      manager.open({
        kind: 'conversation',
        entityId,
        title: entityId.toUpperCase(),
        canonicalHref: `/chat/${entityId}`,
      });
    }
    const { rerender } = render(WorkspaceDock, { windows: get(manager), manager });
    const itemKeys = () => [...screen.getByTestId('workspace-dock').querySelectorAll('[data-testid^="workspace-dock-item-"]')]
      .map((element) => element.getAttribute('data-testid'));

    expect(itemKeys()).toEqual([
      'workspace-dock-item-conversation:a',
      'workspace-dock-item-conversation:b',
      'workspace-dock-item-conversation:c',
    ]);
    await fireEvent.click(screen.getByTestId('workspace-dock-restore-conversation:b'));
    await rerender({ windows: get(manager), manager });
    await fireEvent.click(screen.getByTestId('workspace-dock-restore-conversation:a'));
    await rerender({ windows: get(manager), manager });

    expect(itemKeys()).toEqual([
      'workspace-dock-item-conversation:a',
      'workspace-dock-item-conversation:b',
      'workspace-dock-item-conversation:c',
    ]);
    expect(screen.getByTestId('workspace-dock-restore-conversation:a')).toHaveAttribute('aria-current', 'true');
  });

  it('reorders with pointer drag and Alt-arrow without activating the item', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (const entityId of ['a', 'b', 'c']) {
      manager.open({ kind: 'conversation', entityId, title: entityId.toUpperCase(), canonicalHref: `/chat/${entityId}` });
    }
    const { rerender } = render(WorkspaceDock, { windows: get(manager), manager });
    const reorder = vi.spyOn(manager, 'reorderSwitcher');
    const a = screen.getByTestId('workspace-dock-item-conversation:a');
    const b = screen.getByTestId('workspace-dock-restore-conversation:b');
    const bItem = screen.getByTestId('workspace-dock-item-conversation:b');
    const c = screen.getByTestId('workspace-dock-item-conversation:c');
    const originalRects = [a, bItem, c].map((item) => item.getBoundingClientRect);
    a.getBoundingClientRect = vi.fn(() => ({
      x: 20, y: 0, top: 0, left: 20, right: 120, bottom: 32, width: 100, height: 32, toJSON: () => ({}),
    }));
    bItem.getBoundingClientRect = vi.fn(() => ({
      x: 128, y: 0, top: 0, left: 128, right: 228, bottom: 32, width: 100, height: 32, toJSON: () => ({}),
    }));
    c.getBoundingClientRect = vi.fn(() => ({
      x: 236, y: 0, top: 0, left: 236, right: 336, bottom: 32, width: 100, height: 32, toJSON: () => ({}),
    }));

    try {
      await fireEvent.pointerDown(b, { button: 0, pointerId: 1, clientX: 180, clientY: 10 });
      await fireEvent.pointerMove(window, { pointerId: 1, clientX: 25, clientY: 10 });
      await fireEvent.pointerUp(window, { pointerId: 1, clientX: 25, clientY: 10 });
      await fireEvent.pointerUp(window, { pointerId: 1, clientX: 25, clientY: 10 });
      await fireEvent.click(b);
      await rerender({ windows: get(manager), manager });
      expect([...screen.getByTestId('workspace-dock').querySelectorAll('[data-workspace-switcher-key]')]
        .map((element) => element.getAttribute('data-workspace-switcher-key'))).toEqual([
        'conversation:b', 'conversation:a', 'conversation:c',
      ]);
      expect(manager.focusedTopVisibleKey()).toBe('conversation:c');
      expect(reorder).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('workspace-dock-announcement')).toHaveTextContent('B moved to position 1 of 3.');
      await new Promise((resolve) => setTimeout(resolve, 0));
      await fireEvent.click(screen.getByTestId('workspace-dock-restore-conversation:a'));
      await fireEvent.click(screen.getByTestId('workspace-dock-restore-conversation:b'));
      expect(manager.focusedTopVisibleKey()).toBe('conversation:b');

      await fireEvent.keyDown(screen.getByTestId('workspace-dock-restore-conversation:b'), {
        key: 'ArrowRight',
        altKey: true,
      });
      await rerender({ windows: get(manager), manager });
      expect([...get(manager)].sort((left, right) => left.switcherOrder - right.switcherOrder)
        .map((window) => window.key)).toEqual(['conversation:a', 'conversation:b', 'conversation:c']);
    } finally {
      [a, bItem, c].forEach((item, index) => {
        item.getBoundingClientRect = originalRects[index];
      });
    }
  });

  it('does not reorder when a pointer drag is cancelled', async () => {
    const manager = managerWithTwoWindows();
    const { rerender } = render(WorkspaceDock, { windows: get(manager), manager });
    const first = screen.getByTestId('workspace-dock-restore-conversation:conversation-1');

    await fireEvent.pointerDown(first, { button: 0, pointerId: 1, clientX: 20, clientY: 10 });
    await fireEvent.pointerMove(first, { pointerId: 1, clientX: 40, clientY: 10 });
    await fireEvent.pointerCancel(first, { pointerId: 1, clientX: 40, clientY: 10 });
    await rerender({ windows: get(manager), manager });

    expect([...get(manager)].sort((left, right) => left.switcherOrder - right.switcherOrder)
      .map((window) => window.key)).toEqual(['conversation:conversation-1', 'task:task-1']);
  });

  it('cleans up a drag when pointer capture is lost', async () => {
    const manager = managerWithTwoWindows();
    render(WorkspaceDock, { windows: get(manager), manager });
    const source = screen.getByTestId('workspace-dock-restore-conversation:conversation-1');

    await fireEvent.pointerDown(source, { button: 0, pointerId: 7, clientX: 20, clientY: 10 });
    await fireEvent.pointerMove(window, { pointerId: 7, clientX: 80, clientY: 10 });
    expect(screen.getByTestId('workspace-dock-drag-ghost')).toBeInTheDocument();

    await fireEvent(window, new PointerEvent('lostpointercapture', { pointerId: 7 }));

    expect(screen.queryByTestId('workspace-dock-drag-ghost')).toBeNull();
    expect(screen.getByTestId('workspace-dock')).toHaveAttribute('data-dragging', 'false');
    expect([...get(manager)].sort((left, right) => left.switcherOrder - right.switcherOrder)
      .map((item) => item.key)).toEqual(['conversation:conversation-1', 'task:task-1']);
  });

  it('shows the lifted item and provisional target after the drag threshold', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (const entityId of ['a', 'b', 'c']) {
      manager.open({ kind: 'conversation', entityId, title: entityId.toUpperCase(), canonicalHref: `/chat/${entityId}` });
    }
    render(WorkspaceDock, { windows: get(manager), manager });

    const dock = screen.getByTestId('workspace-dock');
    const sourceItem = screen.getByTestId('workspace-dock-item-conversation:b');
    const source = screen.getByTestId('workspace-dock-restore-conversation:b');
    const target = screen.getByTestId('workspace-dock-item-conversation:a');
    const originalElementFromPoint = document.elementFromPoint;
    const originalElementsFromPoint = document.elementsFromPoint;
    const originalDockRect = dock.getBoundingClientRect;
    const originalMatchMedia = window.matchMedia;
    const itemRects: Map<string, { x: number; left: number; right: number; width: number }> = new Map([
      ['conversation:a', { x: 12, left: 12, right: 112, width: 100 }],
      ['conversation:b', { x: 120, left: 120, right: 260, width: 140 }],
      ['conversation:c', { x: 268, left: 268, right: 348, width: 80 }],
    ]);
    let elementAtPoint: Element | null = target;
    document.elementFromPoint = vi.fn(() => elementAtPoint);
    document.elementsFromPoint = vi.fn(() => elementAtPoint ? [sourceItem, elementAtPoint] : []);
    dock.getBoundingClientRect = vi.fn(() => ({
      x: 12, y: 0, top: 0, left: 12, right: 328, bottom: 40, width: 316, height: 40, toJSON: () => ({}),
    }));
    for (const item of [sourceItem, target, screen.getByTestId('workspace-dock-item-conversation:c')]) {
      const rect = itemRects.get(item.getAttribute('data-workspace-switcher-key')!)
        ?? { x: 0, left: 0, right: 0, width: 0 };
      item.getBoundingClientRect = vi.fn(() => ({
        ...rect,
        y: 0,
        top: 0,
        bottom: 32,
        height: 32,
        toJSON: () => ({}),
      }));
    }

    try {
      await fireEvent.pointerDown(source, { button: 0, pointerId: 4, clientX: 170, clientY: 10 });
      await fireEvent.pointerMove(source, { pointerId: 4, clientX: 174, clientY: 10 });
      expect(dock).toHaveAttribute('data-dragging', 'false');
      expect(screen.queryByTestId('workspace-dock-drop-indicator')).not.toBeInTheDocument();

      await fireEvent.pointerMove(source, { pointerId: 4, clientX: 40, clientY: 10 });

      expect(dock).toHaveAttribute('data-dragging', 'true');
      await waitFor(() => expect(dock).toHaveAttribute(
        'data-provisional-order',
        'conversation:b,conversation:a,conversation:c',
      ));
      expect(sourceItem).toHaveAttribute('data-dragged', 'true');
      expect(source).toHaveAttribute('aria-grabbed', 'true');
      expect(sourceItem).toHaveClass('workspace-dock-item--placeholder');
      expect(screen.getAllByTestId('workspace-dock-drag-ghost')).toHaveLength(1);
      expect(screen.getByTestId('workspace-dock-item-conversation:a')).toHaveStyle({
        transform: 'translate3d(148px, 0, 0)',
      });
      const indicator = screen.getByTestId('workspace-dock-drop-indicator');
      expect(indicator).toHaveAttribute('data-insertion-index', '0');
      expect(indicator).toHaveStyle({ left: '10px' });

      elementAtPoint = null;
      await fireEvent.pointerMove(source, { pointerId: 4, clientX: 60, clientY: 10 });
      expect(screen.getByTestId('workspace-dock-drag-ghost')).toHaveStyle({ left: '10px' });
      expect(screen.getByTestId('workspace-dock-drop-indicator')).toBeInTheDocument();

      Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        value: vi.fn(() => ({ matches: true }) as unknown as MediaQueryList),
      });
      elementAtPoint = target;
      await fireEvent.pointerMove(source, { pointerId: 4, clientX: 50, clientY: 10 });
      // Reduced motion drops the 3 px lift of the ghost.
      expect(screen.getByTestId('workspace-dock-drag-ghost')).toHaveStyle({ top: '0px' });
      expect(screen.getByTestId('workspace-dock-drop-indicator')).toBeInTheDocument();
    } finally {
      document.elementFromPoint = originalElementFromPoint;
      document.elementsFromPoint = originalElementsFromPoint;
      dock.getBoundingClientRect = originalDockRect;
      Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        value: originalMatchMedia,
      });
    }
  });

  it('restores the exact visual and persisted order when Escape cancels a drag', async () => {
    const manager = managerWithTwoWindows();
    render(WorkspaceDock, { windows: get(manager), manager });
    const source = screen.getByTestId('workspace-dock-restore-conversation:conversation-1');
    const target = screen.getByTestId('workspace-dock-item-task:task-1');
    const originalElementFromPoint = document.elementFromPoint;
    document.elementFromPoint = vi.fn(() => target);

    try {
      await fireEvent.pointerDown(source, { button: 0, pointerId: 5, clientX: 20, clientY: 10 });
      await fireEvent.pointerMove(source, { pointerId: 5, clientX: 80, clientY: 10 });
      expect(screen.getByTestId('workspace-dock')).toHaveAttribute('data-dragging', 'true');

      await fireEvent.keyDown(window, { key: 'Escape' });
      await fireEvent.pointerMove(window, { pointerId: 5, clientX: 200, clientY: 10 });

      expect(screen.getByTestId('workspace-dock')).toHaveAttribute('data-dragging', 'false');
      expect(screen.queryByTestId('workspace-dock-drag-ghost')).toBeNull();
      expect(screen.queryByTestId('workspace-dock-drop-indicator')).toBeNull();
      expect([...get(manager)].sort((left, right) => left.switcherOrder - right.switcherOrder)
        .map((item) => item.key)).toEqual(['conversation:conversation-1', 'task:task-1']);
    } finally {
      document.elementFromPoint = originalElementFromPoint;
    }
  });

  it('toggles only the visible workspace windows through the fixed dashboard control', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'conversation', entityId: 'a', title: 'A', canonicalHref: '/chat/a' });
    manager.open({ kind: 'task', entityId: 'b', title: 'B', canonicalHref: '/tasks/b' });
    manager.open({ kind: 'conversation', entityId: 'already-minimized', title: 'Hidden', canonicalHref: '/chat/hidden' });
    manager.minimize('conversation:already-minimized');
    const { rerender } = render(WorkspaceDock, { windows: get(manager), manager });
    const control = screen.getByTestId('workspace-dock-dashboard');

    expect(control).toHaveAccessibleName('Show dashboard');
    expect(control).toHaveAttribute('aria-pressed', 'false');
    await fireEvent.click(control);
    await rerender({ windows: get(manager), manager });
    expect(control).toHaveAccessibleName('Restore windows');
    expect(control).toHaveAttribute('aria-pressed', 'true');
    expect(get(manager).every((window) => window.minimized)).toBe(true);

    await fireEvent.click(control);
    await rerender({ windows: get(manager), manager });
    expect(control).toHaveAccessibleName('Show dashboard');
    expect(get(manager).find((window) => window.key === 'conversation:a')?.minimized).toBe(false);
    expect(get(manager).find((window) => window.key === 'task:b')?.minimized).toBe(false);
    expect(get(manager).find((window) => window.key === 'conversation:already-minimized')?.minimized).toBe(true);
  });

  it('publishes the rendered dock top', async () => {
    const manager = managerWithTwoWindows();
    const onTopChange = vi.fn();
    const original = HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect = vi.fn(() => ({
      x: 12, y: 640, top: 640, left: 12, right: 800, bottom: 680,
      width: 788, height: 40, toJSON: () => ({}),
    }));

    try {
      render(WorkspaceDock, { windows: get(manager), manager, onTopChange });
      await waitFor(() => expect(onTopChange).toHaveBeenCalledWith(640));
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });

  it('gives every window kind its own tile shape', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'conversation', entityId: 'c', title: 'Trip planning', canonicalHref: '/chat/c' });
    manager.open({ kind: 'task', entityId: 't', title: 'Report', canonicalHref: '/tasks/t' });
    manager.open({ kind: 'deliverable', entityId: 'dlv_1', title: 'Coffee', canonicalHref: '/library/deliverable/dlv_1',
      icon: { kind: 'name', name: 'activity', alt: 'Coffee' } });
    manager.open({ kind: 'artifact', entityId: 'art_1', title: 'Notes', canonicalHref: '/library/artifact/art_1' });
    manager.open({ kind: 'schedule', entityId: 's', title: 'Morning', canonicalHref: '/schedules/s' });
    render(WorkspaceDock, { windows: get(manager), manager });

    const shape = (key: string) => screen.getByTestId(`workspace-dock-restore-${key}`)
      .querySelector('[data-dock-shape]')?.getAttribute('data-dock-shape');
    expect(shape('conversation:c')).toBe('bubble');
    expect(screen.getByTestId('workspace-dock-restore-conversation:c')).toHaveTextContent('TP');
    expect(shape('task:t')).toBe('task');
    expect(shape('deliverable:dlv_1')).toBe('page');
    expect(shape('artifact:art_1')).toBe('page');
    expect(shape('schedule:s')).toBe('schedule');
    expect(screen.getByTestId('workspace-dock-restore-deliverable:dlv_1').querySelector('[data-icon-state="named"]')).not.toBeNull();
    expect(screen.queryAllByTestId('activity-avatar')).toHaveLength(0);
  });

  it('draws a topic chat its generated icon inside the bubble', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'conversation', entityId: 'c', title: 'Trip planning', canonicalHref: '/chat/c' });
    const conversation = { conversation_id: 'c', title: 'Trip planning', agent_id: 'ada', icon: 'lucide:plane' } as unknown as Conversation;
    render(WorkspaceDock, { windows: get(manager), manager, conversations: [conversation] });

    const bubble = screen.getByTestId('workspace-dock-restore-conversation:c').querySelector('[data-dock-shape="bubble"]')!;
    await waitFor(() => expect(bubble.querySelector('[data-testid="topic-icon"]')).toHaveAttribute('data-icon', 'plane'));
    expect(bubble).not.toHaveTextContent('TP');
  });

  it('closes a window from its menu, opened with Shift+F10', async () => {
    const manager = managerWithTwoWindows();
    render(WorkspaceDock, { windows: get(manager), manager });

    await fireEvent.keyDown(screen.getByTestId('workspace-dock-restore-task:task-1'), { key: 'F10', shiftKey: true });
    const menu = await screen.findByTestId('workspace-dock-menu');
    expect([...menu.querySelectorAll('[data-dock-menu]')].map((item) => item.textContent?.trim()))
      .toEqual(['Show', 'Open full page', 'Keep in Dock', 'Close']);
    await fireEvent.click(menu.querySelector('[data-dock-menu="close"]')!);

    expect(get(manager).map((window) => window.key)).toEqual(['conversation:conversation-1']);
  });

  it('takes the keyboard focus and moves it between items with the arrows', async () => {
    const manager = managerWithTwoWindows();
    const { component } = render(WorkspaceDock, { windows: get(manager), manager });

    component.focusDock();
    expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-restore-conversation:conversation-1'));
    await fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' });
    expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-restore-task:task-1'));
    await fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' });
    expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-dashboard'));
    await fireEvent.keyDown(document.activeElement!, { key: 'Home' });
    expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-restore-conversation:conversation-1'));
  });

  describe('with a launcher', () => {
    const agent = (id: string, name: string) => ({ agent_id: id, name, display_name: name, avatar_url: null }) as unknown as Agent;
    const quiet: ActivityAvatarState = {
      active: false, background: false, attention: false, unread: false, error: false, tone: 'default', label: 'No new activity',
    };
    const app = (id: string, title: string) => ({
      id, title, status: 'active', app: { accent: 'blue', icon: null }, icon_url: null, entry: null, badge: null,
      health_status: 'ok',
    }) as unknown as PackageConfigurationSummary;

    const projectOf = (id: string, name: string) => ({ project_id: id, name, status: 'active', avatar_url: null, metadata: {}, color: '#38bdf8' }) as unknown as Project;

    function launcher(overrides: Partial<DockLauncher> = {}): DockLauncher {
      return {
        agents: [
          { key: 'agent:ada', agent: agent('ada', 'Ada'), state: quiet, lastActivity: 300, mainConversationId: 'main-ada', runningWorkConversationId: null },
          { key: 'agent:bob', agent: agent('bob', 'Bob'), state: { ...quiet, background: true, label: '1 worker running' }, lastActivity: 200, mainConversationId: null, runningWorkConversationId: 'conv-work' },
        ],
        apps: [{ key: 'app:notes', app: app('notes', 'Notes'), lastActivity: 100 }],
        projects: [],
        chats: [],
        pins: [],
        caps: { agents: 4, apps: 5, projects: 3 },
        openAgent: vi.fn(),
        newTopicChat: vi.fn(),
        showRunningWork: vi.fn(),
        openApp: vi.fn(),
        openProject: vi.fn(),
        openChat: vi.fn(),
        setPinned: vi.fn(async () => true),
        movePin: vi.fn(async () => true),
        ...overrides,
      };
    }

    const dockKeys = () => [...screen.getByTestId('workspace-dock').querySelectorAll('[data-dock-key]')]
      .map((element) => element.getAttribute('data-dock-key'));

    it('shows agents and apps on the left even without windows, and no stack while everything fits', () => {
      const manager = new WorkspaceManager('desktop', safe);
      render(WorkspaceDock, { windows: [], manager, launcher: launcher() });

      expect(dockKeys()).toEqual(['agent:ada', 'agent:bob', 'app:notes', 'dashboard']);
      expect(screen.getByTestId('workspace-dock-agent-bob')).toHaveAccessibleName('Bob, 1 worker running');
    });

    it('separates agents, apps and projects, and a project click opens that project', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const dock = launcher({ projects: [{ key: 'project:apollo', project: projectOf('apollo', 'Apollo'), lastActivity: 2 }] });
      render(WorkspaceDock, { windows: [], manager, launcher: dock });

      expect(dockKeys()).toEqual(['agent:ada', 'agent:bob', 'app:notes', 'project:apollo', 'dashboard']);
      expect(screen.getByTestId('workspace-dock-left').querySelectorAll('.dock-sep')).toHaveLength(2);
      await fireEvent.click(screen.getByTestId('workspace-dock-project-apollo'));
      expect(dock.openProject).toHaveBeenCalledWith(dock.projects[0].project);
    });

    it('collapses what a kind does not show into one stack with the count, only when something is hidden', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const projects = ['a', 'b', 'c', 'd', 'e'].map((id, index) => ({ key: `project:${id}`, project: projectOf(id, id.toUpperCase()), lastActivity: 5 - index }));
      render(WorkspaceDock, { windows: [], manager, launcher: launcher({ projects }) });

      expect(dockKeys()).toEqual(['agent:ada', 'agent:bob', 'app:notes', 'project:a', 'project:b', 'project:c', 'more:project', 'dashboard']);
      const stack = screen.getByTestId('workspace-dock-more-project');
      expect(stack).toHaveAccessibleName('2 more projects');
      expect(stack.querySelectorAll('.dock-pile-face')).toHaveLength(2);

      await fireEvent.click(stack);
      const panel = await screen.findByTestId('workspace-dock-more-panel');
      expect([...panel.querySelectorAll('[data-testid^="workspace-dock-more-row-"]')].map((row) => row.getAttribute('data-testid')))
        .toEqual(['workspace-dock-more-row-project:d', 'workspace-dock-more-row-project:e']);
      // A short list needs no search.
      expect(screen.queryByTestId('workspace-dock-more-search')).toBeNull();
    });

    it('shows the tooltip at once, and puts no native title on any dock item', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      render(WorkspaceDock, { windows: [], manager, launcher: launcher() });

      await fireEvent.pointerEnter(screen.getByTestId('workspace-dock-agent-ada'));
      expect(screen.getByTestId('workspace-dock-label')).toHaveTextContent('Ada');
      expect(screen.getByTestId('workspace-dock').querySelectorAll('[title]')).toHaveLength(0);
    });

    it('shows the project of a topic chat as a second badge', () => {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'conversation', entityId: 'c', title: 'Trip', canonicalHref: '/chat/c' });
      const conversation = { conversation_id: 'c', title: 'Trip', agent_id: 'ada', project_id: 'apollo' } as unknown as Conversation;
      const projects = [{ key: 'project:apollo', project: projectOf('apollo', 'Apollo'), lastActivity: 1 }];
      render(WorkspaceDock, { windows: get(manager), manager, conversations: [conversation], launcher: launcher({ projects }) });

      const tile = screen.getByTestId('workspace-dock-restore-conversation:c');
      expect(tile.querySelector('[data-testid="dock-tile-project"]')).not.toBeNull();
      expect(tile.querySelector('[data-testid="dock-tile-project"] [aria-label="Apollo"]')).not.toBeNull();
    });

    describe('main assistant', () => {
      const capsOf = (testId: string) => [...screen.getByTestId(testId).querySelectorAll('[data-dock-kind="agent"]')]
        .map((element) => element.getAttribute('data-testid'));

      it('leads the desktop dock once it is known, ahead of a more active and a pinned agent', async () => {
        const manager = new WorkspaceManager('desktop', safe);
        const props = (overrides: Partial<DockLauncher>) => ({ windows: get(manager), manager, launcher: launcher(overrides) });
        const { rerender } = render(WorkspaceDock, props({ pins: ['agent:ada'] }));
        await waitFor(() => expect(capsOf('workspace-dock')).toEqual(['workspace-dock-agent-ada', 'workspace-dock-agent-bob']));

        await rerender(props({ pins: ['agent:ada'], lead: 'agent:bob' }));

        await waitFor(() => expect(capsOf('workspace-dock')).toEqual(['workspace-dock-agent-bob', 'workspace-dock-agent-ada']));
      });

      it('leads the phone bar, closed or open, and shows only once', async () => {
        const manager = new WorkspaceManager('desktop', safe);
        manager.open({ kind: 'agent', entityId: 'ada', title: 'Ada', canonicalHref: '/chat/main-ada' });
        const lead = launcher({ lead: 'agent:bob' });
        const props = () => ({
          variant: 'bar' as const, windows: get(manager), manager, launcher: lead, loading: false,
          agents: [agent('ada', 'Ada'), agent('bob', 'Bob')],
        });
        const names = () => [...screen.getByTestId('phone-dock-slots').querySelectorAll('.dock-cap')].map((cap) => cap.textContent);
        const { rerender } = render(WorkspaceDock, props());
        await waitFor(() => expect(names()).toEqual(['Bob', 'Ada']));

        manager.open({ kind: 'agent', entityId: 'bob', title: 'Bob', canonicalHref: '/chat/main-bob' });
        await rerender(props());

        await waitFor(() => expect(names()).toEqual(['Bob', 'Ada']));
        await fireEvent.click(screen.getByTestId('workspace-dock-agent-bob'));
        expect(lead.openAgent).not.toHaveBeenCalled();
      });
    });

    describe('pinned chats', () => {
      const chatOf = (id: string, title: string) => ({
        key: `conversation:${id}`,
        conversation: { conversation_id: id, title, agent_id: 'ada', project_id: null, icon: 'plane' } as unknown as Conversation,
        agent: agent('ada', 'Ada'),
        state: quiet,
      });
      const chats = [chatOf('trip', 'Trip to Lisbon'), chatOf('tax', 'Tax return')];
      const pins = ['conversation:tax', 'project:apollo', 'conversation:trip'];
      const projects = [{ key: 'project:apollo', project: projectOf('apollo', 'Apollo'), lastActivity: 2 }];

      it('come last on the left in their own group after the projects, as chat bubbles in pin order', () => {
        const manager = new WorkspaceManager('desktop', safe);
        render(WorkspaceDock, { windows: [], manager, launcher: launcher({ projects, chats, pins }) });

        expect(dockKeys()).toEqual([
          'agent:ada', 'agent:bob', 'app:notes', 'project:apollo', 'conversation:tax', 'conversation:trip', 'dashboard',
        ]);
        const group = screen.getByTestId('workspace-dock-chats');
        expect(group).toHaveAccessibleName('Pinned chats');
        expect(group.previousElementSibling).toHaveClass('dock-sep');
        expect(screen.getByTestId('workspace-dock-chat-trip')).toHaveAttribute('data-dock-kind', 'chat');
        expect(screen.getByTestId('workspace-dock-chat-trip')).toHaveAccessibleName('Trip to Lisbon');
      });

      it('open their chat on a click, and stand for its window instead of a second tile', async () => {
        const manager = new WorkspaceManager('desktop', safe);
        const dock = launcher({ chats, pins });
        const { rerender } = render(WorkspaceDock, { windows: [], manager, launcher: dock });
        await fireEvent.click(screen.getByTestId('workspace-dock-chat-trip'));
        expect(dock.openChat).toHaveBeenCalledWith(chats[0].conversation);

        manager.open({ kind: 'conversation', entityId: 'trip', title: 'Trip to Lisbon', canonicalHref: '/chat/trip' });
        await rerender({ windows: get(manager), manager, launcher: dock });
        expect(screen.queryByTestId('workspace-dock-restore-conversation:trip')).toBeNull();
        expect(screen.getByTestId('workspace-dock-chat-trip').querySelector('[data-testid="dock-open-indicator"], [data-testid="dock-focus-indicator"]')).not.toBeNull();
      });

      it('reorder among themselves by drag', async () => {
        const manager = new WorkspaceManager('desktop', safe);
        const dock = launcher({ chats, pins });
        render(WorkspaceDock, { windows: [], manager, launcher: dock });

        await fireEvent.dragStart(screen.getByTestId('workspace-dock-chat-trip'));
        await fireEvent.dragOver(screen.getByTestId('workspace-dock-chat-tax'));
        await fireEvent.drop(screen.getByTestId('workspace-dock-chat-tax'));
        // Before tax, the first chat pin: index 0 of the pin list.
        expect(dock.movePin).toHaveBeenCalledWith('conversation:trip', 0);
      });
    });

    describe('fitted to the row', () => {
      let rowWidth = 0;
      const clientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth');
      const observer = globalThis.ResizeObserver;
      beforeAll(() => {
        // jsdom has no layout: the row is whatever the test says, and the observer reports it after the first render, as a browser's does.
        Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
          configurable: true,
          get(this: HTMLElement) { return this.classList.contains('workspace-dock-wrap') ? rowWidth : 0; },
        });
        globalThis.ResizeObserver = class {
          constructor(private readonly callback: ResizeObserverCallback) {}
          observe() { queueMicrotask(() => this.callback([], this as unknown as ResizeObserver)); }
          unobserve() {}
          disconnect() {}
        } as unknown as typeof ResizeObserver;
      });
      afterAll(() => {
        if (clientWidth) Object.defineProperty(HTMLElement.prototype, 'clientWidth', clientWidth);
        globalThis.ResizeObserver = observer;
      });

      const agents = Array.from({ length: 8 }, (_, index) => ({
        key: `agent:a${index}`, agent: agent(`a${index}`, `Agent ${index}`), state: quiet, lastActivity: 100 - index,
        mainConversationId: `main-a${index}`, runningWorkConversationId: null,
      }));
      const apps = Array.from({ length: 9 }, (_, index) => ({ key: `app:p${index}`, app: app(`p${index}`, `App ${index}`), lastActivity: 100 - index }));
      /**
       * Three open apps (the least active ones), an open agent main chat, and five topic chats. Their tiles stand for
       * the apps' and the agent's windows, so the window group holds the five chats. The manager caps open windows, so
       * the states are built here.
       */
      function openSet() {
        const manager = new WorkspaceManager('desktop', safe);
        manager.open({ kind: 'conversation', entityId: 'template', title: 'Template', canonicalHref: '/chat/template' });
        const template = get(manager)[0];
        const window = (index: number, fields: Record<string, unknown>) => ({ ...template, zOrder: index + 1, switcherOrder: index, minimized: true, ...fields }) as typeof template;
        const states = [
          window(0, { key: 'conversation:main-a7', entityId: 'main-a7', title: 'Agent 7', agentId: 'a7', canonicalHref: '/chat/main-a7' }),
          ...['p6', 'p7', 'p8'].map((id, index) => window(1 + index, {
            key: `deliverable:dlv_${id}`, kind: 'deliverable', entityId: `dlv_${id}`, title: id, appConfigurationId: id, canonicalHref: `/library/deliverable/dlv_${id}`,
          })),
          ...Array.from({ length: 5 }, (_, index) => window(4 + index, {
            key: `conversation:t${index}`, entityId: `t${index}`, title: `Topic ${index}`, canonicalHref: `/chat/t${index}`,
          })),
        ];
        return { manager, states };
      }

      it.each([1024, 1366])('at %i px keeps every open item and window as a tile and stacks only the rest', async (width) => {
        rowWidth = width;
        const { manager, states } = openSet();
        render(WorkspaceDock, { windows: states, manager, launcher: launcher({ agents, apps, newChat: vi.fn() }) });
        const tiles = () => screen.getByTestId('workspace-dock-left').querySelectorAll('[data-dock-left-key], [data-dock-kind="more"]').length;
        // The row is measured after the first render. 5 windows, the system group, the padding and 3 separators leave
        // room for 9 launcher tiles at 1024 px (58 px each); at 1366 px the caps are what limits them.
        if (width === 1024) await waitFor(() => expect(tiles()).toBeLessThanOrEqual(9));

        // All five chat windows show, with no scrolling and no +N stack.
        expect(screen.getByTestId('workspace-dock-strip').querySelectorAll('[data-workspace-switcher-key]')).toHaveLength(5);
        for (let index = 0; index < 5; index += 1) expect(screen.getByTestId(`workspace-dock-restore-conversation:t${index}`)).toBeInTheDocument();
        expect(screen.queryByTestId('workspace-dock-stack')).toBeNull();
        // The open agent and the three open apps stay tiles, whatever their rank.
        expect(screen.getByTestId('workspace-dock-agent-a7')).toBeInTheDocument();
        for (const id of ['p6', 'p7', 'p8']) expect(screen.getByTestId(`workspace-dock-app-${id}`)).toBeInTheDocument();
        // What is not open collapses.
        expect(screen.getByTestId('workspace-dock-more-agent')).toBeInTheDocument();
        expect(screen.getByTestId('workspace-dock-more-app')).toBeInTheDocument();
        expect(tiles()).toBeGreaterThanOrEqual(4 + 2);
      });

      it('gives the open items and windows the room first: with none left over, every unopened item is stacked', async () => {
        rowWidth = 830;
        const { manager, states } = openSet();
        render(WorkspaceDock, { windows: states, manager, launcher: launcher({ agents, apps, newChat: vi.fn() }) });

        await waitFor(() => expect([...screen.getByTestId('workspace-dock-left').querySelectorAll('[data-dock-left-key], [data-dock-kind="more"]')].map((tile) => tile.getAttribute('data-dock-key')))
          .toEqual(['agent:a7', 'more:agent', 'app:p6', 'app:p7', 'app:p8', 'more:app']));
        expect(screen.getByTestId('workspace-dock-more-agent')).toHaveAccessibleName('7 more agents');
        expect(screen.getByTestId('workspace-dock-more-app')).toHaveAccessibleName('6 more apps');
      });

      it('divides the groups with a separator but never two windows, and labels no stack with text', () => {
        rowWidth = 1366;
        const manager = new WorkspaceManager('desktop', safe);
        manager.open({ kind: 'conversation', entityId: 'one', title: 'One', canonicalHref: '/chat/one' });
        manager.open({ kind: 'conversation', entityId: 'two', title: 'Two', canonicalHref: '/chat/two' });
        const kept = { key: 'conversation:trip', conversation: { conversation_id: 'trip', title: 'Trip', agent_id: 'ada', project_id: null, icon: null } as unknown as Conversation, agent: null, state: quiet };
        render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher({ agents, apps, chats: [kept], pins: ['conversation:trip'] }) });

        const nav = screen.getByTestId('workspace-dock');
        // agents | apps | pinned chat | open windows | system.
        expect(nav.querySelectorAll('.dock-sep')).toHaveLength(4);
        expect(screen.getByTestId('workspace-dock-strip').previousElementSibling).toHaveClass('dock-sep');
        expect(screen.getByTestId('workspace-dock-strip').querySelectorAll('[data-workspace-switcher-key]')).toHaveLength(2);
        expect(screen.getByTestId('workspace-dock-strip').querySelector('.dock-sep')).toBeNull();
        // One scroller holds every group, and nothing inside it scrolls on its own.
        const scroller = screen.getByTestId('workspace-dock-left');
        expect(scroller.querySelectorAll('[data-hscroll]')).toHaveLength(0);
        expect(scroller.contains(screen.getByTestId('workspace-dock-chats'))).toBe(true);
        expect(scroller.contains(screen.getByTestId('workspace-dock-strip'))).toBe(true);
        expect(scroller.contains(screen.getByTestId('workspace-dock-dashboard'))).toBe(false);
        expect(screen.getByTestId('workspace-dock-more-agent')).toHaveAccessibleName('4 more agents');
        expect(screen.getByTestId('workspace-dock-more-agent').querySelector('.dock-pile-count')).toHaveTextContent('4');
        expect(nav.querySelector('.dock-cap')).toBeNull();
        expect(nav).not.toHaveTextContent(/more/i);
      });
    });

    describe('the phone bar', () => {
      const chatOf = (id: string, title: string) => ({
        key: `conversation:${id}`,
        conversation: { conversation_id: id, title, agent_id: 'ada', project_id: null, icon: null } as unknown as Conversation,
        agent: agent('ada', 'Ada'),
        state: quiet,
      });
      const chats = [chatOf('a', 'Pinned A'), chatOf('b', 'Pinned B')];
      const pins = ['conversation:a', 'conversation:b'];
      const labels = () => [...screen.getByTestId('phone-dock-slots').querySelectorAll('.dock-cap, .dock-sep')]
        .map((element) => (element.classList.contains('dock-sep') ? '|' : element.textContent));

      function phoneManager(): WorkspaceManager {
        const manager = new WorkspaceManager('desktop', safe);
        manager.open({ kind: 'conversation', entityId: 'topic', title: 'Open topic', canonicalHref: '/chat/topic' });
        manager.open({ kind: 'agent', entityId: 'ada', title: 'Ada', canonicalHref: '/chat/main-ada' });
        manager.open({ kind: 'agent', entityId: 'bob', title: 'Bob', canonicalHref: '/chat/main-bob' });
        return manager;
      }
      const props = (manager: WorkspaceManager) => ({
        variant: 'bar' as const, windows: get(manager), manager, launcher: launcher({ chats, pins }), loading: false,
        agents: [agent('ada', 'Ada'), agent('bob', 'Bob')],
      });

      it('lists the open main chats as agents, a separator, then the pinned chats and the other open windows', async () => {
        const manager = phoneManager();
        const { rerender } = render(WorkspaceDock, props(manager));

        await waitFor(() => expect(labels()).toEqual(['Bob', 'Ada', '|', 'Pinned A', 'Pinned B', 'Open topic']));
        const pinned = screen.getAllByTestId('dock-pinned-glyph');
        expect(pinned).toHaveLength(2);
        expect(screen.getByTestId('workspace-dock-chat-a')).toContainElement(pinned[0]);
        expect(screen.getByTestId('workspace-dock-chat-b')).toContainElement(pinned[1]);

        manager.open({ kind: 'conversation', entityId: 'later', title: 'Later topic', canonicalHref: '/chat/later' });
        await rerender(props(manager));
        await waitFor(() => expect(labels()).toEqual(['Bob', 'Ada', '|', 'Pinned A', 'Pinned B', 'Later topic', 'Open topic']));
      });

      it('has no separator when only one group has items', async () => {
        const manager = new WorkspaceManager('desktop', safe);
        manager.open({ kind: 'agent', entityId: 'ada', title: 'Ada', canonicalHref: '/chat/main-ada' });
        render(WorkspaceDock, { ...props(manager), launcher: launcher() });

        await waitFor(() => expect(labels()).toEqual(['Ada']));
      });
    });

    it('starts a quick new chat from the plus at the dock end', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const newChat = vi.fn();
      render(WorkspaceDock, { windows: [], manager, launcher: launcher({ newChat }) });

      expect(dockKeys().slice(-2)).toEqual(['dashboard', 'new']);
      await fireEvent.click(screen.getByTestId('workspace-dock-new-chat'));
      expect(newChat).toHaveBeenCalledOnce();
    });

    it('moves a kept item to a dropped place and keeps an unkept one dropped on a kept one', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const dock = launcher({ pins: ['agent:ada'] });
      render(WorkspaceDock, { windows: [], manager, launcher: dock });

      await fireEvent.dragStart(screen.getByTestId('workspace-dock-agent-bob'));
      await fireEvent.dragOver(screen.getByTestId('workspace-dock-agent-ada'));
      await fireEvent.drop(screen.getByTestId('workspace-dock-agent-ada'));
      expect(dock.movePin).toHaveBeenCalledWith('agent:bob', 0);
    });

    it('does not take a drop from another kind', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const dock = launcher({ pins: ['agent:ada'] });
      render(WorkspaceDock, { windows: [], manager, launcher: dock });

      await fireEvent.dragStart(screen.getByTestId('workspace-dock-app-notes'));
      await fireEvent.dragOver(screen.getByTestId('workspace-dock-agent-ada'));
      await fireEvent.drop(screen.getByTestId('workspace-dock-agent-ada'));
      expect(dock.movePin).not.toHaveBeenCalled();
    });

    it("shows an app's status line as the second line of its tooltip", async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const den = { ...app('den', 'My Day'), status_line: { text: 'Evening · tomorrow 07:00 parcel', tone: 'neutral' } };
      render(WorkspaceDock, { windows: [], manager, launcher: launcher({ apps: [{ key: 'app:den', app: den as PackageConfigurationSummary, lastActivity: 100 }] }) });

      await fireEvent.pointerEnter(screen.getByTestId('workspace-dock-app-den'));

      const label = await screen.findByTestId('workspace-dock-label', undefined, { timeout: 3000 });
      expect(label).toHaveTextContent('My DayEvening · tomorrow 07:00 parcel');
      expect(screen.getByTestId('workspace-dock-label-status')).toHaveTextContent('Evening · tomorrow 07:00 parcel');
    });

    it('starts a project dashboard dock with its project, which goes back to the main dashboard', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      render(WorkspaceDock, {
        windows: [], manager, launcher: launcher(),
        project: { projectId: 'apollo', name: 'Apollo', avatarUrl: null, icon: null, color: '#38bdf8' },
      });

      const keys = [...screen.getByTestId('workspace-dock').querySelectorAll('[data-dock-key]')]
        .map((element) => element.getAttribute('data-dock-key'));
      expect(keys).toEqual(['project', 'agent:ada', 'agent:bob', 'app:notes', 'dashboard']);
      const chip = screen.getByTestId('workspace-dock-project');
      expect(chip).toHaveAccessibleName('Apollo · back to main dashboard');
      expect(chip).toHaveAttribute('tabindex', '0');

      await fireEvent.contextMenu(chip);
      expect(screen.queryByTestId('workspace-dock-menu')).toBeNull();
      goto.mockClear();
      await fireEvent.click(chip);
      expect(goto).toHaveBeenCalledWith('/');
    });

    it('reaches the project chip with the arrow keys and leaves Enter to the button, without a menu', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      render(WorkspaceDock, {
        windows: [], manager, launcher: launcher(),
        project: { projectId: 'apollo', name: 'Apollo', avatarUrl: null, icon: null, color: null },
      });
      const chip = screen.getByTestId('workspace-dock-project');

      chip.focus();
      await fireEvent.keyDown(chip, { key: 'ArrowRight' });
      expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-agent-ada'));
      await fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' });
      expect(document.activeElement).toBe(chip);
      // Without windows the dashboard button is disabled, so the last app is the last stop.
      await fireEvent.keyDown(chip, { key: 'End' });
      expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-app-notes'));
      await fireEvent.keyDown(document.activeElement!, { key: 'Home' });
      expect(document.activeElement).toBe(chip);

      await fireEvent.keyDown(chip, { key: 'F10', shiftKey: true });
      expect(screen.queryByTestId('workspace-dock-menu')).toBeNull();
      // Enter is not taken by the dock, so the browser activates the chip's button.
      expect(await fireEvent.keyDown(chip, { key: 'Enter' })).toBe(true);
      expect(chip.tagName).toBe('BUTTON');
    });

    it('offers the agent menu and opens running work', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const dock = launcher({ pins: ['agent:bob'] });
      render(WorkspaceDock, { windows: [], manager, launcher: dock });

      await fireEvent.contextMenu(screen.getByTestId('workspace-dock-agent-bob'));
      const menu = await screen.findByTestId('workspace-dock-menu');
      expect([...menu.querySelectorAll('[data-dock-menu]')].map((item) => item.textContent?.trim()))
        .toEqual(['Open main chat', 'New topic chat', 'Show running work', 'Remove from Dock']);
      await fireEvent.click(menu.querySelector('[data-dock-menu="work"]')!);
      expect(dock.showRunningWork).toHaveBeenCalledWith(dock.agents[1]);

      await fireEvent.contextMenu(screen.getByTestId('workspace-dock-agent-ada'));
      const second = await screen.findByTestId('workspace-dock-menu');
      expect(second.querySelector('[data-dock-menu="work"]')).toBeDisabled();
      await fireEvent.click(second.querySelector('[data-dock-menu="pin"]')!);
      expect(dock.setPinned).toHaveBeenCalledWith('agent:ada', true);
    });

    it('keeps a focused main chat open from the agent menu and closes it there', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'agent', entityId: 'ada', title: 'Ada', canonicalHref: '/chat/agent/ada' });
      const windowKey = get(manager)[0].key;
      const { rerender } = render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher() });

      await fireEvent.contextMenu(screen.getByTestId('workspace-dock-agent-ada'));
      const menu = await screen.findByTestId('workspace-dock-menu');
      expect([...menu.querySelectorAll('[data-dock-menu]')].map((item) => item.textContent?.trim()))
        .toEqual(['Open main chat', 'New topic chat', 'Show running work', 'Keep in Dock', 'Close']);
      await fireEvent.click(menu.querySelector('[data-dock-menu="open"]')!);
      expect(get(manager).find((window) => window.key === windowKey)?.minimized).toBe(false);

      await rerender({ windows: get(manager), manager, launcher: launcher() });
      await fireEvent.contextMenu(screen.getByTestId('workspace-dock-agent-ada'));
      await fireEvent.click((await screen.findByTestId('workspace-dock-menu')).querySelector('[data-dock-menu="close"]')!);
      await waitFor(() => expect(get(manager)).toHaveLength(0));
    });

    it("shows a main chat opened by its conversation on the agent's tile only, and a topic chat as a window", async () => {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'conversation', entityId: 'main-ada', title: 'Ada', agentId: 'ada', canonicalHref: '/chat/main-ada' });
      manager.open({ kind: 'conversation', entityId: 'topic-ada', title: 'Release notes', agentId: 'ada', canonicalHref: '/chat/topic-ada' });
      const mainKey = get(manager).find((window) => window.entityId === 'main-ada')!.key;
      render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher() });

      expect(screen.queryByTestId(`workspace-dock-restore-${mainKey}`)).toBeNull();
      expect(screen.getByTestId('workspace-dock-restore-conversation:topic-ada')).toBeInTheDocument();
      const tile = screen.getByTestId('workspace-dock-agent-ada');
      expect(tile.querySelector('.dock-ind')).not.toBeNull();
      expect(manager.focusedTopVisibleKey()).not.toBe(mainKey);
      await fireEvent.click(tile);
      expect(manager.focusedTopVisibleKey()).toBe(mainKey);
    });

    it('closes a kind stack on a second press of its trigger, which stays closed, and on Escape', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      render(WorkspaceDock, { windows: [], manager, launcher: launcher({ caps: { agents: 1, apps: 5, projects: 3 } }) });
      const stack = screen.getByTestId('workspace-dock-more-agent');

      await fireEvent.click(stack);
      await screen.findByTestId('workspace-dock-more-panel');
      // A real press is pointerdown then click on the trigger.
      await fireEvent.pointerDown(stack);
      await fireEvent.click(stack);
      await waitFor(() => expect(screen.queryByTestId('workspace-dock-more-panel')).toBeNull());
      expect(stack).toHaveAttribute('aria-expanded', 'false');

      await fireEvent.click(stack);
      await screen.findByTestId('workspace-dock-more-panel');
      await fireEvent.keyDown(window, { key: 'Escape' });
      await waitFor(() => expect(screen.queryByTestId('workspace-dock-more-panel')).toBeNull());
    });

    it("treats an app's window as the app's own, however it was opened and whichever revision it shows", async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const notes = { ...app('notes', 'Notes'), entry: { kind: 'deliverable', id: 'dlv_lineage', title: null } } as PackageConfigurationSummary;
      const opened = launcher({ apps: [{ key: 'app:notes', app: notes, lastActivity: 100 }] });
      const dock = () => opened;
      // A window opened by a link chip, Starred or Cmd+K shows the newest revision, not the entry id.
      manager.open({ kind: 'deliverable', entityId: 'dlv_revision_2', title: 'Notes', canonicalHref: '/library/deliverable/dlv_revision_2' });
      const key = get(manager)[0].key;
      const { rerender } = render(WorkspaceDock, { windows: get(manager), manager, launcher: dock() });
      expect(screen.getByTestId('workspace-dock-app-notes').querySelector('[data-testid^="dock-"]')).toBeNull();

      // Its document reports the app it belongs to once loaded; from then on the app tile alone shows the window.
      manager.updateMetadata(key, { appConfigurationId: 'notes' });
      await rerender({ windows: get(manager), manager, launcher: dock() });
      expect(screen.getByTestId('workspace-dock-app-notes').querySelector('[data-testid="dock-focus-indicator"]')).not.toBeNull();
      expect(screen.queryByTestId(`workspace-dock-restore-${key}`)).toBeNull();

      await fireEvent.click(screen.getByTestId('workspace-dock-app-notes'));
      expect(get(manager).find((window) => window.key === key)?.minimized).toBe(true);
      await rerender({ windows: get(manager), manager, launcher: dock() });
      expect(screen.getByTestId('workspace-dock-app-notes').querySelector('[data-testid="dock-open-indicator"]')).not.toBeNull();

      await fireEvent.click(screen.getByTestId('workspace-dock-app-notes'));
      expect(get(manager).find((window) => window.key === key)?.minimized).toBe(false);
      expect(opened.openApp).not.toHaveBeenCalled();
    });

    const notesApp = { ...app('notes', 'Notes'), entry: { kind: 'deliverable', id: 'dlv_notes', title: null } } as PackageConfigurationSummary;
    const openDocument = (manager: WorkspaceManager, id: string, title: string) => {
      manager.open({ kind: 'deliverable', entityId: id, title, canonicalHref: `/library/deliverable/${id}` });
      return `deliverable:${id}`;
    };

    it('gives a plain document and a second window of an open app their own tiles', () => {
      const manager = new WorkspaceManager('desktop', safe);
      const first = openDocument(manager, 'dlv_older', 'Notes, last week');
      manager.updateMetadata(first, { appConfigurationId: 'notes' });
      const second = openDocument(manager, 'dlv_notes', 'Notes');
      const plain = openDocument(manager, 'dlv_report', 'Report');
      render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher({ apps: [{ key: 'app:notes', app: notesApp, lastActivity: 1 }] }) });

      expect(dockKeys()).toEqual(['agent:ada', 'agent:bob', 'app:notes', `win:${first}`, `win:${plain}`, 'dashboard']);
      expect(screen.queryByTestId(`workspace-dock-restore-${second}`)).toBeNull();
    });

    it("gives the window switcher an app's window as the app and a plain document as a document", () => {
      const manager = new WorkspaceManager('desktop', safe);
      openDocument(manager, 'dlv_notes', 'Notes, 27 December');
      openDocument(manager, 'dlv_report', 'Report');
      const { component } = render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher({ apps: [{ key: 'app:notes', app: notesApp, lastActivity: 1 }] }) });
      const [notes, report] = ['dlv_notes', 'dlv_report'].map((id) => component.switcherTile(get(manager).find((window) => window.entityId === id)!));

      expect(notes).toMatchObject({ title: 'Notes', meta: 'App', face: { shape: 'app', app: { id: 'notes' } } });
      expect(report).toMatchObject({ title: 'Report', meta: 'Document', face: { shape: 'page', app: null } });
    });

    it("shows an app's window as an app before the app list has loaded, and hands it to the app tile after", async () => {
      const saved = new WorkspaceManager('desktop', safe);
      const opened = openDocument(saved, 'dlv_notes', 'Notes');
      const plain = openDocument(saved, 'dlv_report', 'Report');
      saved.updateMetadata(opened, { appConfigurationId: 'notes' });
      // After a reload only the saved windows are known: the list of apps is still on its way.
      const manager = new WorkspaceManager('desktop', safe);
      manager.hydrate(serializeWorkspaceWindows(saved.snapshot()));
      const { component, rerender } = render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher({ apps: [] }) });
      const shape = (key: string) => screen.getByTestId(`workspace-dock-restore-${key}`).querySelector('[data-dock-shape]')?.getAttribute('data-dock-shape');
      const switcher = (key: string) => component.switcherTile(get(manager).find((window) => window.key === key)!);

      expect(shape(opened)).toBe('app');
      expect(switcher(opened)).toMatchObject({ title: 'Notes', meta: 'App', face: { shape: 'app' } });
      expect(shape(plain)).toBe('page');
      expect(switcher(plain)).toMatchObject({ meta: 'Document', face: { shape: 'page' } });

      // The window's document reports its icon before the list is there: the tile shows it.
      manager.updateMetadata(opened, { icon: { kind: 'image', url: '/api/v1/deliverables/dlv_notes/icon' } });
      await rerender({ windows: get(manager), manager, launcher: launcher({ apps: [] }) });
      expect(shape(opened)).toBe('app');
      expect(screen.getByTestId(`workspace-dock-restore-${opened}`).querySelector('img')).toHaveAttribute('src', expect.stringContaining('/deliverables/dlv_notes/icon'));

      await rerender({ windows: get(manager), manager, launcher: launcher({ apps: [{ key: 'app:notes', app: notesApp, lastActivity: 1 }] }) });
      expect(await screen.findByTestId('workspace-dock-app-notes')).toBeInTheDocument();
      expect(screen.queryByTestId(`workspace-dock-restore-${opened}`)).toBeNull();
    });

    it('keeps calling the own tile of a second app window a document in the dock', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const first = openDocument(manager, 'dlv_older', 'Notes, last week');
      manager.updateMetadata(first, { appConfigurationId: 'notes' });
      openDocument(manager, 'dlv_notes', 'Notes');
      render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher({ apps: [{ key: 'app:notes', app: notesApp, lastActivity: 1 }] }) });

      await fireEvent.pointerEnter(screen.getByTestId(`workspace-dock-restore-${first}`));
      expect(await screen.findByTestId('workspace-dock-preview', {}, { timeout: 3000 })).toHaveTextContent('Document');
    });

    it('takes an app out of the stack while it is open, also while the dock is in use', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const dock = launcher({
        apps: [{ key: 'app:files', app: app('files', 'Files'), lastActivity: 200 }, { key: 'app:notes', app: notesApp, lastActivity: 100 }],
        caps: { agents: 4, apps: 1, projects: 3 },
      });
      const { rerender } = render(WorkspaceDock, { windows: [], manager, launcher: dock });
      expect(screen.queryByTestId('workspace-dock-app-notes')).toBeNull();

      await fireEvent.pointerEnter(screen.getByTestId('workspace-dock'));
      const key = openDocument(manager, 'dlv_notes', 'Notes');
      manager.minimize(key);
      await rerender({ windows: get(manager), manager, launcher: dock });

      const tile = await screen.findByTestId('workspace-dock-app-notes');
      expect(screen.queryByTestId(`workspace-dock-restore-${key}`)).toBeNull();
      await fireEvent.click(tile);
      expect(get(manager)[0].minimized).toBe(false);
    });

    it('keeps a window left minimized with its app after a reload', async () => {
      const saved = new WorkspaceManager('desktop', safe);
      const key = openDocument(saved, 'dlv_newer', 'Notes');
      saved.updateMetadata(key, { appConfigurationId: 'notes' });
      saved.minimize(key);
      // A minimized window's document is not mounted after a reload, so nothing reports the app again.
      const manager = new WorkspaceManager('desktop', safe);
      manager.hydrate(serializeWorkspaceWindows(saved.snapshot()));
      render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher({ apps: [{ key: 'app:notes', app: notesApp, lastActivity: 1 }] }) });

      expect(screen.queryByTestId(`workspace-dock-restore-${key}`)).toBeNull();
      await fireEvent.click(screen.getByTestId('workspace-dock-app-notes'));
      expect(get(manager)[0].minimized).toBe(false);
    });

    it("offers the window's actions on the app tile, down to closing it", async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const key = openDocument(manager, 'dlv_notes', 'Notes');
      manager.minimize(key);
      render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher({ apps: [{ key: 'app:notes', app: notesApp, lastActivity: 1 }] }) });
      const menuItem = async (id: string) => {
        await fireEvent.contextMenu(screen.getByTestId('workspace-dock-app-notes'));
        return (await screen.findByTestId('workspace-dock-menu')).querySelector<HTMLElement>(`[data-dock-menu="${id}"]`)!;
      };

      await fireEvent.contextMenu(screen.getByTestId('workspace-dock-app-notes'));
      const menu = await screen.findByTestId('workspace-dock-menu');
      expect([...menu.querySelectorAll('[data-dock-menu]')].map((item) => item.textContent?.trim()))
        .toEqual(['Open', 'Open full page', 'Keep in Dock', 'Close']);

      goto.mockClear();
      await fireEvent.click(menu.querySelector('[data-dock-menu="full"]')!);
      expect(goto).toHaveBeenCalledWith('/library/deliverable/dlv_notes');
      await fireEvent.click(await menuItem('open'));
      expect(get(manager)[0].minimized).toBe(false);
      await fireEvent.click(await menuItem('close'));
      await waitFor(() => expect(get(manager)).toHaveLength(0));
    });

    it('lists the hidden agents in the stack and keeps one from there', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const dock = launcher({ caps: { agents: 1, apps: 5, projects: 3 } });
      render(WorkspaceDock, { windows: [], manager, launcher: dock });

      await fireEvent.click(screen.getByTestId('workspace-dock-more-agent'));
      const panel = await screen.findByTestId('workspace-dock-more-panel');
      expect([...panel.querySelectorAll('[data-testid^="workspace-dock-more-row-"]')].map((row) => [row.getAttribute('data-testid'), row.getAttribute('data-pinned')]))
        .toEqual([['workspace-dock-more-row-agent:bob', 'false']]);
      await fireEvent.click(screen.getByTestId('workspace-dock-more-pin-agent:bob'));
      expect(dock.setPinned).toHaveBeenCalledWith('agent:bob', true);
    });

    it('keeps a row in the open list after it is kept, now with its Remove button', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const caps = { agents: 1, apps: 5, projects: 3 };
      const { rerender } = render(WorkspaceDock, { windows: [], manager, launcher: launcher({ caps }) });

      await fireEvent.click(screen.getByTestId('workspace-dock-more-agent'));
      await fireEvent.click(await screen.findByTestId('workspace-dock-more-pin-agent:bob'));
      await rerender({ windows: [], manager, launcher: launcher({ caps, pins: ['agent:bob'] }) });

      const row = await screen.findByTestId('workspace-dock-more-row-agent:bob');
      expect(row).toHaveAttribute('data-pinned', 'true');
      expect(screen.getByTestId('workspace-dock-more-pin-agent:bob')).toHaveAccessibleName('Remove Bob from Dock');
    });

    it('searches a long stack with accents ignored, and returns focus to the stack on Escape', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      const apps = ['Alfa', 'Beta', 'Gama', 'Delta', 'Epsilon', 'Zeta', 'Můj den'].map((title, index) => ({
        key: `app:${index}`, app: app(String(index), title), lastActivity: 100 - index,
      }));
      const dock = launcher({ apps, caps: { agents: 4, apps: 0, projects: 3 } });
      render(WorkspaceDock, { windows: [], manager, launcher: dock });

      const stack = screen.getByTestId('workspace-dock-more-app');
      stack.focus();
      await fireEvent.click(stack);
      const search = await screen.findByTestId('workspace-dock-more-search');
      await waitFor(() => expect(document.activeElement).toBe(search));
      await fireEvent.input(search, { target: { value: 'muj' } });
      expect([...screen.getByTestId('workspace-dock-more-panel').querySelectorAll('[data-testid^="workspace-dock-more-row-"]')]
        .map((row) => row.getAttribute('data-testid'))).toEqual(['workspace-dock-more-row-app:6']);

      await fireEvent.keyDown(search, { key: 'Escape' });
      await waitFor(() => expect(screen.queryByTestId('workspace-dock-more-panel')).toBeNull());
      expect(document.activeElement).toBe(stack);
    });

    it('returns focus to the item whose menu was opened by a right click from elsewhere', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      render(WorkspaceDock, { windows: [], manager, launcher: launcher() });
      const elsewhere = document.createElement('textarea');
      document.body.append(elsewhere);
      elsewhere.focus();

      await fireEvent.contextMenu(screen.getByTestId('workspace-dock-agent-bob'));
      const menu = await screen.findByTestId('workspace-dock-menu');
      await fireEvent.keyDown(menu, { key: 'Escape' });
      await waitFor(() => expect(screen.queryByTestId('workspace-dock-menu')).toBeNull());
      expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-agent-bob'));
      elsewhere.remove();
    });

    it('keeps the tab stop on an enabled item when the last window closes', async () => {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'task', entityId: 'task-1', title: 'Task', canonicalHref: '/tasks/task-1' });
      const { rerender } = render(WorkspaceDock, { windows: get(manager), manager, launcher: launcher() });
      screen.getByTestId('workspace-dock-dashboard').focus();

      // Show dashboard becomes disabled once nothing is open.
      manager.close('task:task-1');
      await rerender({ windows: get(manager), manager, launcher: launcher() });
      await waitFor(() => {
        const stops = [...screen.getByTestId('workspace-dock').querySelectorAll('button[tabindex="0"]')];
        expect(stops.map((button) => button.getAttribute('data-dock-key'))).toEqual(['app:notes']);
      });
    });

    it('opens the item menu on a touch long-press without activating the item', async () => {
      vi.useFakeTimers();
      try {
        const manager = new WorkspaceManager('desktop', safe);
        const dock = launcher();
        render(WorkspaceDock, { windows: [], manager, launcher: dock });
        const ada = screen.getByTestId('workspace-dock-agent-ada');

        await fireEvent.pointerDown(ada, { pointerId: 3, pointerType: 'touch', clientX: 10, clientY: 10 });
        await vi.advanceTimersByTimeAsync(500);
        await fireEvent.pointerUp(ada, { pointerId: 3, pointerType: 'touch', clientX: 10, clientY: 10 });
        await fireEvent.click(ada);
        expect(screen.getByTestId('workspace-dock-menu')).toBeInTheDocument();
        expect(dock.openAgent).not.toHaveBeenCalled();

        // A press that moves is a scroll or drag, not a long-press.
        await fireEvent.keyDown(screen.getByTestId('workspace-dock-menu'), { key: 'Escape' });
        await fireEvent.pointerDown(ada, { pointerId: 4, pointerType: 'touch', clientX: 10, clientY: 10 });
        await fireEvent.pointerMove(ada, { pointerId: 4, pointerType: 'touch', clientX: 40, clientY: 10 });
        await vi.advanceTimersByTimeAsync(600);
        expect(screen.queryByTestId('workspace-dock-menu')).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    });
  });

  it('hands focus to the neighbouring item when the focused window closes', async () => {
    const manager = managerWithTwoWindows();
    const { rerender } = render(WorkspaceDock, { windows: get(manager), manager });
    screen.getByTestId('workspace-dock-restore-task:task-1').focus();

    manager.close('task:task-1');
    await rerender({ windows: get(manager), manager });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('workspace-dock-dashboard')));
  });
});
