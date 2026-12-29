import { afterEach, describe, expect, it, vi } from 'vitest';
import { windowPreview } from './window-preview';

/** A 400×300 window; elements sit at their `data-top` and are `data-height` high. */
function mount(body: string): HTMLElement {
  document.body.innerHTML = `<div class="workspace-window" data-window-key="task:1" data-minimized="true"><div class="window-body">${body}</div></div>`;
  vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(400);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(300);
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const { top = '0', height = '300' } = (this as HTMLElement).dataset;
    return new DOMRect(0, Number(top), 400, Number(height));
  });
  return document.querySelector<HTMLElement>('.workspace-window')!;
}

afterEach(() => { vi.restoreAllMocks(); document.body.replaceChildren(); });

describe('windowPreview', () => {
  it('has nothing to show for a window whose content is not mounted', () => {
    expect(windowPreview(mount(''), 200, 200)).toBeNull();
  });

  it('copies what is in view and keeps only the size of what is not', () => {
    const panel = mount('<p id="seen" data-top="10" data-height="20">Seen</p><p data-top="900" data-height="28.4">Unseen</p>');
    const { element } = windowPreview(panel, 200, 200)!;
    expect(element).toHaveTextContent('Seen');
    expect(element).not.toHaveTextContent('Unseen');
    expect((element.querySelectorAll('p')[1] as HTMLElement).style.height).toBe('28.4px');
    // The copy cannot be found in place of the window, reached or read out.
    expect(element.querySelector('#seen, [data-window-key]')).toBeNull();
    expect(element).toHaveAttribute('aria-hidden', 'true');
    expect(element.style.width).toBe('200px');
    expect(panel.dataset.minimized).toBe('true');
  });

  it('never loads an embedded page again, in view or not', () => {
    const { element } = windowPreview(mount('<iframe title="a"></iframe><iframe title="b" data-top="900"></iframe><video></video>'), 200, 200)!;
    expect(element.querySelector('iframe, video')).toBeNull();
  });

  it('keeps what the person typed', () => {
    const panel = mount('<textarea></textarea>');
    panel.querySelector('textarea')!.value = 'Draft';
    expect(windowPreview(panel, 200, 200)!.element.querySelector('textarea')!.value).toBe('Draft');
  });
});
