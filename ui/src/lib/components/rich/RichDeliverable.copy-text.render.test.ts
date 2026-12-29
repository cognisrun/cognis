import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(async () => ({ items: [], can_act: false, can_inspect: false })),
}));

const text = 'Yesterday (Mon 14 Dec)\n- I shipped the export limit.';
const writeText = vi.fn(async (_text: string) => {});
const width = window.innerWidth;

function device(name: 'clipboard' | 'share', value: unknown) {
  Object.defineProperty(navigator, name, { configurable: true, value });
}
async function setWidth(value: number) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, value });
  await fireEvent(window, new Event('resize'));
}
const show = (copy_text: string | null) => render(RichDeliverable, { props: {
  instanceId: 'dlv_' + 'c'.repeat(32), surface: 'standalone',
  payload: { title: 'Recap', blocks: [{ type: 'actions', copy_text }] },
} });

describe('Copy as text', () => {
  beforeAll(async () => { await import('./blocks/ActionsBlock.svelte'); });
  beforeEach(() => { writeText.mockReset(); device('clipboard', { writeText }); device('share', undefined); });
  afterEach(async () => { cleanup(); await setWidth(width); });

  it('puts the exact text on the clipboard, also for a reader who cannot act', async () => {
    show(text);
    await fireEvent.click(await screen.findByRole('button', { name: 'Copy' }));
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeVisible();
    expect(writeText.mock.calls).toEqual([[text]]);
  });

  it('says so when the browser refuses the clipboard', async () => {
    writeText.mockRejectedValueOnce(new Error('denied'));
    show(text);
    await fireEvent.click(await screen.findByRole('button', { name: 'Copy' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Select the text');
  });

  it('opens the share sheet on a phone and copies only when the device refuses it', async () => {
    const share = vi.fn(async (_data: ShareData) => {});
    device('share', share);
    show(text);
    await screen.findByRole('button', { name: 'Copy' });
    await setWidth(390);
    const button = await screen.findByRole('button', { name: 'Share' });
    await fireEvent.click(button);
    expect(share).toHaveBeenCalledWith({ text });

    share.mockRejectedValueOnce(new DOMException('closed', 'AbortError'));
    await fireEvent.click(button);
    await waitFor(() => expect(share).toHaveBeenCalledTimes(2));
    expect(writeText).not.toHaveBeenCalled();

    share.mockRejectedValueOnce(new DOMException('no', 'NotAllowedError'));
    await fireEvent.click(button);
    await waitFor(() => expect(writeText.mock.calls).toEqual([[text]]));
  });

  it('is disabled without text', async () => {
    show(null);
    expect(await screen.findByRole('button', { name: 'Copy' })).toBeDisabled();
  });
});
