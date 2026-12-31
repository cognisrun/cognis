import { ApiError } from '$lib/api/client';
import type {
  StoreAudience, StoreAudienceChange, StoreAudienceRef, StoreAudienceRequest, StoreCapability, StoreExpectedAudience, StoreGrowthItem,
  PackageConfigurationSummary, StoreListing, StoreProduct, StoreUpdatePreview, StoreVersion, StoreVisibility,
} from '$lib/types/api';

/** `1.10.0` is newer than `1.9.0`: versions are compared number by number, as the server does. */
export function compareVersions(a: string, b: string): number {
  const left = a.split('.').map(Number);
  const right = b.split('.').map(Number);
  for (let index = 0; index < Math.max(left.length, right.length); index += 1) {
    const difference = (left[index] ?? 0) - (right[index] ?? 0);
    if (difference) return difference;
  }
  return 0;
}

/** A release may already be installed while the saved app still needs its plan. */
export function appUpdateVersion(listing: StoreListing | undefined | null, app: PackageConfigurationSummary): string | null {
  if (!listing || !app.can_manage || app.status === 'removed') return null;
  if (listing.update_available) return listing.latest_version;
  const version = listing.installed_version;
  return version && compareVersions(version, app.package_version) > 0 ? version : null;
}

export const audienceKey = (audience: StoreAudienceRef): string => `${audience.type}:${audience.id ?? ''}`;

/** The request body of an audience: a project names its ID, the others send no ID. */
export function audienceRequest(audience: StoreAudienceRef): StoreAudienceRequest {
  return audience.type === 'project' ? { type: 'project', id: audience.id as string } : { type: audience.type };
}

export const versionOf = (product: Pick<StoreProduct, 'versions'>, version: string): StoreVersion | undefined =>
  product.versions.find((item) => item.version === version);

/**
 * One capability of a release as the person sees it next to an update: `isNew` for a whole new capability, `newDetails`
 * for new plain-language items of one they have, `changed` when only a technical detail changed that the words do not
 * tell apart. The server decides all three (the rule that decides consent); this only shows them.
 */
export interface CapabilityLine { capability: StoreCapability; isNew: boolean; newDetails: string[]; changed: boolean }

export function capabilityLines(after: StoreCapability[], growth: StoreGrowthItem[]): CapabilityLine[] {
  const byCode = new Map(growth.map((item) => [item.code, item]));
  return after.map((capability) => {
    const item = byCode.get(capability.code);
    if (!item) return { capability, isNew: false, newDetails: [], changed: false };
    return { capability, isNew: item.new_capability, newDetails: item.items, changed: !item.new_capability && item.items.length === 0 };
  });
}

/** What moving the audiences that start from one release to another adds, as the server computed it for them. */
export interface ReleaseComparison {
  from: string;
  to: string;
  /** The audiences that start from `from`. */
  audiences: StoreAudience[];
  /** What the starting release can do; null when it is not one the person can see. */
  before: StoreCapability[] | null;
  after: StoreCapability[];
  lines: CapabilityLine[];
  /** The update needs the person's OK. */
  grew: boolean;
  /** The release begins to run its own programs. */
  runsPrograms: boolean;
}

/** One comparison per distinct release the audiences start from, oldest first: an acceptance covers all of them. */
export function compareFromEach(product: Pick<StoreProduct, 'versions'>, audiences: StoreAudience[]): ReleaseComparison[] {
  const starts = [...new Set(audiences.map((item) => item.version))].sort(compareVersions);
  return starts.flatMap((from) => {
    const group = audiences.filter((item) => item.version === from);
    const previews = group.map((item) => item.update).filter((item): item is StoreUpdatePreview => item !== null);
    if (!previews.length) return [];
    const to = previews[0].to_version;
    const target = versionOf(product, to);
    if (!target) return [];
    const growth = previews.flatMap((item) => item.items);
    return [{
      from, to, audiences: group,
      before: versionOf(product, from)?.capabilities ?? null,
      after: target.capabilities,
      lines: capabilityLines(target.capabilities, growth),
      grew: previews.some((item) => item.needs_ok),
      runsPrograms: previews.some((item) => item.becomes_executable),
    }];
  });
}

/** The update this audience's waiting OK is for: the server only previews a release the person can review. */
const waitingForOk = (item: StoreAudience): boolean =>
  item.pending_version !== null && item.update !== null && item.update.to_version === item.pending_version;

/** The audiences the caller manages that have a newer release to move to, including ones whose waiting update is gone. */
export function updatable(product: Pick<StoreProduct, 'audiences'>): StoreAudience[] {
  return product.audiences.filter((item) => item.can_manage && item.update !== null && !waitingForOk(item));
}

/** Audiences whose waiting update can no longer be accepted. */
export function staleUpdates(product: Pick<StoreProduct, 'audiences'>): StoreAudience[] {
  return product.audiences.filter((item) => item.can_manage && item.pending_version !== null && !waitingForOk(item));
}

export interface PendingUpdate { version: string; audiences: StoreAudience[] }

/** The updates waiting for the caller's OK that can be reviewed, one per version; accepting a version takes every audience waiting for it. */
export function pendingUpdates(product: Pick<StoreProduct, 'audiences'>): PendingUpdate[] {
  const groups = new Map<string, StoreAudience[]>();
  for (const item of product.audiences) {
    if (!item.can_manage || !waitingForOk(item)) continue;
    groups.set(item.pending_version!, [...(groups.get(item.pending_version!) ?? []), item]);
  }
  return [...groups].map(([version, audiences]) => ({ version, audiences })).sort((a, b) => compareVersions(a.version, b.version));
}

/** The audiences a person reviewed, with the release each started from: what an accept must be bound to. */
export const reviewedAudiences = (audiences: StoreAudience[]): StoreExpectedAudience[] =>
  audiences.map((item) => ({ audience: item.audience, from_version: item.version }));

export const visibilityLabels: Record<StoreVisibility, string> = {
  private: 'Only me',
  projects: 'Projects',
  people: 'People',
  everyone: 'Everyone',
};

/** What an update did, audience by audience, in one line for the person. */
export function describeChanges(product: Pick<StoreProduct, 'audiences'>, changes: StoreAudienceChange[]): string {
  const names = new Map(product.audiences.map((item) => [audienceKey(item.audience), item.label]));
  // Nothing moved: the new release is not available where the person has the app. Never say it was updated.
  if (changes.every((change) => change.outcome === 'unchanged')) return 'Nothing was updated. This version is not available where you have the app.';
  return changes
    .filter((change) => change.outcome !== 'unchanged')
    .map((change) => {
      const label = names.get(audienceKey(change.audience)) ?? 'An audience';
      return change.outcome === 'pending'
        ? `${label}: waiting for your OK.`
        : `${label}: now on ${change.version}.`;
    })
    .join(' ');
}

export type LifecycleAction = 'get' | 'available' | 'update' | 'accept' | 'remove' | 'visibility' | 'offer' | 'withdraw';

export interface LifecycleFailure {
  message: string;
  /** What the person was looking at is out of date: read the page again. */
  refetch: boolean;
}

const count = (value: unknown): number => (typeof value === 'number' && Number.isFinite(value) ? value : 0);
const plural = (n: number, one: string, many: string): string => `${n} ${n === 1 ? one : many}`;

/** What went wrong, in words for people: never the server's text, an ID or a code. */
export function lifecycleFailure(error: unknown, action: LifecycleAction): LifecycleFailure {
  if (!(error instanceof ApiError)) return { message: 'Could not reach Cognis. Check your connection and try again.', refetch: false };
  const { status, code, details } = error;
  if (code === 'consent_required') return { message: 'Only you can get this app for yourself. Your agent cannot do it for you.', refetch: false };
  if (code === 'pending_changed' && action === 'available') {
    return { message: 'This app changed while you were looking, so nothing was made available. The page now shows the new version. Look it over, then try again.', refetch: true };
  }
  if (code === 'pending_changed' && action === 'get') {
    return { message: 'This app changed while you were looking, so nothing was added. The page now shows the new version. Look it over, then get it again.', refetch: true };
  }
  // The host of another instance, when the app comes from one.
  const instance = typeof details?.instance === 'string' ? details.instance : null;
  if (code === 'not_offered') return { message: `${instance ?? 'Cognis Store'} no longer offers this version. The page shows what is available now.`, refetch: true };
  if (code === 'instance_unavailable') return { message: `${instance ?? 'The other Cognis'} isn’t answering right now. Try again later.`, refetch: true };
  if (code === 'import_limit') return { message: `Too much was added from ${instance ?? 'the other Cognis'} today. Try again tomorrow.`, refetch: false };
  if (code === 'not_visible_to_everyone') return { message: 'Let everyone in this Cognis see the app first.', refetch: true };
  if (code === 'federation_inactive') return { message: 'This Cognis isn’t connected to other Cognis instances.', refetch: true };
  if (code === 'store_unavailable') return { message: 'Cognis Store isn’t available right now. Try again later.', refetch: false };
  if (code === 'requires_newer_cognis') return { message: 'This version needs a newer Cognis than the one you have.', refetch: true };
  if (code === 'validation_failed' && (action === 'get' || action === 'update' || action === 'accept')) {
    return { message: 'This version of the app can’t be used with this Cognis. Ask its publisher for a newer version.', refetch: false };
  }
  if (code === 'pending_changed') {
    return { message: 'The update changed while you were looking, so nothing was changed. The page shows what is waiting now.', refetch: true };
  }
  if (code === 'already_installed') return { message: 'This app is already there. The page shows how it is set up now.', refetch: true };
  if (code === 'in_use') {
    const setups = count(details?.configurations);
    return {
      message: setups > 0
        ? `${plural(setups, 'setup still uses', 'setups still use')} this app. Remove ${setups === 1 ? 'it' : 'them'} first.`
        : 'Something still uses this app. Remove its setups first.',
      refetch: true,
    };
  }
  if (code === 'tasks_running') {
    const running = count(details?.count);
    return {
      message: running > 0
        ? `${plural(running, 'task started by this app is', 'tasks started by this app are')} still running. Try again when ${running === 1 ? 'it finishes' : 'they finish'}.`
        : 'Tasks started by this app are still running. Try again when they finish.',
      refetch: false,
    };
  }
  if (code === 'version_in_use') {
    const people = count(details?.audiences);
    const setups = count(details?.configurations);
    const plans = count(details?.plans);
    const parts = [
      people > 0 ? plural(people, 'place has', 'places have') + ' it' : '',
      setups > 0 ? plural(setups, 'setup uses', 'setups use') + ' it' : '',
      plans > 0 ? plural(plans, 'change waits', 'changes wait') + ' to be applied' : '',
    ].filter(Boolean);
    return {
      message: `This version cannot be withdrawn yet: ${parts.length ? parts.join(', ') : 'people or setups still use it'}. Update or remove them first.`,
      refetch: true,
    };
  }
  if (code === 'project_not_found') return { message: 'That project is no longer available to you.', refetch: true };
  if (code === 'package_not_found' || code === 'audience_not_found' || status === 404) {
    const message = action === 'remove' ? 'This app is no longer there. The page shows what is left.'
      : action === 'update' || action === 'accept' ? 'This version is no longer available. The page shows what is available now.'
        : 'This app is no longer available to you.';
    return { message, refetch: true };
  }
  if (code === 'invalid_visibility' || (status === 422 && action === 'visibility')) {
    // The server words these for people ("Choose people with an account."), so its sentence is the one to show.
    return { message: error.message || 'Choose who can see this app: only you, some of your projects, some people or everyone.', refetch: false };
  }
  if (status === 403) {
    const message = action === 'available' ? 'You cannot make this app available there.'
      : action === 'remove' ? 'You cannot remove this app there.'
        : action === 'visibility' || action === 'offer' || action === 'withdraw' ? 'Only the person who published this app can change it.'
          : 'You cannot do this.';
    return { message, refetch: true };
  }
  const fallback: Record<LifecycleAction, string> = {
    get: 'The app could not be added. Try again.',
    available: 'The app could not be made available. Try again.',
    update: 'The app could not be updated. Try again.',
    accept: 'The update could not be accepted. Try again.',
    remove: 'The app could not be removed. Try again.',
    visibility: 'Who can see this app could not be changed. Try again.',
    offer: 'The offer could not be changed. Try again.',
    withdraw: 'This version could not be withdrawn. Try again.',
  };
  return { message: fallback[action], refetch: false };
}
