import { describe, expect, it, vi } from 'vitest';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
const { backTarget, edgeBack, shouldGoBack } = await import('./edge-back');

const origin = { href: '/', previous: true };
const params = (query = '') => new URLSearchParams(query);

describe('back target', () => {
  it('goes back from a chat only when it was opened from another page', () => {
    expect(backTarget('/chat/conv-1', params(), origin)).toEqual({ kind: 'origin', fallback: '/chat' });
    expect(backTarget('/chat/conv-1', params(), null)).toBeNull();
    expect(backTarget('/chat/new', params(), origin)).toBeNull();
  });

  it('closes a document to its origin, or to the Library or Apps without one', () => {
    expect(backTarget('/d/doc-1', params(), null)).toEqual({ kind: 'origin', fallback: '/library' });
    expect(backTarget('/d/doc-1', params('from=apps'), null)).toEqual({ kind: 'origin', fallback: '/apps' });
    expect(backTarget('/library/deliverable/doc-1', params(), origin)).toEqual({ kind: 'origin', fallback: '/library' });
  });

  it('goes from a detail page to its list, and has none on a top-level page', () => {
    expect(backTarget('/tasks/t-1', params(), null)).toEqual({ kind: 'href', href: '/tasks' });
    expect(backTarget('/apps/review/plan-1', params(), null)).toEqual({ kind: 'href', href: '/apps' });
    for (const path of ['/', '/tasks', '/chat', '/settings/web']) expect(backTarget(path, params(), null)).toBeNull();
  });
});

describe('edge swipe release', () => {
  it('goes back past about a third of the width or on a quick flick, not on a short slow drag', () => {
    expect(shouldGoBack(137, 390, 0)).toBe(true);
    expect(shouldGoBack(130, 390, 0.1)).toBe(false);
    expect(shouldGoBack(70, 390, 0.9)).toBe(true);
    expect(shouldGoBack(10, 390, 2)).toBe(false);
  });
});

describe('edge swipe on a page rendered outside the shell', () => {
  // A document's docked reader is portaled to the body, beside the content shell the action is on.
  function mount() {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 });
    const shell = document.body.appendChild(document.createElement('main'));
    const reader = document.body.appendChild(document.createElement('div'));
    const onBack = vi.fn();
    const action = edgeBack(shell, { disabled: false, key: '/d/doc-1', onBack, surface: () => reader });
    return { shell, reader, onBack, destroy: () => { action.destroy?.(); shell.remove(); reader.remove(); } };
  }
  const touch = (target: Element, id: number, x: number) => ({ identifier: id, target, clientX: x, clientY: 400 }) as unknown as Touch;
  function fire(target: Element, type: string, active: Touch[], changed: Touch[], timeStamp: number) {
    const event = new Event(type, { bubbles: true, cancelable: true });
    Object.defineProperties(event, { touches: { value: active }, changedTouches: { value: changed }, timeStamp: { value: timeStamp } });
    target.dispatchEvent(event);
  }
  function drag(target: Element, to: number) {
    fire(target, 'touchstart', [touch(target, 1, 4)], [touch(target, 1, 4)], 0);
    for (let x = 24; x <= to; x += 20) fire(target, 'touchmove', [touch(target, 1, x)], [touch(target, 1, x)], x);
  }

  it('moves the reader and goes back when the swipe starts on it', () => {
    const view = mount();
    drag(view.reader, 244);
    expect(view.reader.style.transform).toBe('translateX(240px)');
    fire(view.reader, 'touchend', [], [touch(view.reader, 1, 244)], 260);
    expect(view.onBack).toHaveBeenCalledOnce();
    view.destroy();
  });

  it('leaves the edge to a modal sheet open on the reader', () => {
    const view = mount();
    view.reader.appendChild(document.createElement('aside')).setAttribute('aria-modal', 'true');
    drag(view.reader, 244);
    fire(view.reader, 'touchend', [], [touch(view.reader, 1, 244)], 260);
    expect(view.reader.style.transform).toBe('');
    expect(view.onBack).not.toHaveBeenCalled();
    view.destroy();
  });

  it('puts the reader back when a second finger lands anywhere', () => {
    const view = mount();
    const elsewhere = document.body.appendChild(document.createElement('nav'));
    drag(view.reader, 244);
    fire(elsewhere, 'touchstart', [touch(view.reader, 1, 244), touch(elsewhere, 2, 200)], [touch(elsewhere, 2, 200)], 270);
    fire(view.reader, 'touchend', [], [touch(view.reader, 1, 244), touch(elsewhere, 2, 200)], 280);
    expect(view.reader.style.transform).toBe('');
    expect(view.onBack).not.toHaveBeenCalled();
    elsewhere.remove();
    view.destroy();
  });
});
