import { existsSync, readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import type { StoreProduct } from '../src/lib/types/api';
import { FOLLOWUP_ID, FOLLOWUP_ISSUES, PROJECT_ID, TEAM_ID, storeFixtures } from '../src/lib/store.fixtures';

/**
 * The recorded packages and Store APIs (see store.fixtures.ts). Journal's media comes from the repository;
 * the other listings get a plain glyph.
 */
export const packages = JSON.parse(readFileSync(new URL('./fixtures/packages-api.json', import.meta.url), 'utf8'));
const mediaRoot = new URL('../../cognis/system_skills/journal/media/', import.meta.url);
const recorded = JSON.parse(readFileSync(new URL('./fixtures/store-api.json', import.meta.url), 'utf8'));
/** The bundled Journal release the recording was made with. */
export const JOURNAL_VERSION: string = recorded.product.installed_version;
const showcaseRoot = new URL('./fixtures/store-showcase/', import.meta.url);
const { CAR_ID, showcase, showcaseProduct, PACKAGE_ID, household, productOf, storeCatalog, officialCatalog, unreachableCatalog, officialProduct, followupDetail, followupSummary, personalSummary, teamSummary, teamDetail, notesApp, notesWithGrownUpdate } = storeFixtures({ recorded, configuration: packages.configuration });

/** The executable instance app of phase B (recorded as `local.alice.notes`, shown here as an app that is set up). */
export const NOTES_ID = 'local.alice.notes';
export { CAR_ID, PACKAGE_ID, FOLLOWUP_ID, PROJECT_ID, TEAM_ID };
/** Cognis Store as recorded: a skill that can be got, an app that needs a newer Cognis. */
export const STORE_SKILL_ID = 'acme.notes';
export const STORE_BLOCKED_ID = 'acme.ledger';
export const STORE_SKILL_DIGEST: string = officialProduct(STORE_SKILL_ID).versions[0].release_digest!;
export const CONFIGURATION_ID: string = packages.configuration.id;
export const PERSONAL_ID: string = personalSummary.id;
/** The entry document of the personal journal when `entry` is set. */
export const ENTRY_ID = 'dlv_journal_entry';

/** Display names of the agents in the recorded journal's resources (their IDs are atlas, brook and cedar). */
export const AGENT_NAMES = { atlas: 'Research helper', brook: 'Inbox helper', cedar: 'Weekly planner' } as const;
const agent = (agent_id: string, display_name: string) => ({
  agent_id, name: agent_id, display_name, agent_type: 'primary', status: 'active', avatar_url: null, avatar_image_id: null,
});
const AGENTS = [
  agent('agent-stage39', 'Stage 39 Agent'),
  ...Object.entries(AGENT_NAMES).map(([id, name]) => agent(id, name)),
];

/** The caller's agents; the first two work in the project, the others do not. */
const PROJECT_AGENTS = ['atlas', 'brook'];
const projectAgent = (agentId: string) => ({
  project_id: PROJECT_ID, agent_id: agentId, agent_name: agentId, agent_display_name: AGENT_NAMES[agentId as keyof typeof AGENT_NAMES],
  agent_description: null, agent_avatar_url: null, agent_owner_email: 'owner@cognis.test', is_default: false, executor_scope: 'inherit',
  shared_with_members: false, added_by: 'owner@cognis.test', is_owned_by_caller: true, created_at: null, updated_at: null,
});
const project = (id: string, name: string, role: string, extra: Record<string, unknown> = {}) => ({
  project_id: id, owner_email: role === 'owner' ? 'owner@cognis.test' : 'alice@example.org', name, description: null, instructions: null,
  default_workflow_id: null, avatar_image_id: null, avatar_url: null, metadata: {}, status: 'active', sources: [], workflow_ids: [],
  active_schedule_count: 0, grants: [], agents: [], skills: [], apps: [], is_shared_with_me: role !== 'owner', shared_by_email: role === 'owner' ? null : 'alice@example.org',
  granted_permission: null, caller_role: role, is_readonly_for_caller: role === 'viewer', created_at: null, updated_at: null, ...extra,
});

export interface StoreMockOptions {
  /** Phase P: a Marketing project the caller works in, a colleague's app in it, and a project they can only read. */
  projects?: boolean;
  /** The caller's role in the Marketing project. */
  projectRole?: 'owner' | 'manager' | 'member' | 'viewer';
  apply?: 'done' | 'failed';
  /** The app set up by an applied plan has no dashboard, so its app page is where the person lands. */
  withoutDashboard?: boolean;
  /** Dashboard notification for the unhealthy app; dismissing it empties the list. */
  notification?: boolean;
  /** A second read of the follow-up journal finds its problems fixed. */
  recovers?: boolean;
  /** The status of the dismiss request; 409 answers `stale_incident`, after which the incident has changed. */
  dismissStatus?: number;
  /** The personal journal has an entry document (`ENTRY_ID`), so tapping its tile opens the document instead of the app page. */
  entry?: boolean;
  /** One saved Journal still on the recorded older version. */
  bundledUpdate?: boolean;
  /** Phase B: an executable instance app. `get`: not got yet. `update`: got at 1.0.0, and 1.1.0 can do more, so it waits for the OK. */
  instance?: 'get' | 'update' | 'clean';
  /** Phase C: what Cognis Store answers. `ok` lists its apps beside the others; `unreachable` and `disabled` list none. */
  official?: 'ok' | 'unreachable' | 'disabled';
  /** With `official: 'ok'`: three store apps with real art (Car service book, Coffee brewer, Family tree) lead the hero. */
  showcase?: boolean;
}

/** An issue ID as the backend builds it: `issue_` and 20 hex characters of a hash. */
export const ISSUE_ID = 'issue_3f1c9a7e52b0d4861a2c';

const types: Record<string, string> = { svg: 'image/svg+xml', webp: 'image/webp', png: 'image/png' };
const glyph = (hue: number) => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" fill="hsl(${hue} 55% 45%)"/><circle cx="32" cy="32" r="14" fill="white" opacity=".9"/></svg>`;

/** Mocks the packages, store and dashboard-issue routes; returns what the page sent. */
export async function installStoreMock(page: Page, options: StoreMockOptions = {}) {
  const { apply = 'done', notification = false, dismissStatus = 200, projects = false, projectRole = 'manager' } = options;
  let applied = false;
  let dismissed = false;
  let followupReads = 0;
  let recovered = false;
  let dismissAttempted = false;
  const clean = options.instance === 'clean';
  let notesGot = options.instance === 'update' || clean;
  let notesAccepted = false;
  let storeSkillGot = false;
  const requests: { method: string; path: string; body: any }[] = [];
  // One state feeds every response: the recording's follow-up (error) and personal (ok) configurations, a third once a
  // setup is applied, and the follow-up turning healthy once its problems are checked again.
  const followup = () => (recovered
    ? { ...followupSummary, status: 'active', status_detail: null, health_status: 'ok', health_issue_count: 0 } : followupSummary);
  const personal = { ...personalSummary, entry: options.entry ? { kind: 'deliverable' as const, id: ENTRY_ID, title: null } : personalSummary.entry };
  if (options.bundledUpdate) personal.package_version = recorded.product.configurations[1].package_version;
  // With `instance: 'update'` the person also has a Notes app set up, whose tile then offers the update.
  const notesSetUp = { ...personalSummary, id: 'pcfg_notes', package_id: NOTES_ID, package_version: '1.0.0', package_name: 'Notes', title: 'Notes', entry: options.entry ? personal.entry : null, badge: 0 };
  const configurations = () => options.bundledUpdate ? [personal] : [
    followup(), personal, ...(applied ? [packages.configurations[0]] : []), ...(projects ? [teamSummary] : []),
    ...(options.instance === 'update' || clean ? [notesSetUp] : []),
  ];
  const marketing = () => project(PROJECT_ID, 'Marketing', projectRole, {
    agents: PROJECT_AGENTS.map(projectAgent),
    apps: projects ? [{
      configuration_id: TEAM_ID, package_id: PACKAGE_ID, title: teamSummary.title, health_status: teamSummary.health_status,
      icon_url: teamSummary.icon_url, entry: options.entry ? personal.entry : teamSummary.entry,
    }] : [],
  });
  const worst = () => {
    const all = configurations();
    return all.some((item) => item.health_status === 'error') ? 'error' : all.some((item) => item.health_status === 'warning') ? 'warning' : 'ok';
  };
  const catalog = () => {
    const value = storeCatalog();
    if (options.official) {
      const official = options.official === 'ok' ? officialCatalog() : unreachableCatalog();
      value.store_status = options.official === 'disabled' ? 'disabled' : official.store_status;
      value.new_on_store = official.new_on_store;
      const journal = value.listings.find((item) => item.package_id === PACKAGE_ID)!;
      journal.comes_with = official.listings.find((item) => item.package_id === PACKAGE_ID)?.comes_with ?? null;
      value.listings.push(...official.listings.filter((item) => item.source === 'store').map((item) => (
        item.package_id === STORE_SKILL_ID && storeSkillGot ? { ...item, installed_version: '1.0.0' } : item)));
      if (options.official === 'ok') value.featured = official.featured;
      if (options.official === 'ok') value.heroes = official.heroes;
      if (options.official === 'ok' && options.showcase) {
        const art = showcase();
        value.listings.push(...art);
        value.heroes = [...art.filter((item) => item.banner_url).map((item) => item.package_id), ...value.heroes];
        value.new_on_store = [...art.map((item) => item.package_id), ...value.new_on_store];
      }
    }

    for (const listing of [...value.listings, ...(value.featured ? [value.featured] : [])]) {
      if (listing.package_id !== PACKAGE_ID) continue;
      listing.configuration_count = configurations().filter((item) => item.package_id === PACKAGE_ID).length;
      listing.health_status = worst();
    }
    return value;
  };
  const listings = () => catalog().listings;
  const notes = (): StoreProduct => {
    if (options.instance === 'update' || clean) {
      const waiting = notesWithGrownUpdate({ pending: !notesAccepted && !clean });
      waiting.configurations = [notesSetUp];
      waiting.configuration_count = 1;
      if (clean) {
        const audience = waiting.audiences[0];
        audience.update = { to_version: '1.1.0', needs_ok: false, becomes_executable: false, items: [] };
        const first = waiting.versions.find(v => v.version === '1.0.0')!;
        waiting.versions = [first, { ...first, version: '1.1.0' }];
      }
      return notesAccepted
        ? { ...waiting, update_available: false, installed_version: '1.1.0', got: { version: '1.1.0', pending_version: null },
          audiences: [{ ...waiting.audiences[0], version: '1.1.0', pending_version: null, update: null }] }
        : waiting;
    }
    const offered = notesApp();
    return notesGot
      ? { ...offered, installed_version: '1.0.0', got: { version: '1.0.0', pending_version: null }, can_install: [],
        audiences: [{ audience: { type: 'user', id: null }, label: 'You', version: '1.0.0', pending_version: null, can_manage: true, update: null }] }
      : offered;
  };

  await page.route((url) => /^\/api\/v1\/(packages|package-|store|dashboard\/issues|agents$|projects(\/|$))/.test(url.pathname), async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    const body = request.postData() ? JSON.parse(request.postData()!) : null;
    if (method !== 'GET') requests.push({ method, path, body });
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value });

    if (path.startsWith('/api/v1/projects')) {
      // Other project routes belong to the page fixtures; the Marketing project is answered here.
      if (!projects) return route.fallback();
      if (path === '/api/v1/projects') return json([marketing(), project('proj_legal', 'Legal', 'viewer')]);
      if (path === `/api/v1/projects/${PROJECT_ID}`) return json(marketing());
      if (/^\/api\/v1\/projects\/[^/]+\/(conversations\/page|tasks\/page)$/.test(path)) return json({ items: [], cursor: null, next_cursor: null, has_more: false });
      if (path === `/api/v1/projects/${PROJECT_ID}/activity`) return json({ deliverables: [], artifacts: [] });
      return route.fallback();
    }
    if (path === '/api/v1/agents') {
      // The agents the journal's resources belong to, beside the one the setup form picks.
      return json({ items: [...AGENTS], cursor: null, has_more: false });
    }
    if (path === '/api/v1/store/catalog') {
      const value = catalog();
      return json(options.instance ? { ...value, listings: [...value.listings, notes()] } : value);
    }
    if (options.official && path.startsWith('/api/v1/store/media/publisher/')) {
      return route.fulfill({ status: 200, contentType: 'image/svg+xml', body: glyph(150) });
    }
    const art = /^\/api\/v1\/store\/media\/store\/acme\.(car-service-book|coffee-brewer|family-tree)\/[^/]+\/(.+)$/.exec(path);
    if (options.showcase && art) {
      const short = { 'car-service-book': 'car', 'coffee-brewer': 'coffee', 'family-tree': 'tree' }[art[1]]!;
      const name = art[2] === 'screenshot-desktop.webp' ? 'desktop.webp' : art[2];
      const file = new URL(`${short}-${name}`, showcaseRoot);
      return existsSync(file)
        ? route.fulfill({ status: 200, contentType: types[name.split('.').pop()!], body: readFileSync(file) })
        : json({ error: { code: 'not_found', message: 'No such media' } }, 404);
    }
    if (options.showcase) {
      const product = /^\/api\/v1\/store\/packages\/(acme\.[^/]+)$/.exec(path);
      const found = product ? showcaseProduct(decodeURIComponent(product[1])) : null;
      if (found) return json(found);
    }
    if (options.official && path.startsWith('/api/v1/store/media/store/')) {
      return route.fulfill({ status: 200, contentType: 'image/svg+xml', body: glyph(path.includes(STORE_SKILL_ID) ? 260 : 330) });
    }
    if (options.official === 'ok' && path.startsWith(`/api/v1/store/packages/${STORE_SKILL_ID}`)) {
      const offered = officialProduct(STORE_SKILL_ID);
      if (path.endsWith('/install')) storeSkillGot = true;
      return json(storeSkillGot ? { ...offered, installed_version: '1.0.0', got: { version: '1.0.0', pending_version: null }, can_install: [] } : offered);
    }
    if (options.official === 'ok' && path === `/api/v1/store/packages/${STORE_BLOCKED_ID}`) return json(officialProduct(STORE_BLOCKED_ID));
    if (options.instance && path.startsWith(`/api/v1/store/packages/${NOTES_ID}`)) {
      if (path === `/api/v1/store/packages/${NOTES_ID}`) return json(notes());
      if (path.endsWith('/install')) { notesGot = true; return json(notes()); }
      if (path.endsWith('/update')) {
        notesAccepted = clean || notesAccepted || body.accept === true;
        return json({ package_id: NOTES_ID, version: body.version, changes: [
          { audience: { type: 'user', id: null }, version: notesAccepted ? body.version : '1.0.0', pending_version: notesAccepted ? null : body.version, outcome: clean ? 'updated' : notesAccepted ? 'accepted' : 'pending' }] });
      }
    }
    if (options.instance && path === `/api/v1/packages/${NOTES_ID}`) {
      return notesGot ? json({ ...packages.package, id: NOTES_ID, name: 'Notes', configurations: [] })
        : json({ error: { code: 'package_not_installed', message: 'Get this app first, then set it up.' } }, 403);
    }
    const media = /^\/api\/v1\/store\/packages\/([^/]+)\/versions\/[^/]+\/media\/media\/(.+)$/.exec(path);
    if (media) {
      // Journal's media is the real file; a missing file fails the request like the real route would.
      if (media[1] === PACKAGE_ID) {
        const file = new URL(media[2], mediaRoot);
        return existsSync(file)
          ? route.fulfill({ status: 200, contentType: types[media[2].split('.').pop()!], body: readFileSync(file) })
          : json({ error: { code: 'not_found', message: 'No such media' } }, 404);
      }
      return route.fulfill({ status: 200, contentType: 'image/svg+xml', body: glyph(media[1] === household.package_id ? 200 : 20) });
    }
    const product = /^\/api\/v1\/store\/packages\/([^/]+)$/.exec(path);
    if (product) {
      const listing = listings().find((item) => item.package_id === decodeURIComponent(product[1]));
      return listing ? json(productOf(listing, configurations())) : json({ error: { code: 'package_not_found', message: 'Not found' } }, 404);
    }

    if (path === '/api/v1/packages') return json(packages.catalog);
    if (path === `/api/v1/packages/${PACKAGE_ID}`) return json({ ...packages.package, configurations: configurations() });
    if (path === '/api/v1/package-configurations') return json(configurations());
    if (path === '/api/v1/package-configurations/pcfg_notes') return json({ ...packages.configuration, ...notesSetUp });
    if (path === `/api/v1/package-configurations/${CONFIGURATION_ID}`) return json(options.withoutDashboard ? { ...packages.configuration, entry: null } : packages.configuration);
    if (path === `/api/v1/package-configurations/${TEAM_ID}`) return json(teamDetail);
    if (path === `/api/v1/package-configurations/${personalSummary.id}`) return json({ ...packages.configuration, ...personal });
    if (path === `/api/v1/package-configurations/${FOLLOWUP_ID}`) {
      // The first read shows the problems; later reads (Check again) find them fixed.
      followupReads += 1;
      if (followupReads > 1 && options.recovers) recovered = true;
      return json(recovered
        ? { ...followupDetail, status: 'active', status_detail: null, health_status: 'ok', health_issue_count: 0, health: { status: 'ok', issues: [] } } : followupDetail);
    }
    if (path === '/api/v1/package-plans' && method === 'POST') {
      if (options.bundledUpdate && body.configuration_id === PERSONAL_ID) {
        return json({ ...packages.plans.new, configuration_id: PERSONAL_ID, package_version: recorded.product.installed_version });
      }
      if (body.configuration_id === notesSetUp.id && notesAccepted) {
        return json({ ...packages.plans.new, package_id: NOTES_ID, package_version: '1.1.0', configuration_id: notesSetUp.id });
      }
      if (!body.config?.collector?.agent_id || !body.config?.handlers?.length) {
        return json(packages.errors.invalid_config_required.body, packages.errors.invalid_config_required.status);
      }
      return json({ ...packages.plans.new, project_id: body.project_id ?? null });
    }
    if (path === `/api/v1/package-plans/${packages.plans.new.plan_id}/apply`) {
      if (options.bundledUpdate) {
        if (apply === 'done') personal.package_version = recorded.product.installed_version;
        return json({ ...packages.apply[apply], configuration_id: PERSONAL_ID });
      }
      if (notesAccepted) {
        if (apply === 'done') notesSetUp.package_version = '1.1.0';
        return json({ ...packages.apply[apply], configuration_id: notesSetUp.id });
      }
      applied = true;
      return json(packages.apply[apply]);
    }
    if (path === `/api/v1/package-plans/${packages.plans.new.plan_id}`) return json(apply === 'done' ? packages.plans.applied : packages.plans.failed);

    if (path === '/api/v1/dashboard/issues' && method === 'GET') {
      const shown = notification && !dismissed;
      const changed = dismissStatus === 409 && dismissAttempted;
      return json({
        generated_at: new Date().toISOString(),
        summary: { total: shown ? 1 : 0, warning: 0, critical: shown ? 1 : 0, info: 0, truncated: false },
        issues: shown ? [{
          id: ISSUE_ID, severity: 'critical', kind: 'app_unhealthy', title: followupSummary.title,
          detail: changed ? `${FOLLOWUP_ISSUES[0].title} and 3 more` : `${FOLLOWUP_ISSUES[0].title} and ${FOLLOWUP_ISSUES.length - 1} more`,
          resource: { type: 'app', id: FOLLOWUP_ID, label: followupSummary.title }, observed_at: null,
          action_url: `/apps/${FOLLOWUP_ID}`, action_label: 'View', dismiss_token: changed ? 'tokenfedcba9876543210fedcba98765' : 'token0123456789abcdef0123456789ab',
        }] : [],
      });
    }
    if (path === `/api/v1/dashboard/issues/apps/${FOLLOWUP_ID}/dismiss`) {
      dismissAttempted = true;
      if (dismissStatus === 200) dismissed = true;
      return dismissStatus === 200 ? json({ ok: true })
        : json({ error: { code: 'stale_incident', message: 'The incident changed.' } }, dismissStatus);
    }
    return json({ error: { code: 'not_found', message: 'Not mocked' } }, 404);
  });
  return { requests };
}
