import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WorkspaceManager, type WorkspaceWindowState } from '$lib/dashboard/workspace';
import { WINDOW_SWITCH_EVENT } from '$lib/dashboard/window-switcher';
import WindowSwitcher from './WindowSwitcher.svelte';

function setup(names: string[]) {
  const manager = new WorkspaceManager('desktop', { x: 0, y: 0, width: 1200, height: 800 });
  for (const name of names) manager.open({ kind: 'task', entityId: name, title: name, canonicalHref: `/tasks/${name}` });
  const onFocusDock = vi.fn();
  render(WindowSwitcher, {
    manager,
    tileOf: (window: WorkspaceWindowState) => ({ title: window.title, meta: 'Task', face: { shape: 'task' as const, name: window.title } }),
    onFocusDock,
  });
  return { manager, onFocusDock, front: () => manager.focusedTopVisibleKey()?.replace('task:', '') };
}

const press = (init: KeyboardEventInit = {}) => fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Tab', code: 'Tab', ctrlKey: true, ...init });
const release = () => fireEvent.keyUp(document.activeElement ?? document.body, { key: 'Control' });
const title = () => screen.findByTestId('window-switcher-title');

beforeEach(() => { Element.prototype.scrollIntoView = vi.fn(); });

describe('WindowSwitcher', () => {
  it('toggles the last two windows with a quick press, without showing itself', async () => {
    const { front } = setup(['a', 'b', 'c']);
    await press();
    await release();
    expect(front()).toBe('b');
    await press({ key: '`', code: 'Backquote' });
    await release();
    expect(front()).toBe('c');
    expect(screen.queryByTestId('window-switcher')).toBeNull();
  });

  it('steps by recency while Ctrl is held and names the selected window', async () => {
    const { front } = setup(['a', 'b', 'c']);
    await press();
    expect(await title()).toHaveTextContent('b');
    await press();
    expect(await title()).toHaveTextContent('a');
    await press();
    expect(await title()).toHaveTextContent('c');
    await press({ shiftKey: true });
    expect(await title()).toHaveTextContent('a');
    // Nothing moves until the choice is made.
    expect(front()).toBe('c');
    await release();
    expect(front()).toBe('a');
  });

  it('puts minimized windows last and restores the one that is chosen', async () => {
    const { manager, front } = setup(['a', 'b', 'c']);
    manager.minimize('task:b');
    await press();
    expect(await title()).toHaveTextContent('a');
    await press();
    expect(await title()).toHaveTextContent('b');
    await release();
    expect(front()).toBe('b');
  });

  it('starts at the most recent window when all are minimized', async () => {
    const { manager, front } = setup(['a', 'b']);
    manager.minimize('task:a');
    manager.minimize('task:b');
    await press();
    await release();
    expect(front()).toBe('b');
  });

  it('Escape, or leaving the app, keeps the window in front and gives the focus back', async () => {
    const { front } = setup(['a', 'b']);
    const field = document.body.appendChild(document.createElement('textarea'));
    field.focus();
    await press();
    await title();
    await waitFor(() => expect(document.activeElement).not.toBe(field));
    const pageHandler = vi.fn();
    document.body.addEventListener('keydown', pageHandler);
    await fireEvent.keyDown(document.activeElement!, { key: 'Escape', ctrlKey: true });
    // The page never sees it: Escape would close the window in front.
    await fireEvent.keyDown(document.activeElement!, { key: 'Escape', ctrlKey: true, repeat: true });
    expect(pageHandler).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(field);
    await press();
    await fireEvent.blur(window);
    await release();
    expect(front()).toBe('b');
    field.remove();
  });

  it('reaches the dock with Arrow Down, or directly while no window is open', async () => {
    const { onFocusDock, front } = setup(['a', 'b']);
    await press();
    await title();
    await fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown', ctrlKey: true });
    await release();
    expect(onFocusDock).toHaveBeenCalledTimes(1);
    expect(front()).toBe('b');
  });

  it('leaves Ctrl+Tab to the browser and gives Ctrl+` to the dock without windows', async () => {
    const { onFocusDock } = setup([]);
    expect(await press()).toBe(true);
    expect(onFocusDock).not.toHaveBeenCalled();
    expect(await press({ key: '`', code: 'Backquote' })).toBe(false);
    expect(onFocusDock).toHaveBeenCalledTimes(1);
  });

  it('stays closed under a dialog', async () => {
    const { front, manager, onFocusDock } = setup(['a', 'b']);
    const dialog = document.body.appendChild(document.createElement('div'));
    dialog.setAttribute('data-blocking-overlay', '');
    await press();
    await release();
    expect(front()).toBe('b');
    manager.close('task:a');
    manager.close('task:b');
    await press({ key: '`', code: 'Backquote' });
    expect(onFocusDock).not.toHaveBeenCalled();
    dialog.remove();
  });

  it('follows the keys a sandboxed view passes on', async () => {
    const { front } = setup(['a', 'b', 'c']);
    const pass = (back: boolean, held: boolean) => window.dispatchEvent(new CustomEvent(WINDOW_SWITCH_EVENT, { detail: { back, held } }));
    pass(false, true);
    pass(false, true);
    pass(false, false);
    expect(front()).toBe('a');
    // A view cannot end a switch the person began in the page.
    await press();
    pass(false, false);
    expect(front()).toBe('a');
    await release();
    expect(front()).toBe('c');
  });

  it('opens the window that is pressed', async () => {
    const { front } = setup(['a', 'b', 'c']);
    await press();
    await title();
    await fireEvent.pointerDown(screen.getByRole('option', { name: 'a, Task' }), { ctrlKey: true });
    expect(front()).toBe('a');
    await release();
    expect(front()).toBe('a');
  });
});
