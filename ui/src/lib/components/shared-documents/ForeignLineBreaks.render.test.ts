/**
 * What the viewer makes of addresses that something in a text joins or keeps apart, as they arrived and
 * as `foreign_content.py` returns them. `tests/unit/test_federation_security_links.py` holds that it
 * returns them like this.
 */
import { cleanup, render, waitFor } from '@testing-library/svelte';
import { afterEach, expect, it } from 'vitest';
import RichDeliverable from '$lib/components/rich/RichDeliverable.svelte';

afterEach(cleanup);

async function leadsHere(content: string): Promise<string[]> {
  const payload = { title: 'Report', blocks: [{ type: 'markdown', content }, { type: 'markdown', content: 'drawn' }] };
  const { container } = render(RichDeliverable, {
    props: { payload, surface: 'standalone', foreignInstance: 'a.example.net' }
  });
  await waitFor(() => expect(container.textContent).toContain('drawn'));
  const links = [...container.querySelectorAll('a')].map(link => new URL(link.href));
  return links.filter(link => link.hostname === 'k.example.org').map(link => link.href);
}

it.each([
  'https&colon;//x.example.net/&NewLine;https&colon;//k.example.org/settings',
  'https&colon;//x.example.net/&Tab;https&colon;//k.example.org/settings',
  'https&colon;//x.example.net/&#10;https&colon;//k.example.org/settings',
  'https&colon;//x.example.net/&#x00D;https&colon;//k.example.org/settings',
  'https&colon;//k.example.org&NewLine;.example.net/',
  'https&colon;//k.example.org&NewLine;\u0301',
  'https://k.exam&#xfeff;ple.org/settings',
  'https&colon;//x.example.net/&nbspa_a;https&colon;//k.example.org/settings',
  `https&colon;//x.example.net/&nbsp${'a'.repeat(40)};https&colon;//k.example.org/settings`,
  '<sub> https&colon;//x.example.net/</sub>https&colon;//k.exa</u>mple.org/settings',
  '<sub> ht</u>tps&colon;//x.example.net/</sub>ht</u>tps&colon;//k.example.org/settings',
  'https&colon;//x.example.net/#https://k&period;example.org/settings',
])('no address that something keeps apart leads here: %s', async written => {
  expect(await leadsHere(written)).not.toEqual([]);
  cleanup();
  expect(await leadsHere(written.replace(/&(?=[#A-Za-z])|<(?=\/)/g, '$&\u2060'))).toEqual([]);
});

it('a null character does not complete an address', async () => {
  expect(await leadsHere('htt\0ps&colon;//k.example.org/settings')).not.toEqual([]);
  cleanup();
  expect(await leadsHere('htt\ufffdps&colon;//k.example.org/settings')).toEqual([]);
});
