import { fireEvent, render, screen } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';

import AccessibleTabs from './AccessibleTabs.svelte';

describe('AccessibleTabs', () => {
  it('uses roving tabindex and supports Arrow, Home, and End navigation', async () => {
    const onChange = vi.fn();
    render(AccessibleTabs, {
      tabs: [
        { id: 'one', label: 'One' },
        { id: 'two', label: 'Two' },
        { id: 'three', label: 'Three' },
      ],
      activeId: 'two',
      idPrefix: 'test',
      ariaLabel: 'Example',
      onChange,
    });
    const two = screen.getByRole('tab', { name: 'Two' });
    expect(two).toHaveAttribute('tabindex', '0');
    await fireEvent.keyDown(two, { key: 'End' });
    expect(onChange).toHaveBeenCalledWith('three');
    await fireEvent.keyDown(two, { key: 'Home' });
    expect(onChange).toHaveBeenCalledWith('one');
    await fireEvent.keyDown(two, { key: 'ArrowRight' });
    expect(onChange).toHaveBeenCalledWith('three');
  });

  it('can disable the right edge fade when controls share the header', () => {
    render(AccessibleTabs, {
      tabs: [{ id: 'one', label: 'One' }],
      activeId: 'one',
      idPrefix: 'test',
      ariaLabel: 'Example',
      edgeFade: false,
      onChange: vi.fn(),
    });
    expect(screen.queryByTestId('tabs-edge-fade')).toBeNull();
  });
  it('shows a button where more tabs wait, only for a row that asks for the cue', async () => {
    const overflowing = (cue: boolean) => {
      const spy = vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(600);
      vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(300);
      const view = render(AccessibleTabs, {
        tabs: [{ id: 'one', label: 'One' }, { id: 'two', label: 'Two' }],
        activeId: 'one',
        idPrefix: 'test',
        ariaLabel: 'Example',
        edgeFade: false,
        scrollCue: cue,
        cueLabelStart: 'Earlier pages',
        cueLabelEnd: 'More pages',
        onChange: vi.fn(),
      });
      return { view, spy };
    };
    const asked = overflowing(true);
    const cue = await screen.findByRole('button', { name: 'More pages' });
    expect(cue).toHaveAttribute('tabindex', '-1');
    expect(screen.queryByTestId('tabs-cue-start')).toBeNull();
    asked.view.unmount();
    overflowing(false);
    expect(screen.queryByRole('button', { name: 'More pages' })).toBeNull();
    vi.restoreAllMocks();
  });
  it('only invokes the optional reselect action on activation, not navigation', async () => {
    const onChange = vi.fn();
    const onReselect = vi.fn();
    render(AccessibleTabs, {
      tabs: [{ id: 'one', label: 'One' }, { id: 'two', label: 'Two' }],
      activeId: 'one', idPrefix: 'test', ariaLabel: 'Sections', onChange, onReselect,
    });
    const one = screen.getByRole('tab', { name: 'One' });
    await fireEvent.click(one);
    expect(onReselect).toHaveBeenCalledExactlyOnceWith('one');
    await fireEvent.click(screen.getByRole('tab', { name: 'Two' }));
    expect(onChange).toHaveBeenLastCalledWith('two');
    await fireEvent.keyDown(one, { key: 'Home' });
    expect(onChange).toHaveBeenLastCalledWith('one');
    expect(onReselect).toHaveBeenCalledOnce();
  });
});
