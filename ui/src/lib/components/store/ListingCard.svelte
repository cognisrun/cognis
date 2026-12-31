<script lang="ts">
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import HealthDot from '$lib/components/packages/HealthDot.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { categoryLabel, productHref, sourceLabels, type ListingAction } from '$lib/store';
  import { accentTone } from '$lib/store-art';
  import type { StoreCategory, StoreListing } from '$lib/types/api';
  import BadgeCheck from 'lucide-svelte/icons/badge-check';
  import PublisherAvatar from './PublisherAvatar.svelte';
  import RemotePublisher from './RemotePublisher.svelte';
  import './store.css';

  let { listing, categories, projectId = null, action = null }: {
    listing: StoreListing;
    categories: StoreCategory[];
    projectId?: string | null;
    /** The card's one button by the caller's state (Get, Update, Open…); null shows none. */
    action?: ListingAction | null;
  } = $props();

  const href = $derived(productHref(listing.package_id, projectId));
  // Without a banner the card shows the app's accent with its icon; a store listing has no accent and is neutral.
  const tone = $derived(accentTone(listing.accent));
</script>

<Card class="store-card flex h-full min-w-0 flex-col overflow-hidden p-0">
  <a {href} class="store-card-banner store-art" style:--art-bg={tone.background} data-ink={tone.ink} tabindex="-1" aria-hidden="true" data-testid="listing-banner">
    {#if listing.banner_url}
      <img src={listing.banner_url} alt="" loading="lazy" decoding="async" />
    {:else}
      <span class="store-hero-icon"><AppIcon src={listing.icon_url} class="store-icon h-20 w-20" /></span>
    {/if}
  </a>
  <div class="flex min-w-0 flex-1 items-start gap-3 p-4">
    <AppIcon src={listing.icon_url} class="store-icon h-12 w-12" />
    <div class="min-w-0 flex-1">
      <a {href} class="block truncate rounded-md text-base font-semibold text-foreground hover:underline focus-visible:outline focus-visible:outline-accent" data-testid="listing-card">{listing.name}</a>
      <p class="m-0 mt-0.5 line-clamp-2 text-sm text-secondary">{listing.tagline}</p>
      <p class="m-0 mt-1.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
        {#if listing.source === 'store'}
          <span class="flex min-w-0 items-center gap-1" data-testid="listing-publisher">
            <PublisherAvatar publisher={listing.publisher} class="h-4 w-4 text-xs" />
            <span class="truncate">{listing.publisher.name}</span>
            {#if listing.publisher.verified}<BadgeCheck class="h-3.5 w-3.5 shrink-0 text-accent" aria-label="Verified publisher" />{/if}
          </span>
        {:else if listing.remote}
          <RemotePublisher {listing} />
        {:else}
          <span class="truncate">{categoryLabel(categories, listing.category)} · {sourceLabels[listing.source]}</span>
        {/if}
        {#if listing.configuration_count}
          <span class="inline-flex shrink-0 items-center gap-1.5">
            <HealthDot status={listing.health_status} />
            {listing.configuration_count} {listing.configuration_count === 1 ? 'app' : 'apps'}
          </span>
        {/if}
      </p>
      {#if listing.available_for.length}<p class="m-0 mt-1 truncate text-xs text-secondary" data-testid="listing-available-for">For {listing.available_for.join(', ')}</p>{/if}
    </div>
    {#if action?.href}
      <a href={action.href} class={`store-pill mt-0.5 shrink-0 ${action.kind === 'update' ? 'strong' : ''}`}
        aria-label={`${action.label} ${listing.name}`} data-testid="listing-action" data-action={action.kind}>{action.label}</a>
    {:else if action}
      <span class="store-pill mt-0.5 max-w-[9rem] shrink whitespace-normal text-center text-xs" aria-disabled="true" data-testid="listing-action" data-action={action.kind}>{action.label}</span>
    {/if}
  </div>
</Card>
