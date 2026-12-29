import { render } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import WorkResult from './WorkResult.svelte';

const MESSAGE = '**FCB-DR8P-BI-STD-02 is at 90.5%.** Two things add up:\n\n- **Baseline:** 72–77%\n- **This cycle:** higher than usual\n';

afterEach(() => vi.restoreAllMocks());

describe('WorkResult', () => {
  it("renders the agent's message as markdown, not as literal markers", () => {
    const { getByTestId } = render(WorkResult, { result: { summary: MESSAGE } });
    const box = getByTestId('work-result-text');
    expect(box.textContent).not.toContain('**');
    expect(box.querySelector('strong')?.textContent).toBe('FCB-DR8P-BI-STD-02 is at 90.5%.');
    expect([...box.querySelectorAll('li')].map((li) => li.textContent?.trim())).toEqual(['Baseline: 72–77%', 'This cycle: higher than usual']);
  });

  it('keeps a long result in a scrolling box and offers the whole run', async () => {
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(2400);
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(252);
    const onopen = vi.fn();
    const { getByTestId, findByTestId } = render(WorkResult, { result: { summary: 'line\n\n'.repeat(80) }, onopen });
    const box = getByTestId('work-result-text');
    expect(box.getAttribute('role')).toBe('region');
    expect(box.dataset.overflowing).toBe('true');
    // At the top there is more below: the fade shows; at the end it leaves.
    expect(box.dataset.faded).toBe('true');
    box.scrollTop = 2400;
    box.dispatchEvent(new Event('scroll'));
    await vi.waitFor(() => expect(box.dataset.faded).toBeUndefined());
    (await findByTestId('work-result-show-all')).click();
    expect(onopen).toHaveBeenCalledOnce();
  });

  it('shows no Show all for a short result', () => {
    const { queryByTestId, getByTestId } = render(WorkResult, { result: { summary: 'Done.' }, onopen: vi.fn() });
    expect(getByTestId('work-result-text').dataset.overflowing).toBeUndefined();
    expect(queryByTestId('work-result-show-all')).toBeNull();
  });

  it('shows a deliverable as a card that opens as a document link everywhere else does', () => {
    const { getByTestId } = render(WorkResult, { result: { summary: 'Report attached.', deliverable_id: 'dlv_abc', deliverable_title: 'Disk report' } });
    const card = getByTestId('work-result-deliverable');
    expect(card.getAttribute('href')).toBe('/d/dlv_abc');
    expect(card.hasAttribute('data-workspace-launch')).toBe(true);
    expect(card.textContent).toContain('Disk report');
    expect(card.classList.contains('primary')).toBe(false);
  });

  it('makes the deliverable card the content when the run produced almost no text', () => {
    const { getByTestId, queryByTestId } = render(WorkResult, { result: { summary: null, deliverable_id: 'dlv_abc', deliverable_title: null } });
    expect(queryByTestId('work-result-text')).toBeNull();
    const card = getByTestId('work-result-deliverable');
    expect(card.classList.contains('primary')).toBe(true);
    expect(card.textContent).toContain('Document');
  });
});
