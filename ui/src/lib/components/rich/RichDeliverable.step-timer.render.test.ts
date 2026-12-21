import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const wake = vi.hoisted(() => ({ keepAwake: vi.fn(async () => true), releaseKeepAwake: vi.fn() }));
vi.mock('$lib/rich-custom/wake-lock', () => wake);

import RichDeliverable from './RichDeliverable.svelte';

const steps = [
  { at: 0, label: 'Bloom', sub: '50 g, swirl gently', target: 50 },
  { at: 45, label: 'Second pour', sub: '+50 g in circles until 1:00', target: 100 },
  { at: 180, label: 'Drawdown', target: 250, end: true },
];
const block = (extra: Record<string, unknown> = {}) => ({ type: 'step_timer', title: 'V60', steps, ...extra });
const open = async (extra: Record<string, unknown> = {}, props: Record<string, unknown> = {}) => {
  render(RichDeliverable, { props: { surface: 'standalone', payload: { title: 'Brew', blocks: [block(extra)] }, ...props } });
  // The first test pays the cold transform of the lazily loaded block.
  await waitFor(() => expect(document.querySelector('[data-rich-block-type="step_timer"]')).toBeTruthy(), { timeout: 15_000 });
  return document.querySelector<HTMLElement>('[data-rich-block-type="step_timer"]')!;
};

beforeEach(() => wake.keepAwake.mockClear());
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('step timer block', () => {
  it('lists the steps with their times and targets, scaled, and the scale shown in the centre', async () => {
    const timer = await open({ scale: { base: 15, value: 20 }, summary: [{ label: 'Dose', value: '20 g' }] });
    const buttons = timer.querySelectorAll('.st-step');
    expect([...buttons].map(button => button.querySelector('small')?.textContent)).toEqual([
      '0:00 · 66.7 g', '0:45 · 133.3 g', '3:00 · 333.3 g',
    ]);
    expect(timer.querySelector('.st-sub')?.textContent).toBe('66.7 g, swirl gently');
    expect(timer.querySelectorAll('.st-sub')[1].textContent).toBe('+66.7 g in circles until 1:00');
    expect(within(timer).getByText('Dose')).toBeTruthy();
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:00');
  }, 20_000);

  it('runs on the clock, shows the cumulative target and next step, and stops on pause', async () => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] });
    const timer = await open();
    // Whatever else the viewer schedules is not the timer's loop. The document toolbar
    // measures once in the next frame after each DOM change; those frames run out, the loop does not.
    const settle = () => vi.advanceTimersByTimeAsync(100);
    await settle();
    const baseline = vi.getTimerCount();
    await fireEvent.click(within(timer).getByRole('button', { name: 'Start' }));
    await settle();
    expect(vi.getTimerCount()).toBe(baseline + 1);
    expect(wake.keepAwake).toHaveBeenLastCalledWith(expect.anything(), true);
    await vi.advanceTimersByTimeAsync(50_000);
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:50');
    expect(timer.querySelector('.st-scale')?.textContent).toContain('100 g');
    expect(timer.querySelector('.st-now')?.textContent).toBe('Second pour');
    expect(timer.querySelector('.st-next')?.textContent).toContain('Drawdown in 130 s');
    expect(timer.querySelector('[aria-current="step"]')?.textContent).toContain('Second pour');
    await fireEvent.click(within(timer).getByRole('button', { name: 'Pause' }));
    expect(wake.keepAwake).toHaveBeenLastCalledWith(expect.anything(), false);
    await settle();
    expect(vi.getTimerCount()).toBe(baseline);
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:50');
    await fireEvent.click(within(timer).getByRole('button', { name: 'Continue' }));
    await vi.advanceTimersByTimeAsync(2_100);
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:52');
    await fireEvent.click(within(timer).getByRole('button', { name: 'Reset' }));
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:00');
    await settle();
    expect(vi.getTimerCount()).toBe(baseline);
    expect(wake.keepAwake).toHaveBeenLastCalledWith(expect.anything(), false);
  }, 20_000);

  it('jumps to a tapped step', async () => {
    const timer = await open();
    await fireEvent.click(within(timer).getByRole('button', { name: /Drawdown, 3:00/ }));
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('3:00');
    expect(timer.querySelector('.st-scale')?.textContent).toContain('250 g');
  }, 20_000);

  it('keeps the clock when the scale changes and resets it for other steps', async () => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] });
    const view = render(RichDeliverable, { props: { surface: 'standalone', payload: { title: 'Brew', blocks: [block({ scale: { base: 15, value: 15 } })] } } });
    await waitFor(() => expect(document.querySelector('[data-rich-block-type="step_timer"]')).toBeTruthy(), { timeout: 15_000 });
    const timer = document.querySelector<HTMLElement>('[data-rich-block-type="step_timer"]')!;
    await fireEvent.click(within(timer).getByRole('button', { name: 'Start' }));
    await vi.advanceTimersByTimeAsync(10_100);
    await view.rerender({ surface: 'standalone', payload: { title: 'Brew', blocks: [block({ scale: { base: 15, value: 30 } })] } });
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:10');
    expect(timer.querySelector('.st-step small')?.textContent).toBe('0:00 · 100 g');
    await view.rerender({ surface: 'standalone', payload: { title: 'Brew', blocks: [{ ...block(), steps: [{ at: 0, label: 'Other' }] }] } });
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:00');
    expect(within(timer).getByRole('button', { name: 'Start' })).toBeTruthy();
  }, 20_000);

  it('keeps running while a changed param re-evaluates its bound fields', async () => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] });
    const view = render(RichDeliverable, { props: { surface: 'standalone', payload: { title: 'Brew', blocks: [block({ scale: { base: 15, value: 20 } })] } } });
    await waitFor(() => expect(document.querySelector('[data-rich-block-type="step_timer"]')).toBeTruthy(), { timeout: 15_000 });
    const timer = document.querySelector<HTMLElement>('[data-rich-block-type="step_timer"]')!;
    await fireEvent.click(within(timer).getByRole('button', { name: 'Start' }));
    await vi.advanceTimersByTimeAsync(10_100);
    // The evaluation of the old param is gone and the new one has not arrived: bound fields are null.
    await view.rerender({ surface: 'standalone', payload: { title: 'Brew', blocks: [{ ...block(), steps: null, scale: null, __data_status: 'loading' }] } });
    expect(document.querySelector('[data-rich-block-type="step_timer"]')).toBe(timer);
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:10');
    expect(timer.querySelector('.st-step small')?.textContent).toBe('0:00 · 66.7 g');
    await vi.advanceTimersByTimeAsync(2_000);
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:12');
    await view.rerender({ surface: 'standalone', payload: { title: 'Brew', blocks: [block({ scale: { base: 15, value: 25 } })] } });
    expect(timer.querySelector('.st-step small')?.textContent).toBe('0:00 · 83.3 g');
    expect(timer.querySelector('[role="timer"]')?.textContent).toBe('0:12');
  }, 20_000);

  it('prints a numbered list with a total in offline copies, which cannot run a timer', async () => {
    const timer = await open({ scale: { base: 15, value: 20 } }, { exportMode: true });
    expect(timer.querySelector('button')).toBeNull();
    expect([...timer.querySelectorAll('.st-static li')].map(item => item.querySelector('small')?.textContent)).toEqual([
      '0:00 · 66.7 g', '0:45 · 133.3 g', '3:00 · 333.3 g',
    ]);
    expect(timer.querySelector('.st-total')?.textContent).toBe('Total 333.3 g');
  }, 20_000);

  it('uses the document language for its labels and decimals', async () => {
    const timer = await open({}, { payload: { title: 'Káva', language: 'cs', blocks: [block({ scale: { base: 15, value: 20 } })] } });
    expect(within(timer).getByRole('button', { name: 'Start' })).toBeTruthy();
    expect(timer.querySelector('.st-step small')?.textContent).toBe('0:00 · 66,7 g');
    expect(screen.queryByText('Scale shows')).toBeNull();
  }, 20_000);
});
