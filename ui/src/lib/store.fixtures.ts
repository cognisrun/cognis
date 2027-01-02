import type {
  PackageConfigurationDetail, PackageConfigurationSummary, PackageHealthIssue, StoreCapability, StoreCatalog, StoreListing, StoreProduct,
  StoreVersion,
} from '$lib/types/api';

/**
 * The Store API as the real routes answer it (tests/unit/test_store_ui_fixtures.py validates the recording against the
 * backend models). The recording holds one package, Journal; the other listings below only fill the shelves for
 * Discover and search: they copy Journal's recorded listing and change identity, text and source, nothing else.
 * Shared by vitest and the Playwright mock.
 */
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

export const FOLLOWUP_ID = 'pcfg_followup';
export const TEAM_ID = 'pcfg_team';
export const PROJECT_ID = 'proj_marketing';
export const TEAM_OWNER = 'alice@example.org';
export const TEAM_OWNER_NAME = 'Alice Novak';

/** A colleague's project app as a reader sees it: no task link, because the reader cannot open the colleague's task. */
export const TEAM_ISSUES: PackageHealthIssue[] = [
  {
    severity: 'error', code: 'task_failed', title: 'Scheduled run failed', resource_key: 'schedule.handler',
    message: 'The last scheduled run failed. Open it to see what happened.',
    schedule_id: 'sched_00000000000000000000000000000003', task_id: null,
  },
  {
    severity: 'warning', code: 'resource_missing', title: 'Something is missing', resource_key: 'schedule.review',
    message: 'Something this app set up is missing. Plan the change again to repair it.', schedule_id: null, task_id: null,
  },
];

/** Two errors and a warning, as the backend orders them (errors first). */
export const FOLLOWUP_ISSUES: PackageHealthIssue[] = [
  {
    severity: 'error', code: 'apply_failed', title: 'Changes didn’t finish', resource_key: null, schedule_id: null, task_id: null,
    message: 'The last change did not finish. Review the changes again to fix the setup.',
  },
  {
    severity: 'error', code: 'task_failed', title: 'Scheduled run failed', resource_key: 'schedule.handler',
    message: 'The last scheduled run failed. Open it to see what happened.',
    schedule_id: 'sched_00000000000000000000000000000001', task_id: 'task_00000000000000000000000000000001',
  },
  {
    severity: 'warning', code: 'schedule_disabled', title: 'Schedule turned off', resource_key: 'schedule.review',
    message: 'A schedule is off. Open it to turn it back on.', schedule_id: 'sched_00000000000000000000000000000002', task_id: null,
  },
];

/** What the fixtures build on: the recorded Store responses and a recorded configuration detail. */
export interface FixtureSource {
  recorded: {
    catalog: StoreCatalog; product: StoreProduct; instance_catalog: StoreCatalog; instance_products: StoreProduct[];
    /** Cognis Store: a catalog with a skill to get, an app that needs a newer Cognis and a bundled app that comes with one; its products; the same catalog when the store is unreachable. */
    official_catalog: StoreCatalog; official_products: StoreProduct[]; official_unreachable_catalog: StoreCatalog;
    /** Another instance: a catalog with an app to get and one the person got; the same when it does not answer; the products of both, and the publisher's own page over there before and after offering. */
    federated_catalog: StoreCatalog; federated_silent_catalog: StoreCatalog;
    federated_products: Record<'own' | 'own_offered' | 'get' | 'got' | 'get_silent' | 'got_silent', StoreProduct>;
  };
  configuration: PackageConfigurationDetail;
}

export function storeFixtures({ recorded, configuration }: FixtureSource) {
  const journal = clone(recorded.catalog.listings.find((item) => item.package_id === 'cognis.journal')!);
  const categories = clone(recorded.catalog.categories);
  const derived = (patch: Partial<StoreListing> & Pick<StoreListing, 'package_id' | 'name' | 'tagline' | 'category'>): StoreListing => ({
    ...journal, keywords: [], banner_url: null, installed_version: null, configuration_count: 0, health_status: null,
    icon_url: `/api/v1/store/packages/${patch.package_id}/versions/1.0.0/media/media/icon.svg`, ...patch,
  });
  const household = derived({
    package_id: 'example.household', name: 'Household Budget', tagline: 'Bills, budgets and what is due this month.',
    category: 'money', keywords: ['bills', 'budget'], source: 'instance', publisher: { id: 'example', name: 'Example Labs', verified: false, avatar_url: null, github_url: null, bio: null },
  });
  const reading = derived({
    package_id: 'example.reading', name: 'Reading Log', tagline: 'What you read, what is next and what to remember.',
    category: 'fun', keywords: ['books'],
  });

  const [followupSummary, personalSummary]: PackageConfigurationSummary[] = clone(recorded.product.configurations);
  // Default scenarios have current setups; update scenarios use the older recording.
  followupSummary.package_version = personalSummary.package_version = journal.installed_version!;
  const followupDetail: PackageConfigurationDetail = {
    ...clone(configuration), id: followupSummary.id, package_version: followupSummary.package_version, title: followupSummary.title, status: followupSummary.status,
    status_detail: followupSummary.status_detail, health_status: 'error', health_issue_count: FOLLOWUP_ISSUES.length,
    health: { status: 'error', issues: clone(FOLLOWUP_ISSUES) },
  };

  // A colleague's app in the project the caller can read but not change.
  const teamSummary: PackageConfigurationSummary = {
    ...clone(personalSummary), id: TEAM_ID, title: 'Team Journal', status: 'active', status_detail: null, health_status: 'error',
    health_issue_count: TEAM_ISSUES.length, project_id: PROJECT_ID, owner_email: TEAM_OWNER, owner_name: TEAM_OWNER_NAME, can_manage: false,
  };
  const teamDetail: PackageConfigurationDetail = {
    ...clone(configuration), ...teamSummary, health: { status: 'error', issues: clone(TEAM_ISSUES) },
  };

  function productOf(listing: StoreListing, configurations: PackageConfigurationSummary[]): StoreProduct {
    // The listing's own fields (counts, health) win over the recording, so a product never contradicts its catalog entry.
    if (listing.package_id === journal.package_id) return { ...clone(recorded.product), ...clone(listing), configurations };
    return {
      ...listing, description_md: `# ${listing.name}\n\n${listing.tagline}`, screenshots: [], capabilities: [], resources: [],
      versions: [{ version: '1.0.0', released_at: '2026-12-01', notes_md: 'First release.', capabilities: [], capabilities_grew: false, withdrawn: false, executable: false, release_digest: null, install_blocked: null, requires_cognis: null }],
      information: { size_bytes: null, license: 'Apache-2.0', requires_cognis: null, homepage: null, support: null, source_code: null,
        publisher_name: listing.publisher.name, source_label: 'Shared in this Cognis', languages: [] },
      configurations: [],
      executable: false, got: null, audiences: [], can_install: [], publisher_can_manage: false, publisher_visibility: null, offered_to_instances: null,
    };
  }

  // Instance packages: the recorded executable Notes (not got) and plain Checklist (got); the variants below change nothing but state.
  const notesRecorded = recorded.instance_products.find((item) => item.package_id === 'local.alice.notes')!;
  const checklist = clone(recorded.instance_products.find((item) => item.package_id === 'local.alice.checklist')!);
  const documents: StoreCapability = { code: 'creates_documents', label: 'Creates documents', detail: [], technical: [] };

  /** The executable Notes the caller has not got, as a set-up app. */
  function notesApp(patch: Partial<StoreProduct> = {}): StoreProduct {
    return { ...clone(notesRecorded), kind: 'app', ...clone(patch) };
  }

  /**
   * Notes the caller got at 1.0.0 with 1.1.0 out: it adds a capability and a host, so it needs their OK.
   * `pending`: the update was already offered and waits for the OK.
   */
  function notesWithGrownUpdate({ pending }: { pending: boolean }): StoreProduct {
    const first = clone(notesRecorded.versions[0]);
    const grown: StoreCapability[] = [
      ...clone(first.capabilities).map((item) => (item.code === 'network'
        ? { ...item, detail: [...item.detail, 'cdn.example.org'], technical: [...item.technical, 'cdn.example.org'] } : item)),
      clone(documents),
    ];
    const next: StoreVersion = { version: '1.1.0', released_at: '2026-12-10', notes_md: 'Notes 1.1.0 adds documents.', capabilities: grown, capabilities_grew: true, withdrawn: false, executable: true, release_digest: null, install_blocked: null, requires_cognis: null };
    return notesApp({
      latest_version: '1.1.0', installed_version: '1.0.0', update_available: true, capabilities: grown, versions: [next, first],
      got: { version: '1.0.0', pending_version: pending ? '1.1.0' : null },
      // What the server says the update adds: a new host inside the internet capability, and a whole new capability.
      audiences: [{
        audience: { type: 'user', id: null }, label: 'You', version: '1.0.0', pending_version: pending ? '1.1.0' : null, can_manage: true,
        update: {
          to_version: '1.1.0', needs_ok: true, becomes_executable: false,
          items: [{ code: 'network', new_capability: false, items: ['cdn.example.org'] }, { code: 'creates_documents', new_capability: true, items: [] }],
        },
      }],
      can_install: [],
    });
  }

  /** The recorded catalog plus the two shelf fillers. */
  function storeCatalog(): StoreCatalog {
    return { categories, featured: clone(journal), listings: [clone(journal), clone(household), clone(reading)], store_status: 'ok', new_on_store: [], heroes: [], instances: [] };
  }

  /** Cognis Store as recorded: `acme.notes` can be got, `acme.ledger` needs a newer Cognis, `cognis.journal` comes with a later one. */
  const officialCatalog = (): StoreCatalog => clone(recorded.official_catalog);
  const unreachableCatalog = (): StoreCatalog => clone(recorded.official_unreachable_catalog);
  const federatedCatalog = (): StoreCatalog => clone(recorded.federated_catalog);
  const silentCatalog = (): StoreCatalog => clone(recorded.federated_silent_catalog);
  const federatedProduct = (name: keyof typeof recorded.federated_products): StoreProduct => clone(recorded.federated_products[name]);
  const officialProduct = (id: string): StoreProduct => clone(recorded.official_products.find((item) => item.package_id === id)!);

  /**
   * Store apps with real art for the look: copies of the recorded store listing `acme.notes` with another identity and
   * media under the store media route. Car service book has a banner, five phone panels and a desktop capture (in
   * the publisher's order: the capture first, so the page must put it last); Coffee brewer a banner; Family tree none.
   */
  const recordedStore = () => clone(recorded.official_catalog.listings.find((item) => item.package_id === 'acme.notes')!);
  const media = (id: string, name: string) => `/api/v1/store/media/store/${id}/1.0.0/${name}`;
  const showcaseListing = (id: string, patch: Partial<StoreListing>): StoreListing => ({
    ...recordedStore(), package_id: id, kind: 'app', icon_url: media(id, 'icon.svg'), banner_url: media(id, 'banner.webp'), ...patch,
  });
  const CAR_ID = 'acme.car-service-book';
  const showcase = (): StoreListing[] => [
    showcaseListing(CAR_ID, { name: 'Car service book', tagline: 'Services, inspections and costs for every car you own.', category: 'home' }),
    showcaseListing('acme.coffee-brewer', { name: 'Coffee brewer', tagline: 'Recipes, a brew timer and a tasting log for your coffee.', category: 'fun' }),
    showcaseListing('acme.family-tree', { name: 'Family tree', tagline: 'Your family, their stories and places, kept together.', category: 'family', banner_url: null }),
  ];
  const CAR_PANELS = ['Every car at a glance', 'Your cars, not a spreadsheet', 'Log a service in seconds', 'See what each car really costs', 'Your agent keeps the book'];
  function showcaseProduct(id: string): StoreProduct | null {
    const listing = showcase().find((item) => item.package_id === id);
    if (!listing) return null;
    const base = clone(recorded.official_products.find((item) => item.package_id === 'acme.notes')!);
    const car = id === CAR_ID;
    return {
      ...base, ...listing,
      description_md: car
        ? '# Car service book\n\nOne place for every car you own: when the next service or inspection is due, what you spent, and what was done.'
          + ' Your agent reminds you before a deadline and logs a service from a photo of the receipt.\n\n'
          + '## What you get\n\n- **A garage dashboard.** Each car with its next due item and what it cost this year.\n'
          + '- **A weekly check.** A scheduled run looks for anything due in the next month.\n'
          + '- **An agent skill.** Ask in chat to log a service or compare costs.\n'
          + '- **Your own data.** Everything stays in your Cognis, in a table you can export.\n\n'
          + '## Good to know\n\nCosts are in the currency you choose at setup.'
        : `# ${listing.name}\n\n${listing.tagline}`,
      screenshots: car
        ? [{ url: media(id, 'screenshot-desktop.webp'), caption: 'The garage on a wide screen' },
          ...CAR_PANELS.map((caption, index) => ({ url: media(id, `panel-${index + 1}.webp`), caption }))]
        : [],
      information: { ...base.information, license: 'MIT', requires_cognis: '0.24.0', publisher_name: listing.publisher.name },
      versions: base.versions.map((item) => ({ ...item, notes_md: `First release of ${listing.name}.` })),
    };
  }

  return { CAR_ID, showcase, showcaseProduct, officialCatalog, unreachableCatalog, officialProduct, federatedCatalog, silentCatalog, federatedProduct, PACKAGE_ID: journal.package_id, categories, journal, household, reading, followupSummary, personalSummary, followupDetail, teamSummary, teamDetail, productOf, storeCatalog, notesApp, notesWithGrownUpdate, checklist };
}
