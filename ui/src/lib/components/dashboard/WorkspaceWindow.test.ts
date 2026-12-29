import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { get } from 'svelte/store';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { WorkspaceManager } from '$lib/dashboard/workspace';
import WorkspaceWindowFixture from './WorkspaceWindow.test-fixture.svelte';
import WorkspaceWindowHostedFixture from './WorkspaceWindowHosted.test-fixture.svelte';

const safe = { x: 100, y: 50, width: 1000, height: 700 };

describe('WorkspaceWindow pointer controls', () => {
  beforeAll(() => {
    Object.defineProperty(HTMLElement.prototype, 'setPointerCapture', {
      configurable: true,
      value: vi.fn(),
    });
    Object.defineProperty(HTMLElement.prototype, 'releasePointerCapture', {
      configurable: true,
      value: vi.fn(),
    });
    Object.defineProperty(HTMLElement.prototype, 'hasPointerCapture', {
      configurable: true,
      value: () => true,
    });
  });

  function setup() {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({
      kind: 'conversation',
      entityId: 'conversation-1',
      title: 'Conversation',
      canonicalHref: '/chat/conversation-1',
    });
    // A window opens at the full safe height; leave it room to be dragged up and down.
    const key = get(manager)[0].key;
    manager.resize(key, 688, 500);
    manager.move(key, get(manager)[0].rect.x, safe.y + 70);
    const windowState = get(manager)[0];
    const component = render(WorkspaceWindowFixture, { window: windowState, manager });
    return { manager, windowState, component };
  }

  it.each(['mouse', 'touch'])('drags with %s pointer capture and keeps page scroll unchanged', async (pointerType) => {
    const { manager, windowState } = setup();
    const handle = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
    const pageScroll = window.scrollY;
    await fireEvent.pointerDown(handle, {
      pointerId: 7, pointerType, button: 0, clientX: 300, clientY: 200,
    });
    await fireEvent.pointerMove(handle, {
      pointerId: 7, pointerType, clientX: 360, clientY: 240,
    });
    await fireEvent.pointerUp(handle, { pointerId: 7, pointerType });
    expect(get(manager)[0].rect.x).toBe(windowState.rect.x + 60);
    expect(get(manager)[0].rect.y).toBe(windowState.rect.y + 40);
    expect(HTMLElement.prototype.setPointerCapture).toHaveBeenCalledWith(7);
    expect(window.scrollY).toBe(pageScroll);
  });

  it.each(['up', 'cancel', 'blur', 'lostcapture'] as const)(
    'flushes final pending movement on %s and releases capture without reentrant commit', async (ending) => {
      const frames = new Map<number, FrameRequestCallback>();
      const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
        frames.set(1, callback);
        return 1;
      });
      const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation((id) => { frames.delete(id); });
      try {
        const { manager, windowState } = setup();
        const handle = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
        const panel = screen.getByTestId(`workspace-window-${windowState.key}`);
        const preview = vi.spyOn(manager, 'finishInteraction');
        await fireEvent.pointerDown(handle, { pointerId: 17, button: 0, clientX: 400, clientY: 200 });
        const publication = vi.fn();
        const stop = manager.subscribe(publication);
        publication.mockClear();
        await fireEvent.pointerMove(handle, { pointerId: 17, clientX: 420, clientY: 210 });
        await fireEvent.pointerMove(handle, { pointerId: 17, clientX: 460, clientY: 240 });
        expect(raf).toHaveBeenCalledTimes(1);
        expect(publication).not.toHaveBeenCalled();
        expect(panel).toHaveStyle({ left: `${windowState.rect.x}px` });
        const release = vi.spyOn(HTMLElement.prototype, 'releasePointerCapture').mockImplementation(() => {
          handle.dispatchEvent(new PointerEvent('lostpointercapture', { pointerId: 17, bubbles: true }));
        });
        if (ending === 'up') await fireEvent.pointerUp(handle, { pointerId: 17 });
        if (ending === 'cancel') await fireEvent.pointerCancel(handle, { pointerId: 17 });
        if (ending === 'blur') await fireEvent(window, new Event('blur'));
        if (ending === 'lostcapture') await fireEvent(handle, new PointerEvent('lostpointercapture', { pointerId: 17 }));
        expect(get(manager)[0].rect.x).toBe(windowState.rect.x + 60);
        expect(get(manager)[0].rect.y).toBe(windowState.rect.y + 40);
        expect(publication).toHaveBeenCalledTimes(1);
        expect(preview).toHaveBeenCalledTimes(1);
        expect(frames.size).toBe(0);
        expect(panel).toHaveAttribute('data-interacting', 'false');
        release.mockRestore();
        stop();
      } finally {
        raf.mockRestore();
        cancel.mockRestore();
      }
    },
  );

  it('paints one coalesced preview frame without publication and reconciles safe bounds', async () => {
    let queued: FrameRequestCallback | undefined;
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
      queued = callback;
      return 23;
    });
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});
    try {
      const { manager, windowState } = setup();
      const handle = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
      const panel = screen.getByTestId(`workspace-window-${windowState.key}`);
      await fireEvent.pointerDown(handle, { pointerId: 21, button: 0, clientX: 400, clientY: 200 });
      const publication = vi.fn();
      const stop = manager.subscribe(publication);
      publication.mockClear();
      await fireEvent.pointerMove(handle, { pointerId: 21, clientX: 430, clientY: 220 });
      await fireEvent.pointerMove(handle, { pointerId: 21, clientX: 450, clientY: 230 });
      expect(raf).toHaveBeenCalledTimes(1);
      queued!(0);
      await tick();
      expect(panel).toHaveStyle({ left: `${windowState.rect.x + 50}px`, top: `${windowState.rect.y + 30}px` });
      expect(publication).not.toHaveBeenCalled();
      manager.setSafeRect({ x: 100, y: 50, width: 400, height: 350 });
      await tick();
      publication.mockClear();
      queued!(1);
      await tick();
      expect(panel).toHaveStyle({ left: '100px', top: '50px', width: '400px', height: '350px' });
      expect(publication).not.toHaveBeenCalled();
      await fireEvent.pointerUp(handle, { pointerId: 21 });
      expect(publication).toHaveBeenCalledTimes(1);
      stop();
    } finally {
      raf.mockRestore();
      cancel.mockRestore();
    }
  });

  it.each(['unmount', 'minimize', 'close'] as const)('abandons pending frames on %s', async (action) => {
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockReturnValue(19);
    const cancel = vi.spyOn(window, 'cancelAnimationFrame');
    try {
      const { manager, windowState, component } = setup();
      const handle = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
      await fireEvent.pointerDown(handle, { pointerId: 18, button: 0, clientX: 400, clientY: 200 });
      await fireEvent.pointerMove(handle, { pointerId: 18, clientX: 450, clientY: 230 });
      const finish = vi.spyOn(manager, 'finishInteraction');
      if (action === 'unmount') component.unmount();
      if (action === 'minimize') manager.minimize(windowState.key);
      if (action === 'close') await manager.close(windowState.key);
      await waitFor(() => expect(cancel).toHaveBeenCalledWith(19));
      expect(finish).not.toHaveBeenCalled();
      if (action !== 'close') expect(get(manager)[0].rect).toEqual(windowState.rect);
      else expect(get(manager)).toHaveLength(0);
    } finally {
      raf.mockRestore();
      cancel.mockRestore();
    }
  });

  it('resizes through a border-corner handle without covering window content', async () => {
    const { manager, windowState } = setup();
    const windowElement = screen.getByTestId(`workspace-window-${windowState.key}`);
    const grip = screen.getByTestId(`workspace-window-resize-${windowState.key}`);
    expect(grip).toHaveClass('h-6', 'w-6');
    expect(grip).toHaveStyle({ minWidth: '24px', minHeight: '24px' });
    await fireEvent.pointerDown(grip, {
      pointerId: 9, pointerType: 'mouse', button: 0, clientX: 900, clientY: 600,
    });
    expect(windowElement).toHaveAttribute('data-interacting', 'true');
    await fireEvent.pointerMove(grip, {
      pointerId: 9, pointerType: 'mouse', clientX: -1000, clientY: -1000,
    });
    await fireEvent.pointerUp(grip, { pointerId: 9, pointerType: 'mouse' });
    expect(windowElement).toHaveAttribute('data-interacting', 'false');
    expect(get(manager)[0].rect).toMatchObject({ width: 360, height: 320 });
  });

  it('raises z-order without stealing focus from interactive child content', async () => {
    setup();
    const input = screen.getByTestId('workspace-child-state');
    await fireEvent.pointerDown(input, { pointerId: 11, pointerType: 'mouse', button: 0 });
    input.focus();
    await waitFor(() => expect(document.activeElement).toBe(input));
    await Promise.resolve();
    expect(document.activeElement).toBe(input);
  });

  it('minimizes through the window control', async () => {
    const { manager, windowState } = setup();
    await fireEvent.click(screen.getByTestId(`workspace-window-minimize-${windowState.key}`));
    expect(get(manager)[0].minimized).toBe(true);
  });

  it('preserves child identity and paints an opaque transform-only restore', async () => {
    const { manager, windowState } = setup();
    const windowElement = screen.getByTestId(`workspace-window-${windowState.key}`);
    const child = screen.getByTestId('workspace-child-state');

    manager.minimize(windowState.key);
    await waitFor(() => expect(windowElement).toHaveAttribute('data-minimized', 'true'));
    manager.restore(windowState.key);

    await waitFor(() => {
      expect(windowElement).toHaveAttribute('data-minimized', 'false');
      expect(windowElement).toHaveAttribute('data-restoring', 'true');
    });
    expect(screen.getByTestId('workspace-child-state')).toBe(child);
    expect(windowElement).toHaveStyle({ visibility: 'visible' });
    expect(windowElement).toHaveAttribute('data-restoring', 'true');

    const animationEnd = new Event('animationend', { bubbles: true });
    Object.defineProperty(animationEnd, 'animationName', { value: 'workspace-window-restore' });
    windowElement.dispatchEvent(animationEnd);
    await waitFor(() => expect(windowElement).toHaveAttribute('data-restoring', 'false'));
    expect(screen.getByTestId('workspace-child-state')).toBe(child);
  });

  it('keeps a briefly minimized body and unmounts one left minimized', async () => {
    vi.useFakeTimers();
    try {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Conversation', canonicalHref: '/chat/conversation-1' });
      const windowState = get(manager)[0];
      render(WorkspaceWindowFixture, { window: windowState, manager, parkWhenMinimized: true });
      const child = screen.getByTestId('workspace-child-state');

      manager.minimize(windowState.key);
      await tick();
      await vi.advanceTimersByTimeAsync(10_000);
      manager.restore(windowState.key);
      await tick();
      expect(screen.getByTestId('workspace-child-state')).toBe(child);

      manager.minimize(windowState.key);
      await tick();
      await vi.advanceTimersByTimeAsync(29_000);
      expect(screen.getByTestId('workspace-child-state')).toBe(child);
      await vi.advanceTimersByTimeAsync(1_000);
      expect(screen.queryByTestId('workspace-child-state')).toBeNull();

      manager.restore(windowState.key);
      await tick();
      expect(screen.getByTestId('workspace-child-state')).not.toBe(child);
    } finally {
      vi.useRealTimers();
    }
  });

  it('releases minimized bodies as soon as the page goes to the background and keeps shown ones', async () => {
    let hidden = false;
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => (hidden ? 'hidden' : 'visible'));
    try {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Shown', canonicalHref: '/chat/conversation-1' });
      manager.open({ kind: 'deliverable', entityId: 'dlv_1', title: 'Minimized', canonicalHref: '/d/dlv_1' });
      const [shown, minimized] = get(manager);
      const shownView = render(WorkspaceWindowFixture, { window: shown, manager, parkWhenMinimized: true });
      const minimizedView = render(WorkspaceWindowFixture, { window: minimized, manager, parkWhenMinimized: true });
      manager.minimize(minimized.key);
      await minimizedView.rerender({ window: get(manager)[1], manager, parkWhenMinimized: true });
      const shownBody = () => within(shownView.container).queryByTestId('workspace-child-state');
      const minimizedBody = () => within(minimizedView.container).queryByTestId('workspace-child-state');
      expect(shownBody()).not.toBeNull();
      expect(minimizedBody()).not.toBeNull();

      hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
      await tick();
      expect(shownBody()).not.toBeNull();
      expect(minimizedBody()).toBeNull();

      hidden = false;
      document.dispatchEvent(new Event('visibilitychange'));
      await tick();
      expect(shownBody()).not.toBeNull();
      expect(minimizedBody()).toBeNull();
    } finally {
      visibility.mockRestore();
    }
  });

  it('keeps a minimized body while its content vetoes parking', async () => {
    vi.useFakeTimers();
    try {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Conversation', canonicalHref: '/chat/conversation-1' });
      const windowState = get(manager)[0];
      let busy = true;
      render(WorkspaceWindowFixture, { window: windowState, manager, parkWhenMinimized: true, canPark: () => !busy });

      manager.minimize(windowState.key);
      await tick();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(screen.getByTestId('workspace-child-state')).toBeInTheDocument();
      busy = false;
      await vi.advanceTimersByTimeAsync(30_000);
      expect(screen.queryByTestId('workspace-child-state')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('mounts a window restored minimized that holds unsent work, then parks it after the delay', async () => {
    vi.useFakeTimers();
    try {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Conversation', canonicalHref: '/chat/conversation-1' });
      const key = get(manager)[0].key;
      manager.minimize(key);
      render(WorkspaceWindowFixture, {
        window: get(manager)[0], manager, parkWhenMinimized: true, holdsUnsentWork: () => Promise.resolve(true),
      });

      await vi.advanceTimersByTimeAsync(0);
      expect(screen.getByTestId('workspace-child-state')).toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(30_000);
      expect(screen.queryByTestId('workspace-child-state')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('mounts a window restored minimized when its unsent work cannot be checked', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Conversation', canonicalHref: '/chat/conversation-1' });
    manager.minimize(get(manager)[0].key);
    render(WorkspaceWindowFixture, {
      window: get(manager)[0], manager, parkWhenMinimized: true, holdsUnsentWork: () => Promise.reject(new Error('storage lost')),
    });

    expect(await screen.findByTestId('workspace-child-state')).toBeInTheDocument();
  });

  it('mounts a parked window when a send was queued for it while it was parked and the network returns', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Conversation', canonicalHref: '/chat/conversation-1' });
    manager.minimize(get(manager)[0].key);
    let queued = false;
    render(WorkspaceWindowFixture, {
      window: get(manager)[0], manager, parkWhenMinimized: true, holdsUnsentWork: () => Promise.resolve(queued),
    });
    await tick();
    await Promise.resolve();
    expect(screen.queryByTestId('workspace-child-state')).toBeNull();

    queued = true;
    window.dispatchEvent(new Event('online'));

    expect(await screen.findByTestId('workspace-child-state')).toBeInTheDocument();
  });

  it('loads a window restored minimized without unsent work only when it is restored', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Conversation', canonicalHref: '/chat/conversation-1' });
    const key = get(manager)[0].key;
    manager.minimize(key);
    render(WorkspaceWindowFixture, {
      window: get(manager)[0], manager, parkWhenMinimized: true, holdsUnsentWork: () => Promise.resolve(false),
    });

    await tick();
    await Promise.resolve();
    expect(screen.queryByTestId('workspace-child-state')).toBeNull();
    manager.restore(key);
    expect(await screen.findByTestId('workspace-child-state')).toBeInTheDocument();
  });

  it('keeps a minimized body that holds text typed into a form field', async () => {
    vi.useFakeTimers();
    try {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'conversation', entityId: 'conversation-1', title: 'Conversation', canonicalHref: '/chat/conversation-1' });
      const windowState = get(manager)[0];
      render(WorkspaceWindowFixture, { window: windowState, manager, parkWhenMinimized: true });
      const field = screen.getByTestId('workspace-child-state') as HTMLInputElement;
      await fireEvent.input(field, { target: { value: 'unsent answer' } });

      manager.minimize(windowState.key);
      await tick();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(screen.getByTestId('workspace-child-state')).toBe(field);

      // A cleared field (for example after its form was submitted) holds nothing.
      await fireEvent.input(field, { target: { value: '' } });
      await vi.advanceTimersByTimeAsync(30_000);
      expect(screen.queryByTestId('workspace-child-state')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps a rapid restore then minimize hidden', async () => {
    const { manager, windowState } = setup();
    const windowElement = screen.getByTestId(`workspace-window-${windowState.key}`);

    manager.minimize(windowState.key);
    await waitFor(() => expect(windowElement).toHaveAttribute('data-minimized', 'true'));
    manager.restore(windowState.key);
    await waitFor(() => expect(windowElement).toHaveAttribute('data-restoring', 'true'));
    manager.minimize(windowState.key);

    await waitFor(() => {
      expect(windowElement).toHaveAttribute('data-minimized', 'true');
      expect(windowElement).toHaveAttribute('data-opening', 'false');
      expect(windowElement).toHaveAttribute('data-restoring', 'false');
    });
    await waitFor(() => expect(windowElement).toHaveAttribute('data-dormant', 'true'));
  });

  it('moves keyboard focus past a minimized window in the direction it travels', async () => {
    const { manager, windowState } = setup();
    const before = document.createElement('button');
    const after = document.createElement('button');
    document.body.prepend(before);
    document.body.append(after);
    try {
      manager.minimize(windowState.key);
      await tick();
      const inside = screen.getByTestId(`workspace-window-close-${windowState.key}`);

      before.focus();
      inside.focus();
      expect(document.activeElement).toBe(after);

      after.focus();
      inside.focus();
      expect(document.activeElement).toBe(before);

      manager.restore(windowState.key);
      await tick();
      inside.focus();
      expect(document.activeElement).toBe(inside);
    } finally {
      before.remove();
      after.remove();
    }
  });

  it('ends with plain minimise and close glyphs at the trailing edge', () => {
    const { windowState } = setup();
    const header = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
    const minimize = screen.getByTestId(`workspace-window-minimize-${windowState.key}`);
    const close = screen.getByTestId(`workspace-window-close-${windowState.key}`);

    expect(header.lastElementChild).toBe(minimize.parentElement);
    expect([...minimize.parentElement!.children]).toEqual([minimize, close]);
    for (const control of [minimize, close]) {
      expect(control).toHaveClass('button-glyph', 'h-11', 'w-11');
      expect(control.className).not.toMatch(/\bbg-|border/);
    }
  });

  it('folds the full page and the layout presets into one … menu on a window without a chat', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'deliverable', entityId: 'dlv_menu', title: 'Doc', canonicalHref: '/library/deliverable/dlv_menu' });
    const windowState = get(manager)[0];
    render(WorkspaceWindowFixture, { window: windowState, manager });
    expect(screen.queryByRole('link', { name: 'Open full page' })).not.toBeInTheDocument();

    await fireEvent.click(screen.getByRole('button', { name: 'More window options' }));
    const items = (await screen.findAllByRole('menuitem')).map((item) => item.textContent?.trim());
    expect(items).toEqual(['Open full page', 'Center / default', 'Left 50%', 'Right 50%', 'Maximize', 'Restore']);

    await fireEvent.click(screen.getByRole('menuitem', { name: 'Left 50%' }));
    expect(get(manager)[0].rect.x).toBe(safe.x);
  });

  it('places the conversation inspector control before the window buttons', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({
      kind: 'conversation',
      entityId: 'header-inspector',
      title: 'Conversation',
      canonicalHref: '/chat/header-inspector',
    });
    const windowState = get(manager)[0];
    const onToggleInspector = vi.fn();
    render(WorkspaceWindowFixture, {
      window: windowState,
      manager,
      inspectorExpanded: true,
      inspectorControlsId: 'dashboard-conversation-inspector-header-inspector',
      onToggleInspector,
    });

    const header = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
    const inspector = screen.getByTestId(`workspace-window-inspector-${windowState.key}`);
    const minimize = screen.getByTestId(`workspace-window-minimize-${windowState.key}`);
    expect([...header.children].indexOf(inspector)).toBeLessThan([...header.children].indexOf(minimize.parentElement!));
    expect(inspector).toHaveAttribute('aria-expanded', 'true');
    expect(inspector).toHaveAttribute('aria-controls', 'dashboard-conversation-inspector-header-inspector');
    await fireEvent.click(inspector);
    expect(onToggleInspector).toHaveBeenCalledOnce();
  });

  it('does not render an inspector control without a conversation callback', () => {
    const { windowState } = setup();
    expect(screen.queryByTestId(`workspace-window-inspector-${windowState.key}`)).not.toBeInTheDocument();
  });

  it('applies an edge snap on pointer release', async () => {
    const { manager, windowState } = setup();
    const handle = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
    await fireEvent.pointerDown(handle, {
      pointerId: 12, pointerType: 'mouse', button: 0, clientX: 400, clientY: 200,
    });
    await fireEvent.pointerMove(handle, {
      pointerId: 12, pointerType: 'mouse', clientX: safe.x, clientY: safe.y + 100,
    });
    await fireEvent.pointerUp(handle, { pointerId: 12, pointerType: 'mouse' });
    expect(get(manager)[0].rect).toEqual({
      x: safe.x,
      y: safe.y,
      width: safe.width / 2,
      height: safe.height,
    });
    expect(get(manager)[0].restoreRect).toEqual({
      ...windowState.rect,
      x: safe.x,
      y: safe.y + 20,
    });

    await fireEvent.pointerDown(handle, {
      pointerId: 14, pointerType: 'mouse', button: 0, clientX: 250, clientY: 100,
    });
    await fireEvent.pointerMove(handle, {
      pointerId: 14, pointerType: 'mouse', clientX: 310, clientY: 160,
    });
    await fireEvent.pointerUp(handle, { pointerId: 14, pointerType: 'mouse' });
    expect(get(manager)[0].restoreRect).toBeNull();
    expect(get(manager)[0].rect.width).toBe(windowState.rect.width);
  });

  it.each([['stale', 'Data is out of date. Open live status'], ['error', 'Data could not be loaded. Open live status']] as const)(
    'a document window badges its one sidebar toggle when the data is %s and opens live status from it', async (badge, label) => {
      const manager = new WorkspaceManager('desktop', safe);
      manager.open({ kind: 'deliverable', entityId: 'dlv_1', title: 'Doc', canonicalHref: '/library/deliverable/dlv_1' });
      const windowState = get(manager)[0];
      const onLive = vi.fn();
      const onToggleInspector = vi.fn();
      render(WorkspaceWindowHostedFixture, { window: windowState, manager, badge, onLive, onToggleInspector });
      const toggle = await screen.findByRole('button', { name: label });
      expect(toggle.getAttribute('data-badge')).toBe(badge);
      await fireEvent.click(toggle);
      expect(onLive).toHaveBeenCalledTimes(1);
      expect(onToggleInspector).not.toHaveBeenCalled();
    });

  it('with a data warning the open sidebar still closes from its toggle, the badge staying on it', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'deliverable', entityId: 'dlv_3', title: 'Doc', canonicalHref: '/library/deliverable/dlv_3' });
    const onLive = vi.fn();
    const onToggleInspector = vi.fn();
    render(WorkspaceWindowHostedFixture, {
      window: get(manager)[0], manager, badge: 'stale', onLive, onToggleInspector, inspectorExpanded: true,
    });
    const toggle = await screen.findByRole('button', { name: 'Close document sidebar' });
    expect(toggle.getAttribute('data-badge')).toBe('stale');
    await fireEvent.click(toggle);
    expect(onToggleInspector).toHaveBeenCalledTimes(1);
    expect(onLive).not.toHaveBeenCalled();
  });

  it('a document window without a data warning keeps a plain sidebar toggle', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'deliverable', entityId: 'dlv_2', title: 'Doc', canonicalHref: '/library/deliverable/dlv_2' });
    const onToggleInspector = vi.fn();
    render(WorkspaceWindowHostedFixture, { window: get(manager)[0], manager, badge: null, onLive: vi.fn(), onToggleInspector });
    const toggle = await screen.findByRole('button', { name: 'Open document sidebar' });
    expect(toggle.getAttribute('data-badge')).toBeNull();
    await fireEvent.click(toggle);
    expect(onToggleInspector).toHaveBeenCalledTimes(1);
  });

  it('does not snap when the pointer interaction is cancelled', async () => {
    const { manager, windowState } = setup();
    const handle = screen.getByTestId(`workspace-window-drag-${windowState.key}`);
    await fireEvent.pointerDown(handle, {
      pointerId: 13, pointerType: 'mouse', button: 0, clientX: 400, clientY: 200,
    });
    await fireEvent.pointerMove(handle, {
      pointerId: 13, pointerType: 'mouse', clientX: safe.x + 10, clientY: safe.y + 100,
    });
    await fireEvent.pointerCancel(handle, { pointerId: 13, pointerType: 'mouse' });
    expect(get(manager)[0].restoreRect).toBeNull();
  });
});
