import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import PaletteLauncher from './PaletteLauncher.svelte';

const { openPalette } = vi.hoisted(() => ({ openPalette: vi.fn() }));
vi.mock('$lib/palette/open', () => ({ openPalette }));

beforeEach(() => openPalette.mockReset());

describe('PaletteLauncher', () => {
  it('opens the command palette on click', async () => {
    render(PaletteLauncher);

    await fireEvent.click(screen.getByTestId('dashboard-launcher'));

    expect(openPalette).toHaveBeenCalledWith();
  });

  it('opens it with the first typed character as the query', async () => {
    render(PaletteLauncher);

    await fireEvent.keyDown(screen.getByTestId('dashboard-launcher'), { key: 'r' });

    expect(openPalette).toHaveBeenCalledWith('r');
  });

  it('keeps the characters typed while the palette is still loading', async () => {
    let finish!: () => void;
    openPalette.mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve; }));
    render(PaletteLauncher);
    const launcher = screen.getByTestId('dashboard-launcher');

    await fireEvent.keyDown(launcher, { key: 'r' });
    await fireEvent.keyDown(launcher, { key: 'e' });
    await fireEvent.keyDown(launcher, { key: 'l' });
    finish();

    await waitFor(() => expect(openPalette).toHaveBeenLastCalledWith('rel'));
    expect(openPalette.mock.calls.map((call) => call[0])).toEqual(['r', 'rel']);
  });

  it('leaves shortcuts and navigation keys to the browser and the palette', async () => {
    render(PaletteLauncher);
    const launcher = screen.getByTestId('dashboard-launcher');

    await fireEvent.keyDown(launcher, { key: 'k', metaKey: true });
    await fireEvent.keyDown(launcher, { key: 'Tab' });

    expect(openPalette).not.toHaveBeenCalled();
  });
});
