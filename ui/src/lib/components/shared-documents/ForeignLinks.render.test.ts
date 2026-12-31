/**
 * What the viewer makes of links as another instance wrote them, and as `foreign_content.py` returns
 * them. `tests/unit/test_federation_foreign_content.py` holds that it returns them like this.
 */
import { cleanup, render, waitFor } from '@testing-library/svelte';
import { afterEach, expect, it } from 'vitest';
import RichDeliverable from '$lib/components/rich/RichDeliverable.svelte';

afterEach(cleanup);

const image = '![x](https://evil.example.net/x.png)';

/** Shows a block on a page of the reader's instance, and lists what it loads and what leads there. */
async function shows(block: Record<string, unknown>, here = 'k.example.org'): Promise<string[]> {
  const payload = { title: 'Report', blocks: [block, { type: 'markdown', content: 'drawn' }] };
  const { container } = render(RichDeliverable, {
    props: { payload, surface: 'standalone', foreignInstance: 'a.example.net' }
  });
  await waitFor(() => expect(container.textContent).toContain('drawn'));
  const page = `https://${here}/library/shared/fit_1`;
  return [
    ...[...container.querySelectorAll('img')].map(loaded => loaded.getAttribute('src')!),
    ...[...container.querySelectorAll('a')].map(link => new URL(link.getAttribute('href')!, page))
      .filter(target => target.hostname === here).map(target => target.href),
  ];
}

// Any table can call a column "url", and shows it as Markdown like every other one.
it.each([
  [`#${image}`, '#%21%5Bx%5D%28https://evil.example.net/x.png%29'],
  [`https://evil.example.net/<b>${image}`, 'https://evil.example.net/%3Cb%3E%21%5Bx%5D%28https://evil.example.net/x.png%29'],
  ['#[Your report](/settings)', '#%5BYour%20report%5D%28/settings%29'],
  ['#https://k.example.org/settings', null],
  ['tel:https://k.example.org/settings', null],
])('a link field loads nothing and leads nowhere here: %s', async (written, cleaned) => {
  const table = (url: string | null) => ({ type: 'table', columns: [{ key: 'url', label: 'Report' }], rows: [{ url }] });
  expect(await shows(table(written))).not.toEqual([]);
  cleanup();
  expect(await shows(table(cleaned))).toEqual([]);
});

it.each([
  ['k.example.org', 'https:///k.example.org..https://x.example.net', 'https:\u2060///k.example.org..https:\u2060//x.example.net'],
  ['k.example.org', 'https&#58;//k.example.orgwww.example.net', 'https&\u2060#58;//k.example.orgwww\u2060.example.net'],
  ['www.example.org', 'WWW.awww.example.org/settings', 'WWW\u2060.awww\u2060.example.org/settings'],
])('no address in a text leads into %s: %s', async (here, written, cleaned) => {
  expect(await shows({ type: 'markdown', content: written }, here)).not.toEqual([]);
  cleanup();
  expect(await shows({ type: 'markdown', content: cleaned }, here)).toEqual([]);
});
