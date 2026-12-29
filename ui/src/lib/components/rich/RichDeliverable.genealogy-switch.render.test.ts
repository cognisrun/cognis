import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import { request } from '$lib/feedback/transport';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(),
}));

const id = 'dlv_' + 'a'.repeat(32);
const photo = `art_${'b'.repeat(32)}`;
const father = { id: 'P1', name: 'Adam Example', birth: '1880', death: '1920', gender: 'M' };
const son = { id: 'P2', name: 'Boris Example', birth: '1910', death: '1950', gender: 'M', photo };
let people = [father, son];
let aliases: string[] = [];
const posted: Record<string, unknown>[] = [];
/** Answers to data requests wait here until the test releases them. */
let hold: Promise<void> | undefined;

class Events {
  static current: Events | undefined;
  listeners = new Map<string, EventListener>();
  constructor() { Events.current = this; }
  addEventListener(name: string, listener: EventListener) { this.listeners.set(name, listener); }
  change() {
    this.listeners.get('document_changed')?.(new MessageEvent('document_changed', {
      data: JSON.stringify({ head_id: id, heads: { ledger: 'rev_2' }, unavailable: false }),
    }));
  }
  close() {}
}

function evaluate(url: string) {
  const params = JSON.parse(new URL(url, location.origin).searchParams.get('params') ?? '{}');
  const person = people.find(row => row.id === params.person);
  const child = person?.id === father.id;
  return {
    deliverable_id: id, source_vector: {}, params: { focus: '', person: '', ...params }, options: {}, invalid_params: [],
    media_manifest: { [`media_${'b'.repeat(32)}`]: { artifact_ref: photo, mime_type: 'image/jpeg' } },
    blocks: {
      '$.blocks[0]': { status: 'fresh', error: null, source_time: null, fields: { people } },
      '$.blocks[1]': { status: person ? 'fresh' : 'empty', error: null, source_time: null, fields: {
        person: person ? [person] : [],
        facts: person ? [...aliases.map(value => ({ id: value, label: 'Alias', value })), { id: 'id', label: 'Record', value: person.id }] : [],
        relatives: person ? [{ ...(child ? son : father), relation: child ? 'child' : 'parent' }] : [],
      } },
    },
    evaluated_at: '2030-01-01T00:00:00Z', evaluator_version: 'rich-data-1',
  };
}

function show() {
  const bind = { bind: '{{ data.ledger.rows }}' };
  render(RichDeliverable, { props: {
    instanceId: id, surface: 'standalone',
    payload: {
      language: 'en', data_sources: { ledger: { artifact: 'art_' + 'c'.repeat(32) } },
      params: {
        focus: { type: 'text', max_length: 32, default: '', transient: true },
        person: { type: 'text', max_length: 32, default: '', transient: true },
      },
      actions: {
        edit_person: { label: 'Edit person', workflow: 'wf_edit', inputs: {
          person: { type: 'text', max_length: 40, label: 'Person' }, given: { type: 'text', max_length: 80, label: 'Name' } } },
      },
      blocks: [
        { type: 'person_grid', people: bind, open_param: 'person' },
        { type: 'person_profile', param: 'person', focus_param: 'focus', person: bind, facts: bind, relatives: bind, actions: [
          { run: 'edit_person', label: 'Edit', icon: 'pencil', inputs: { person: 'id', given: 'name' } },
        ] },
      ],
    },
  } });
}

/** What a browser's page translation does to the DOM: every text node moves into new elements. */
function translatePage(root: Element) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const texts: Text[] = [];
  while (walker.nextNode()) if (walker.currentNode.textContent?.trim()) texts.push(walker.currentNode as Text);
  for (const text of texts) {
    const outer = document.createElement('font');
    const inner = outer.appendChild(document.createElement('font'));
    inner.textContent = text.data;
    text.replaceWith(outer);
  }
}

beforeAll(async () => {
  await Promise.all([import('./genealogy/PersonGridBlock.svelte'), import('./genealogy/PersonProfileBlock.svelte'),
    import('./ActionControl.svelte'), import('./live-data-controller'), import('./actions-runtime'),
    import('lucide-svelte/icons/pencil')]);
}, 60_000);
beforeEach(() => {
  people = [father, son];
  aliases = [];
  posted.length = 0;
  hold = undefined;
  localStorage.clear();
  history.replaceState({}, '', '/family');
  vi.stubGlobal('EventSource', Events);
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    await hold;
    return Response.json(evaluate(String(input)));
  }));
  vi.mocked(request).mockImplementation(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posted.push(JSON.parse(String(init.body)).inputs);
      throw new Error('Recorded.');
    }
    return { items: [], can_act: true, can_inspect: false } as never;
  });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it.each([['as rendered', false], ['translated by the browser', true]])(
  'names the person its details and actions belong to after a relative opens, %s', async (_page, translated) => {
    show();
    await fireEvent.click(await screen.findByRole('button', { name: 'Adam Example, 1880–1920' }));
    const sheet = await screen.findByRole('dialog', { name: 'Adam Example' });
    await within(sheet).findByText('P1');
    if (translated) translatePage(sheet);

    let release = () => {};
    hold = new Promise(resolve => { release = resolve; });
    await fireEvent.click(within(sheet).getByRole('button', { name: 'Boris Example, 1910–1950' }));
    // Known from the grid, the son is named while his details load, and nothing can be edited yet.
    expect(sheet).toHaveTextContent('Boris Example');
    expect(sheet).not.toHaveTextContent('Adam Example');
    expect(within(sheet).queryByRole('button', { name: 'Edit' })).toBeNull();
    release();
    await within(sheet).findByText('P2');

    expect(sheet.querySelector('.profile-header-title')).toHaveTextContent('Boris Example');
    const hero = within(sheet).getByRole('heading', { level: 2 }).parentElement!;
    expect(hero).toHaveTextContent('1910–1950');
    expect([...hero.querySelectorAll('dd')].map(value => value.textContent)).toEqual(['1910', '1950']);
    expect(within(sheet).getByRole('img', { name: 'Photo: Boris Example' })).toBeInTheDocument();

    await fireEvent.click(await within(sheet).findByRole('button', { name: 'Edit' }, { timeout: 20_000 }));
    const form = await screen.findByRole('dialog', { name: 'Edit person' });
    await fireEvent.click(within(form).getByRole('button', { name: 'Edit person' }));
    await waitFor(() => expect(posted).toEqual([{ person: 'P2', given: 'Boris Example' }]), { timeout: 10_000 });
  }, 60_000);

it('shows a corrected name and the remaining rows of the open person on a translated page', async () => {
  aliases = ['Old alias', 'Kept alias'];
  show();
  await fireEvent.click(await screen.findByRole('button', { name: 'Adam Example, 1880–1920' }));
  const sheet = await screen.findByRole('dialog', { name: 'Adam Example' });
  await within(sheet).findByText('P1');
  translatePage(sheet);
  people = [{ ...father, name: 'Adam Corrected' }, son];
  aliases = ['Kept alias'];
  Events.current!.change();
  await waitFor(() => expect(within(sheet).getByRole('heading', { level: 2 })).toHaveTextContent('Adam Corrected'));
  expect(sheet.querySelector('.profile-header-title')).toHaveTextContent('Adam Corrected');
  expect([...sheet.querySelectorAll('.profile-facts dd')].map(value => value.textContent)).toEqual(['Kept alias', 'P1']);
});
