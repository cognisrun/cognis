import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterAll, afterEach, beforeAll, expect, it, vi } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(async () => ({ items: [], can_act: false, can_inspect: false })),
}));
afterEach(cleanup);
// jsdom has no Web Animations; card transitions run in the real browser checks.
const originalAnimate = Object.getOwnPropertyDescriptor(Element.prototype, 'animate');
afterAll(() => {
  if (originalAnimate) Object.defineProperty(Element.prototype, 'animate', originalAnimate);
  else Reflect.deleteProperty(Element.prototype, 'animate');
});
beforeAll(async () => {
  Object.defineProperty(Element.prototype, 'animate', { configurable: true, value: vi.fn(() => ({
    cancel: vi.fn(), pause: vi.fn(), play: vi.fn(), finished: Promise.resolve(), currentTime: 0, onfinish: null,
    effect: { getComputedTiming: () => ({ progress: 1 }) },
  })) });
  await Promise.all([
    import('./genealogy/FamilyTreeBlock.svelte'), import('./genealogy/PersonProfileBlock.svelte'),
    import('./genealogy/PersonGridBlock.svelte'), import('./genealogy/PhotoGridBlock.svelte'),
  ]);
  globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver;
});

const photo = `art_${'a'.repeat(32)}`;
const unlisted = `art_${'b'.repeat(32)}`;
const scan = `art_${'c'.repeat(32)}`;
const media = {
  [`media_${'a'.repeat(32)}`]: { artifact_ref: photo, mime_type: 'image/jpeg' },
  [`media_${'c'.repeat(32)}`]: { artifact_ref: scan, mime_type: 'application/pdf' },
};
const people = [
  { id: 'I1', name: 'Jan Novák', birth: '1950', gender: 'M', photo },
  { id: 'I2', name: 'Marie Nováková', birth: '1952', gender: 'F', photo: unlisted },
  { id: 'I3', name: 'Petr Novák', birth: '1980', gender: 'M' },
];
const params = {
  focus: { type: 'text', max_length: 32, default: '', transient: true },
  person: { type: 'text', max_length: 32, default: '', transient: true },
};
const profile = {
  type: 'person_profile', param: 'person', focus_param: 'focus',
  person: [{ id: 'I1', name: 'Jan Novák', birth: '1950', photo, birth_text: '3. 5. 1950', birth_place: 'Lipová' }],
  events: [{ label: 'Narození', date: '3. 5. 1950', place: 'Lipová' }, { label: 'Sňatek', date: '1975' }],
  relatives: [{ relation: 'partner', id: 'I2', name: 'Marie Nováková', birth: '1952' },
    { relation: 'child', id: 'I3', name: 'Petr Novák', birth: '1980' }],
  photos: [{ photo, caption: 'Svatba' }, { photo: unlisted, caption: 'Nepovolená' }],
  // As the server sends them: a granted PDF, and a file outside the grant without its artifact.
  documents: [
    { id: 'D1', artifact: scan, title: 'Křestní list', date: '1950', kind: 'matrika', mime_type: 'application/pdf' },
    { id: 'D2', artifact: null, title: 'Dopis z fronty', mime_type: null },
  ],
  notes: [{ text: 'Pracoval jako kovář.' }],
  sources: [{ title: 'Matrika narozených', detail: 'fol. 12' }],
};

function show(blocks: Record<string, unknown>[]) {
  return render(RichDeliverable, { props: {
    surface: 'standalone', mediaUrlFor: (key: string) => `/media/${key}`,
    payload: { language: 'cs', params, media_manifest: media, blocks },
  } });
}

it('draws the tree around the focus with authorized photos only and opens a person card', async () => {
  const { container } = show([
    { type: 'family_tree', title: 'Strom', focus_param: 'focus', open_param: 'person', people, home: [{ id: 'I3' }],
      parents: [{ child: 'I3', parent: 'I1', relation: 'adopted' }, { child: 'I3', parent: 'I2' }] },
    profile,
  ]);
  const focus = await screen.findByRole('button', { name: 'Petr Novák, * 1980' });
  expect(focus).toHaveAttribute('aria-current', 'true');
  // The adoptive father's line is named in the document language; the mother's is not.
  expect([...container.querySelectorAll('.tree-relation')].map((label) => label.textContent)).toEqual(['adoptivní']);
  const cards = [...container.querySelectorAll('.tree-card')];
  expect(cards.map((card) => card.getAttribute('data-person')).sort()).toEqual(['I1', 'I2', 'I3']);
  // The photo the evaluation authorized loads; a reference outside the manifest shows the silhouette.
  expect(container.querySelector('[data-person="I1"] img')).toHaveAttribute('src', `/media/media_${'a'.repeat(32)}`);
  expect(container.querySelector('[data-person="I2"] img')).toBeNull();

  await fireEvent.click(screen.getByRole('button', { name: 'Jan Novák, * 1950' }));
  const card = await screen.findByRole('dialog', { name: 'Jan Novák' });
  const body = within(card);
  expect(body.getByRole('heading', { level: 2, name: 'Jan Novák' })).toBeInTheDocument();
  expect(body.getByText('3. 5. 1950, Lipová')).toBeInTheDocument();
  expect(body.getByText('Sňatek')).toBeInTheDocument();
  expect(body.getByText('Pracoval jako kovář.')).toBeInTheDocument();
  expect(body.getByText('Matrika narozených')).toBeInTheDocument();
  expect(body.getAllByRole('button', { name: /Zvětšit fotku/ })).toHaveLength(1);
  // A granted document opens and downloads from the media route; one outside the grant only names itself.
  const scanUrl = `/media/media_${'c'.repeat(32)}`;
  expect(body.getByRole('link', { name: 'Křestní list' })).toHaveAttribute('href', scanUrl);
  expect(body.getByText('matrika · 1950')).toBeInTheDocument();
  expect(body.getByRole('link', { name: 'Otevřít: Křestní list' })).toHaveAttribute('target', '_blank');
  expect(body.getByRole('link', { name: 'Stáhnout: Křestní list' })).toHaveAttribute('download');
  expect(body.getByText('Dopis z fronty')).toBeInTheDocument();
  expect(body.getByText('Soubor není k dispozici')).toBeInTheDocument();
  expect(body.queryByRole('link', { name: /Dopis z fronty/ })).toBeNull();

  // A relative opens in the same card from what the tree already knows.
  await fireEvent.click(body.getByRole('button', { name: 'Marie Nováková, * 1952' }));
  expect(await screen.findByRole('dialog', { name: 'Marie Nováková' })).toBeInTheDocument();
});

it('expands a line in place without moving the focus, and collapses the tree again', async () => {
  const line = [...people,
    { id: 'G1', name: 'Josef Novák', birth: '1920', gender: 'M' },
    { id: 'G2', name: 'Karel Novák', birth: '1890', gender: 'M' },
    { id: 'G3', name: 'Václav Novák', birth: '1860', gender: 'M' }];
  const { container } = show([
    { type: 'family_tree', title: 'Strom', focus_param: 'focus', open_param: 'person', people: line, home: [{ id: 'I3' }],
      ancestors: 1, parents: [{ child: 'I3', parent: 'I1' }, { child: 'I3', parent: 'I2' },
        { child: 'I1', parent: 'G1' }, { child: 'G1', parent: 'G2' }, { child: 'G2', parent: 'G3' }] },
  ]);
  const shown = () => [...container.querySelectorAll('.tree-card')].map((card) => card.getAttribute('data-person')).sort();
  await screen.findByRole('button', { name: 'Petr Novák, * 1980' });
  expect(shown()).toEqual(['I1', 'I2', 'I3']);

  await fireEvent.click(screen.getByRole('button', { name: 'Rozbalit předky: Jan Novák' }));
  expect(shown()).toEqual(['G1', 'G2', 'I1', 'I2', 'I3']);
  expect(screen.getByRole('button', { name: 'Petr Novák, * 1980' })).toHaveAttribute('aria-current', 'true');
  await fireEvent.click(screen.getByRole('button', { name: 'Rozbalit předky: Karel Novák' }));
  expect(shown()).toContain('G3');

  await fireEvent.click(screen.getByRole('button', { name: 'Sbalit strom' }));
  expect(shown()).toEqual(['I1', 'I2', 'I3']);
  await fireEvent.click(screen.getByRole('button', { name: 'Rozbalit všechny generace' }));
  expect(shown()).toEqual(['G1', 'G2', 'G3', 'I1', 'I2', 'I3']);
});

it('switches the tree to ancestor and descendant fans that open the same person card', async () => {
  const { container } = show([
    { type: 'family_tree', title: 'Strom', focus_param: 'focus', open_param: 'person', people, home: [{ id: 'I3' }],
      parents: [{ child: 'I3', parent: 'I1' }, { child: 'I3', parent: 'I2' }] },
    profile,
  ]);
  await screen.findByRole('button', { name: 'Petr Novák, * 1980' });
  expect(screen.getByRole('button', { name: 'Rozbalit všechny generace' })).toBeInTheDocument();

  await fireEvent.click(screen.getByRole('radio', { name: 'Předci' }));
  const fan = await screen.findByRole('group', { name: 'Vějíř předků' });
  expect(container.querySelector('.tree-card')).toBeNull();
  // The focus in the centre, the father on the left half and the mother on the right.
  expect(within(fan).getByRole('button', { name: 'Petr Novák, * 1980' })).toBeInTheDocument();
  expect([...fan.querySelectorAll('[data-person]')].map((wedge) => wedge.getAttribute('data-person'))).toEqual(['I3', 'I1', 'I2']);
  expect(screen.queryByRole('button', { name: 'Rozbalit všechny generace' })).toBeNull();

  await fireEvent.click(within(fan).getByRole('button', { name: 'Jan Novák, * 1950' }));
  expect(await screen.findByRole('dialog', { name: 'Jan Novák' })).toBeInTheDocument();
  // "Show in tree" refocuses the fan on the person; their descendants fan holds their son.
  await fireEvent.click(screen.getByRole('button', { name: 'Zobrazit ve stromu' }));
  await fireEvent.click(screen.getByRole('radio', { name: 'Potomci' }));
  const descendants = await screen.findByRole('group', { name: 'Vějíř potomků' });
  expect([...descendants.querySelectorAll('[data-person]')].map((wedge) => wedge.getAttribute('data-person'))).toEqual(['I1', 'I3']);
});

it('offers only the views a document lists, opening the first', async () => {
  const { container } = show([
    { type: 'family_tree', focus_param: 'focus', people, views: ['fan'], home: [{ id: 'I3' }],
      parents: [{ child: 'I3', parent: 'I1' }] },
  ]);
  const fan = await screen.findByRole('group', { name: 'Vějíř předků' });
  expect(screen.queryByRole('radiogroup')).toBeNull();
  expect(container.querySelector('.tree-card')).toBeNull();
  // The mother is not recorded: her slot says so to screen readers too.
  expect(within(fan).getByRole('img', { name: 'matka neuvedena' })).toBeInTheDocument();

  // Enter on the father refocuses the fan on him and keeps the keyboard on the new centre.
  const father = within(fan).getByRole('button', { name: 'Jan Novák, * 1950' });
  father.focus();
  await fireEvent.keyDown(father, { key: 'Enter' });
  await waitFor(() => expect(document.activeElement?.getAttribute('data-person')).toBe('I1'));
  expect(document.activeElement?.classList.contains('centre')).toBe(true);
});

it('shows a localized evidence chip only on the cards and rows that carry evidence', async () => {
  const rated = people.map(row => row.id === 'I1' ? { ...row, evidence: 'documented' }
    : row.id === 'I2' ? { ...row, evidence: null } : row);
  const { container } = show([
    { type: 'family_tree', title: 'Strom', focus_param: 'focus', open_param: 'person', people: rated, home: [{ id: 'I3' }],
      parents: [{ child: 'I3', parent: 'I1' }, { child: 'I3', parent: 'I2' }] },
    { ...profile,
      events: [{ label: 'Narození', evidence: 'family' }, { label: 'Sňatek' }],
      relatives: [{ relation: 'partner', id: 'I2', name: 'Marie Nováková', evidence: 'other_tree' },
        { relation: 'child', id: 'I3', name: 'Petr Novák', evidence: null }] },
  ]);
  const card = await screen.findByRole('button', { name: 'Jan Novák, * 1950, doloženo' });
  expect(within(card).getByText('doloženo')).toBeInTheDocument();
  expect(container.querySelectorAll('.tree-card .evidence-chip')).toHaveLength(1);

  await fireEvent.click(card);
  const body = within(await screen.findByRole('dialog', { name: 'Jan Novák' }));
  expect(body.getByText('rodinné podání').closest('li')).toHaveTextContent('Narození');
  expect(body.getByText('cizí strom').closest('li')).toHaveTextContent('Marie Nováková');
  expect(body.getByText('Sňatek').closest('li')!.querySelector('.evidence-chip')).toBeNull();
  expect(body.getByRole('button', { name: 'Petr Novák' }).querySelector('.evidence-chip')).toBeNull();
});

it('labels the evidence chip in the document language', async () => {
  const { container } = render(RichDeliverable, { props: {
    surface: 'standalone', mediaUrlFor: (key: string) => `/media/${key}`,
    payload: { language: 'en', params, blocks: [{ type: 'family_tree', title: 'Tree', focus_param: 'focus',
      people: [{ id: 'I1', name: 'Jan Novák', evidence: 'unknown' }], parents: [] }] },
  } });
  await screen.findByRole('button', { name: 'Jan Novák, unknown' });
  expect(container.querySelector('.tree-card .evidence-chip')).toHaveTextContent('unknown');
});

it('shows only the crop of a profile photo in every avatar of the person', async () => {
  const spies = [
    vi.spyOn(HTMLImageElement.prototype, 'naturalWidth', 'get').mockReturnValue(400),
    vi.spyOn(HTMLImageElement.prototype, 'naturalHeight', 'get').mockReturnValue(300),
  ];
  const cropped = people.map(row => row.id === 'I1' ? { ...row, photo_crop: [50, 0, 100, 50] } : row);
  const { container } = show([{ type: 'person_grid', people: cropped, open_param: 'person' }]);
  await screen.findByText('3 osoby');
  const image = container.querySelector<HTMLImageElement>('.genealogy-avatar img')!;
  await fireEvent.load(image);
  // The top right quarter is 200 x 150 px of a 400 x 300 photo: its centre 150 px square
  // (x 225-375, y 0-150) fills the frame.
  expect(parseFloat(image.style.width)).toBeCloseTo(400 / 150 * 100);
  expect(image.style.height).toBe('200%');
  expect(parseFloat(image.style.left)).toBeCloseTo(-150);
  expect(image.style.top).toBe('0%');
  for (const spy of spies) spy.mockRestore();
});

it('lists people and photos with search, and a photo names everyone pictured', async () => {
  show([
    { type: 'person_grid', people, open_param: 'person' },
    { type: 'photo_grid', open_param: 'person', photos: [
      { photo, caption: 'Svatba', person: 'I1', person_name: 'Jan Novák' },
      { photo, caption: 'Svatba', person: 'I2', person_name: 'Marie Nováková' },
    ] },
    profile,
  ]);
  expect(await screen.findByText('3 osoby')).toBeInTheDocument();
  await fireEvent.input(screen.getAllByRole('searchbox', { name: 'Hledat osobu' })[0], { target: { value: 'novakova' } });
  expect(screen.getByText('1 osoba')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Marie Nováková, * 1952' })).toBeInTheDocument();

  expect(screen.getByText('1 fotka')).toBeInTheDocument();
  await fireEvent.click(screen.getByRole('button', { name: 'Jan Novák' }));
  expect(await screen.findByRole('dialog', { name: 'Jan Novák' })).toBeInTheDocument();
});
