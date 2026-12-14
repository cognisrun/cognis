import { render as renderComponent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';

import RichDeliverable from './RichDeliverable.svelte';

const PIXEL = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';

function render(blocks: unknown[]) {
  return renderComponent(RichDeliverable, { surface: 'standalone', payload: { blocks } });
}

describe('shared Rich look', () => {
  it('keeps a metric value and its smaller unit on one line', async () => {
    const { container } = render([{ type: 'metric', title: 'Spent', value: 1425, unit: 'suffix: EUR' }]);

    // The metric block loads lazily; a cold dev transform can take longer than the 1 s default.
    await screen.findByText('Spent', {}, { timeout: 20000 });
    const value = container.querySelector('.rich-metric-value')!;
    expect(value.textContent).toBe('1,425\u00a0EUR');
    expect(value.querySelector('.rich-metric-unit')?.textContent).toBe('\u00a0EUR');
  });

  it('shows a numeric delta without delta_unit in the metric unit', async () => {
    const { container } = render([{ type: 'metric', title: 'Spent', value: 1425, unit: 'suffix: EUR', delta: 86 }]);

    // The metric block loads lazily; a cold dev transform can take longer than the 1 s default.
    await screen.findByText('Spent', {}, { timeout: 20000 });
    expect(container.querySelector('.metric-delta')?.textContent).toContain('+86\u00a0EUR');
  });

  it('places an aside hero image beside the title instead of behind it', async () => {
    const { container } = render([{ type: 'hero', title: 'Garage', media: { src: PIXEL, alt: 'Two cars', placement: 'aside' } }]);

    const hero = container.querySelector('.rich-hero')!;
    expect(hero).toHaveClass('has-aside');
    expect(hero).not.toHaveClass('has-media');
    await waitFor(() => expect(hero.querySelector('.rich-hero-aside img')).toHaveAttribute('alt', 'Two cars'));
  });

  it('ends a section title with its action link', () => {
    const { container } = render([
      { type: 'section', title: 'Your cars', link: { label: 'Add a car', href: '#car' }, blocks: [] },
    ]);

    const link = container.querySelector('.rich-section-heading a.rich-section-link');
    expect(link).toHaveTextContent('Add a car');
    expect(link?.getAttribute('href')).toContain('#car');
  });
});
