import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, expect, it } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';
import './blocks/DataTableBlock.svelte';

afterEach(cleanup);

function brief(rows: Record<string, unknown>[]) {
  return { type: 'data_table', layout: 'decision', columns: Object.keys(rows[0]), rows };
}

it('keeps task navigation live before an edition arrives', async () => {
  render(RichDeliverable, { surface: 'embedded', payload: { type: 'dashboard', pages: [
    { id: 'overview', title: 'Přehled', blocks: [
      brief([{ notice: 'Ranní vydání vyjde v 08:00' }]),
      brief([{ target_page: 'tasks', label: 'Čekám', amount: 3 }]),
    ] },
    { id: 'tasks', title: 'Úkoly', blocks: [brief([{ notice: 'Poslat nabídku' }])] },
  ] } });
  expect(await screen.findByText('Ranní vydání vyjde v 08:00')).toBeTruthy();
  expect(screen.queryByRole('table')).toBeNull();
  await fireEvent.click(screen.getByRole('button', { name: /3\s*Čekám/ }));
  expect(await screen.findByText('Poslat nabídku')).toBeTruthy();
});

it('formats conditions separately without splitting historical decision text', async () => {
  const facts = JSON.stringify({ weather: { celsius: 3, rain_mm: 0 }, 'EUR/CZK': { value: 24.52 },
    '^GSPC': {value: 6984.58}, '^OTHER': {value: 42}, 'VND/USD': {value: 0.000038432} });
  render(RichDeliverable, { surface: 'embedded', payload: { type: 'dashboard', number_format: { locale: 'cs' }, blocks: [
    brief([{ heading: 'Dnes', focus: 'Rozhodnutí', decision: 'Jet vlakem', facts }]),
    brief([{ heading: 'Včera', focus: 'Rozhodnutí', decision: 'Počkat · EUR/CZK 24.10' }]),
  ] } });
  expect(await screen.findByText('Jet vlakem')).toBeTruthy();
  expect(screen.getByText('Počkat · EUR/CZK 24.10')).toBeTruthy();
  expect(screen.getByText('3 °C · 0 mm')).toBeTruthy();
  expect(screen.getByText('EUR 24,52 Kč')).toBeTruthy();
  expect(screen.getByText('S&P 500 6 984,58')).toBeTruthy();
  expect(screen.getByText('^OTHER 42,00')).toBeTruthy();
  expect(screen.getByText('VND/USD 0,00003843')).toBeTruthy();
});

it('renders feed rows from another source as sanitized Markdown with only web links', async () => {
  const rows = [
    {section_heading: 'Weather', item: 'Rain **later**', body_md: 'Take an umbrella.\n\n<img src=x onerror=alert(1)>', url: 'https://example.org/forecast', source_label: 'Example feed'},
    {section_heading: 'Weather', item: 'Wind', body_md: '[open](javascript:alert(1))', url: 'javascript:alert(1)', source_label: null},
  ];
  const { container } = render(RichDeliverable, {surface: 'embedded', payload: {type:'dashboard', blocks:[
    {type:'data_table', layout:'list', columns:Object.keys(rows[0]), rows},
  ]}});
  const title = await screen.findByRole('link', {name: /^Rain later/});
  expect(title.getAttribute('href')).toBe('https://example.org/forecast');
  expect(screen.getByText('later').tagName).toBe('STRONG');
  expect(screen.getByText('Take an umbrella.')).toBeTruthy();
  expect(screen.getByText('Example feed')).toBeTruthy();
  expect(screen.getByText('Wind').closest('a')).toBeNull();
  expect(container.querySelector('img, [onerror], a[href^="javascript"]')).toBeNull();
});

it('shows a compact story without a photo as text, without a placeholder tile', async () => {
  const row = {preview: true, outlet: 'example.org', title: 'Skyline', url: 'https://example.org/story'};
  render(RichDeliverable, {surface: 'embedded', payload: {type:'dashboard', blocks:[
    {type:'data_table', layout:'news', columns:Object.keys(row), rows:[row]},
  ]}});
  const card = (await screen.findByText('Skyline')).closest('article');
  expect(card?.textContent?.trim().startsWith('example.org')).toBe(true);
  expect(screen.queryByText('E')).toBeNull();
});

it('keeps an unillustrated sixth story visible with its outlet and topic', async () => {
  const rows = Array.from({length: 6}, (_, i) => ({
    rank: i+1, title: `Article ${i+1}`, url:`https://example.org/${i}`,
    outlet: i === 5 ? 'Sample News' : 'Daily', topic: i === 5 ? 'Česko' : 'AI', image_ref: null,
  }));
  render(RichDeliverable, {surface:'embedded', payload:{type:'dashboard', blocks:[
    {type:'data_table', layout:'news', columns:Object.keys(rows[0]), rows},
  ]}});
  const card = (await screen.findByText('Article 6')).closest('article');
  expect(card?.querySelector('img')).toBeNull();
  expect(card?.querySelector('small')?.textContent).toBe('Sample News · Česko');
});

it('sizes news cards per row from size_column and ignores the implicit lead and headline rules', async () => {
  const key = `media_${'a'.repeat(24)}`, ref = `art_${'1'.repeat(32)}`;
  const rows = [
    {size: 'compact', title: 'Person one', outlet: 'Zeta Wire', photo: null, url: 'https://example.org/1'},
    {size: 'hero', title: 'Top story', consequence: 'Why it matters', outlet: 'Daily', photo: ref, url: 'https://example.org/2'},
    {size: 'large', title: 'Second story', consequence: 'More', outlet: 'Daily', photo: ref, url: 'https://example.org/3'},
    {size: 'compact', title: 'Person two', outlet: 'Daily', photo: ref, url: 'https://example.org/4', preview: true},
    {size: '', title: 'Unsized story', consequence: 'Plain', outlet: 'Daily', photo: null, url: 'https://example.org/5'},
  ];
  render(RichDeliverable, {surface: 'embedded', mediaUrlFor: (name: string) => `/media/${name}`, payload: {
    type: 'dashboard', media_manifest: {[key]: {artifact_ref: ref, mime_type: 'image/png'}}, blocks: [{
      type: 'data_table', layout: 'news', size_column: 'size',
      columns: [{key: 'photo', label: 'Photo', format: 'image', images: [{key, alt: 'Shot'}]}, 'size', 'title', 'consequence', 'outlet', 'url'],
      rows,
    }],
  }});
  const article = async (title: string) => (await screen.findByText(title)).closest('article') as HTMLElement;
  const person = await article('Person one');
  expect(person.classList.contains('row')).toBe(true);
  expect(person.querySelector('img')).toBeNull();
  expect(person.querySelector('.masthead')?.textContent).toBe('Z');
  expect(person.querySelector('p')).toBeNull();
  const hero = await article('Top story');
  expect(hero.classList.contains('hero')).toBe(true);
  expect(hero.classList.contains('lead')).toBe(false);
  expect(hero.querySelector('img')?.getAttribute('src')).toMatch(new RegExp(`/media/${key}$`));
  expect(screen.getByText('Why it matters')).toBeTruthy();
  const large = await article('Second story');
  expect(large.classList.contains('row') || large.classList.contains('hero')).toBe(false);
  expect(large.querySelector('img')).not.toBeNull();
  // A compact row with an image shows a thumbnail, not the initial; `preview` no longer switches the block.
  const photo = await article('Person two');
  expect(photo.classList.contains('row')).toBe(true);
  expect(photo.querySelector('.masthead')).toBeNull();
  const unsized = await article('Unsized story');
  expect(unsized.classList.contains('row') || unsized.classList.contains('hero') || unsized.classList.contains('lead')).toBe(false);
  expect(document.querySelector('.news-rows.headlines')).toBeNull();
});
