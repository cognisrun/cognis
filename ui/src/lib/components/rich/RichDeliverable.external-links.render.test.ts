import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, expect, it } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';
import './blocks/DataTableBlock.svelte';

afterEach(cleanup);

it('marks a news card that opens the publisher site, in the edition language, next to its source line', async () => {
  const row = {
    rank: 1, title: 'Skyline', outlet: 'Example News', topic: 'Svět', url: 'https://news.example.org/story',
    published_at: '2026-12-21T06:00:00Z', edition_at: '2026-12-21T08:00:00Z', image_ref: null,
  };
  render(RichDeliverable, {surface: 'embedded', payload: {type: 'dashboard', number_format: {locale: 'cs'}, blocks: [
    {type: 'data_table', layout: 'news', columns: Object.keys(row), rows: [row]},
  ]}});
  const card = (await screen.findByText('Skyline')).closest('article');
  const mark = card?.querySelector('small .external-link-mark');
  expect(mark?.getAttribute('aria-label')).toBe('(otevře externí web)');
  expect(card?.querySelector('img .external-link-mark')).toBeNull();
});

it('marks a Markdown link to another site and leaves an in-app document link alone', async () => {
  const { container } = render(RichDeliverable, {surface: 'embedded', payload: {type: 'dashboard', blocks: [
    {type: 'markdown', content: 'Read [the report](https://news.example.org/report) or open [the brief](/d/dlv_0123456789abcdef0123456789abcdef).'},
  ]}});
  const external = (await screen.findByText('the report')).closest('a');
  expect(external?.querySelector('.external-link-mark')?.getAttribute('aria-label')).toBe('(opens external site)');
  expect(external?.getAttribute('rel')).toBe('noopener noreferrer');
  const internal = screen.getByText('the brief').closest('a');
  expect(internal?.querySelector('.external-link-mark')).toBeNull();
  expect(container.querySelectorAll('.external-link-mark')).toHaveLength(1);
});
