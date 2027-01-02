import { appLaunchHref } from '$lib/packages';
import type { PackageConfigurationSummary, PackageKind, StoreCatalog, StoreCategory, StoreInstallBlocked, StoreListing } from '$lib/types/api';

/** Apps and integrations are set up (configured) by the person; a skill is simply there once got. */
export const setsUp = (kind: PackageKind): boolean => kind !== 'skill';

/** An app needs attention when its last change failed or its health is not ok. */
export const needsAttention = (item: Pick<PackageConfigurationSummary, 'status' | 'health_status'>): boolean =>
  item.status === 'needs_attention' || item.health_status !== 'ok';

/** Launcher order: apps that need attention first, then alphabetical. Removed apps are not shown. */
export function launcherOrder(items: PackageConfigurationSummary[]): PackageConfigurationSummary[] {
  return items
    .filter((item) => item.status !== 'removed')
    .sort((a, b) => Number(needsAttention(b)) - Number(needsAttention(a))
      || a.title.localeCompare(b.title, undefined, { sensitivity: 'base' }));
}

/** A product page; a setup started from a project carries the project along. */
export const productHref = (packageId: string, projectId?: string | null): string =>
  `/store/${encodeURIComponent(packageId)}${projectId ? `?project=${encodeURIComponent(projectId)}` : ''}`;

export const categoryLabel = (categories: StoreCategory[], id: string): string =>
  categories.find((item) => item.id === id)?.label ?? id;

/** Client-side search: every word of the query must appear in the name, tagline, keywords, publisher or category. */
export function searchListings(listings: StoreListing[], categories: StoreCategory[], query: string): StoreListing[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return listings;
  return listings.filter((listing) => {
    const haystack = [listing.name, listing.tagline, ...listing.keywords, listing.publisher.name, listing.category, categoryLabel(categories, listing.category)]
      .join(' ').toLowerCase();
    return words.every((word) => haystack.includes(word));
  });
}

export interface StoreRow { id: string; title: string; listings: StoreListing[] }

/** Made available to a project the caller is in: shown under *For your projects*, not again under *Shared in this Cognis*. */
const forProjects = (item: StoreListing): boolean => item.source === 'instance' && item.available_for.length > 0;

const sourceRows: { id: string; title: string; includes: (item: StoreListing) => boolean }[] = [
  { id: 'projects', title: 'For your projects', includes: forProjects },
  { id: 'instance', title: 'Shared in this Cognis', includes: (item) => item.source === 'instance' && !forProjects(item) },
];

/** What trusted instances offer now; an app someone has from one that ended its offer is only under Yours. */
export const instanceListings = (catalog: StoreCatalog): StoreListing[] =>
  catalog.listings.filter((item) => item.source === 'federated' && item.remote?.offered === true);

/** The hosts of the instances that did not answer, in one sentence; null when all did. */
export function silentInstances(catalog: StoreCatalog): string | null {
  const names = catalog.instances.filter((item) => item.status === 'unreachable').map((item) => item.instance);
  if (!names.length) return null;
  const list = new Intl.ListFormat('en', { type: 'conjunction' }).format(names);
  return `${list} ${names.length === 1 ? 'isn’t' : 'aren’t'} answering right now.`;
}

/**
 * Discover's card rows in order; empty ones are left out. The store's row is the server's list, newest first. Packages
 * that come with Cognis are not cards: they sit in their own strip (`comesWithCognis`).
 */
export function discoverRows(catalog: StoreCatalog): StoreRow[] {
  const fresh = catalog.new_on_store
    .map((id) => catalog.listings.find((item) => item.package_id === id && item.source === 'store'))
    .filter((item): item is StoreListing => item !== undefined);
  return [
    { id: 'store', title: 'New on Cognis Store', listings: fresh },
    ...sourceRows.map((row) => ({ id: row.id, title: row.title, listings: catalog.listings.filter(row.includes) })),
  ].filter((row) => row.listings.length > 0);
}

/** The packages that come with Cognis, for the quiet strip at the end of Discover; integrations have their own section. */
export const comesWithCognis = (catalog: StoreCatalog): StoreListing[] =>
  catalog.listings.filter((item) => item.source === 'bundled' && item.kind !== 'integration');

/** Connections to the person's services (Google, GitHub, Telegram…) that apps and agents then use. */
export const integrationListings = (catalog: StoreCatalog): StoreListing[] =>
  catalog.listings.filter((item) => item.kind === 'integration' && (item.source !== 'federated' || item.remote?.offered === true));

/** The hero advances every this many milliseconds while nobody points at it or is inside it. */
export const HERO_INTERVAL_MS = 7000;

/** The hero's slides: the server's `heroes` in order, only Cognis Store listings (never one that comes with Cognis). */
export const heroListings = (catalog: StoreCatalog): StoreListing[] => catalog.heroes
  .map((id) => catalog.listings.find((item) => item.package_id === id && item.source === 'store'))
  .filter((item): item is StoreListing => item !== undefined);

/** Why an app cannot be got, short enough for a button. */
export function blockedLabel(reason: StoreInstallBlocked, requiresCognis: string | null): string {
  if (reason === 'instance_unreachable') return 'Not reachable';
  if (reason === 'not_usable') return 'Not usable here';
  return requiresCognis ? `Requires Cognis ${requiresCognis}` : 'Requires a newer Cognis';
}

export interface ListingAction {
  kind: 'get' | 'update' | 'open' | 'set-up' | 'blocked';
  label: string;
  /** Where it goes; null for a state that cannot be acted on from a card. */
  href: string | null;
}

/**
 * The one button a card or hero slide shows for the caller. Get, Update and Set up lead to the product page, where the
 * Get sheet and the update panel ask; Open launches the app. Null: nothing to do from the card.
 */
export function listingAction(
  listing: StoreListing,
  { configurations, projectId = null, viewer = false }: {
    configurations: PackageConfigurationSummary[];
    projectId?: string | null;
    viewer?: boolean;
  },
): ListingAction | null {
  const product = productHref(listing.package_id, projectId);
  if (listing.install_blocked && listing.installed_version === null) {
    return viewer ? null : { kind: 'blocked', label: blockedLabel(listing.install_blocked, listing.requires_cognis), href: null };
  }
  if (listing.update_available && !viewer) return { kind: 'update', label: 'Update', href: product };
  const own = projectId ? [] : configurations.filter((item) => item.package_id === listing.package_id && item.status !== 'removed');
  if (own.length) return { kind: 'open', label: 'Open', href: own.length === 1 ? appLaunchHref(own[0]) : '/apps' };
  if (viewer) return null;
  if (listing.installed_version !== null) {
    return setsUp(listing.kind) ? { kind: 'set-up', label: 'Set up', href: product } : null;
  }
  return { kind: 'get', label: 'Get', href: product };
}

/** What a bundled app brings with a later Cognis, in words; null when nothing newer is known. */
export const comesWithText = (listing: Pick<StoreListing, 'comes_with'>): string | null => {
  if (!listing.comes_with) return null;
  return listing.comes_with.requires_cognis ? `Comes with Cognis ${listing.comes_with.requires_cognis}` : 'Comes with a later version of Cognis';
};

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** The languages an app comes in, each named in its own language (`cs` → `čeština`). */
export function languageNames(tags: string[]): string {
  return tags
    .map((tag) => {
      try {
        return new Intl.DisplayNames([tag], { type: 'language' }).of(tag) ?? tag;
      } catch {
        return tag;
      }
    })
    .join(', ');
}

export const sourceLabels: Record<StoreListing['source'], string> = { bundled: 'Included with Cognis', instance: 'Shared', store: 'Cognis Store', federated: 'Another Cognis' };

/** The product page already shows the name as its title; drop the README's own first heading when it repeats it. */
export function withoutTitle(markdown: string, name: string): string {
  const match = /^\s*#\s+(.+?)\s*(?:\r?\n|$)/.exec(markdown);
  return match && match[1].toLowerCase() === name.toLowerCase() ? markdown.slice(match[0].length) : markdown;
}

export interface ReadmeParts {
  /** The text before the first section heading: the About text. */
  about: string;
  /** The body of the README's "What you get" section, shown open; empty when it has none. */
  whatYouGet: string;
  /** Every other section, with its heading. */
  more: string;
}

/** Splits a README at its `##` headings (outside code fences) into About, What you get and the rest. */
export function readmeParts(markdown: string): ReadmeParts {
  const sections: { heading: string | null; lines: string[] }[] = [{ heading: null, lines: [] }];
  // Link reference definitions apply to the whole README, so each part carries all of them.
  const references: string[] = [];
  let fence: string | null = null;
  // A definition cannot interrupt a paragraph: it starts a block (after a blank line, a heading or another
  // definition), and its destination may sit on the next, indented line.
  let blockStart = true;
  let label: string | null = null;
  for (const line of markdown.split(/\r?\n/)) {
    const marker = /^\s*(`{3,}|~{3,})/.exec(line)?.[1];
    if (marker && (fence === null || marker.startsWith(fence))) fence = fence === null ? marker : null;
    if (fence === null) {
      const pending: string | null = label;
      label = null;
      if (pending !== null && /^\s+\S/.test(line)) { references.push(`${pending}\n${line}`); blockStart = true; continue; }
      // A label without a destination on the next line is not a definition: it stays text.
      if (pending !== null) sections[sections.length - 1].lines.push(pending);
      const definition: RegExpExecArray | null = blockStart ? /^ {0,3}\[[^\]]+\]:(.*)$/.exec(line) : null;
      blockStart = definition !== null || !line.trim() || /^#{1,6}\s/.test(line);
      if (definition && definition[1].trim()) { references.push(line); continue; }
      if (definition) { label = line; continue; }
    }
    const heading = fence === null ? /^##\s+(.+?)\s*#*\s*$/.exec(line) : null;
    if (heading) sections.push({ heading: heading[1], lines: [line] });
    else sections[sections.length - 1].lines.push(line);
  }
  if (label !== null) sections[sections.length - 1].lines.push(label);
  const offer = sections.find((section) => section.heading !== null && /^what you get$/i.test(section.heading));
  const withReferences = (text: string) => (text && references.length ? `${text}\n\n${references.join('\n')}` : text);
  return {
    about: withReferences(sections[0].lines.join('\n').trim()),
    whatYouGet: withReferences(offer ? offer.lines.slice(1).join('\n').trim() : ''),
    more: withReferences(sections.slice(1).filter((section) => section !== offer).map((section) => section.lines.join('\n').trim()).join('\n\n')),
  };
}

export type ShotShape = 'phone' | 'wide';

/** A landscape image is a desktop capture, any other one a phone panel. */
export function shotShape(size: { width: number; height: number }): ShotShape {
  return size.width > size.height ? 'wide' : 'phone';
}

/** Phone panels (portrait) first, desktop captures (landscape) last; otherwise the publisher's order. Unknown shapes count as phone. */
export function orderShots<T extends { url: string }>(shots: T[], shapes: Record<string, ShotShape>): T[] {
  return [...shots.filter((shot) => shapes[shot.url] !== 'wide'), ...shots.filter((shot) => shapes[shot.url] === 'wide')];
}

/** A link from a package's own metadata is shown only when it is an http(s) URL. */
export function webUrl(value: string | null | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : null;
  } catch {
    return null;
  }
}
