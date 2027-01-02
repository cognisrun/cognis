import { describe, expect, it } from 'vitest';
import type { PackageConfigurationSummary } from '$lib/types/api';
import { storeFixtures } from '$lib/store.fixtures';
import { packagesSource } from '$lib/packages.fixtures';
import {
  comesWithCognis, discoverRows, heroListings, integrationListings, launcherOrder, listingAction, orderShots, readmeParts, searchListings, webUrl, withoutTitle,
} from './store';

const { household, reading, journal, categories, storeCatalog, followupSummary, officialCatalog, checklist } = storeFixtures(packagesSource());

const app = (title: string, patch: Partial<PackageConfigurationSummary> = {}): PackageConfigurationSummary =>
  ({ ...followupSummary, id: `pcfg_${title}`, title, health_status: 'ok', health_issue_count: 0, status: 'active', ...patch });

describe('launcher order', () => {
  it('puts apps that need attention first, then sorts by name, and leaves removed apps out', () => {
    const ordered = launcherOrder([
      app('Zeta'), app('alpha'), app('Mid', { health_status: 'error' }), app('Beta', { status: 'needs_attention' }),
      app('Gone', { status: 'removed' }), app('Aardvark', { health_status: 'warning' }),
    ]);
    expect(ordered.map((item) => item.title)).toEqual(['Aardvark', 'Beta', 'Mid', 'alpha', 'Zeta']);
  });
});

describe('store search', () => {
  const listings = [journal, household, reading];
  const find = (query: string) => searchListings(listings, categories, query).map((item) => item.name);

  it('matches name, tagline, keywords, publisher and the category label', () => {
    expect(find('journal')).toEqual(['Journal']);
    expect(find('what is due')).toEqual(['Household Budget']);
    expect(find('reminders')).toEqual(['Journal']);
    expect(find('example labs')).toEqual(['Household Budget']);
    expect(find('Money')).toEqual(['Household Budget']);
  });

  it('needs every word to match and returns all listings for a blank query', () => {
    expect(find('journal bills')).toEqual([]);
    expect(find('  ')).toHaveLength(3);
  });
});

describe('discover rows', () => {
  it('lists the source sections only, leaving empty ones out and packages that come with Cognis to their strip', () => {
    const rows = discoverRows(storeCatalog());
    expect(rows.map((row) => row.title)).toEqual(['Shared in this Cognis']);
    expect(rows[0].listings.map((item) => item.name)).toEqual(['Household Budget']);
    expect(comesWithCognis(storeCatalog()).map((item) => item.name)).toEqual(['Journal', 'Reading Log']);
  });

  it('gives integrations their own section instead of the Comes with Cognis strip', () => {
    const catalog = storeCatalog();
    const journal = catalog.listings.find((item) => item.name === 'Journal')!;
    catalog.listings = [...catalog.listings, { ...journal, package_id: 'cognis.github', name: 'GitHub', kind: 'integration' }];
    expect(comesWithCognis(catalog).map((item) => item.name)).toEqual(['Journal', 'Reading Log']);
    expect(integrationListings(catalog).map((item) => item.name)).toEqual(['GitHub']);
  });

  it('puts the store’s newest row first, in the server’s order, and only what it lists', () => {
    const catalog = officialCatalog();
    catalog.new_on_store = ['acme.notes'];
    expect(discoverRows(catalog).map((row) => [row.title, row.listings.map((item) => item.package_id)])).toEqual([
      ['New on Cognis Store', ['acme.notes']],
    ]);
  });
});

describe('hero', () => {
  it('takes the server’s heroes in order and never a package that comes with Cognis or is not from the store', () => {
    const catalog = officialCatalog();
    expect(heroListings(catalog).map((item) => item.package_id)).toEqual(['acme.ledger', 'acme.notes']);
    catalog.heroes = ['cognis.journal', 'acme.notes', 'acme.unknown'];
    expect(heroListings(catalog).map((item) => item.package_id)).toEqual(['acme.notes']);
    const local = { ...household, package_id: 'acme.notes', source: 'instance' as const };
    expect(heroListings({ ...catalog, listings: [local], heroes: ['acme.notes'] })).toEqual([]);
  });
});

describe('card action', () => {
  const configurations = [app('Mine', { package_id: 'acme.notes', entry: null })];
  const notes = () => officialCatalog().listings.find((item) => item.package_id === 'acme.notes')!;

  it('reads Get for something not got, and leads to the product page where the Get sheet asks', () => {
    expect(listingAction(notes(), { configurations: [] })).toEqual({ kind: 'get', label: 'Get', href: '/store/acme.notes' });
    expect(listingAction(notes(), { configurations: [], projectId: 'proj_a' })?.href).toBe('/store/acme.notes?project=proj_a');
  });

  it('reads Update when a newer version waits, before Open', () => {
    expect(listingAction({ ...notes(), installed_version: '1.0.0', update_available: true }, { configurations }))
      .toEqual({ kind: 'update', label: 'Update', href: '/store/acme.notes' });
  });

  it('reads Open for an app the person set up: the app itself, or the launcher when there are several', () => {
    expect(listingAction({ ...notes(), installed_version: '1.0.0' }, { configurations })).toEqual({ kind: 'open', label: 'Open', href: '/apps/pcfg_Mine' });
    const two = [...configurations, app('Other', { package_id: 'acme.notes', entry: null })];
    expect(listingAction({ ...notes(), installed_version: '1.0.0' }, { configurations: two })?.href).toBe('/apps');
  });

  it('says a newer Cognis is needed instead of Get, and shows a viewer nothing to do', () => {
    const ledger = officialCatalog().listings.find((item) => item.package_id === 'acme.ledger')!;
    expect(listingAction(ledger, { configurations: [] })).toEqual({ kind: 'blocked', label: 'Requires Cognis 99.0.0', href: null });
    expect(listingAction(ledger, { configurations: [], viewer: true })).toBeNull();
    expect(listingAction(notes(), { configurations: [], viewer: true })).toBeNull();
  });

  it('offers Set up for an app that is got but not set up, and nothing for a skill that is got', () => {
    expect(listingAction({ ...notes(), kind: 'app', installed_version: '1.0.0' }, { configurations: [] }))
      .toEqual({ kind: 'set-up', label: 'Set up', href: '/store/acme.notes' });
    expect(listingAction({ ...checklist, kind: 'skill', installed_version: '1.0.0' }, { configurations: [] })).toBeNull();
  });

  it('offers Set up for an integration that comes with Cognis and is not connected yet', () => {
    expect(listingAction({ ...notes(), kind: 'integration', installed_version: '1.0.0' }, { configurations: [] }))
      .toEqual({ kind: 'set-up', label: 'Set up', href: '/store/acme.notes' });
  });
});

describe('product page parts', () => {
  it('gives every part the README’s link references, wherever they are defined', () => {
    const parts = readmeParts('See the [guide][g].\n\n## What you get\n\n- **A** from [the docs][g]\n\n## More\n\nText.\n\n[g]: https://example.org/guide\n');
    expect(parts.about).toBe('See the [guide][g].\n\n[g]: https://example.org/guide');
    expect(parts.whatYouGet).toBe('- **A** from [the docs][g]\n\n[g]: https://example.org/guide');
    expect(parts.more).toBe('## More\n\nText.\n\n[g]: https://example.org/guide');
  });

  it('reads a definition whose destination is on the next line, and leaves definition-like text in a paragraph alone', () => {
    const parts = readmeParts('Read the [guide].\n\n## More\n\nA note\n[x]: is not a definition here.\n\n[guide]:\n   https://example.org/guide\n');
    expect(parts.about).toBe('Read the [guide].\n\n[guide]:\n   https://example.org/guide');
    expect(parts.more).toBe('## More\n\nA note\n[x]: is not a definition here.\n\n[guide]:\n   https://example.org/guide');
  });

  it('splits the README into About, an open What you get, and the rest, ignoring headings in code', () => {
    const parts = readmeParts('Intro text.\n\n## What you get\n\n- **A**\n- **B**\n\n## Good to know\n\n```md\n## not a heading\n```\n');
    expect(parts.about).toBe('Intro text.');
    expect(parts.whatYouGet).toBe('- **A**\n- **B**');
    expect(parts.more).toBe('## Good to know\n\n```md\n## not a heading\n```');
    expect(readmeParts('Only text.')).toEqual({ about: 'Only text.', whatYouGet: '', more: '' });
  });

  it('puts phone panels first and desktop captures last, keeping the publisher’s order within each', () => {
    const shots = ['a', 'wide1', 'b', 'wide2', 'c'].map((url) => ({ url }));
    const ordered = orderShots(shots, { wide1: 'wide', wide2: 'wide', a: 'phone' });
    expect(ordered.map((shot) => shot.url)).toEqual(['a', 'b', 'c', 'wide1', 'wide2']);
  });
});

describe('product description', () => {
  it('drops only a first heading that repeats the name', () => {
    expect(withoutTitle('# Journal\n\nBody', 'Journal')).toBe('Body');
    expect(withoutTitle('# Other\n\nBody', 'Journal')).toBe('# Other\n\nBody');
  });
});

describe('package links', () => {
  it('keeps http(s) URLs and drops every other scheme and anything unparsable', () => {
    expect(webUrl('https://example.org/support')).toBe('https://example.org/support');
    expect(webUrl('http://example.org')).toBe('http://example.org/');
    expect(webUrl('javascript:alert(1)')).toBeNull();
    expect(webUrl('data:text/html,x')).toBeNull();
    expect(webUrl('example.org')).toBeNull();
    expect(webUrl(null)).toBeNull();
  });
});
